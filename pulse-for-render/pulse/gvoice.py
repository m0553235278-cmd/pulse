"""Google Voice ↔ Pulse via Gmail IMAP/SMTP. No Twilio."""

from __future__ import annotations

import email
import imaplib
import logging
import re
import smtplib
from email.header import decode_header
from email.message import EmailMessage
from email.utils import parseaddr

from . import db, settings as S

log = logging.getLogger("pulse.gvoice")

FROM_RE = re.compile(
    r"1(\d{10,11})\.1(\d{10,11})\.?@txt\.voice\.google\.com",
    re.I,
)
FOOTER_RE = re.compile(
    r"(To respond to this text message|To reply to this message|YOUR ACCOUNT).*",
    re.I | re.S,
)


def configured(cfg: dict | None = None) -> bool:
    cfg = cfg or S.load()
    return bool(cfg.get("gvoice_number") and cfg.get("gmail_address") and cfg.get("gmail_app_password"))


def _norm_us(num: str) -> str:
    d = re.sub(r"\D", "", num or "")
    if len(d) == 11 and d.startswith("1"):
        d = d[1:]
    if len(d) == 10:
        return "+1" + d
    if num.startswith("+"):
        return "+" + re.sub(r"\D", "", num)
    return "+" + d if d else ""


def _decode(val) -> str:
    if not val:
        return ""
    parts = decode_header(val)
    out = []
    for chunk, enc in parts:
        if isinstance(chunk, bytes):
            out.append(chunk.decode(enc or "utf-8", errors="replace"))
        else:
            out.append(chunk)
    return "".join(out)


def _plain_body(msg: email.message.Message) -> str:
    if msg.is_multipart():
        for part in msg.walk():
            if part.get_content_type() == "text/plain" and "attachment" not in str(part.get("Content-Disposition") or ""):
                raw = part.get_payload(decode=True) or b""
                return raw.decode(part.get_content_charset() or "utf-8", errors="replace")
        return ""
    raw = msg.get_payload(decode=True) or b""
    if isinstance(raw, bytes):
        return raw.decode(msg.get_content_charset() or "utf-8", errors="replace")
    return str(raw)


def _sms_text(body: str) -> str:
    text = body.replace("\r\n", "\n").strip()
    text = FOOTER_RE.sub("", text).strip()
    # common GV wrappers
    text = re.sub(r"^.*sent you an? (SMS|text message):\s*", "", text, flags=re.I)
    lines = [ln.strip() for ln in text.split("\n")]
    keep = []
    for ln in lines:
        if re.match(r"^(play message|https?://voice\.google|this message was sent)", ln, re.I):
            break
        keep.append(ln)
    return "\n".join(keep).strip()


def parse_inbound(msg: email.message.Message) -> dict | None:
    mid = (msg.get("Message-ID") or "").strip()
    raw_from = msg.get("From") or ""
    _, addr = parseaddr(raw_from)
    m = FROM_RE.search(addr) or FROM_RE.search(raw_from)
    if not m:
        # sometimes only in Reply-To
        rt = msg.get("Reply-To") or ""
        m = FROM_RE.search(rt)
        addr = parseaddr(rt)[1] or addr
    if not m:
        return None
    gv, sender = m.group(1), m.group(2)
    body = _sms_text(_plain_body(msg))
    if not body:
        return None
    return {
        "id": mid or f"{addr}:{msg.get('Date')}",
        "from_email": addr,
        "reply_to": parseaddr(msg.get("Reply-To") or addr)[1] or addr,
        "subject": _decode(msg.get("Subject")),
        "gv": _norm_us(gv),
        "sender": _norm_us(sender),
        "body": body,
    }


def send_sms(to_email: str, subject: str, body: str, cfg: dict | None = None) -> None:
    cfg = cfg or S.load()
    user = cfg["gmail_address"]
    pw = cfg["gmail_app_password"].replace(" ", "")
    msg = EmailMessage()
    msg["From"] = user
    msg["To"] = to_email
    msg["Subject"] = subject if subject.lower().startswith("re:") else f"Re: {subject or 'SMS'}"
    msg.set_content(body)
    with smtplib.SMTP_SSL("smtp.gmail.com", 465, timeout=20) as smtp:
        smtp.login(user, pw)
        smtp.send_message(msg)


def fetch_new() -> list[dict]:
    cfg = S.load()
    if not configured(cfg):
        return []
    user = cfg["gmail_address"]
    pw = cfg["gmail_app_password"].replace(" ", "")
    out: list[dict] = []
    imap = imaplib.IMAP4_SSL("imap.gmail.com", timeout=20)
    try:
        imap.login(user, pw)
        imap.select("INBOX")
        typ, data = imap.search(None, '(FROM "txt.voice.google.com")')
        if typ != "OK":
            return []
        ids = (data[0] or b"").split()
        # newest last; only check the tail
        for eid in ids[-40:]:
            typ, raw = imap.fetch(eid, "(RFC822)")
            if typ != "OK" or not raw or not raw[0]:
                continue
            msg = email.message_from_bytes(raw[0][1])
            parsed = parse_inbound(msg)
            if not parsed:
                continue
            if db.seen_mail(parsed["id"]):
                continue
            db.mark_mail(parsed["id"])
            out.append(parsed)
    finally:
        try:
            imap.logout()
        except Exception:
            pass
    return out


def test_login(gmail: str, app_password: str) -> None:
    pw = app_password.replace(" ", "")
    imap = imaplib.IMAP4_SSL("imap.gmail.com", timeout=20)
    try:
        imap.login(gmail.strip(), pw)
    finally:
        try:
            imap.logout()
        except Exception:
            pass

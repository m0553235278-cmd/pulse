"""Twilio send / signature helpers."""

from __future__ import annotations

import logging
from typing import Any

from twilio.base.exceptions import TwilioRestException
from twilio.request_validator import RequestValidator
from twilio.rest import Client
from twilio.twiml.messaging_response import MessagingResponse

from . import settings as S

log = logging.getLogger("pulse.sms")


def split_sms(text: str, limit: int = 1500) -> list[str]:
    text = (text or "").strip()
    if not text:
        return []
    if len(text) <= limit:
        return [text]
    parts: list[str] = []
    rest = text
    while rest:
        if len(rest) <= limit:
            parts.append(rest)
            break
        cut = rest[:limit]
        brk = max(cut.rfind("\n"), cut.rfind(". "), cut.rfind(" "))
        if brk < limit * 0.5:
            brk = limit
        parts.append(rest[:brk].strip())
        rest = rest[brk:].strip()
    return [p for p in parts if p]


def twiml_for(text: str) -> str:
    resp = MessagingResponse()
    for part in split_sms(text) or [""]:
        if part:
            resp.message(part)
    return str(resp)


def validate_request(url: str, params: dict[str, Any], signature: str) -> bool:
    cfg = S.load()
    token = cfg.get("twilio_auth_token") or ""
    if not token or not cfg.get("validate_signatures"):
        return True
    if not signature:
        return False
    validator = RequestValidator(token)
    # Twilio signs the exact URL it requested
    candidates = [url]
    if url.startswith("http://"):
        candidates.append("https://" + url[len("http://") :])
    base = (cfg.get("public_base_url") or "").rstrip("/")
    if base:
        candidates.append(base + "/sms")
    for cand in candidates:
        try:
            if validator.validate(cand, params, signature):
                return True
        except Exception:
            continue
    return False


def send_sms(to: str, body: str, from_number: str | None = None) -> list[dict[str, Any]]:
    cfg = S.load()
    if not S.twilio_ready(cfg):
        raise RuntimeError("Twilio is not configured")
    client = Client(cfg["twilio_account_sid"], cfg["twilio_auth_token"])
    frm = from_number or cfg["twilio_phone_number"]
    out = []
    for part in split_sms(body):
        try:
            msg = client.messages.create(to=to, from_=frm, body=part)
            out.append({"sid": msg.sid, "status": msg.status, "body": part})
        except TwilioRestException as e:
            log.exception("Twilio send failed")
            raise RuntimeError(str(e)) from e
    return out

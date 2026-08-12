"""Buy or reuse a Twilio number and point SMS at Pulse. No console clicking."""

from __future__ import annotations

import logging
from typing import Any

from twilio.base.exceptions import TwilioRestException
from twilio.rest import Client

from . import settings as S

log = logging.getLogger("pulse.provision")

AREA_CODES = ("845", "917", "212", "646", "201", "718", "347", "929", "516", "914")


def _sms_capable(number) -> bool:
    caps = getattr(number, "capabilities", None)
    if caps is None:
        return True
    if isinstance(caps, dict):
        return bool(caps.get("sms") or caps.get("SMS"))
    return bool(getattr(caps, "sms", True))


def _webhook() -> str:
    info = S.public_view()
    url = info.get("webhook_url") or ""
    if not url:
        raise RuntimeError("No public webhook URL. Pulse isn't reachable from the internet.")
    return url


def _point(client: Client, sid: str, webhook: str):
    return client.incoming_phone_numbers(sid).update(
        sms_url=webhook,
        sms_method="POST",
        sms_fallback_url=webhook,
        sms_fallback_method="POST",
        friendly_name="Pulse",
    )


def provision(sid: str, token: str, area_code: str = "845") -> dict[str, Any]:
    sid = (sid or "").strip()
    token = (token or "").strip()
    if not sid.startswith("AC") or len(sid) < 30:
        raise RuntimeError("That doesn't look like a Twilio Account SID (starts with AC).")
    if len(token) < 20:
        raise RuntimeError("That doesn't look like a Twilio Auth Token.")

    client = Client(sid, token)
    try:
        account = client.api.accounts(sid).fetch()
    except TwilioRestException as e:
        raise RuntimeError(f"Twilio rejected those keys: {e.msg}") from e

    webhook = _webhook()
    existing = client.incoming_phone_numbers.list(limit=30)
    sms_nums = [n for n in existing if _sms_capable(n)]
    chosen = sms_nums[0] if sms_nums else (existing[0] if existing else None)
    action = "connected"

    if chosen:
        try:
            chosen = _point(client, chosen.sid, webhook)
        except TwilioRestException as e:
            raise RuntimeError(f"Couldn't point the number at Pulse: {e.msg}") from e
    else:
        wanted = []
        ac = "".join(c for c in (area_code or "") if c.isdigit())[:3]
        if ac:
            wanted.append(ac)
        wanted.extend(a for a in AREA_CODES if a != ac)
        wanted.append("")  # any US local
        last = None
        for code in wanted:
            try:
                kwargs: dict[str, Any] = {"sms_enabled": True, "limit": 8}
                if code:
                    kwargs["area_code"] = int(code)
                avail = client.available_phone_numbers("US").local.list(**kwargs)
                if not avail:
                    continue
                chosen = client.incoming_phone_numbers.create(
                    phone_number=avail[0].phone_number,
                    sms_url=webhook,
                    sms_method="POST",
                    friendly_name="Pulse",
                )
                action = "purchased"
                break
            except TwilioRestException as e:
                last = e
                continue
        if not chosen:
            msg = last.msg if last else "No US SMS numbers were available."
            raise RuntimeError(
                f"Couldn't buy a number: {msg} "
                "On a trial, grab a number once in the Twilio console (Get a Twilio number), then click again."
            )

    saved = S.save(
        {
            "twilio_account_sid": sid,
            "twilio_auth_token": token,
            "twilio_phone_number": chosen.phone_number,
        }
    )
    return {
        "ok": True,
        "action": action,
        "phone": chosen.phone_number,
        "sid": chosen.sid,
        "account": getattr(account, "friendly_name", None),
        "status": getattr(account, "status", None),
        "webhook": webhook,
        "settings": S.public_view(saved),
    }

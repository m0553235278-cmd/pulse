"""Persisted Pulse settings. Free personal line is provisioned automatically."""

from __future__ import annotations

import json
import os
import secrets
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = Path(os.environ.get("PULSE_DATA") or (ROOT / "data"))
SETTINGS_PATH = DATA_DIR / "settings.json"

DEFAULTS: dict[str, Any] = {
    "agent_name": "Pulse",
    "agent_persona": "Warm, concise, resourceful. Texts like a sharp friend — never corporate.",
    "twilio_account_sid": "",
    "twilio_auth_token": "",
    "twilio_phone_number": "",
    "public_base_url": "",
    "validate_signatures": True,
    "owner_phone": "",
    "personal_token": "",
    "ntfy_topic": "",
    "ntfy_replies": True,
    "gvoice_number": "",
    "gmail_address": "",
    "gmail_app_password": "",
}


def _host_guess(port: int = 8787) -> str:
    for key in ("PUBLIC_BASE_URL", "RENDER_EXTERNAL_URL"):
        v = (os.environ.get(key) or "").strip().rstrip("/")
        if v:
            return v if v.startswith("http") else f"https://{v}"
    railway = (os.environ.get("RAILWAY_PUBLIC_DOMAIN") or "").strip()
    if railway:
        return railway if railway.startswith("http") else f"https://{railway}"
    fly = (os.environ.get("FLY_APP_NAME") or "").strip()
    if fly:
        return f"https://{fly}.fly.dev"
    sid = os.environ.get("E2B_SANDBOX_ID", "").strip()
    if sid:
        return f"https://{port}-{sid}.e2b.app"
    return ""


def _sandbox_guess(port: int = 8787) -> str:
    return _host_guess(port)


def _token() -> str:
    raw = secrets.token_urlsafe(12)
    return "".join(c for c in raw if c.isalnum()).lower()[:10]


def _persist(data: dict[str, Any]) -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    SETTINGS_PATH.write_text(json.dumps(data, indent=2))


def provision(data: dict[str, Any]) -> dict[str, Any]:
    changed = False
    env_base = _host_guess()
    if env_base and data.get("public_base_url") != env_base:
        data["public_base_url"] = env_base
        changed = True
    elif not data.get("public_base_url"):
        guess = _host_guess()
        if guess:
            data["public_base_url"] = guess
            changed = True
    if not data.get("personal_token"):
        data["personal_token"] = _token()
        changed = True
    if not data.get("ntfy_topic"):
        data["ntfy_topic"] = "pulse-" + data["personal_token"]
        changed = True
    if changed:
        _persist(data)
    return data


def load() -> dict[str, Any]:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    data = dict(DEFAULTS)
    if SETTINGS_PATH.exists():
        try:
            data.update(json.loads(SETTINGS_PATH.read_text()))
        except Exception:
            pass
    return provision(data)


def save(patch: dict[str, Any]) -> dict[str, Any]:
    data = load()
    allowed = set(DEFAULTS) | {"public_base_url"}
    for k, v in patch.items():
        if k not in allowed:
            continue
        if k in {"twilio_auth_token", "gmail_app_password"} and isinstance(v, str) and set(v) <= set("•*") and len(v) > 4:
            continue
        if v is None:
            continue
        if k == "personal_token":
            continue  # never overwrite the free line from the form
        if isinstance(v, str) and k != "agent_persona":
            data[k] = v.strip()
        elif isinstance(v, str):
            data[k] = v.strip()
        else:
            data[k] = v
    _persist(data)
    return data


def line_info(data: dict[str, Any] | None = None) -> dict[str, Any]:
    data = data or load()
    base = (data.get("public_base_url") or "").rstrip("/")
    token = data.get("personal_token") or ""
    topic = data.get("ntfy_topic") or ""
    code = "PULSE-" + (token[-4:] or "LINE").upper()
    talk = f"{base}/t/{token}" if base and token else f"/t/{token}"
    return {
        "line_code": code,
        "personal_token": token,
        "talk_url": talk,
        "ntfy_topic": topic,
        "ntfy_url": f"https://ntfy.sh/{topic}" if topic else "",
        "ntfy_app": f"ntfy://ntfy.sh/{topic}" if topic else "",
        "ntfy_replies": bool(data.get("ntfy_replies", True)),
    }


def public_view(data: dict[str, Any] | None = None) -> dict[str, Any]:
    data = dict(data or load())
    token = data.get("twilio_auth_token") or ""
    data["twilio_auth_token_set"] = bool(token)
    data["twilio_auth_token"] = ("•" * 12) if token else ""
    data["twilio_configured"] = bool(
        data.get("twilio_account_sid") and token and data.get("twilio_phone_number")
    )
    gpw = data.get("gmail_app_password") or ""
    data["gmail_app_password_set"] = bool(gpw)
    data["gmail_app_password"] = ("•" * 12) if gpw else ""
    data["gvoice_configured"] = bool(
        data.get("gvoice_number") and data.get("gmail_address") and gpw
    )
    data["live_number"] = data.get("twilio_phone_number") or data.get("gvoice_number") or ""
    base = (data.get("public_base_url") or "").rstrip("/")
    data["webhook_url"] = f"{base}/sms" if base else ""
    data["status_url"] = f"{base}/sms/status" if base else ""
    data.update(line_info(data))
    data["free_live"] = True
    return data


def twilio_ready(data: dict[str, Any] | None = None) -> bool:
    data = data or load()
    return bool(
        data.get("twilio_account_sid")
        and data.get("twilio_auth_token")
        and data.get("twilio_phone_number")
    )

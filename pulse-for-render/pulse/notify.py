"""Free lock-screen pings via ntfy.sh — no account, no card."""

from __future__ import annotations

import logging

import httpx

from . import settings as S

log = logging.getLogger("pulse.notify")


async def ping(title: str, body: str, *, priority: str = "default") -> None:
    cfg = S.load()
    info = S.line_info(cfg)
    topic = info.get("ntfy_topic") or ""
    if not topic:
        return
    click = info.get("talk_url") or ""
    try:
        async with httpx.AsyncClient(timeout=8.0) as client:
            await client.post(
                f"https://ntfy.sh/{topic}",
                content=(body or "").encode("utf-8")[:1800],
                headers={
                    "Title": (title or "Pulse")[:80],
                    "Tags": "speech_balloon",
                    "Priority": priority,
                    "Click": click,
                    "Icon": f"{(cfg.get('public_base_url') or '').rstrip('/')}/static/img/pulse-avatar.png",
                },
            )
    except Exception:
        log.exception("ntfy ping failed")


async def maybe_reply_ping(text: str) -> None:
    if not S.load().get("ntfy_replies", True):
        return
    await ping("Pulse", text, priority="default")


async def reminder_ping(text: str) -> None:
    await ping("Pulse reminder", text, priority="high")

"""Pulse — personal SMS agent. Dashboard + Twilio webhook."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from fastapi import FastAPI, Form, Request, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles

from pulse import agent, db, gvoice, notify, provision, settings as S
from pulse import sms as smsio

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
log = logging.getLogger("pulse")

ROOT = Path(__file__).resolve().parent
STATIC = ROOT / "static"
PORT = int(os.environ.get("PORT", "8787"))

SIM_DEFAULT = "+15555550100"


class Hub:
    def __init__(self) -> None:
        self.clients: set[WebSocket] = set()

    async def add(self, ws: WebSocket) -> None:
        await ws.accept()
        self.clients.add(ws)

    def discard(self, ws: WebSocket) -> None:
        self.clients.discard(ws)

    async def broadcast(self, payload: dict[str, Any]) -> None:
        dead = []
        data = json.dumps(payload, default=str)
        for ws in list(self.clients):
            try:
                await ws.send_text(data)
            except Exception:
                dead.append(ws)
        for ws in dead:
            self.discard(ws)


hub = Hub()


async def reminder_loop() -> None:
    await asyncio.sleep(2)
    while True:
        try:
            now = datetime.now(timezone.utc).isoformat()
            due = db.due_reminders(now)
            for rem in due:
                body = f"Reminder: {rem['body']}"
                db.add_message(rem["phone"], "out", body, source="reminder")
                db.mark_reminder_sent(rem["id"])
                if S.twilio_ready() and not rem["phone"].startswith("+1555555"):
                    try:
                        smsio.send_sms(rem["phone"], body)
                    except Exception:
                        log.exception("Failed to send reminder SMS to %s", rem["phone"])
                # Google Voice reminders: we only have a reply-to after they've texted us.
                # Store last reply-to on the user label field if present.
                if gvoice.configured() and rem.get("phone"):
                    reply_to = db.get_fact(rem["phone"], "gvoice_reply_to") or ""
                    if "@txt.voice.google.com" in reply_to:
                        try:
                            gvoice.send_sms(reply_to, "Pulse", body)
                        except Exception:
                            log.exception("GV reminder send failed")
                try:
                    await notify.reminder_ping(body)
                except Exception:
                    log.exception("reminder ping")
                await hub.broadcast(
                    {
                        "type": "message",
                        "phone": rem["phone"],
                        "direction": "out",
                        "body": body,
                        "source": "reminder",
                    }
                )
                await hub.broadcast({"type": "refresh"})
        except Exception:
            log.exception("reminder loop")
        await asyncio.sleep(12)


@asynccontextmanager
async def lifespan(app: FastAPI):
    db.init()
    S.load()
    # seed a simulator thread so the inbox isn't a blank stare
    if not db.get_user(SIM_DEFAULT):
        db.upsert_user(SIM_DEFAULT, name="You", label="Simulator")
        db.upsert_user(SIM_DEFAULT, intro_sent=1)
        db.add_message(
            SIM_DEFAULT,
            "out",
            "Hey — I'm Pulse. This is your free line. Text me like a person.\n\nTry: “remember my coffee is an oat latte”, “add milk to groceries”, “remind me to stretch in 2 minutes”, or “weather in Brooklyn”.",
            source="system",
        )
    tasks = [
        asyncio.create_task(reminder_loop()),
        asyncio.create_task(gvoice_loop()),
    ]
    log.info("Pulse up on port %s", PORT)
    yield
    for t in tasks:
        t.cancel()


async def gvoice_loop() -> None:
    await asyncio.sleep(4)
    while True:
        try:
            if gvoice.configured():
                items = await asyncio.to_thread(gvoice.fetch_new)
                for item in items:
                    phone = item["sender"]
                    db.touch_user(phone)
                    db.set_facts(phone, "gvoice_reply_to", item["reply_to"])
                    db.add_message(phone, "in", item["body"], source="gvoice")
                    await hub.broadcast(
                        {
                            "type": "message",
                            "phone": phone,
                            "direction": "in",
                            "body": item["body"],
                            "source": "gvoice",
                        }
                    )
                    result = await agent.handle(phone, item["body"], source="gvoice")
                    db.add_message(phone, "out", result["reply"], source="gvoice")
                    try:
                        await asyncio.to_thread(
                            gvoice.send_sms,
                            item["reply_to"],
                            item.get("subject") or "Pulse",
                            result["reply"],
                        )
                    except Exception:
                        log.exception("GV reply send failed")
                    await hub.broadcast(
                        {
                            "type": "message",
                            "phone": phone,
                            "direction": "out",
                            "body": result["reply"],
                            "source": "gvoice",
                            "meta": result,
                        }
                    )
                    await notify.maybe_reply_ping(result["reply"])
        except Exception:
            log.exception("gvoice loop")
        await asyncio.sleep(12)


app = FastAPI(title="Pulse", version="1.0.0", lifespan=lifespan)
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)
app.mount("/static", StaticFiles(directory=STATIC), name="static")


@app.get("/")
async def index():
    return FileResponse(STATIC / "index.html")


@app.get("/go")
async def go_talk():
    info = S.line_info()
    token = info.get("personal_token") or ""
    return RedirectResponse(f"/t/{token}")


@app.get("/t/{token}")
async def talk(token: str):
    info = S.line_info()
    if token != info.get("personal_token"):
        return JSONResponse({"error": "unknown line"}, 404)
    return FileResponse(STATIC / "index.html")


@app.get("/favicon.png")
async def favicon():
    return FileResponse(STATIC / "img" / "pulse-avatar.png")


@app.get("/sw.js")
async def service_worker():
    return FileResponse(STATIC / "sw.js", media_type="application/javascript")


@app.get("/manifest.webmanifest")
async def manifest():
    info = S.line_info()
    return JSONResponse(
        {
            "name": "Pulse",
            "short_name": "Pulse",
            "description": "Your AI, one text away.",
            "start_url": f"/t/{info.get('personal_token')}",
            "scope": "/",
            "display": "standalone",
            "background_color": "#090a0c",
            "theme_color": "#090a0c",
            "icons": [
                {
                    "src": "/static/img/pulse-avatar.png",
                    "sizes": "512x512",
                    "type": "image/png",
                    "purpose": "any maskable",
                }
            ],
        },
        media_type="application/manifest+json",
    )


@app.get("/api/line/qr")
async def line_qr():
    import io

    import qrcode
    import qrcode.image.svg

    info = S.line_info()
    url = info.get("talk_url") or "https://pulse.local"
    img = qrcode.make(
        url,
        image_factory=qrcode.image.svg.SvgPathImage,
        box_size=12,
        border=2,
    )
    buf = io.BytesIO()
    img.save(buf)
    return Response(content=buf.getvalue(), media_type="image/svg+xml")


@app.get("/api/health")
async def health():
    cfg = S.public_view()
    return {
        "ok": True,
        "agent": cfg.get("agent_name") or "Pulse",
        "free": True,
        "talk_url": cfg.get("talk_url"),
        "line_code": cfg.get("line_code"),
        "twilio": cfg["twilio_configured"],
        "webhook": cfg["webhook_url"],
    }


@app.get("/api/settings")
async def get_settings():
    return S.public_view()


@app.put("/api/settings")
async def put_settings(request: Request):
    body = await request.json()
    saved = S.save(body or {})
    return S.public_view(saved)


@app.post("/api/settings/gvoice")
async def connect_gvoice(request: Request):
    body = await request.json() or {}
    number = (body.get("gvoice_number") or "").strip()
    gmail = (body.get("gmail_address") or "").strip()
    pw = (body.get("gmail_app_password") or "").strip()
    if not pw or set(pw) <= set("•*"):
        pw = S.load().get("gmail_app_password") or ""
    if not number or not gmail or not pw:
        return JSONResponse(
            {"ok": False, "error": "Need Google Voice number, Gmail, and an app password."},
            400,
        )
    try:
        await asyncio.to_thread(gvoice.test_login, gmail, pw)
    except Exception as e:
        return JSONResponse(
            {
                "ok": False,
                "error": (
                    f"Gmail login failed: {e}. "
                    "Use an App Password, not your normal Google password. 2-Step Verification must be on."
                ),
            },
            400,
        )
    digits = re.sub(r"\D", "", number)
    if len(digits) == 10:
        number = "+1" + digits
    elif not number.startswith("+"):
        number = "+" + digits
    saved = S.save(
        {
            "gvoice_number": number,
            "gmail_address": gmail,
            "gmail_app_password": pw.replace(" ", ""),
        }
    )
    await hub.broadcast({"type": "refresh"})
    return {"ok": True, "phone": number, "settings": S.public_view(saved)}


@app.post("/api/settings/provision")
async def provision_number(request: Request):
    body = await request.json() or {}
    sid = (body.get("twilio_account_sid") or "").strip()
    token = (body.get("twilio_auth_token") or "").strip()
    if not token or set(token) <= set("•*"):
        token = S.load().get("twilio_auth_token") or ""
    area = (body.get("area_code") or "845").strip()
    try:
        result = provision.provision(sid, token, area_code=area)
        await hub.broadcast({"type": "refresh"})
        return result
    except Exception as e:
        log.exception("provision failed")
        return JSONResponse({"ok": False, "error": str(e)}, 400)


@app.post("/api/settings/test-sms")
async def test_sms(request: Request):
    body = await request.json()
    to = (body or {}).get("to") or ""
    to = re.sub(r"[^\d+]", "", to)
    if to and not to.startswith("+"):
        to = "+1" + to if len(to) == 10 else "+" + to
    if not to:
        return JSONResponse({"ok": False, "error": "Need a destination number."}, 400)
    try:
        sent = smsio.send_sms(to, "Pulse is live. You can text this number like a person.")
        db.upsert_user(to)
        db.add_message(to, "out", "Pulse is live. You can text this number like a person.", source="sms")
        await hub.broadcast({"type": "refresh"})
        return {"ok": True, "sent": sent}
    except Exception as e:
        return JSONResponse({"ok": False, "error": str(e)}, 400)


@app.get("/api/conversations")
async def list_conversations():
    return {"conversations": db.conversations()}


@app.get("/api/conversations/{phone}")
async def get_conversation(phone: str):
    phone = _norm_phone(phone)
    user = db.get_user(phone)
    if not user:
        return JSONResponse({"error": "not found"}, 404)
    return {
        "user": user,
        "messages": db.all_messages(phone),
        "memory": db.memory_snapshot(phone),
    }


@app.delete("/api/conversations/{phone}")
async def delete_conversation(phone: str):
    phone = _norm_phone(phone)
    db.delete_conversation(phone)
    await hub.broadcast({"type": "refresh"})
    return {"ok": True}


@app.post("/api/conversations")
async def new_conversation(request: Request):
    body = await request.json()
    phone = _norm_phone((body or {}).get("phone") or SIM_DEFAULT)
    label = (body or {}).get("label") or ""
    user = db.upsert_user(phone, label=label or None, intro_sent=1)
    if not db.recent_messages(phone, 1):
        db.add_message(
            phone,
            "out",
            "New thread. Text me anything.",
            source="system",
        )
    await hub.broadcast({"type": "refresh"})
    return {"user": user}


@app.post("/api/conversations/{phone}/simulate")
async def simulate(phone: str, request: Request):
    phone = _norm_phone(phone)
    body = await request.json()
    text = ((body or {}).get("body") or "").strip()
    if not text:
        return JSONResponse({"error": "empty"}, 400)
    inbound = db.add_message(phone, "in", text, source="sim")
    await hub.broadcast({"type": "message", "phone": phone, **inbound})
    result = await agent.handle(phone, text, source="sim")
    outbound = db.add_message(phone, "out", result["reply"], source="sim")
    await hub.broadcast({"type": "message", "phone": phone, **outbound, "meta": result})
    if result.get("intent") != "intro":
        await notify.maybe_reply_ping(result["reply"])
    return {"inbound": inbound, "outbound": outbound, "result": result}


@app.post("/api/conversations/{phone}/send")
async def dashboard_send(phone: str, request: Request):
    phone = _norm_phone(phone)
    body = await request.json()
    text = ((body or {}).get("body") or "").strip()
    if not text:
        return JSONResponse({"error": "empty"}, 400)
    if not S.twilio_ready():
        return JSONResponse({"error": "Twilio is not configured."}, 400)
    try:
        sent = smsio.send_sms(phone, text)
    except Exception as e:
        return JSONResponse({"error": str(e)}, 400)
    outbound = db.add_message(
        phone, "out", text, source="sms", twilio_sid=(sent[0]["sid"] if sent else None)
    )
    await hub.broadcast({"type": "message", "phone": phone, **outbound})
    return {"ok": True, "message": outbound}


@app.get("/api/conversations/{phone}/memory")
async def get_memory(phone: str):
    return db.memory_snapshot(_norm_phone(phone))


@app.put("/api/conversations/{phone}/memory")
async def put_memory(phone: str, request: Request):
    phone = _norm_phone(phone)
    body = await request.json() or {}
    if "name" in body:
        db.upsert_user(phone, name=body.get("name") or None)
    if "timezone" in body and body["timezone"]:
        db.upsert_user(phone, timezone=body["timezone"])
    if "location_name" in body:
        db.upsert_user(phone, location_name=body.get("location_name") or None)
    if body.get("fact_key") and body.get("fact_value"):
        db.set_facts(phone, body["fact_key"], body["fact_value"])
    if body.get("delete_fact"):
        db.delete_fact(phone, body["delete_fact"])
    await hub.broadcast({"type": "refresh"})
    return db.memory_snapshot(phone)


@app.post("/sms")
async def twilio_inbound(
    request: Request,
    From: str = Form(""),
    To: str = Form(""),
    Body: str = Form(""),
    MessageSid: str = Form(""),
    NumMedia: str = Form("0"),
):
    form = await request.form()
    params = {k: str(v) for k, v in form.items()}
    sig = request.headers.get("X-Twilio-Signature", "")
    # Prefer the public URL Twilio actually called
    public = (S.load().get("public_base_url") or "").rstrip("/")
    url = f"{public}/sms" if public else str(request.url)
    if S.twilio_ready() and S.load().get("validate_signatures") and not smsio.validate_request(url, params, sig):
        log.warning("Rejected Twilio signature from %s", request.client)
        return Response(status_code=403, content="invalid signature")

    phone = _norm_phone(From)
    text = (Body or "").strip()
    if not text and int(NumMedia or 0) > 0:
        text = "(sent a photo or attachment)"
    if not text:
        text = "(empty message)"

    db.add_message(phone, "in", text, source="sms", twilio_sid=MessageSid or None)
    await hub.broadcast({"type": "message", "phone": phone, "direction": "in", "body": text, "source": "sms"})

    result = await agent.handle(phone, text, source="sms")
    db.add_message(phone, "out", result["reply"], source="sms")
    await hub.broadcast(
        {"type": "message", "phone": phone, "direction": "out", "body": result["reply"], "source": "sms", "meta": result}
    )
    await notify.maybe_reply_ping(result["reply"])
    return Response(content=smsio.twiml_for(result["reply"]), media_type="application/xml")


@app.post("/sms/status")
async def twilio_status():
    return Response(status_code=204)


@app.websocket("/ws")
async def ws(ws: WebSocket):
    await hub.add(ws)
    try:
        while True:
            await ws.receive_text()
    except WebSocketDisconnect:
        hub.discard(ws)
    except Exception:
        hub.discard(ws)


def _norm_phone(raw: str) -> str:
    raw = (raw or "").strip()
    if raw.startswith("sim:"):
        return raw
    digits = re.sub(r"[^\d+]", "", raw)
    if not digits:
        return SIM_DEFAULT
    if digits.startswith("+"):
        return digits
    if len(digits) == 10:
        return "+1" + digits
    if len(digits) == 11 and digits.startswith("1"):
        return "+" + digits
    return "+" + digits if not digits.startswith("+") else digits


if __name__ == "__main__":
    import uvicorn

    uvicorn.run("app:app", host="0.0.0.0", port=PORT, reload=False)

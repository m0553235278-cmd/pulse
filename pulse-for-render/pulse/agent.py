"""Pulse's local brain — intent routing, memory, tools, SMS-sized replies."""

from __future__ import annotations

import asyncio
import re
from datetime import timedelta
from typing import Any
from urllib.parse import quote
from zoneinfo import ZoneInfo

import dateparser
from dateparser.search import search_dates

from . import db, tools

AGENT_NAME = "Pulse"

HELP_TEXT = (
    "I'm Pulse. Text me like a person.\n"
    "• remember my coffee is an oat latte\n"
    "• add milk + eggs to groceries\n"
    "• remind me to call mom at 6\n"
    "• weather / briefing\n"
    "• what's 18% of 86\n"
    "• who is Ada Lovelace\n"
    "• note: gate code 4412\n"
    "Just talk. I'll keep up."
)

INTRO = (
    "Hey — I'm Pulse, your text-message assistant. "
    "I remember things, keep lists, set reminders, check weather, look stuff up, and just talk. "
    "What's your name?"
)

LIST_WORDS = (
    r"grocer(?:y|ies)|shopping|todo|to-?dos?|tasks?|packing|wishlist|ideas?"
)

YES = re.compile(r"^\s*(y|yes|yeah|yep|yup|sure|ok|okay|please|do it|go ahead|yea)\s*[.!]?\s*$", re.I)
NO = re.compile(r"^\s*(n|no|nope|nah|cancel|never ?mind|stop|don't)\s*[.!]?\s*$", re.I)


def _clean(text: str) -> str:
    return re.sub(r"\s+", " ", (text or "").strip())


def _first_name(name: str | None) -> str | None:
    if not name:
        return None
    return name.strip().split()[0]


def _vocative(user: dict) -> str:
    n = _first_name(user.get("name"))
    return f" {n}" if n else ""


def _clip(text: str, limit: int = 1400) -> str:
    text = text.strip()
    if len(text) <= limit:
        return text
    cut = text[: limit - 1]
    if " " in cut:
        cut = cut.rsplit(" ", 1)[0]
    return cut.rstrip(",;:") + "…"


def _sentences(text: str, n: int = 2) -> str:
    parts = re.split(r"(?<=[.!?])\s+", text.strip())
    keep = [p for p in parts if p][:n]
    return " ".join(keep).strip()


# ---------------------------------------------------------------------------
# Time / reminder parsing
# ---------------------------------------------------------------------------

def _tz(user: dict) -> str:
    return user.get("timezone") or "America/New_York"


_RELATIVE = re.compile(
    r"\b(?:in)\s+(\d+)\s*(seconds?|secs?|minutes?|mins?|hours?|hrs?|days?|weeks?)\b",
    re.I,
)
_CLOCK = re.compile(
    r"\b(?:at|@)\s*(\d{1,2})(?::(\d{2}))?\s*(a\.?m\.?|p\.?m\.?)?\b",
    re.I,
)
_CLOCK_BARE = re.compile(
    r"\b(\d{1,2})(?::(\d{2}))\s*(a\.?m\.?|p\.?m\.?)\b",
    re.I,
)
_NAMED_CLOCK = re.compile(r"\b(noon|midnight|tonight|this evening|this morning)\b", re.I)
_DAY_WORD = re.compile(
    r"\b(today|tomorrow|tonight|monday|tuesday|wednesday|thursday|friday|saturday|sunday)\b",
    re.I,
)


def _clock_dt(now, hour, minute, ampm):
    hour = int(hour)
    minute = int(minute or 0)
    ap = (ampm or "").lower().replace(".", "")
    if ap == "pm" and hour < 12:
        hour += 12
    if ap == "am" and hour == 12:
        hour = 0
    if not ap and hour <= 7:
        # "at 6" in the evening usually means 6pm if we're past morning
        if now.hour >= 8:
            hour += 12
    try:
        return now.replace(hour=hour, minute=minute, second=0, microsecond=0)
    except ValueError:
        return None


def _parse_when(text: str, tz_name: str):
    now = tools.now_in(tz_name)
    low = text.lower()

    m = _RELATIVE.search(text)
    if m:
        n = int(m.group(1))
        unit = m.group(2).lower()
        delta = {
            "s": timedelta(seconds=n),
            "sec": timedelta(seconds=n),
            "min": timedelta(minutes=n),
            "hour": timedelta(hours=n),
            "hr": timedelta(hours=n),
            "day": timedelta(days=n),
            "week": timedelta(weeks=n),
        }
        key = next((k for k in delta if unit.startswith(k)), None)
        if key:
            return now + delta[key], m.group(0)

    day_shift = 0
    if re.search(r"\btomorrow\b", low):
        day_shift = 1
    elif re.search(r"\btoday\b", low):
        day_shift = 0
    else:
        weekdays = [
            "monday",
            "tuesday",
            "wednesday",
            "thursday",
            "friday",
            "saturday",
            "sunday",
        ]
        for i, w in enumerate(weekdays):
            if re.search(rf"\b{w}\b", low):
                ahead = (i - now.weekday()) % 7
                day_shift = 7 if ahead == 0 else ahead
                break

    named = _NAMED_CLOCK.search(text)
    if named:
        word = named.group(1).lower()
        if word == "noon":
            dt = now.replace(hour=12, minute=0, second=0, microsecond=0)
        elif word == "midnight":
            dt = now.replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(days=1)
        elif word in {"tonight", "this evening"}:
            dt = now.replace(hour=20, minute=0, second=0, microsecond=0)
        else:
            dt = now.replace(hour=9, minute=0, second=0, microsecond=0)
        dt = dt + timedelta(days=day_shift)
        return dt, named.group(0)

    m = _CLOCK.search(text) or _CLOCK_BARE.search(text)
    if m:
        dt = _clock_dt(now, m.group(1), m.group(2), m.group(3) if m.lastindex and m.lastindex >= 3 else None)
        if dt:
            dt = dt + timedelta(days=day_shift)
            return dt, m.group(0)

    if day_shift:
        # "tomorrow" with no clock → 9am
        dt = now.replace(hour=9, minute=0, second=0, microsecond=0) + timedelta(days=day_shift)
        hit = _DAY_WORD.search(text)
        return dt, hit.group(0) if hit else "tomorrow"

    settings = {
        "PREFER_DATES_FROM": "future",
        "TIMEZONE": tz_name,
        "TO_TIMEZONE": tz_name,
        "RETURN_AS_TIMEZONE_AWARE": True,
        "RELATIVE_BASE": now,
    }
    try:
        hits = search_dates(text, settings=settings) or []
        if hits:
            hits = sorted(hits, key=lambda h: len(h[0]), reverse=True)
            return hits[0][1], hits[0][0]
    except Exception:
        pass
    try:
        dt = dateparser.parse(text, settings=settings)
        if dt:
            return dt, text
    except Exception:
        pass
    return None, None


def _future(dt, tz_name: str):
    if dt is None:
        return None
    now = tools.now_in(tz_name)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=ZoneInfo(tz_name))
    if dt < now - timedelta(seconds=30):
        # "at 6pm" after 6pm → tomorrow
        if dt.date() == now.date() or dt < now:
            dt = dt + timedelta(days=1)
    if dt < now:
        return None
    return dt


def _fmt_when(dt) -> str:
    hour = dt.strftime("%I").lstrip("0") or "0"
    same_year = dt.year == tools.now_in(str(dt.tzinfo) if dt.tzinfo else "America/New_York").year
    # friendlier: today / tomorrow / weekday
    try:
        tz = str(dt.tzinfo) if dt.tzinfo else "America/New_York"
        now = tools.now_in(tz if "/" in tz else "America/New_York")
    except Exception:
        now = dt
    delta_days = (dt.date() - now.date()).days if hasattr(now, "date") else 0
    clock = f"{hour}:{dt.strftime('%M %p')}"
    if delta_days == 0:
        return f"today at {clock}"
    if delta_days == 1:
        return f"tomorrow at {clock}"
    if 0 < delta_days < 7:
        return f"{dt.strftime('%A')} at {clock}"
    if same_year:
        return f"{dt.strftime('%b')} {dt.day} at {clock}"
    return f"{dt.strftime('%b')} {dt.day}, {dt.year} at {clock}"


def _split_reminder(text: str, tz_name: str) -> tuple[str | None, Any]:
    raw = text.strip()
    raw = re.sub(
        r"^\s*(hey\s+)?(pulse[,:]?\s+)?(please\s+)?",
        "",
        raw,
        flags=re.I,
    )
    raw = re.sub(
        r"^\s*(can you |could you |will you )?(please )?(remind me to|remind me|set a reminder to|set a reminder|reminder[: ]+)\s*",
        "",
        raw,
        flags=re.I,
    )
    dt, span = _parse_when(raw, tz_name)
    dt = _future(dt, tz_name) if dt else None
    task = raw
    if span:
        task = raw.replace(span, " ")
        task = re.sub(r"\b(at|on|by|around|for)\s*$", "", task, flags=re.I)
        task = re.sub(r"^\s*(to|that|about)\s+", "", task, flags=re.I)
    task = re.sub(r"\s+", " ", task).strip(" .,!-")
    if task.lower() in {"me", "to", ""}:
        task = None
    return task, dt


# ---------------------------------------------------------------------------
# Intent detection
# ---------------------------------------------------------------------------

def detect(text: str, ctx: dict) -> dict[str, Any]:
    t = _clean(text)
    low = t.lower()

    # awaiting replies
    if ctx.get("awaiting") and YES.match(t):
        return {"intent": "confirm_yes", "text": t}
    if ctx.get("awaiting") and NO.match(t):
        return {"intent": "confirm_no", "text": t}

    if re.fullmatch(r"(help|commands|\?|what can you do|how do you work|menu)", low):
        return {"intent": "help", "text": t}

    if re.fullmatch(r"(hi|hey|hello|yo|howdy|hiya|hey there|hello there|hi pulse|hey pulse)[!?. ]*", low):
        return {"intent": "greet", "text": t}

    if re.fullmatch(r"(good morning|morning|gm)[!?. ]*", low):
        return {"intent": "briefing", "text": t, "style": "morning"}
    if re.fullmatch(r"(good afternoon)[!?. ]*", low):
        return {"intent": "greet", "text": t, "style": "afternoon"}
    if re.fullmatch(r"(good evening|good night|night|gn|bye|goodbye|later|see ya)[!?. ]*", low):
        return {"intent": "farewell", "text": t}

    if re.search(r"\b(thank(s| you)|thx|ty|appreciate it)\b", low):
        return {"intent": "thanks", "text": t}

    if re.search(r"\b(how are you|how's it going|how're you|you good)\b", low):
        return {"intent": "how_are_you", "text": t}

    if re.search(r"\b(who are you|what are you|what'?s your name)\b", low):
        return {"intent": "who_are_you", "text": t}

    if re.search(r"\b(briefing|daily brief|what'?s today|what do i have|on my plate)\b", low):
        return {"intent": "briefing", "text": t}

    # name
    m = re.search(
        r"\b(?:my name is|i'm|i am|this is|call me|it's)\s+([A-Z][a-zA-Z''\-]+(?:\s+[A-Z][a-zA-Z''\-]+)?)\b",
        t,
    )
    if not m:
        m = re.search(
            r"\b(?:my name is|i'm|i am|call me)\s+([a-zA-Z''\-]+)\b",
            t,
        )
    if m and not re.match(r"(in|at|the|a|an|going|trying|just|not|so|here)$", m.group(1), re.I):
        if low.startswith(("my name is", "i'm ", "i am ", "call me", "this is")) or "my name is" in low:
            return {"intent": "set_name", "name": m.group(1).strip(), "text": t}

    if re.search(r"\b(what'?s my name|who am i|do you know (me|my name))\b", low):
        return {"intent": "get_name", "text": t}

    # timezone
    m = re.search(
        r"\b(?:i(?:'m| am) on|my timezone is|timezone|time zone)\s+([A-Za-z_+\-0-9/ ]{2,40})",
        t,
        re.I,
    )
    if m and any(k in low for k in ("timezone", "time zone", "pacific", "eastern", "central", "mountain", "i'm on")):
        return {"intent": "set_timezone", "value": m.group(1).strip(" ."), "text": t}

    # location
    m = re.search(
        r"\b(?:i live in|i'm in|i am in|i'm from|i am from|my (?:city|town|location) is)\s+(.+)$",
        t,
        re.I,
    )
    if m:
        place = re.sub(r"\b(right now|currently|these days)\b", "", m.group(1), flags=re.I)
        return {"intent": "set_location", "place": place.strip(" .!,"), "text": t}

    # remember / forget / recall
    m = re.search(r"^\s*(?:please\s+)?(?:remember|save|store)(?:\s+that)?\s+(.+)$", t, re.I)
    if m:
        return {"intent": "remember", "blob": m.group(1).strip(), "text": t}
    m = re.search(r"^\s*(?:my|the)\s+([a-z0-9 \-']{2,40})\s+is\s+(.+)$", t, re.I)
    if m and not re.match(
        r"(name|first name|last name)$", m.group(1).strip(), re.I
    ):
        # only treat as memory if it looks like a preference, not a question
        if not t.strip().endswith("?"):
            key = m.group(1).strip()
            if key.lower() not in {"question", "problem", "thing", "one"}:
                return {
                    "intent": "remember",
                    "key": key,
                    "value": m.group(2).strip(" ."),
                    "text": t,
                }

    if re.search(r"\b(what do you know(?: about me)?|what do you remember|my facts|about me)\b", low):
        return {"intent": "recall_all", "text": t}
    m = re.search(r"\b(?:what(?:'s| is) my|whats my)\s+(.+?)\??$", t, re.I)
    if m and not re.search(r"\b(name|schedule|day|plan)\b", m.group(1), re.I):
        return {"intent": "recall", "key": m.group(1).strip(" ?."), "text": t}
    m = re.search(r"^\s*(?:forget|delete fact|unlearn)\s+(.+)$", t, re.I)
    if m:
        return {"intent": "forget", "key": m.group(1).strip(), "text": t}

    # notes
    m = re.search(r"^\s*(?:note[:\- ]+|jot down|write this down|take a note[: ]+|save a note[: ]+)(.+)$", t, re.I)
    if m:
        return {"intent": "note_add", "body": m.group(1).strip(), "text": t}
    if re.search(r"\b(show notes|my notes|list notes|what are my notes)\b", low):
        return {"intent": "note_list", "text": t}
    m = re.search(r"^\s*(?:delete note|remove note)\s+#?(\d+)\s*$", t, re.I)
    if m:
        return {"intent": "note_delete", "id": int(m.group(1)), "text": t}
    if re.fullmatch(r"clear notes", low):
        return {"intent": "note_clear", "text": t}

    # lists
    m = re.search(
        rf"^\s*(?:add|put)\s+(.+?)\s+to(?:\s+my)?\s+({LIST_WORDS}|[a-z][a-z0-9 \-]{{1,20}}?)\s*(?:list)?\s*$",
        t,
        re.I,
    )
    if m:
        return {"intent": "list_add", "items": m.group(1), "list": m.group(2), "text": t}
    m = re.search(
        rf"^\s*(?:add|put)\s+(.+?)\s+to(?:\s+my)?\s+list\s*$",
        t,
        re.I,
    )
    if m:
        return {"intent": "list_add", "items": m.group(1), "list": "todos", "text": t}
    m = re.search(r"^\s*(?:todo|to-?do|task)[:\- ]+(.+)$", t, re.I)
    if m:
        return {"intent": "list_add", "items": m.group(1), "list": "todos", "text": t}
    m = re.search(r"^\s*(?:buy|grab|pick up)\s+(.+)$", t, re.I)
    if m and not t.strip().endswith("?"):
        return {"intent": "list_add", "items": m.group(1), "list": "groceries", "text": t}
    m = re.search(
        rf"\b(?:show|list|what's on|whats on|what is on)\s+(?:my\s+)?({LIST_WORDS}|[a-z][a-z0-9 \-]{{1,20}}?)\s*(?:list)?\b",
        t,
        re.I,
    )
    if m:
        return {"intent": "list_show", "list": m.group(1), "text": t}
    if re.search(r"\b(my lists|show lists|all lists)\b", low):
        return {"intent": "list_show_all", "text": t}
    m = re.search(
        rf"\b(?:remove|delete|drop|take off)\s+(.+?)\s+from(?:\s+my)?\s+({LIST_WORDS}|[a-z][a-z0-9 \-]+)\b",
        t,
        re.I,
    )
    if m:
        return {"intent": "list_remove", "item": m.group(1), "list": m.group(2), "text": t}
    m = re.search(
        rf"\b(?:check off|done|finish(?:ed)?|complete)\s+(.+?)(?:\s+on(?:\s+my)?\s+({LIST_WORDS}))?\s*$",
        t,
        re.I,
    )
    if m and not re.search(r"\bremind", low):
        return {"intent": "list_done", "item": m.group(1), "list": m.group(2) or "todos", "text": t}
    m = re.search(rf"\bclear(?:\s+my)?\s+({LIST_WORDS})\b", t, re.I)
    if m:
        return {"intent": "list_clear", "list": m.group(1), "text": t}

    # reminders
    if re.search(r"\b(my reminders|show reminders|upcoming|what's coming up|whats coming up)\b", low):
        return {"intent": "reminder_list", "text": t}
    m = re.search(r"\b(?:cancel|delete|remove)\s+(?:the\s+)?reminder\s+(?:to\s+)?(.+)$", t, re.I)
    if m:
        return {"intent": "reminder_cancel", "item": m.group(1).strip(), "text": t}
    if re.search(r"\b(remind me|set a reminder|reminder to)\b", low):
        return {"intent": "reminder_set", "text": t}
    # "in 20 minutes, ..."
    if re.match(r"^\s*in\s+\d+\s*(min|minute|minutes|hr|hour|hours|sec|day|days)\b", low):
        if not low.endswith("?"):
            return {"intent": "reminder_set", "text": t}

    # weather
    if re.search(r"\b(weather|forecast|temperature|raining|rain today|how hot|how cold|do i need a jacket)\b", low):
        horizon = "now"
        if re.search(r"\btomorrow\b", low):
            horizon = "tomorrow"
        elif re.search(r"\b(week|forecast|next few days)\b", low):
            horizon = "forecast"
        place = None
        m = re.search(r"\b(?:in|for|at)\s+([A-Za-z][A-Za-z .'\-]{1,40})$", t)
        if m and m.group(1).lower() not in {"the morning", "the afternoon", "a bit", "a jacket"}:
            place = m.group(1).strip(" ?.")
        return {"intent": "weather", "place": place, "horizon": horizon, "text": t}

    # time / date
    if re.search(r"\b(what time|current time|the time|what(?:'s| is) the date|what day|today'?s date)\b", low):
        return {"intent": "time", "text": t}

    # convert
    m = re.search(
        r"(-?\d+(?:\.\d+)?)\s*([A-Za-z°]+)\s+(?:to|in)\s+([A-Za-z°]+)",
        t,
    )
    if m and re.search(r"\b(convert|how many|to|in)\b", low):
        return {
            "intent": "convert",
            "amount": float(m.group(1)),
            "src": m.group(2),
            "dst": m.group(3),
            "text": t,
        }

    # percent / calc
    if tools.parse_percent_of(t) is not None:
        return {"intent": "calc", "expr": t, "text": t}
    if re.search(r"\b(calculate|compute|what's|whats|what is|how much is)\b", low) and re.search(
        r"[\d][\d\s+\-*/x×÷.^%()]+", t
    ):
        return {"intent": "calc", "expr": t, "text": t}
    if re.fullmatch(r"[\d\s+\-*/x×÷.^%()]+", t) and re.search(r"[+\-*/x×÷^%]", t):
        return {"intent": "calc", "expr": t, "text": t}

    # define
    m = re.search(r"^\s*(?:define|definition of|what does|meaning of)\s+(.+?)(?:\s+mean)?\??\s*$", t, re.I)
    if m:
        return {"intent": "define", "word": m.group(1).strip(" ?."), "text": t}

    # joke / fact
    if re.search(r"\b(joke|make me laugh|funny)\b", low):
        return {"intent": "joke", "text": t}
    if re.search(r"\b(fun fact|random fact|tell me a fact)\b", low):
        return {"intent": "fact", "text": t}

    # follow-up weather / research
    follow = re.match(r"^\s*(?:what about|and|how about)\s+(.+?)\??\s*$", t, re.I)
    if ctx.get("last_intent") == "weather" and follow:
        bit = follow.group(1).strip(" ?.")
        home = (ctx.get("last_slots") or {}).get("place")
        if re.search(r"\b(tomorrow|today)\b", bit, re.I):
            return {
                "intent": "weather",
                "place": home,
                "horizon": "tomorrow" if "tomorrow" in bit.lower() else "now",
                "text": t,
            }
        if re.search(r"\b(week|weekend|forecast)\b", bit, re.I):
            return {"intent": "weather", "place": home, "horizon": "forecast", "text": t}
        return {"intent": "weather", "place": bit, "horizon": "now", "text": t}
    if ctx.get("last_intent") == "weather" and re.search(r"\b(tomorrow|the weekend|this week)\b", low):
        horizon = "tomorrow" if "tomorrow" in low else "forecast"
        return {
            "intent": "weather",
            "place": (ctx.get("last_slots") or {}).get("place"),
            "horizon": horizon,
            "text": t,
        }

    # lookup / who is / what is
    if t.endswith("?") or re.match(
        r"^\s*(who|what|when|where|why|how|which|tell me about|look up|search|google|wiki)\b",
        low,
    ):
        q = re.sub(r"^\s*(look up|search(?: for)?|google|wiki)\s+", "", t, flags=re.I)
        q = re.sub(r"^\s*(tell me about)\s+", "", q, flags=re.I)
        return {"intent": "research", "query": q.strip(" ?"), "text": t}

    return {"intent": "chat", "text": t}


def _split_items(blob: str) -> list[str]:
    blob = blob.strip()
    parts = re.split(r"\s*(?:,| & | and |\+| / )\s*", blob)
    return [p.strip(" .") for p in parts if p.strip(" .")]


def _remember_blob(blob: str) -> tuple[str, str]:
    m = re.match(r"(?:my\s+)?(.+?)\s+is\s+(.+)$", blob, re.I)
    if m:
        return m.group(1).strip().lower(), m.group(2).strip(" .")
    m = re.match(r"(?:that\s+)?(.+?)\s*[:=]\s*(.+)$", blob)
    if m:
        return m.group(1).strip().lower(), m.group(2).strip(" .")
    return "note", blob.strip(" .")


def _tz_from_label(value: str) -> str | None:
    v = value.strip().lower().replace("time", "").strip()
    aliases = {
        "pt": "America/Los_Angeles",
        "pst": "America/Los_Angeles",
        "pdt": "America/Los_Angeles",
        "pacific": "America/Los_Angeles",
        "mt": "America/Denver",
        "mst": "America/Denver",
        "mdt": "America/Denver",
        "mountain": "America/Denver",
        "ct": "America/Chicago",
        "cst": "America/Chicago",
        "cdt": "America/Chicago",
        "central": "America/Chicago",
        "et": "America/New_York",
        "est": "America/New_York",
        "edt": "America/New_York",
        "eastern": "America/New_York",
        "nyc": "America/New_York",
        "new york": "America/New_York",
        "london": "Europe/London",
        "uk": "Europe/London",
        "utc": "UTC",
        "gmt": "UTC",
    }
    if v in aliases:
        return aliases[v]
    # America/New_York style
    cand = value.strip().replace(" ", "_")
    try:
        ZoneInfo(cand)
        return cand
    except Exception:
        return aliases.get(v)


# ---------------------------------------------------------------------------
# Reply handlers
# ---------------------------------------------------------------------------

async def handle(phone: str, text: str, source: str = "sms") -> dict[str, Any]:
    user = db.touch_user(phone)
    ctx = db.get_context(phone)
    parsed = detect(text, ctx)
    intent = parsed["intent"]

    # first-time intro unless they're already saying their name
    if not user.get("intro_sent") and intent not in {"set_name", "help"}:
        db.upsert_user(phone, intro_sent=1)
        db.set_context(phone, last_intent="intro", awaiting="name", pending={})
        return _result(INTRO, "intro", ["intro"])

    if not user.get("intro_sent"):
        db.upsert_user(phone, intro_sent=1)

    handler = {
        "help": _help,
        "greet": _greet,
        "farewell": _farewell,
        "thanks": _thanks,
        "how_are_you": _how_are_you,
        "who_are_you": _who_are_you,
        "briefing": _briefing,
        "set_name": _set_name,
        "get_name": _get_name,
        "set_timezone": _set_timezone,
        "set_location": _set_location,
        "remember": _remember,
        "recall": _recall,
        "recall_all": _recall_all,
        "forget": _forget,
        "note_add": _note_add,
        "note_list": _note_list,
        "note_delete": _note_delete,
        "note_clear": _note_clear,
        "list_add": _list_add,
        "list_show": _list_show,
        "list_show_all": _list_show_all,
        "list_remove": _list_remove,
        "list_done": _list_done,
        "list_clear": _list_clear,
        "reminder_set": _reminder_set,
        "reminder_list": _reminder_list,
        "reminder_cancel": _reminder_cancel,
        "confirm_yes": _confirm_yes,
        "confirm_no": _confirm_no,
        "weather": _weather,
        "time": _time,
        "convert": _convert,
        "calc": _calc,
        "define": _define,
        "joke": _joke,
        "fact": _fact,
        "research": _research,
        "chat": _chat,
    }.get(intent, _chat)

    reply, tools_used, new_ctx = await handler(user, parsed, ctx)
    db.set_context(
        phone,
        last_intent=new_ctx.get("last_intent", intent),
        last_slots=new_ctx.get("last_slots", {}),
        awaiting=new_ctx.get("awaiting"),
        pending=new_ctx.get("pending", {}),
    )
    return _result(reply, intent, tools_used)


def _result(reply: str, intent: str, used: list[str]) -> dict[str, Any]:
    return {"reply": _clip(reply), "intent": intent, "tools": used}


def _ctx(intent: str, **kwargs) -> dict:
    return {
        "last_intent": intent,
        "last_slots": kwargs.get("slots", {}),
        "awaiting": kwargs.get("awaiting"),
        "pending": kwargs.get("pending", {}),
    }


async def _help(user, parsed, ctx):
    return HELP_TEXT, ["help"], _ctx("help")


async def _greet(user, parsed, ctx):
    name = _vocative(user)
    style = parsed.get("style")
    if style == "afternoon":
        msg = f"Afternoon{name}. What do you need?"
    else:
        msg = f"Hey{name}. What's up?"
    # light briefing if we know them
    extra = _tiny_status(user)
    if extra:
        msg += " " + extra
    return msg, ["greet"], _ctx("greet")


def _tiny_status(user) -> str:
    rems = db.pending_reminders(user["phone"])
    now = tools.now_in(_tz(user))
    today = [r for r in rems if r["fire_at"][:10] == now.date().isoformat()]
    if today:
        return f"You've got {len(today)} reminder{'s' if len(today) != 1 else ''} today."
    return ""


async def _farewell(user, parsed, ctx):
    name = _vocative(user)
    low = parsed["text"].lower()
    if "night" in low:
        return f"Night{name}. I've got your lists if you need them tomorrow.", ["chat"], _ctx("farewell")
    return f"Later{name}. Text whenever.", ["chat"], _ctx("farewell")


async def _thanks(user, parsed, ctx):
    return "Anytime.", ["chat"], _ctx("thanks")


async def _how_are_you(user, parsed, ctx):
    name = _vocative(user)
    return (
        f"Good{name} — here and paying attention. What can I do?",
        ["chat"],
        _ctx("how_are_you"),
    )


async def _who_are_you(user, parsed, ctx):
    return (
        "I'm Pulse, your SMS agent. I live in this inbox — memory, lists, reminders, weather, lookups. "
        "No app to open. Just text.",
        ["chat"],
        _ctx("who_are_you"),
    )


async def _briefing(user, parsed, ctx):
    phone = user["phone"]
    name = _vocative(user)
    now = tools.format_now(_tz(user))
    bits = [f"Morning{name}." if parsed.get("style") == "morning" else f"Here's today{name}."]
    bits.append(now + ".")
    used = ["briefing", "time"]

    if user.get("latitude") is not None:
        wx = await tools.weather(user["latitude"], user["longitude"])
        if wx:
            bits.append(tools.format_weather(user.get("location_name") or "Home", wx, "now"))
            used.append("weather")
    else:
        bits.append("Tell me where you live and I'll add weather.")

    rems = db.pending_reminders(phone)
    today_iso = tools.now_in(_tz(user)).date().isoformat()
    today = [r for r in rems if r["fire_at"][:10] == today_iso]
    later = [r for r in rems if r["fire_at"][:10] != today_iso]
    if today:
        lines = []
        for r in today[:5]:
            try:
                dt = dateparser.parse(r["fire_at"])
                when = _fmt_when(dt) if dt else r["fire_at"]
            except Exception:
                when = r["fire_at"]
            lines.append(f"• {r['body']} ({when})")
        bits.append("Today:\n" + "\n".join(lines))
    elif later:
        bits.append(f"{len(later)} upcoming reminder{'s' if len(later) != 1 else ''} after today.")
    else:
        bits.append("No reminders set.")

    todos = db.list_items(phone, "todos")
    open_todos = [i for i in todos if not i.get("done")]
    if open_todos:
        show = ", ".join(i["body"] for i in open_todos[:4])
        more = f" +{len(open_todos)-4} more" if len(open_todos) > 4 else ""
        bits.append(f"Open todos: {show}{more}.")

    return " ".join(bits) if len(bits) <= 4 else "\n".join(bits), used, _ctx("briefing")


async def _set_name(user, parsed, ctx):
    name = parsed["name"].strip().title()
    # don't treat common words as names
    if name.lower() in {"here", "good", "fine", "ok", "back", "trying", "going", "just", "not"}:
        return await _chat(user, parsed, ctx)
    db.upsert_user(user["phone"], name=name)
    db.set_facts(user["phone"], "name", name)
    return f"Nice to meet you, {name}. I'll remember.", ["memory"], _ctx("set_name", slots={"name": name})


async def _get_name(user, parsed, ctx):
    if user.get("name"):
        return f"You're {user['name']}.", ["memory"], _ctx("get_name")
    return "You haven't told me yet. What should I call you?", ["memory"], _ctx("get_name", awaiting="name")


async def _set_timezone(user, parsed, ctx):
    tz = _tz_from_label(parsed.get("value") or "")
    if not tz:
        return (
            "I didn't catch that timezone. Try ET, PT, CT, MT, or something like America/New_York.",
            ["memory"],
            _ctx("set_timezone"),
        )
    db.upsert_user(user["phone"], timezone=tz)
    return f"Timezone set to {tz}. It's {tools.format_now(tz)} there.", ["memory", "time"], _ctx("set_timezone")


async def _set_location(user, parsed, ctx):
    place = parsed.get("place") or ""
    geo = await tools.geocode(place)
    if not geo:
        return f"I couldn't find “{place}”. Try a city name?", ["geo"], _ctx("set_location")
    db.upsert_user(
        user["phone"],
        location_name=geo["name"],
        latitude=geo["latitude"],
        longitude=geo["longitude"],
        timezone=geo.get("timezone") or user.get("timezone"),
    )
    db.set_facts(user["phone"], "location", geo["name"])
    return f"Got it — I'll treat {geo['name']} as home.", ["geo", "memory"], _ctx("set_location", slots={"place": geo["name"]})


async def _remember(user, parsed, ctx):
    if parsed.get("key") and parsed.get("value"):
        key, value = parsed["key"], parsed["value"]
    else:
        key, value = _remember_blob(parsed.get("blob") or "")
    key = re.sub(r"^(my|the)\s+", "", key, flags=re.I).strip().lower()
    db.set_facts(user["phone"], key, value)
    return f"Got it — {key} is {value}.", ["memory"], _ctx("remember", slots={"key": key})


async def _recall(user, parsed, ctx):
    key = re.sub(r"^(my|the)\s+", "", parsed.get("key") or "", flags=re.I).strip().lower()
    val = db.get_fact(user["phone"], key)
    if val:
        return f"Your {key} is {val}.", ["memory"], _ctx("recall")
    # fuzzy
    facts = db.get_facts(user["phone"])
    hits = [f for f in facts if key in f["key"] or key in f["value"].lower()]
    if hits:
        return " / ".join(f"{f['key']}: {f['value']}" for f in hits[:4]), ["memory"], _ctx("recall")
    return f"I don't have a {key} saved. Tell me and I will.", ["memory"], _ctx("recall")


async def _recall_all(user, parsed, ctx):
    facts = db.get_facts(user["phone"])
    bits = []
    if user.get("name"):
        bits.append(f"Name: {user['name']}")
    if user.get("location_name"):
        bits.append(f"Home: {user['location_name']}")
    for f in facts:
        if f["key"] in {"name", "location"}:
            continue
        bits.append(f"{f['key']}: {f['value']}")
    if not bits:
        return "Blank slate so far. Tell me anything with “remember …”.", ["memory"], _ctx("recall_all")
    return "Here's what I've got:\n" + "\n".join(f"• {b}" for b in bits[:20]), ["memory"], _ctx("recall_all")


async def _forget(user, parsed, ctx):
    key = re.sub(r"^(my|the|about)\s+", "", parsed.get("key") or "", flags=re.I).strip().lower()
    if db.delete_fact(user["phone"], key):
        return f"Forgotten: {key}.", ["memory"], _ctx("forget")
    return f"I wasn't holding onto “{key}”.", ["memory"], _ctx("forget")


async def _note_add(user, parsed, ctx):
    note = db.add_note(user["phone"], parsed["body"])
    return f"Noted (#{note['id']}): {note['body']}", ["notes"], _ctx("note_add")


async def _note_list(user, parsed, ctx):
    notes = db.list_notes(user["phone"])
    if not notes:
        return "No notes yet. Text “note: …” and I'll keep it.", ["notes"], _ctx("note_list")
    lines = [f"#{n['id']} {n['body']}" for n in notes[:15]]
    extra = f"\n(+{len(notes)-15} more)" if len(notes) > 15 else ""
    return "Notes:\n" + "\n".join(lines) + extra, ["notes"], _ctx("note_list")


async def _note_delete(user, parsed, ctx):
    ok = db.delete_note(user["phone"], parsed["id"])
    return ("Deleted." if ok else "I don't have that note id."), ["notes"], _ctx("note_delete")


async def _note_clear(user, parsed, ctx):
    n = db.clear_notes(user["phone"])
    return f"Cleared {n} note{'s' if n != 1 else ''}.", ["notes"], _ctx("note_clear")


async def _list_add(user, parsed, ctx):
    items = _split_items(parsed["items"])
    if not items:
        return "Add what?", ["lists"], _ctx("list_add")
    result = db.add_list_items(user["phone"], parsed.get("list") or "todos", items)
    names = ", ".join(i["body"] for i in result["added"])
    total = len(result["items"])
    label = result["list"]
    return f"Added {names} to {label}. {total} item{'s' if total != 1 else ''} now.", ["lists"], _ctx("list_add", slots={"list": label})


async def _list_show(user, parsed, ctx):
    name = parsed.get("list") or "todos"
    items = db.list_items(user["phone"], name)
    label = db.normalize_list_name(name)
    if not items:
        return f"{label.capitalize()} is empty.", ["lists"], _ctx("list_show", slots={"list": label})
    lines = []
    for i, it in enumerate(items, 1):
        mark = "✓" if it.get("done") else "•"
        lines.append(f"{mark} {it['body']}")
    return f"{label.capitalize()}:\n" + "\n".join(lines), ["lists"], _ctx("list_show", slots={"list": label})


async def _list_show_all(user, parsed, ctx):
    lists = db.all_lists(user["phone"])
    if not lists:
        return "No lists yet. Try “add milk to groceries”.", ["lists"], _ctx("list_show_all")
    chunks = []
    for lst in lists:
        open_items = [i for i in lst["items"] if not i.get("done")]
        chunks.append(f"{lst['name']} ({len(open_items)}): " + (", ".join(i["body"] for i in open_items[:8]) or "empty"))
    return "\n".join(chunks), ["lists"], _ctx("list_show_all")


async def _list_remove(user, parsed, ctx):
    hit = db.remove_list_item(user["phone"], parsed["list"], parsed["item"])
    if not hit:
        return "I couldn't find that on the list.", ["lists"], _ctx("list_remove")
    return f"Removed {hit['body']}.", ["lists"], _ctx("list_remove")


async def _list_done(user, parsed, ctx):
    hit = db.mark_list_item(user["phone"], parsed.get("list") or "todos", parsed["item"], True)
    if not hit:
        return "I couldn't find that to check off.", ["lists"], _ctx("list_done")
    return f"Checked off: {hit['body']}.", ["lists"], _ctx("list_done")


async def _list_clear(user, parsed, ctx):
    n = db.clear_list(user["phone"], parsed["list"])
    return f"Cleared {n} item{'s' if n != 1 else ''}.", ["lists"], _ctx("list_clear")


async def _reminder_set(user, parsed, ctx):
    task, dt = _split_reminder(parsed["text"], _tz(user))
    if dt and task:
        rem = db.add_reminder(user["phone"], task, dt.isoformat())
        return (
            f"On it. I'll text you {_fmt_when(dt)}: {rem['body']}",
            ["reminders"],
            _ctx("reminder_set"),
        )
    if task and not dt:
        return (
            f"Remind you to {task} — when?",
            ["reminders"],
            _ctx("reminder_set", awaiting="reminder_time", pending={"task": task}),
        )
    if dt and not task:
        return (
            f"What should I remind you {_fmt_when(dt)}?",
            ["reminders"],
            _ctx("reminder_set", awaiting="reminder_task", pending={"when": dt.isoformat()}),
        )
    return "What should I remind you, and when? e.g. “remind me to call mom at 6”.", ["reminders"], _ctx("reminder_set")


async def _reminder_list(user, parsed, ctx):
    items = db.pending_reminders(user["phone"])
    if not items:
        return "No upcoming reminders.", ["reminders"], _ctx("reminder_list")
    lines = []
    for r in items[:12]:
        dt = dateparser.parse(r["fire_at"])
        when = _fmt_when(dt) if dt else r["fire_at"]
        lines.append(f"• {r['body']} — {when}")
    extra = f"\n(+{len(items)-12} more)" if len(items) > 12 else ""
    return "Coming up:\n" + "\n".join(lines) + extra, ["reminders"], _ctx("reminder_list")


async def _reminder_cancel(user, parsed, ctx):
    hit = db.cancel_reminder(user["phone"], parsed["item"])
    if not hit:
        return "I couldn't find that reminder.", ["reminders"], _ctx("reminder_cancel")
    return f"Cancelled: {hit['body']}.", ["reminders"], _ctx("reminder_cancel")


async def _confirm_yes(user, parsed, ctx):
    awaiting = ctx.get("awaiting")
    pending = ctx.get("pending") or {}
    if awaiting == "name":
        return "What name should I use?", ["memory"], _ctx("set_name", awaiting="name")
    if awaiting == "reminder_offer" and pending.get("task") and pending.get("when"):
        rem = db.add_reminder(user["phone"], pending["task"], pending["when"])
        dt = dateparser.parse(pending["when"])
        when = _fmt_when(dt) if dt else pending["when"]
        return f"Set. I'll text you {when}: {rem['body']}", ["reminders"], _ctx("reminder_set")
    return "Okay.", ["chat"], _ctx("confirm_yes")


async def _confirm_no(user, parsed, ctx):
    return "No problem.", ["chat"], _ctx("confirm_no")


async def _weather(user, parsed, ctx):
    place = parsed.get("place")
    horizon = parsed.get("horizon") or "now"
    geo = None
    if place:
        geo = await tools.geocode(place)
        if not geo:
            return f"I couldn't find “{place}”.", ["weather"], _ctx("weather")
    elif user.get("latitude") is not None:
        geo = {
            "name": user.get("location_name") or "Home",
            "latitude": user["latitude"],
            "longitude": user["longitude"],
        }
    else:
        return (
            "Where should I check? Text a city, or say “I live in …” and I'll remember.",
            ["weather"],
            _ctx("weather", awaiting="location"),
        )
    wx = await tools.weather(geo["latitude"], geo["longitude"], horizon)
    text = tools.format_weather(geo["name"], wx, horizon)
    return text, ["weather"], _ctx("weather", slots={"place": geo["name"]})


async def _time(user, parsed, ctx):
    return f"It's {tools.format_now(_tz(user))}.", ["time"], _ctx("time")


async def _convert(user, parsed, ctx):
    src = parsed["src"].replace("°", "")
    dst = parsed["dst"].replace("°", "")
    out = tools.convert_units(parsed["amount"], src, dst)
    if not out:
        return "I can convert length, weight, volume, time, and °F/°C.", ["convert"], _ctx("convert")
    return out + ".", ["convert"], _ctx("convert")


async def _calc(user, parsed, ctx):
    pct = tools.parse_percent_of(parsed.get("expr") or parsed["text"])
    if pct is not None:
        return tools.format_number(pct), ["calc"], _ctx("calc")
    expr = parsed.get("expr") or parsed["text"]
    expr = re.sub(
        r"^\s*(calculate|compute|what's|whats|what is|how much is)\s+",
        "",
        expr,
        flags=re.I,
    )
    val = tools.safe_calc(expr)
    if val is None:
        return "I couldn't parse that math.", ["calc"], _ctx("calc")
    return tools.format_number(val), ["calc"], _ctx("calc")


async def _define(user, parsed, ctx):
    data = await tools.define_word(parsed["word"])
    if not data:
        return f"No definition found for {parsed['word']}.", ["define"], _ctx("define")
    bits = [data["word"] + (f" {data['phonetic']}" if data.get("phonetic") else "")]
    for m in data["meanings"][:2]:
        pos = m["pos"]
        for d in m["defs"][:1]:
            bits.append(f"{pos}: {d}")
    return _clip("\n".join(bits), 500), ["define"], _ctx("define")


async def _joke(user, parsed, ctx):
    j = await tools.random_joke()
    return j or "I'd tell you a UDP joke, but you might not get it.", ["joke"], _ctx("joke")


async def _fact(user, parsed, ctx):
    f = await tools.random_fact()
    return f or "Octopuses have three hearts. That's the one I keep in my pocket.", ["fact"], _ctx("fact")


async def _research(user, parsed, ctx):
    q = parsed.get("query") or parsed["text"]
    q = q.strip()
    # opportunistic: "what time is it in Tokyo"
    m = re.search(r"what time (?:is it )?(?:in|at)\s+(.+)", q, re.I)
    if m:
        geo = await tools.geocode(m.group(1))
        if geo and geo.get("timezone"):
            return (
                f"In {geo['short']} it's {tools.format_now(geo['timezone'])}.",
                ["time", "geo"],
                _ctx("research", slots={"place": geo["name"]}),
            )
    ddg, wiki, meaning = await asyncio.gather(
        tools.ddg_instant(q),
        tools.wiki_summary(q),
        tools.define_word(q) if len(q.split()) <= 3 else asyncio.sleep(0, result=None),
        return_exceptions=True,
    )
    if isinstance(ddg, Exception):
        ddg = None
    if isinstance(wiki, Exception):
        wiki = None
    if isinstance(meaning, Exception):
        meaning = None

    if ddg and ddg.get("answer"):
        return _clip(ddg["answer"], 500), ["search"], _ctx("research", slots={"query": q})
    if wiki and wiki.get("extract"):
        return _sentences(wiki["extract"], 2), ["wiki"], _ctx("research", slots={"query": q})
    if ddg and ddg.get("abstract"):
        return _sentences(ddg["abstract"], 2), ["search"], _ctx("research", slots={"query": q})
    if ddg and ddg.get("definition"):
        return _clip(ddg["definition"], 400), ["search"], _ctx("research", slots={"query": q})
    if meaning and meaning.get("meanings"):
        d0 = meaning["meanings"][0]
        return f"{meaning['word']} ({d0['pos']}): {d0['defs'][0]}", ["define"], _ctx("research")
    if ddg and ddg.get("related"):
        return _clip(ddg["related"][0], 400), ["search"], _ctx("research")
    return (
        "I couldn't find a clean answer. I'm the local brain — great at memory, lists, reminders, weather, and lookups. "
        "Try a name, a place, or a tighter question.",
        ["search"],
        _ctx("research"),
    )


_CHAT_FALLBACKS = [
    "I'm listening. Want me to remember that, put it on a list, or look something up?",
    "Got it. I can save that, remind you later, or search — which way?",
    "Say more, or tell me what to do with that.",
]


async def _chat(user, parsed, ctx):
    text = parsed["text"]
    low = text.lower().strip()

    # awaiting slots
    if ctx.get("awaiting") == "name":
        name = re.sub(r"^\s*(i(?:'m| am)|its|it's|this is)\s+", "", text, flags=re.I)
        name = name.strip(" .!").title()
        if 1 <= len(name.split()) <= 3 and re.match(r"^[A-Za-z][A-Za-z''\- ]+$", name):
            db.upsert_user(user["phone"], name=name)
            db.set_facts(user["phone"], "name", name)
            return f"Nice to meet you, {name}. I'll remember.", ["memory"], _ctx("set_name")

    if ctx.get("awaiting") == "reminder_time":
        task = (ctx.get("pending") or {}).get("task")
        dt, _ = _parse_when(text, _tz(user))
        dt = _future(dt, _tz(user)) if dt else None
        if dt and task:
            rem = db.add_reminder(user["phone"], task, dt.isoformat())
            return (
                f"On it. I'll text you {_fmt_when(dt)}: {rem['body']}",
                ["reminders"],
                _ctx("reminder_set"),
            )
        return "When? Try “in 20 minutes” or “tomorrow at 9”.", ["reminders"], ctx

    if ctx.get("awaiting") == "reminder_task":
        when = (ctx.get("pending") or {}).get("when")
        task = text.strip()
        if when and task:
            rem = db.add_reminder(user["phone"], task, when)
            dt = dateparser.parse(when)
            return (
                f"On it. I'll text you {_fmt_when(dt) if dt else when}: {rem['body']}",
                ["reminders"],
                _ctx("reminder_set"),
            )

    if ctx.get("awaiting") == "location":
        geo = await tools.geocode(text)
        if geo:
            db.upsert_user(
                user["phone"],
                location_name=geo["name"],
                latitude=geo["latitude"],
                longitude=geo["longitude"],
                timezone=geo.get("timezone") or user.get("timezone"),
            )
            wx = await tools.weather(geo["latitude"], geo["longitude"])
            return tools.format_weather(geo["name"], wx, "now"), ["weather", "geo"], _ctx("weather", slots={"place": geo["name"]})

    # offer reminder if they mention a timed event
    offer = _maybe_offer_reminder(user, text)
    if offer:
        return offer

    # if it looks like a statement of fact about themselves
    m = re.match(r"^\s*i (?:like|love|hate|prefer|drink|drive|work|have)\s+(.+)$", text, re.I)
    if m:
        blob = text.strip(" .")
        return (
            f"Want me to remember that ({blob})?",
            ["memory"],
            _ctx("chat", awaiting="remember_offer", pending={"blob": blob}),
        )

    if ctx.get("awaiting") == "remember_offer" and YES.match(text):
        blob = (ctx.get("pending") or {}).get("blob") or ""
        key, value = _remember_blob(blob)
        db.set_facts(user["phone"], key, value)
        return f"Saved — {key}: {value}.", ["memory"], _ctx("remember")

    # short acknowledgements
    if re.fullmatch(r"(ok|okay|k|cool|nice|great|perfect|sounds good|got it)[.! ]*", low):
        return "Here if you need me.", ["chat"], _ctx("chat")

    # try research if it looks even vaguely like a question without a mark
    if re.match(r"^(who|what|when|where|why|how)\b", low):
        return await _research(user, {"query": text, "text": text}, ctx)

    name = _vocative(user)
    # keep it human, not a brick wall
    if len(text) < 80:
        return (
            f"I heard you{name}. I can remember that, put it on a list, set a reminder, or look it up — say which.",
            ["chat"],
            _ctx("chat"),
        )
    return (
        f"Got it{name}. Want that saved as a note, or is there something you want me to do with it?",
        ["chat"],
        _ctx("chat", pending={"blob": text}),
    )


def _maybe_offer_reminder(user, text: str):
    if not re.search(r"\b(meeting|call|appointment|interview|flight|shift|class)\b", text, re.I):
        return None
    dt, span = _parse_when(text, _tz(user))
    dt = _future(dt, _tz(user)) if dt else None
    if not dt:
        return None
    task = text.strip()
    if span:
        task = re.sub(re.escape(span), "", task, flags=re.I)
    task = re.sub(r"\s+", " ", task).strip(" .,")
    task = re.sub(r"^(i have |i've got |i got )", "", task, flags=re.I)
    return (
        f"Want a reminder {_fmt_when(dt)} for “{task}”?",
        ["reminders"],
        _ctx("chat", awaiting="reminder_offer", pending={"task": task, "when": dt.isoformat()}),
    )


# silence unused import warning if quote unused
_ = quote

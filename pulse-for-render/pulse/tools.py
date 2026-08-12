"""External and local tools Pulse can call — no API keys required."""

from __future__ import annotations

import ast
import math
import operator
import re
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

import httpx

USER_AGENT = "PulseSMS/1.0 (personal SMS assistant)"
TIMEOUT = 8.0

WMO = {
    0: "clear skies",
    1: "mainly clear",
    2: "partly cloudy",
    3: "overcast",
    45: "fog",
    48: "rime fog",
    51: "light drizzle",
    53: "drizzle",
    55: "heavy drizzle",
    56: "freezing drizzle",
    57: "heavy freezing drizzle",
    61: "light rain",
    63: "rain",
    65: "heavy rain",
    66: "freezing rain",
    67: "heavy freezing rain",
    71: "light snow",
    73: "snow",
    75: "heavy snow",
    77: "snow grains",
    80: "light showers",
    81: "showers",
    82: "heavy showers",
    85: "snow showers",
    86: "heavy snow showers",
    95: "thunderstorms",
    96: "thunderstorms with hail",
    99: "thunderstorms with heavy hail",
}

_client: httpx.AsyncClient | None = None


def client() -> httpx.AsyncClient:
    global _client
    if _client is None or _client.is_closed:
        _client = httpx.AsyncClient(
            timeout=TIMEOUT,
            headers={"User-Agent": USER_AGENT, "Accept": "application/json"},
            follow_redirects=True,
        )
    return _client


async def geocode(place: str) -> dict[str, Any] | None:
    place = (place or "").strip()
    if not place:
        return None
    try:
        r = await client().get(
            "https://geocoding-api.open-meteo.com/v1/search",
            params={"name": place, "count": 1, "language": "en", "format": "json"},
        )
        r.raise_for_status()
        results = (r.json() or {}).get("results") or []
        if not results:
            return None
        hit = results[0]
        parts = [hit.get("name")]
        admin = hit.get("admin1")
        country = hit.get("country")
        if admin and admin != hit.get("name"):
            parts.append(admin)
        if country:
            parts.append(country)
        return {
            "name": ", ".join(p for p in parts if p),
            "short": hit.get("name") or place,
            "latitude": hit["latitude"],
            "longitude": hit["longitude"],
            "timezone": hit.get("timezone") or "America/New_York",
        }
    except Exception:
        return None


async def weather(lat: float, lon: float, when: str = "now") -> dict[str, Any] | None:
    try:
        r = await client().get(
            "https://api.open-meteo.com/v1/forecast",
            params={
                "latitude": lat,
                "longitude": lon,
                "current": "temperature_2m,apparent_temperature,relative_humidity_2m,weather_code,wind_speed_10m,precipitation",
                "daily": "weather_code,temperature_2m_max,temperature_2m_min,precipitation_probability_max,precipitation_sum",
                "temperature_unit": "fahrenheit",
                "wind_speed_unit": "mph",
                "precipitation_unit": "inch",
                "timezone": "auto",
                "forecast_days": 7,
            },
        )
        r.raise_for_status()
        data = r.json()
        current = data.get("current") or {}
        daily = data.get("daily") or {}
        code = int(current.get("weather_code") or 0)
        days = []
        times = daily.get("time") or []
        for i, day in enumerate(times):
            days.append(
                {
                    "date": day,
                    "code": int((daily.get("weather_code") or [0])[i] or 0),
                    "desc": WMO.get(int((daily.get("weather_code") or [0])[i] or 0), "mixed"),
                    "high": (daily.get("temperature_2m_max") or [None])[i],
                    "low": (daily.get("temperature_2m_min") or [None])[i],
                    "pop": (daily.get("precipitation_probability_max") or [None])[i],
                    "precip": (daily.get("precipitation_sum") or [None])[i],
                }
            )
        return {
            "when": when,
            "temp": current.get("temperature_2m"),
            "feels": current.get("apparent_temperature"),
            "humidity": current.get("relative_humidity_2m"),
            "wind": current.get("wind_speed_10m"),
            "precip": current.get("precipitation"),
            "code": code,
            "desc": WMO.get(code, "mixed conditions"),
            "timezone": data.get("timezone"),
            "days": days,
        }
    except Exception:
        return None


def format_weather(place: str, wx: dict[str, Any], horizon: str = "now") -> str:
    if not wx:
        return f"Couldn't reach the weather service for {place}."
    if horizon in {"tomorrow", "week", "forecast"}:
        days = wx.get("days") or []
        if not days:
            return f"No forecast handy for {place}."
        start = 1 if horizon == "tomorrow" and len(days) > 1 else 0
        if horizon == "tomorrow":
            d = days[start]
            return (
                f"{place} tomorrow: {d['desc']}, "
                f"high {int(round(d['high']))}° / low {int(round(d['low']))}°F"
                + (f", {d['pop']}% chance of precip." if d.get("pop") is not None else ".")
            )
        bits = []
        for d in days[:5]:
            label = _weekday(d["date"])
            bits.append(
                f"{label} {d['desc']} {int(round(d['high']))}/{int(round(d['low']))}°"
            )
        return f"{place} forecast: " + " · ".join(bits)
    temp = wx.get("temp")
    feels = wx.get("feels")
    line = f"{place}: {int(round(temp))}°F, {wx.get('desc')}."
    extras = []
    if feels is not None and abs(feels - temp) >= 3:
        extras.append(f"feels like {int(round(feels))}°")
    if wx.get("wind") is not None:
        extras.append(f"wind {int(round(wx['wind']))} mph")
    if wx.get("humidity") is not None:
        extras.append(f"{int(wx['humidity'])}% humidity")
    if extras:
        line += " " + ", ".join(extras).capitalize() + "."
    days = wx.get("days") or []
    if days:
        d0 = days[0]
        line += f" Today {int(round(d0['high']))}° / {int(round(d0['low']))}°."
        if len(days) > 1:
            d1 = days[1]
            line += f" Tomorrow {d1['desc']}, {int(round(d1['high']))}° / {int(round(d1['low']))}°."
    return line


def _weekday(iso_date: str) -> str:
    try:
        d = datetime.strptime(iso_date[:10], "%Y-%m-%d")
        return d.strftime("%a")
    except Exception:
        return iso_date


async def wiki_summary(query: str) -> dict[str, Any] | None:
    from urllib.parse import quote

    query = (query or "").strip()
    if not query:
        return None
    try:
        search = await client().get(
            "https://en.wikipedia.org/w/api.php",
            params={
                "action": "query",
                "list": "search",
                "srsearch": query,
                "srlimit": 1,
                "format": "json",
            },
        )
        search.raise_for_status()
        hits = ((search.json() or {}).get("query") or {}).get("search") or []
        if not hits:
            return None
        title = hits[0]["title"]
        summary = await client().get(
            "https://en.wikipedia.org/api/rest_v1/page/summary/" + quote(title, safe="")
        )
        summary.raise_for_status()
        data = summary.json()
        extract = (data.get("extract") or "").strip()
        if not extract:
            return None
        return {
            "title": data.get("title") or title,
            "extract": extract,
            "url": (data.get("content_urls") or {}).get("desktop", {}).get("page"),
        }
    except Exception:
        return None


async def ddg_instant(query: str) -> dict[str, Any] | None:
    try:
        r = await client().get(
            "https://api.duckduckgo.com/",
            params={
                "q": query,
                "format": "json",
                "no_html": "1",
                "skip_disambig": "1",
            },
        )
        r.raise_for_status()
        data = r.json()
        answer = (data.get("Answer") or "").strip()
        abstract = (data.get("AbstractText") or "").strip()
        definition = (data.get("Definition") or "").strip()
        heading = data.get("Heading") or ""
        related = []
        for t in (data.get("RelatedTopics") or [])[:4]:
            if isinstance(t, dict) and t.get("Text"):
                related.append(t["Text"])
        if not (answer or abstract or definition or related):
            return None
        return {
            "heading": heading,
            "answer": answer,
            "abstract": abstract,
            "definition": definition,
            "related": related,
        }
    except Exception:
        return None


async def define_word(word: str) -> dict[str, Any] | None:
    word = re.sub(r"[^A-Za-z\- ]", "", word).strip()
    if not word:
        return None
    try:
        r = await client().get(
            f"https://api.dictionaryapi.dev/api/v2/entries/en/{word}"
        )
        if r.status_code == 404:
            return None
        r.raise_for_status()
        data = r.json()
        if not data:
            return None
        entry = data[0]
        meanings = []
        for m in (entry.get("meanings") or [])[:3]:
            pos = m.get("partOfSpeech") or ""
            defs = []
            for d in (m.get("definitions") or [])[:2]:
                defs.append(d.get("definition"))
            meanings.append({"pos": pos, "defs": [x for x in defs if x]})
        phon = ""
        for p in entry.get("phonetics") or []:
            if p.get("text"):
                phon = p["text"]
                break
        return {"word": entry.get("word") or word, "phonetic": phon, "meanings": meanings}
    except Exception:
        return None


async def random_joke() -> str | None:
    try:
        r = await client().get("https://official-joke-api.appspot.com/random_joke")
        r.raise_for_status()
        data = r.json()
        setup = data.get("setup")
        punch = data.get("punchline")
        if setup and punch:
            return f"{setup} {punch}"
    except Exception:
        return None
    return None


async def random_fact() -> str | None:
    try:
        r = await client().get("https://uselessfacts.jsph.pl/api/v2/facts/random")
        r.raise_for_status()
        return (r.json() or {}).get("text")
    except Exception:
        return None


# ---------- calculator / units ----------

_OPS = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
    ast.FloorDiv: operator.floordiv,
    ast.Mod: operator.mod,
    ast.Pow: operator.pow,
    ast.USub: operator.neg,
    ast.UAdd: operator.pos,
}

_FUNCS = {
    "sqrt": math.sqrt,
    "sin": math.sin,
    "cos": math.cos,
    "tan": math.tan,
    "log": math.log,
    "log10": math.log10,
    "abs": abs,
    "round": round,
    "floor": math.floor,
    "ceil": math.ceil,
    "pi": math.pi,
    "e": math.e,
}


def safe_calc(expr: str) -> float | None:
    expr = expr.strip().rstrip("?!.")
    expr = expr.replace("×", "*").replace("÷", "/").replace("^", "**")
    expr = re.sub(r"(\d)\s*%", r"(\1/100)", expr)
    expr = re.sub(r"[^0-9eE+\-*/().%\s,]", "", expr)
    expr = expr.replace(",", "")
    if not expr:
        return None
    try:
        tree = ast.parse(expr, mode="eval")
        return float(_eval_ast(tree.body))
    except Exception:
        return None


def _eval_ast(node: ast.AST) -> float:
    if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)):
        return float(node.value)
    if isinstance(node, ast.BinOp) and type(node.op) in _OPS:
        return _OPS[type(node.op)](_eval_ast(node.left), _eval_ast(node.right))
    if isinstance(node, ast.UnaryOp) and type(node.op) in _OPS:
        return _OPS[type(node.op)](_eval_ast(node.operand))
    raise ValueError("unsafe")


def format_number(n: float) -> str:
    if math.isfinite(n) and abs(n - round(n)) < 1e-9:
        return str(int(round(n)))
    s = f"{n:.8f}".rstrip("0").rstrip(".")
    return s


UNIT_TO_SI = {
    # length -> meters
    "m": ("m", 1),
    "meter": ("m", 1),
    "meters": ("m", 1),
    "km": ("m", 1000),
    "kilometer": ("m", 1000),
    "kilometers": ("m", 1000),
    "cm": ("m", 0.01),
    "mm": ("m", 0.001),
    "mi": ("m", 1609.344),
    "mile": ("m", 1609.344),
    "miles": ("m", 1609.344),
    "ft": ("m", 0.3048),
    "foot": ("m", 0.3048),
    "feet": ("m", 0.3048),
    "in": ("m", 0.0254),
    "inch": ("m", 0.0254),
    "inches": ("m", 0.0254),
    "yd": ("m", 0.9144),
    "yard": ("m", 0.9144),
    "yards": ("m", 0.9144),
    # mass -> grams
    "g": ("g", 1),
    "gram": ("g", 1),
    "grams": ("g", 1),
    "kg": ("g", 1000),
    "lb": ("g", 453.59237),
    "lbs": ("g", 453.59237),
    "pound": ("g", 453.59237),
    "pounds": ("g", 453.59237),
    "oz": ("g", 28.349523125),
    "ounce": ("g", 28.349523125),
    "ounces": ("g", 28.349523125),
    # volume -> ml
    "ml": ("ml", 1),
    "l": ("ml", 1000),
    "liter": ("ml", 1000),
    "liters": ("ml", 1000),
    "cup": ("ml", 236.588),
    "cups": ("ml", 236.588),
    "tbsp": ("ml", 14.7868),
    "tsp": ("ml", 4.92892),
    "gal": ("ml", 3785.41),
    "gallon": ("ml", 3785.41),
    "gallons": ("ml", 3785.41),
    "floz": ("ml", 29.5735),
    # time -> seconds
    "sec": ("s", 1),
    "second": ("s", 1),
    "seconds": ("s", 1),
    "min": ("s", 60),
    "minute": ("s", 60),
    "minutes": ("s", 60),
    "hr": ("s", 3600),
    "hour": ("s", 3600),
    "hours": ("s", 3600),
    "day": ("s", 86400),
    "days": ("s", 86400),
    "week": ("s", 604800),
    "weeks": ("s", 604800),
}


def convert_units(amount: float, src: str, dst: str) -> str | None:
    src_l, dst_l = src.lower().rstrip("s"), dst.lower().rstrip("s")
    # temperatures special-cased
    temps = {
        "c": "c",
        "celsius": "c",
        "f": "f",
        "fahrenheit": "f",
        "k": "k",
        "kelvin": "k",
    }
    if src.lower() in temps and dst.lower() in temps:
        return _convert_temp(amount, temps[src.lower()], temps[dst.lower()])
    a = UNIT_TO_SI.get(src.lower()) or UNIT_TO_SI.get(src_l)
    b = UNIT_TO_SI.get(dst.lower()) or UNIT_TO_SI.get(dst_l)
    if not a or not b or a[0] != b[0]:
        return None
    si = amount * a[1]
    out = si / b[1]
    return f"{format_number(amount)} {src} = {format_number(out)} {dst}"


def _convert_temp(amount: float, src: str, dst: str) -> str:
    # to C
    if src == "c":
        c = amount
    elif src == "f":
        c = (amount - 32) * 5 / 9
    else:
        c = amount - 273.15
    if dst == "c":
        out = c
        label = "°C"
    elif dst == "f":
        out = c * 9 / 5 + 32
        label = "°F"
    else:
        out = c + 273.15
        label = "K"
    src_l = {"c": "°C", "f": "°F", "k": "K"}[src]
    return f"{format_number(amount)}{src_l} = {format_number(out)}{label}"


def now_in(tz_name: str) -> datetime:
    try:
        tz = ZoneInfo(tz_name)
    except Exception:
        tz = ZoneInfo("America/New_York")
    return datetime.now(tz)


def format_now(tz_name: str) -> str:
    n = now_in(tz_name)
    day = n.day
    hour = n.strftime("%I").lstrip("0") or "0"
    return f"{n.strftime('%A')}, {n.strftime('%B')} {day}, {n.year} · {hour}:{n.strftime('%M %p')}"


def parse_percent_of(text: str) -> float | None:
    m = re.search(
        r"(-?\d+(?:\.\d+)?)\s*%\s*(?:of)?\s*(-?\d+(?:\.\d+)?)",
        text,
        re.I,
    )
    if m:
        return float(m.group(1)) / 100.0 * float(m.group(2))
    m = re.search(
        r"(-?\d+(?:\.\d+)?)\s*(?:percent|pct)\s*(?:of)\s*(-?\d+(?:\.\d+)?)",
        text,
        re.I,
    )
    if m:
        return float(m.group(1)) / 100.0 * float(m.group(2))
    return None

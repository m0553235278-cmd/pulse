"""SQLite persistence for Pulse."""

from __future__ import annotations

import json
import sqlite3
import threading
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = Path(__import__("os").environ.get("PULSE_DATA") or (ROOT / "data"))
DB_PATH = DATA_DIR / "pulse.db"

_local = threading.local()


def utcnow() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def connect() -> sqlite3.Connection:
    conn = getattr(_local, "conn", None)
    if conn is None:
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(DB_PATH, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA foreign_keys=ON")
        _local.conn = conn
    return conn


@contextmanager
def tx() -> Iterator[sqlite3.Connection]:
    conn = connect()
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise


def init() -> None:
    with tx() as conn:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS users (
                phone TEXT PRIMARY KEY,
                name TEXT,
                timezone TEXT DEFAULT 'America/New_York',
                location_name TEXT,
                latitude REAL,
                longitude REAL,
                created_at TEXT,
                last_seen TEXT,
                intro_sent INTEGER DEFAULT 0,
                label TEXT
            );

            CREATE TABLE IF NOT EXISTS facts (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                phone TEXT NOT NULL,
                key TEXT NOT NULL,
                value TEXT NOT NULL,
                created_at TEXT,
                UNIQUE(phone, key)
            );

            CREATE TABLE IF NOT EXISTS notes (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                phone TEXT NOT NULL,
                body TEXT NOT NULL,
                created_at TEXT
            );

            CREATE TABLE IF NOT EXISTS lists (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                phone TEXT NOT NULL,
                name TEXT NOT NULL,
                UNIQUE(phone, name)
            );

            CREATE TABLE IF NOT EXISTS list_items (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                list_id INTEGER NOT NULL,
                body TEXT NOT NULL,
                done INTEGER DEFAULT 0,
                created_at TEXT,
                FOREIGN KEY(list_id) REFERENCES lists(id) ON DELETE CASCADE
            );

            CREATE TABLE IF NOT EXISTS reminders (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                phone TEXT NOT NULL,
                body TEXT NOT NULL,
                fire_at TEXT NOT NULL,
                sent INTEGER DEFAULT 0,
                created_at TEXT
            );

            CREATE TABLE IF NOT EXISTS messages (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                phone TEXT NOT NULL,
                direction TEXT NOT NULL,
                body TEXT NOT NULL,
                source TEXT NOT NULL,
                twilio_sid TEXT,
                created_at TEXT
            );

            CREATE TABLE IF NOT EXISTS context (
                phone TEXT PRIMARY KEY,
                last_intent TEXT,
                last_slots TEXT,
                awaiting TEXT,
                pending TEXT,
                updated_at TEXT
            );

            CREATE TABLE IF NOT EXISTS seen_mail (
                id TEXT PRIMARY KEY,
                created_at TEXT
            );

            CREATE INDEX IF NOT EXISTS idx_messages_phone ON messages(phone, id);
            CREATE INDEX IF NOT EXISTS idx_reminders_due ON reminders(sent, fire_at);
            CREATE INDEX IF NOT EXISTS idx_facts_phone ON facts(phone);
            """
        )


def get_user(phone: str) -> dict[str, Any] | None:
    row = connect().execute("SELECT * FROM users WHERE phone = ?", (phone,)).fetchone()
    return dict(row) if row else None


def upsert_user(phone: str, **fields: Any) -> dict[str, Any]:
    existing = get_user(phone)
    now = utcnow()
    if not existing:
        with tx() as conn:
            conn.execute(
                """
                INSERT INTO users (phone, created_at, last_seen, timezone)
                VALUES (?, ?, ?, 'America/New_York')
                """,
                (phone, now, now),
            )
        existing = get_user(phone) or {"phone": phone}
    if fields:
        allowed = {
            "name",
            "timezone",
            "location_name",
            "latitude",
            "longitude",
            "last_seen",
            "intro_sent",
            "label",
        }
        sets = []
        vals: list[Any] = []
        for k, v in fields.items():
            if k in allowed:
                sets.append(f"{k} = ?")
                vals.append(v)
        if sets:
            vals.append(phone)
            with tx() as conn:
                conn.execute(f"UPDATE users SET {', '.join(sets)} WHERE phone = ?", vals)
    return get_user(phone) or {"phone": phone}


def touch_user(phone: str) -> dict[str, Any]:
    return upsert_user(phone, last_seen=utcnow())


def add_message(
    phone: str,
    direction: str,
    body: str,
    source: str = "sms",
    twilio_sid: str | None = None,
) -> dict[str, Any]:
    now = utcnow()
    with tx() as conn:
        cur = conn.execute(
            """
            INSERT INTO messages (phone, direction, body, source, twilio_sid, created_at)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (phone, direction, body, source, twilio_sid, now),
        )
        mid = cur.lastrowid
    touch_user(phone)
    return {
        "id": mid,
        "phone": phone,
        "direction": direction,
        "body": body,
        "source": source,
        "twilio_sid": twilio_sid,
        "created_at": now,
    }


def recent_messages(phone: str, limit: int = 20) -> list[dict[str, Any]]:
    rows = connect().execute(
        """
        SELECT * FROM messages WHERE phone = ? ORDER BY id DESC LIMIT ?
        """,
        (phone, limit),
    ).fetchall()
    return [dict(r) for r in reversed(rows)]


def all_messages(phone: str, limit: int = 200) -> list[dict[str, Any]]:
    rows = connect().execute(
        """
        SELECT * FROM messages WHERE phone = ? ORDER BY id ASC LIMIT ?
        """,
        (phone, limit),
    ).fetchall()
    return [dict(r) for r in rows]


def conversations() -> list[dict[str, Any]]:
    rows = connect().execute(
        """
        SELECT
            u.phone,
            u.name,
            u.label,
            u.last_seen,
            u.location_name,
            (
                SELECT body FROM messages m
                WHERE m.phone = u.phone
                ORDER BY m.id DESC LIMIT 1
            ) AS last_body,
            (
                SELECT created_at FROM messages m
                WHERE m.phone = u.phone
                ORDER BY m.id DESC LIMIT 1
            ) AS last_at,
            (
                SELECT direction FROM messages m
                WHERE m.phone = u.phone
                ORDER BY m.id DESC LIMIT 1
            ) AS last_direction,
            (
                SELECT COUNT(*) FROM messages m WHERE m.phone = u.phone
            ) AS message_count
        FROM users u
        ORDER BY COALESCE(last_at, u.last_seen, u.created_at) DESC
        """
    ).fetchall()
    return [dict(r) for r in rows]


def set_facts(phone: str, key: str, value: str) -> None:
    key = key.strip().lower()
    with tx() as conn:
        conn.execute(
            """
            INSERT INTO facts (phone, key, value, created_at)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(phone, key) DO UPDATE SET value = excluded.value, created_at = excluded.created_at
            """,
            (phone, key, value.strip(), utcnow()),
        )


def get_facts(phone: str) -> list[dict[str, Any]]:
    rows = connect().execute(
        "SELECT * FROM facts WHERE phone = ? ORDER BY key", (phone,)
    ).fetchall()
    return [dict(r) for r in rows]


def get_fact(phone: str, key: str) -> str | None:
    row = connect().execute(
        "SELECT value FROM facts WHERE phone = ? AND key = ?",
        (phone, key.strip().lower()),
    ).fetchone()
    return row["value"] if row else None


def delete_fact(phone: str, key: str) -> bool:
    with tx() as conn:
        cur = conn.execute(
            "DELETE FROM facts WHERE phone = ? AND key = ?",
            (phone, key.strip().lower()),
        )
        return cur.rowcount > 0


def add_note(phone: str, body: str) -> dict[str, Any]:
    now = utcnow()
    with tx() as conn:
        cur = conn.execute(
            "INSERT INTO notes (phone, body, created_at) VALUES (?, ?, ?)",
            (phone, body.strip(), now),
        )
        nid = cur.lastrowid
    return {"id": nid, "phone": phone, "body": body.strip(), "created_at": now}


def list_notes(phone: str) -> list[dict[str, Any]]:
    rows = connect().execute(
        "SELECT * FROM notes WHERE phone = ? ORDER BY id DESC", (phone,)
    ).fetchall()
    return [dict(r) for r in rows]


def delete_note(phone: str, note_id: int) -> bool:
    with tx() as conn:
        cur = conn.execute(
            "DELETE FROM notes WHERE phone = ? AND id = ?", (phone, note_id)
        )
        return cur.rowcount > 0


def clear_notes(phone: str) -> int:
    with tx() as conn:
        cur = conn.execute("DELETE FROM notes WHERE phone = ?", (phone,))
        return cur.rowcount


def get_or_create_list(phone: str, name: str) -> dict[str, Any]:
    name = normalize_list_name(name)
    row = connect().execute(
        "SELECT * FROM lists WHERE phone = ? AND name = ?", (phone, name)
    ).fetchone()
    if row:
        return dict(row)
    with tx() as conn:
        cur = conn.execute(
            "INSERT INTO lists (phone, name) VALUES (?, ?)", (phone, name)
        )
        return {"id": cur.lastrowid, "phone": phone, "name": name}


def normalize_list_name(name: str) -> str:
    n = name.strip().lower()
    aliases = {
        "grocery": "groceries",
        "grocery list": "groceries",
        "groceries list": "groceries",
        "shopping": "groceries",
        "shopping list": "groceries",
        "todo": "todos",
        "to-do": "todos",
        "to do": "todos",
        "todos list": "todos",
        "tasks": "todos",
        "task": "todos",
        "checklist": "todos",
    }
    return aliases.get(n, n or "todos")


def add_list_items(phone: str, name: str, items: list[str]) -> dict[str, Any]:
    lst = get_or_create_list(phone, name)
    now = utcnow()
    added = []
    with tx() as conn:
        for raw in items:
            body = raw.strip(" \t-•*")
            if not body:
                continue
            cur = conn.execute(
                "INSERT INTO list_items (list_id, body, created_at) VALUES (?, ?, ?)",
                (lst["id"], body, now),
            )
            added.append({"id": cur.lastrowid, "body": body})
    return {"list": lst["name"], "added": added, "items": list_items(phone, lst["name"])}


def list_items(phone: str, name: str) -> list[dict[str, Any]]:
    lst = connect().execute(
        "SELECT * FROM lists WHERE phone = ? AND name = ?",
        (phone, normalize_list_name(name)),
    ).fetchone()
    if not lst:
        return []
    rows = connect().execute(
        "SELECT * FROM list_items WHERE list_id = ? ORDER BY id", (lst["id"],)
    ).fetchall()
    return [dict(r) for r in rows]


def all_lists(phone: str) -> list[dict[str, Any]]:
    lists = connect().execute(
        "SELECT * FROM lists WHERE phone = ? ORDER BY name", (phone,)
    ).fetchall()
    out = []
    for lst in lists:
        items = connect().execute(
            "SELECT * FROM list_items WHERE list_id = ? ORDER BY id", (lst["id"],)
        ).fetchall()
        out.append({**dict(lst), "items": [dict(i) for i in items]})
    return out


def remove_list_item(phone: str, name: str, matcher: str) -> dict[str, Any] | None:
    items = list_items(phone, name)
    matcher_l = matcher.strip().lower()
    target = None
    if matcher_l.isdigit():
        idx = int(matcher_l) - 1
        if 0 <= idx < len(items):
            target = items[idx]
    if not target:
        for it in items:
            if matcher_l in it["body"].lower():
                target = it
                break
    if not target:
        return None
    with tx() as conn:
        conn.execute("DELETE FROM list_items WHERE id = ?", (target["id"],))
    return target


def mark_list_item(phone: str, name: str, matcher: str, done: bool = True) -> dict[str, Any] | None:
    items = list_items(phone, name)
    matcher_l = matcher.strip().lower()
    target = None
    if matcher_l.isdigit():
        idx = int(matcher_l) - 1
        if 0 <= idx < len(items):
            target = items[idx]
    if not target:
        for it in items:
            if matcher_l in it["body"].lower():
                target = it
                break
    if not target:
        return None
    with tx() as conn:
        conn.execute(
            "UPDATE list_items SET done = ? WHERE id = ?",
            (1 if done else 0, target["id"]),
        )
    target["done"] = 1 if done else 0
    return target


def clear_list(phone: str, name: str) -> int:
    lst = connect().execute(
        "SELECT * FROM lists WHERE phone = ? AND name = ?",
        (phone, normalize_list_name(name)),
    ).fetchone()
    if not lst:
        return 0
    with tx() as conn:
        cur = conn.execute("DELETE FROM list_items WHERE list_id = ?", (lst["id"],))
        return cur.rowcount


def add_reminder(phone: str, body: str, fire_at: str) -> dict[str, Any]:
    now = utcnow()
    with tx() as conn:
        cur = conn.execute(
            """
            INSERT INTO reminders (phone, body, fire_at, sent, created_at)
            VALUES (?, ?, ?, 0, ?)
            """,
            (phone, body.strip(), fire_at, now),
        )
        rid = cur.lastrowid
    return {
        "id": rid,
        "phone": phone,
        "body": body.strip(),
        "fire_at": fire_at,
        "sent": 0,
        "created_at": now,
    }


def pending_reminders(phone: str | None = None) -> list[dict[str, Any]]:
    if phone:
        rows = connect().execute(
            "SELECT * FROM reminders WHERE phone = ? AND sent = 0 ORDER BY fire_at",
            (phone,),
        ).fetchall()
    else:
        rows = connect().execute(
            "SELECT * FROM reminders WHERE sent = 0 ORDER BY fire_at"
        ).fetchall()
    return [dict(r) for r in rows]


def due_reminders(now_iso: str) -> list[dict[str, Any]]:
    rows = connect().execute(
        "SELECT * FROM reminders WHERE sent = 0 AND fire_at <= ? ORDER BY fire_at",
        (now_iso,),
    ).fetchall()
    return [dict(r) for r in rows]


def mark_reminder_sent(rid: int) -> None:
    with tx() as conn:
        conn.execute("UPDATE reminders SET sent = 1 WHERE id = ?", (rid,))


def cancel_reminder(phone: str, matcher: str) -> dict[str, Any] | None:
    items = pending_reminders(phone)
    matcher_l = matcher.strip().lower()
    target = None
    if matcher_l.isdigit():
        idx = int(matcher_l) - 1
        if 0 <= idx < len(items):
            target = items[idx]
    if not target:
        for it in items:
            if matcher_l in it["body"].lower():
                target = it
                break
    if not target:
        return None
    with tx() as conn:
        conn.execute("DELETE FROM reminders WHERE id = ?", (target["id"],))
    return target


def get_context(phone: str) -> dict[str, Any]:
    row = connect().execute(
        "SELECT * FROM context WHERE phone = ?", (phone,)
    ).fetchone()
    if not row:
        return {
            "phone": phone,
            "last_intent": None,
            "last_slots": {},
            "awaiting": None,
            "pending": {},
        }
    d = dict(row)
    d["last_slots"] = json.loads(d["last_slots"] or "{}")
    d["pending"] = json.loads(d["pending"] or "{}")
    return d


def set_context(
    phone: str,
    last_intent: str | None = None,
    last_slots: dict | None = None,
    awaiting: str | None = None,
    pending: dict | None = None,
) -> None:
    payload = {
        "last_intent": last_intent,
        "last_slots": json.dumps(last_slots or {}),
        "awaiting": awaiting,
        "pending": json.dumps(pending or {}),
        "updated_at": utcnow(),
    }
    with tx() as conn:
        conn.execute(
            """
            INSERT INTO context (phone, last_intent, last_slots, awaiting, pending, updated_at)
            VALUES (:phone, :last_intent, :last_slots, :awaiting, :pending, :updated_at)
            ON CONFLICT(phone) DO UPDATE SET
                last_intent = excluded.last_intent,
                last_slots = excluded.last_slots,
                awaiting = excluded.awaiting,
                pending = excluded.pending,
                updated_at = excluded.updated_at
            """,
            {"phone": phone, **payload},
        )


def seen_mail(mid: str) -> bool:
    row = connect().execute("SELECT 1 FROM seen_mail WHERE id = ?", (mid,)).fetchone()
    return bool(row)


def mark_mail(mid: str) -> None:
    with tx() as conn:
        conn.execute(
            "INSERT OR IGNORE INTO seen_mail (id, created_at) VALUES (?, ?)",
            (mid, utcnow()),
        )


def delete_conversation(phone: str) -> None:
    with tx() as conn:
        conn.execute("DELETE FROM messages WHERE phone = ?", (phone,))
        conn.execute("DELETE FROM facts WHERE phone = ?", (phone,))
        conn.execute("DELETE FROM notes WHERE phone = ?", (phone,))
        conn.execute("DELETE FROM reminders WHERE phone = ?", (phone,))
        conn.execute("DELETE FROM context WHERE phone = ?", (phone,))
        list_ids = [
            r["id"]
            for r in conn.execute(
                "SELECT id FROM lists WHERE phone = ?", (phone,)
            ).fetchall()
        ]
        for lid in list_ids:
            conn.execute("DELETE FROM list_items WHERE list_id = ?", (lid,))
        conn.execute("DELETE FROM lists WHERE phone = ?", (phone,))
        conn.execute("DELETE FROM users WHERE phone = ?", (phone,))


def memory_snapshot(phone: str) -> dict[str, Any]:
    user = get_user(phone) or {"phone": phone}
    return {
        "user": user,
        "facts": get_facts(phone),
        "notes": list_notes(phone),
        "lists": all_lists(phone),
        "reminders": pending_reminders(phone),
        "context": get_context(phone),
    }

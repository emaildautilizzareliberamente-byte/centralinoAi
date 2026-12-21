"""Layer SQLite per chiamate, trascrizioni e impostazioni hot-reload."""

import sqlite3
import threading
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from .config import DB_PATH, DEFAULT_SETTINGS

_lock = threading.Lock()


def _connect() -> sqlite3.Connection:
    conn = sqlite3.connect(str(DB_PATH), check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL;")
    return conn


def init_db() -> None:
    """Crea le tabelle necessarie e popola i valori di default mancanti."""
    with _lock, _connect() as conn:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS settings (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS calls (
                id TEXT PRIMARY KEY,
                caller_id TEXT DEFAULT 'sconosciuto',
                started_at TEXT NOT NULL,
                ended_at TEXT,
                duration_sec REAL DEFAULT 0,
                input_audio_sec REAL DEFAULT 0,
                output_audio_sec REAL DEFAULT 0,
                estimated_cost_usd REAL DEFAULT 0,
                transcript TEXT DEFAULT '',
                summary TEXT DEFAULT '',
                recording_path TEXT DEFAULT '',
                status TEXT DEFAULT 'active'
            );

            CREATE TABLE IF NOT EXISTS transcript_entries (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                call_id TEXT NOT NULL,
                speaker TEXT NOT NULL,
                text TEXT NOT NULL,
                created_at TEXT NOT NULL,
                FOREIGN KEY (call_id) REFERENCES calls(id)
            );

            CREATE TABLE IF NOT EXISTS contacts (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                phone_number TEXT UNIQUE NOT NULL,
                name TEXT NOT NULL,
                relation TEXT DEFAULT '',
                notes TEXT DEFAULT ''
            );
            """
        )
        now = datetime.now(timezone.utc).isoformat()
        for key, value in DEFAULT_SETTINGS.items():
            conn.execute(
                "INSERT OR IGNORE INTO settings (key, value, updated_at) VALUES (?, ?, ?)",
                (key, str(value), now),
            )
        conn.commit()


def get_settings() -> Dict[str, str]:
    with _lock, _connect() as conn:
        rows = conn.execute("SELECT key, value FROM settings").fetchall()
    result = dict(DEFAULT_SETTINGS)
    for row in rows:
        result[row["key"]] = row["value"]
    return result


def get_setting(key: str, default: str = "") -> str:
    with _lock, _connect() as conn:
        row = conn.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
    if row:
        return row["value"]
    return DEFAULT_SETTINGS.get(key, default)


def update_settings(updates: Dict[str, Any]) -> Dict[str, str]:
    now = datetime.now(timezone.utc).isoformat()
    with _lock, _connect() as conn:
        for key, value in updates.items():
            if value is None:
                continue
            conn.execute(
                """
                INSERT INTO settings (key, value, updated_at)
                VALUES (?, ?, ?)
                ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at
                """,
                (key, str(value), now),
            )
        conn.commit()
    return get_settings()


def create_call(call_id: str, caller_id: str = "sconosciuto", recording_path: str = "") -> None:
    now = datetime.now(timezone.utc).isoformat()
    with _lock, _connect() as conn:
        conn.execute(
            """
            INSERT OR REPLACE INTO calls (id, caller_id, started_at, recording_path, status)
            VALUES (?, ?, ?, ?, 'active')
            """,
            (call_id, caller_id, now, recording_path),
        )
        conn.commit()


def add_transcript_entry(call_id: str, speaker: str, text: str) -> None:
    if not text.strip():
        return
    now = datetime.now(timezone.utc).isoformat()
    with _lock, _connect() as conn:
        conn.execute(
            "INSERT INTO transcript_entries (call_id, speaker, text, created_at) VALUES (?, ?, ?, ?)",
            (call_id, speaker, text.strip(), now),
        )
        conn.commit()


def get_call_transcript(call_id: str) -> str:
    with _lock, _connect() as conn:
        rows = conn.execute(
            "SELECT speaker, text FROM transcript_entries WHERE call_id = ? ORDER BY id ASC",
            (call_id,),
        ).fetchall()
    lines = []
    for r in rows:
        label = "Chiamante" if r["speaker"] == "user" else "AI"
        lines.append(f"{label}: {r['text']}")
    return "\n".join(lines)


def finish_call(
    call_id: str,
    duration_sec: float,
    input_audio_sec: float,
    output_audio_sec: float,
    estimated_cost_usd: float,
    summary: str = "",
    recording_path: str = "",
) -> None:
    now = datetime.now(timezone.utc).isoformat()
    transcript = get_call_transcript(call_id)
    with _lock, _connect() as conn:
        conn.execute(
            """
            UPDATE calls
            SET ended_at = ?,
                duration_sec = ?,
                input_audio_sec = ?,
                output_audio_sec = ?,
                estimated_cost_usd = ?,
                transcript = ?,
                summary = ?,
                recording_path = COALESCE(NULLIF(?, ''), recording_path),
                status = 'completed'
            WHERE id = ?
            """,
            (
                now,
                round(duration_sec, 2),
                round(input_audio_sec, 2),
                round(output_audio_sec, 2),
                round(estimated_cost_usd, 6),
                transcript,
                summary,
                recording_path,
                call_id,
            ),
        )
        conn.commit()


def list_calls(limit: int = 100) -> List[Dict[str, Any]]:
    with _lock, _connect() as conn:
        rows = conn.execute(
            "SELECT * FROM calls ORDER BY started_at DESC LIMIT ?",
            (limit,),
        ).fetchall()
    return [dict(r) for r in rows]


def get_call(call_id: str) -> Optional[Dict[str, Any]]:
    with _lock, _connect() as conn:
        row = conn.execute("SELECT * FROM calls WHERE id = ?", (call_id,)).fetchone()
    return dict(row) if row else None


def delete_call(call_id: str) -> bool:
    with _lock, _connect() as conn:
        conn.execute("DELETE FROM transcript_entries WHERE call_id = ?", (call_id,))
        cur = conn.execute("DELETE FROM calls WHERE id = ?", (call_id,))
        conn.commit()
    return cur.rowcount > 0


def list_contacts() -> List[Dict[str, Any]]:
    with _lock, _connect() as conn:
        rows = conn.execute("SELECT * FROM contacts ORDER BY name ASC").fetchall()
    return [dict(r) for r in rows]


def get_contact_by_phone(phone_number: str) -> Optional[Dict[str, Any]]:
    if not phone_number:
        return None
    clean_num = "".join(c for c in phone_number if c.isdigit() or c == "+")
    with _lock, _connect() as conn:
        # Cerca corrispondenza esatta o parziale (es. ultime cifre o prefisso)
        rows = conn.execute("SELECT * FROM contacts").fetchall()
    for row in rows:
        db_num = "".join(c for c in row["phone_number"] if c.isdigit() or c == "+")
        if db_num and (db_num in clean_num or clean_num in db_num):
            return dict(row)
    return None


def save_contact(phone_number: str, name: str, relation: str = "", notes: str = "") -> None:
    with _lock, _connect() as conn:
        conn.execute(
            """
            INSERT INTO contacts (phone_number, name, relation, notes)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(phone_number) DO UPDATE SET name = excluded.name, relation = excluded.relation, notes = excluded.notes
            """,
            (phone_number.strip(), name.strip(), relation.strip(), notes.strip()),
        )
        conn.commit()


def delete_contact(contact_id: int) -> bool:
    with _lock, _connect() as conn:
        cur = conn.execute("DELETE FROM contacts WHERE id = ?", (contact_id,))
        conn.commit()
    return cur.rowcount > 0

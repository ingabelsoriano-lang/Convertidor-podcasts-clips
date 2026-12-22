"""SQLite: biblioteca de clips y sesiones en vivo."""
from __future__ import annotations

import json
import sqlite3
import threading
import time

from .config import DB_PATH

_lock = threading.Lock()

SCHEMA = """
CREATE TABLE IF NOT EXISTS clips (
    id TEXT PRIMARY KEY,
    job_id TEXT, session_id TEXT,
    title TEXT, score REAL, start REAL, "end" REAL, duration REAL, size INTEGER,
    path TEXT, thumb TEXT, preview TEXT,
    source_type TEXT, source_url TEXT, source_title TEXT,
    reason TEXT, topic TEXT, transcript TEXT,
    framing_ok INTEGER, quality TEXT, style TEXT, meta TEXT,
    status TEXT DEFAULT 'listo',
    created_at REAL
);
CREATE INDEX IF NOT EXISTS idx_clips_created ON clips(created_at);
CREATE TABLE IF NOT EXISTS sessions (
    id TEXT PRIMARY KEY, url TEXT, title TEXT, platform TEXT,
    started_at REAL, ended_at REAL, summary TEXT, stats TEXT
);
"""


def conn() -> sqlite3.Connection:
    c = sqlite3.connect(DB_PATH, check_same_thread=False, timeout=30)
    c.row_factory = sqlite3.Row
    return c


def init():
    with _lock, conn() as c:
        c.executescript(SCHEMA)


def _row(r: sqlite3.Row | None) -> dict | None:
    if r is None:
        return None
    d = dict(r)
    for k in ("style", "meta", "stats"):
        if k in d and isinstance(d[k], str) and d[k]:
            try:
                d[k] = json.loads(d[k])
            except json.JSONDecodeError:
                pass
    return d


CLIP_COLS = ["id", "job_id", "session_id", "title", "score", "start", "end", "duration", "size", "path", "thumb",
             "preview", "source_type", "source_url", "source_title", "reason", "topic", "transcript", "framing_ok",
             "quality", "style", "meta", "status", "created_at"]


def save_clip(clip: dict):
    d = {k: clip.get(k) for k in CLIP_COLS}
    d["created_at"] = d["created_at"] or time.time()
    for k in ("style", "meta"):
        if isinstance(d[k], (dict, list)):
            d[k] = json.dumps(d[k], ensure_ascii=False)
    if isinstance(d["framing_ok"], bool):
        d["framing_ok"] = int(d["framing_ok"])
    cols = ",".join(f'"{k}"' for k in d)
    q = ",".join("?" for _ in d)
    with _lock, conn() as c:
        c.execute(f"INSERT OR REPLACE INTO clips ({cols}) VALUES ({q})", list(d.values()))


def update_clip(clip_id: str, **fields):
    if not fields:
        return
    for k in ("style", "meta"):
        if isinstance(fields.get(k), (dict, list)):
            fields[k] = json.dumps(fields[k], ensure_ascii=False)
    sets = ",".join(f'"{k}"=?' for k in fields)
    with _lock, conn() as c:
        c.execute(f"UPDATE clips SET {sets} WHERE id=?", [*fields.values(), clip_id])


def get_clip(clip_id: str) -> dict | None:
    with conn() as c:
        return _row(c.execute("SELECT * FROM clips WHERE id=?", (clip_id,)).fetchone())


def list_clips(search: str = "", source: str = "", date_from: float | None = None,
               date_to: float | None = None, job_id: str = "", session_id: str = "", limit: int = 500) -> list[dict]:
    q, args = "SELECT * FROM clips WHERE 1=1", []
    if search:
        q += " AND (title LIKE ? OR transcript LIKE ? OR source_title LIKE ?)"
        args += [f"%{search}%"] * 3
    if source:
        q += " AND source_type=?"
        args.append(source)
    if date_from:
        q += " AND created_at>=?"
        args.append(date_from)
    if date_to:
        q += " AND created_at<=?"
        args.append(date_to)
    if job_id:
        q += " AND job_id=?"
        args.append(job_id)
    if session_id:
        q += " AND session_id=?"
        args.append(session_id)
    q += " ORDER BY created_at DESC LIMIT ?"
    args.append(limit)
    with conn() as c:
        return [_row(r) for r in c.execute(q, args).fetchall()]


def path_in_use(path: str, except_id: str = "") -> bool:
    """¿Otro clip usa este archivo? (clips antiguos de 'Pasar a narrado' podían compartirlo)."""
    with conn() as c:
        return c.execute("SELECT 1 FROM clips WHERE id<>? AND (path=? OR thumb=? OR preview=?) LIMIT 1",
                         (except_id, path, path, path)).fetchone() is not None


def delete_clip(clip_id: str):
    with _lock, conn() as c:
        c.execute("DELETE FROM clips WHERE id=?", (clip_id,))


def save_session(s: dict):
    d = {k: s.get(k) for k in ("id", "url", "title", "platform", "started_at", "ended_at", "summary", "stats")}
    if isinstance(d["stats"], dict):
        d["stats"] = json.dumps(d["stats"], ensure_ascii=False)
    cols = ",".join(d)
    with _lock, conn() as c:
        c.execute(f"INSERT OR REPLACE INTO sessions ({cols}) VALUES ({','.join('?' for _ in d)})", list(d.values()))

"""SQLite memory: conversation history and the log of every action."""
from __future__ import annotations

import json
import logging
import sqlite3
import threading
from datetime import datetime
from pathlib import Path

log = logging.getLogger(__name__)

_SCHEMA = """
CREATE TABLE IF NOT EXISTS turns (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT NOT NULL,
    user_text TEXT NOT NULL,
    reply TEXT NOT NULL,
    messages TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS actions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT NOT NULL,
    tool TEXT NOT NULL,
    args TEXT NOT NULL,
    ok INTEGER NOT NULL,
    message TEXT NOT NULL,
    confirmation TEXT
);
"""


class Memory:
    def __init__(self, path: str | Path = ":memory:") -> None:
        if str(path) != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._db = sqlite3.connect(str(path), check_same_thread=False)
        with self._lock, self._db:
            self._db.executescript(_SCHEMA)

    @staticmethod
    def _now() -> str:
        return datetime.now().isoformat(timespec="seconds")

    def add_turn(self, user_text: str, reply: str, messages: list[dict]) -> None:
        with self._lock, self._db:
            self._db.execute(
                "INSERT INTO turns (ts, user_text, reply, messages) VALUES (?, ?, ?, ?)",
                (self._now(), user_text, reply, json.dumps(messages, ensure_ascii=False)),
            )

    def history_messages(self, max_turns: int) -> list[dict]:
        """Chat messages of the most recent turns, oldest first."""
        if max_turns <= 0:
            return []
        with self._lock:
            rows = self._db.execute(
                "SELECT messages FROM turns ORDER BY id DESC LIMIT ?", (max_turns,)
            ).fetchall()
        messages: list[dict] = []
        for (blob,) in reversed(rows):
            try:
                messages.extend(json.loads(blob))
            except ValueError:
                log.warning("Skipping a corrupted history row")
        return messages

    def log_action(self, tool: str, args: dict, ok: bool, message: str, confirmation: str | None = None) -> None:
        safe_args = {key: (value[:200] + "…" if isinstance(value, str) and len(value) > 200 else value)
                     for key, value in args.items()}
        encoded = json.dumps(safe_args, ensure_ascii=False, default=str)
        log.info("ACTION %s %s -> %s %s%s", tool, encoded, "OK" if ok else "FAIL", message,
                 f" [confirmation: {confirmation}]" if confirmation else "")
        with self._lock, self._db:
            self._db.execute(
                "INSERT INTO actions (ts, tool, args, ok, message, confirmation) VALUES (?, ?, ?, ?, ?, ?)",
                (self._now(), tool, encoded, int(ok), message, confirmation),
            )

    def actions(self, limit: int = 50) -> list[dict]:
        with self._lock:
            rows = self._db.execute(
                "SELECT ts, tool, args, ok, message, confirmation FROM actions ORDER BY id DESC LIMIT ?",
                (limit,),
            ).fetchall()
        return [
            {"ts": ts, "tool": tool, "args": json.loads(args), "ok": bool(ok), "message": message,
             "confirmation": confirmation}
            for ts, tool, args, ok, message, confirmation in reversed(rows)
        ]

    def clear_history(self) -> None:
        with self._lock, self._db:
            self._db.execute("DELETE FROM turns")

    def close(self) -> None:
        with self._lock:
            self._db.close()

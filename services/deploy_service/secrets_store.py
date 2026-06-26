"""Per-project secrets storage backed by SQLite.

Secrets are write-only through the API — values cannot be read back,
only overwritten or deleted. Injected as env vars into containers at deploy time.
"""
from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Dict, List

_DB_PATH = Path("/data/secrets.db")


def _conn() -> sqlite3.Connection:
    _DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(str(_DB_PATH))
    con.execute(
        """CREATE TABLE IF NOT EXISTS secrets (
            project_id TEXT NOT NULL,
            key        TEXT NOT NULL,
            value      TEXT NOT NULL,
            updated_at TEXT NOT NULL DEFAULT (datetime('now')),
            PRIMARY KEY (project_id, key)
        )"""
    )
    con.commit()
    return con


def set_secret(project_id: str, key: str, value: str) -> None:
    with _conn() as con:
        con.execute(
            "INSERT INTO secrets (project_id, key, value) VALUES (?, ?, ?) "
            "ON CONFLICT(project_id, key) DO UPDATE SET value=excluded.value, updated_at=datetime('now')",
            (project_id, key, value),
        )


def delete_secret(project_id: str, key: str) -> bool:
    with _conn() as con:
        cur = con.execute("DELETE FROM secrets WHERE project_id=? AND key=?", (project_id, key))
        return cur.rowcount > 0


def list_secrets(project_id: str) -> List[str]:
    """Returns key names only — values are never exposed through the API."""
    with _conn() as con:
        rows = con.execute(
            "SELECT key FROM secrets WHERE project_id=? ORDER BY key", (project_id,)
        ).fetchall()
    return [r[0] for r in rows]


def get_all_for_inject(project_id: str) -> Dict[str, str]:
    """Returns full key→value map for container env injection. Internal use only."""
    with _conn() as con:
        rows = con.execute(
            "SELECT key, value FROM secrets WHERE project_id=?", (project_id,)
        ).fetchall()
    return {r[0]: r[1] for r in rows}

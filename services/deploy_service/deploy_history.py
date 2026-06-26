"""Deploy history log backed by SQLite.

Every push/update/rollback is recorded. Used by deploy__history MCP tool
and for rollback-by-version ("откатись на версию от вторника").
"""
from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from pathlib import Path
from typing import List, Optional

_DB_PATH = Path("/data/deploy_history.db")


@dataclass
class DeployRecord:
    id: int
    project_id: str
    image_tag: str
    status: str          # "success" | "failed" | "rolled_back"
    deployed_at: str
    url: str
    slot: str            # "blue" | "green" | "preview"
    triggered_by: str    # "api" | "mcp"


def _conn() -> sqlite3.Connection:
    _DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(str(_DB_PATH))
    con.execute(
        """CREATE TABLE IF NOT EXISTS deploys (
            id           INTEGER PRIMARY KEY AUTOINCREMENT,
            project_id   TEXT    NOT NULL,
            image_tag    TEXT    NOT NULL,
            status       TEXT    NOT NULL DEFAULT 'success',
            deployed_at  TEXT    NOT NULL DEFAULT (datetime('now')),
            url          TEXT    NOT NULL DEFAULT '',
            slot         TEXT    NOT NULL DEFAULT 'blue',
            triggered_by TEXT    NOT NULL DEFAULT 'api'
        )"""
    )
    con.commit()
    return con


def record(
    project_id: str,
    image_tag: str,
    url: str,
    status: str = "success",
    slot: str = "blue",
    triggered_by: str = "api",
) -> int:
    with _conn() as con:
        cur = con.execute(
            "INSERT INTO deploys (project_id, image_tag, url, status, slot, triggered_by) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (project_id, image_tag, url, status, slot, triggered_by),
        )
        return cur.lastrowid


def update_status(record_id: int, status: str) -> None:
    with _conn() as con:
        con.execute("UPDATE deploys SET status=? WHERE id=?", (status, record_id))


def get_history(project_id: str, limit: int = 20) -> List[dict]:
    with _conn() as con:
        rows = con.execute(
            "SELECT id, project_id, image_tag, status, deployed_at, url, slot, triggered_by "
            "FROM deploys WHERE project_id=? ORDER BY id DESC LIMIT ?",
            (project_id, limit),
        ).fetchall()
    return [
        {
            "id": r[0],
            "project_id": r[1],
            "image_tag": r[2],
            "status": r[3],
            "deployed_at": r[4],
            "url": r[5],
            "slot": r[6],
            "triggered_by": r[7],
        }
        for r in rows
    ]


def get_last_success(project_id: str, before_id: Optional[int] = None) -> Optional[dict]:
    """Find the last successful deploy to roll back to."""
    with _conn() as con:
        if before_id:
            row = con.execute(
                "SELECT id, image_tag, url, slot FROM deploys "
                "WHERE project_id=? AND status='success' AND id<? ORDER BY id DESC LIMIT 1",
                (project_id, before_id),
            ).fetchone()
        else:
            row = con.execute(
                "SELECT id, image_tag, url, slot FROM deploys "
                "WHERE project_id=? AND status='success' ORDER BY id DESC LIMIT 1",
                (project_id,),
            ).fetchone()
    if not row:
        return None
    return {"id": row[0], "image_tag": row[1], "url": row[2], "slot": row[3]}

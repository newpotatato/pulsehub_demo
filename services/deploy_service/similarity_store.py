"""Project fingerprint and similarity store.

Records stack fingerprints per project and computes cross-project similarity.
Used for project__similar and platform__clusters MCP tools (Блок 9 proposals.md).

Similarity is based on three signals:
  1. Stack tags (language, framework, LLM provider) — from image tag + env vars
  2. Data access patterns (which ClickHouse tables are queried) — from bd-tools audit
  3. Deploy frequency — as a secondary clustering signal

Similarity score = Jaccard(stack_tags) * 0.7 + Jaccard(data_tables) * 0.3
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
import threading
from pathlib import Path
from typing import List, Optional

_DB_PATH = Path("/data/similarity.db")
_lock = threading.Lock()


def _conn() -> sqlite3.Connection:
    _DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(str(_DB_PATH))
    con.executescript("""
        CREATE TABLE IF NOT EXISTS fingerprints (
            project_id   TEXT PRIMARY KEY,
            stack_hash   TEXT NOT NULL DEFAULT '',
            stack_tags   TEXT NOT NULL DEFAULT '[]',
            updated_at   TEXT NOT NULL DEFAULT (datetime('now'))
        );
        CREATE TABLE IF NOT EXISTS data_access (
            id           INTEGER PRIMARY KEY AUTOINCREMENT,
            project_id   TEXT NOT NULL,
            table_name   TEXT NOT NULL,
            query_hash   TEXT NOT NULL DEFAULT '',
            accessed_at  TEXT NOT NULL DEFAULT (datetime('now'))
        );
        CREATE INDEX IF NOT EXISTS idx_da_project ON data_access(project_id);
        CREATE INDEX IF NOT EXISTS idx_da_table   ON data_access(table_name);
    """)
    con.commit()
    return con


def record_fingerprint(project_id: str, stack_tags: List[str]) -> None:
    """Store or update project stack fingerprint (called on every successful deploy)."""
    sorted_tags = sorted({t.lower().strip() for t in stack_tags if t and t.strip()})
    stack_hash = hashlib.sha256("|".join(sorted_tags).encode()).hexdigest()[:16]
    with _lock:
        with _conn() as con:
            con.execute(
                """INSERT INTO fingerprints (project_id, stack_hash, stack_tags)
                   VALUES (?, ?, ?)
                   ON CONFLICT(project_id) DO UPDATE SET
                       stack_hash=excluded.stack_hash,
                       stack_tags=excluded.stack_tags,
                       updated_at=datetime('now')""",
                (project_id, stack_hash, json.dumps(sorted_tags)),
            )


def record_data_access(project_id: str, table_name: str, query_hash: str = "") -> None:
    """Record a ClickHouse data access event from bd-tools audit log."""
    with _lock:
        with _conn() as con:
            con.execute(
                "INSERT INTO data_access (project_id, table_name, query_hash) VALUES (?, ?, ?)",
                (project_id, table_name.strip().lower(), query_hash),
            )


def _get_data_tables(project_id: str) -> set:
    """Get the set of distinct tables accessed by a project (last 7 days)."""
    with _lock:
        with _conn() as con:
            rows = con.execute(
                """SELECT DISTINCT table_name FROM data_access
                   WHERE project_id=?
                   AND accessed_at >= datetime('now', '-7 days')""",
                (project_id,),
            ).fetchall()
    return {r[0] for r in rows}


def _jaccard(a: set, b: set) -> float:
    if not a and not b:
        return 0.0
    union = len(a | b)
    return len(a & b) / union if union else 0.0


def get_similar(
    project_id: str,
    threshold: float = 0.4,
    limit: int = 10,
) -> List[dict]:
    """Find projects similar to project_id.

    Returns list sorted by combined similarity score (desc).
    threshold: minimum combined score to include in results (0.0–1.0).
    """
    with _lock:
        with _conn() as con:
            row = con.execute(
                "SELECT stack_tags FROM fingerprints WHERE project_id=?",
                (project_id,),
            ).fetchone()
            all_rows = con.execute(
                "SELECT project_id, stack_tags FROM fingerprints WHERE project_id != ?",
                (project_id,),
            ).fetchall()

    if not row:
        return []

    my_stack = set(json.loads(row[0]))
    my_tables = _get_data_tables(project_id)

    results = []
    for pid, tags_json in all_rows:
        other_stack = set(json.loads(tags_json))
        other_tables = _get_data_tables(pid)

        stack_sim = _jaccard(my_stack, other_stack)
        data_sim = _jaccard(my_tables, other_tables)
        combined = stack_sim * 0.7 + data_sim * 0.3

        if combined >= threshold:
            results.append({
                "project_id": pid,
                "similarity": round(combined, 3),
                "stack_similarity": round(stack_sim, 3),
                "data_similarity": round(data_sim, 3),
                "shared_tags": sorted(my_stack & other_stack),
                "shared_tables": sorted(my_tables & other_tables),
                "unique_tags": sorted(other_stack - my_stack),
            })

    results.sort(key=lambda x: x["similarity"], reverse=True)
    return results[:limit]


def get_all_clusters(min_similarity: float = 0.4) -> List[dict]:
    """Group all registered projects into similarity clusters.

    Uses greedy single-linkage clustering based on combined similarity score.
    """
    with _lock:
        with _conn() as con:
            rows = con.execute(
                "SELECT project_id, stack_tags FROM fingerprints"
            ).fetchall()

    if not rows:
        return []

    projects = {pid: set(json.loads(tags)) for pid, tags in rows}
    project_ids = list(projects.keys())
    data_tables = {pid: _get_data_tables(pid) for pid in project_ids}

    clusters: List[List[str]] = []
    assigned: set = set()

    for pid in project_ids:
        if pid in assigned:
            continue
        cluster = [pid]
        assigned.add(pid)
        for other in project_ids:
            if other in assigned:
                continue
            stack_sim = _jaccard(projects[pid], projects[other])
            data_sim = _jaccard(data_tables[pid], data_tables[other])
            combined = stack_sim * 0.7 + data_sim * 0.3
            if combined >= min_similarity:
                cluster.append(other)
                assigned.add(other)
        clusters.append(cluster)

    result = []
    for cluster in clusters:
        all_stack: set = set()
        all_tables: set = set()
        for pid in cluster:
            all_stack |= projects.get(pid, set())
            all_tables |= data_tables.get(pid, set())
        result.append({
            "size": len(cluster),
            "projects": sorted(cluster),
            "common_stack_tags": sorted(all_stack),
            "common_data_tables": sorted(all_tables),
        })

    result.sort(key=lambda x: x["size"], reverse=True)
    return result


def get_fingerprint(project_id: str) -> Optional[dict]:
    """Get current fingerprint for a project."""
    with _lock:
        with _conn() as con:
            row = con.execute(
                "SELECT stack_hash, stack_tags, updated_at FROM fingerprints WHERE project_id=?",
                (project_id,),
            ).fetchone()
    if not row:
        return None
    return {
        "project_id": project_id,
        "stack_hash": row[0],
        "stack_tags": json.loads(row[1]),
        "updated_at": row[2],
        "data_tables": sorted(_get_data_tables(project_id)),
    }

"""Container metrics via docker stats.

Returns CPU, memory, network I/O for a running container.
Lightweight — no sidecar or agent needed, uses docker stats --no-stream.
"""
from __future__ import annotations

import json
import subprocess
from typing import Optional


def get_container_metrics(container_name: str) -> Optional[dict]:
    """Get live metrics for a container via docker stats --no-stream.

    Returns None if the container is not running or stats are unavailable.
    """
    try:
        result = subprocess.run(
            [
                "docker", "stats", "--no-stream", "--format",
                json.dumps({
                    "cpu":     "{{.CPUPerc}}",
                    "mem":     "{{.MemUsage}}",
                    "mem_pct": "{{.MemPerc}}",
                    "net":     "{{.NetIO}}",
                    "block":   "{{.BlockIO}}",
                    "pids":    "{{.PIDs}}",
                }),
                container_name,
            ],
            capture_output=True,
            text=True,
            timeout=10,
        )
        if result.returncode != 0 or not result.stdout.strip():
            return None

        data = json.loads(result.stdout.strip())
        return {
            "cpu_percent": data.get("cpu", "0%").rstrip("%"),
            "memory_usage": data.get("mem", "0B / 0B"),
            "memory_percent": data.get("mem_pct", "0%").rstrip("%"),
            "network_io": data.get("net", "0B / 0B"),
            "block_io": data.get("block", "0B / 0B"),
            "pids": data.get("pids", "0"),
        }
    except (subprocess.TimeoutExpired, json.JSONDecodeError, FileNotFoundError):
        return None


def get_project_metrics(project_id: str, active_slot: str = "blue") -> dict:
    """Get metrics for all slots of a project (active + standby + preview)."""
    from .docker_manager import container_name, opposite_slot

    active_name = container_name(project_id, active_slot)
    standby_name = container_name(project_id, opposite_slot(active_slot))
    preview_name = container_name(project_id, "preview")

    active_m = get_container_metrics(active_name)
    standby_m = get_container_metrics(standby_name)
    preview_m = get_container_metrics(preview_name)

    return {
        "project_id": project_id,
        "active_slot": active_slot,
        "active": active_m,
        "standby": standby_m,
        "preview": preview_m,
    }

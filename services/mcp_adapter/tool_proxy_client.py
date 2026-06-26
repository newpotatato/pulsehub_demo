from __future__ import annotations

import json
import os
import uuid
from typing import Any, Dict

import httpx

TOOL_PROXY_URL = os.environ.get("PULSE_TOOL_PROXY_URL", "http://127.0.0.1:8080")
DEFAULT_TIMEOUT_MS = int(os.environ.get("PULSE_TIMEOUT_MS", "5000"))
DEFAULT_MAX_TOOL_CALLS = int(os.environ.get("PULSE_MAX_TOOL_CALLS", "10"))
DEFAULT_MAX_CHARS = int(os.environ.get("PULSE_MAX_CHARS_RETURNED", "200000"))
_API_KEY = os.environ.get("PULSE_API_KEY", "").strip()


def call_tool(
    tool_name: str,
    params: Dict[str, Any],
    access_context: Dict[str, Any],
    timeout_ms: int = DEFAULT_TIMEOUT_MS,
) -> str:
    """Forward a tool call to Tool Proxy and return JSON-encoded result string."""
    payload = {
        "tool_name": tool_name,
        "trace_id": uuid.uuid4().hex,
        "request_id": f"mcp-{uuid.uuid4().hex[:12]}",
        "access_context": access_context,
        "budgets": {
            "timeout_ms": timeout_ms,
            "max_tool_calls": DEFAULT_MAX_TOOL_CALLS,
            "max_chars_returned": DEFAULT_MAX_CHARS,
        },
        "params": params,
    }
    headers: Dict[str, str] = {"Content-Type": "application/json"}
    if _API_KEY:
        headers["Authorization"] = f"Bearer {_API_KEY}"

    try:
        resp = httpx.post(
            f"{TOOL_PROXY_URL}/tool/call",
            json=payload,
            headers=headers,
            timeout=timeout_ms / 1000 + 3,
        )
    except httpx.ConnectError as exc:
        raise RuntimeError(
            f"Cannot connect to Tool Proxy at {TOOL_PROXY_URL}. "
            "Make sure it is running: python scripts/run_tool_proxy.py"
        ) from exc
    except httpx.TimeoutException as exc:
        raise RuntimeError(f"Tool Proxy request timed out after {timeout_ms}ms") from exc

    body = resp.json()
    if body.get("status") == "error":
        err = body.get("error") or {}
        raise RuntimeError(f"{err.get('type', 'error')}: {err.get('message', 'unknown error')}")

    return json.dumps(body.get("result") or {}, ensure_ascii=False)

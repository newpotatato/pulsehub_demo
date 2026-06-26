"""Patch ~/.claude/settings.json with PulseHub MCP server config.

Only registers deploy tools (project_init, deploy_auto).
Data tools run inside deployed containers via graph_client — Claude never sees that data directly.

Usage:
    python scripts/configure_mcp.py /abs/path/to/services/mcp_adapter infra/.env
"""
from __future__ import annotations
import json
import sys
from pathlib import Path


def _read_env_file(env_path: Path) -> dict:
    result = {}
    if not env_path.exists():
        return result
    for line in env_path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, _, v = line.partition("=")
        result[k.strip()] = v.strip()
    return result


def main() -> None:
    if len(sys.argv) < 2:
        print("Usage: configure_mcp.py <mcp_adapter_abs_path> [env_file]")
        sys.exit(1)

    mcp_cwd = Path(sys.argv[1]).resolve()
    env_vars = _read_env_file(Path(sys.argv[2])) if len(sys.argv) > 2 else {}
    deploy_key = env_vars.get("PULSE_KEY_DEPLOY", "")

    settings_path = Path.home() / ".claude" / "settings.json"
    settings: dict = {}
    if settings_path.exists():
        try:
            settings = json.loads(settings_path.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            print(f"WARNING: {settings_path} is not valid JSON — creating backup")
            settings_path.rename(settings_path.with_suffix(".json.bak"))
            settings = {}

    settings.setdefault("mcpServers", {})

    # Claude sees ONLY deploy tools. Bearer token for data tools lives
    # inside deployed container env vars, never in Claude's context.
    pulse_env = {
        "PULSE_TOOL_PROXY_URL": "http://127.0.0.1:8080",
        "PULSE_SUBJECT_TYPE": "user",
        "PULSE_SUBJECT_ID": "local-dev",
        "PULSE_TENANT_ID": "default",
        "PULSE_ACCESS_LABEL": "restricted",
        "PULSE_REGISTRY": "localhost:5000",
        "PULSE_REGISTER_CATALOG": "false",
        "MCP_TRANSPORT": "stdio",
    }
    if deploy_key:
        pulse_env["PULSE_API_KEY"] = deploy_key

    settings["mcpServers"]["pulse"] = {
        "command": "python",
        "args": ["-m", "mcp_adapter"],
        "cwd": str(mcp_cwd),
        "env": pulse_env,
    }

    settings_path.parent.mkdir(parents=True, exist_ok=True)
    settings_path.write_text(
        json.dumps(settings, indent=2, ensure_ascii=False), encoding="utf-8"
    )
    print(f"pulse MCP configured (deploy tools only) -> {settings_path}")
    if deploy_key:
        print("  PULSE_API_KEY injected from infra/.env")


if __name__ == "__main__":
    main()

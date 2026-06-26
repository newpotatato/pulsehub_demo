"""Generate htpasswd file for Docker Registry using bcrypt.

Usage:
    python scripts/gen_htpasswd.py infra/.env infra/auth/htpasswd
"""
from __future__ import annotations
import sys
from pathlib import Path


def _read_env(path: Path) -> dict:
    result = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, _, v = line.partition("=")
        result[k.strip()] = v.strip()
    return result


def main() -> None:
    if len(sys.argv) < 3:
        print("Usage: gen_htpasswd.py <env_file> <htpasswd_out>")
        sys.exit(1)

    env = _read_env(Path(sys.argv[1]))
    user = env.get("REGISTRY_USER", "pulse")
    password = env.get("REGISTRY_PASSWORD", "")
    if not password:
        print("ERROR: REGISTRY_PASSWORD not found in env file")
        sys.exit(1)

    try:
        import bcrypt
    except ImportError:
        print("Installing bcrypt...")
        import subprocess, sys as _sys
        subprocess.check_call([_sys.executable, "-m", "pip", "install", "-q", "bcrypt"])
        import bcrypt

    hashed = bcrypt.hashpw(password.encode(), bcrypt.gensalt(4)).decode()
    # Docker Registry requires $2y$ prefix (Apache htpasswd format), not $2b$ (Python bcrypt default)
    hashed = hashed.replace("$2b$", "$2y$", 1)

    out = Path(sys.argv[2])
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(f"{user}:{hashed}\n", encoding="utf-8")
    print(f"htpasswd written -> {out}  (user: {user})")


if __name__ == "__main__":
    main()

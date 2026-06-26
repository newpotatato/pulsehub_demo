import os
from pathlib import Path


def _load_env_file() -> None:
    """Load infra/.env relative to the repo root (two levels up from this package)."""
    here = Path(__file__).resolve().parent          # services/mcp_adapter/
    env_file = here.parent.parent / "infra" / ".env"  # infra/.env
    if not env_file.exists():
        return
    for line in env_file.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, val = line.partition("=")
        key = key.strip()
        if key and key not in os.environ:  # don't override existing env
            os.environ[key] = val.strip()
    # Map PULSE_KEY_DEPLOY → PULSE_API_KEY (tool proxy auth)
    if "PULSE_API_KEY" not in os.environ and "PULSE_KEY_DEPLOY" in os.environ:
        os.environ["PULSE_API_KEY"] = os.environ["PULSE_KEY_DEPLOY"]


_load_env_file()

from .server import main  # noqa: E402

main()

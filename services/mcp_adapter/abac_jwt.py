from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
from typing import Any, Dict, List, Optional

# Optional: set PULSE_JWT_SECRET to enable HMAC-SHA256 signature verification.
# If not set, signature is NOT verified (rely on gateway — acceptable for dev).
_JWT_SECRET = os.environ.get("PULSE_JWT_SECRET", "")


def _verify_jwt_signature(token: str, secret: str) -> bool:
    """Verify HMAC-SHA256 JWT signature (HS256 only)."""
    parts = token.split(".")
    if len(parts) != 3:
        return False
    signing_input = f"{parts[0]}.{parts[1]}".encode()
    expected_sig = base64.urlsafe_b64decode(parts[2] + "=" * (-len(parts[2]) % 4))
    actual_sig = hmac.new(secret.encode(), signing_input, hashlib.sha256).digest()
    return hmac.compare_digest(expected_sig, actual_sig)


def build_access_context_from_env() -> Dict[str, Any]:
    """Build AccessContext from environment variables (dev / stdio mode)."""
    return {
        "subject_type": os.environ.get("PULSE_SUBJECT_TYPE", "agent"),
        "subject_id": os.environ.get("PULSE_SUBJECT_ID", "mcp-adapter"),
        "scopes": ["read"],
        "tenant_id": os.environ.get("PULSE_TENANT_ID", "default"),
        "access_label_max": os.environ.get("PULSE_ACCESS_LABEL", "confidential"),
        "project_ids": _parse_list(os.environ.get("PULSE_PROJECT_IDS")),
        "site_ids": _parse_list(os.environ.get("PULSE_SITE_IDS")),
        "orgunit_ids": _parse_list(os.environ.get("PULSE_ORGUNIT_IDS")),
        "source_ids": _parse_list(os.environ.get("PULSE_SOURCE_IDS")),
    }


def build_access_context_from_jwt(token: str) -> Dict[str, Any]:
    """Parse JWT payload → AccessContext.

    Signature is verified when PULSE_JWT_SECRET env var is set (HS256).
    Without the secret, signature is skipped and a malformed token falls
    back to the env-based default (dev mode — rely on upstream gateway).
    With the secret set, any failure (bad format or bad signature) is a
    hard rejection — never silently downgraded to the permissive default,
    so a forged token can't pass itself off as "no token at all".
    """
    try:
        parts = token.split(".")
        if len(parts) != 3:
            raise ValueError("invalid JWT format")
        if _JWT_SECRET and not _verify_jwt_signature(token, _JWT_SECRET):
            raise ValueError("JWT signature verification failed")
        padding = "=" * (-len(parts[1]) % 4)
        payload = json.loads(base64.urlsafe_b64decode(parts[1] + padding).decode("utf-8"))
    except Exception:
        if _JWT_SECRET:
            raise
        return build_access_context_from_env()

    roles: List[str] = payload.get("roles", [])
    access_label = _roles_to_access_label(roles)
    scopes = ["read"]
    if access_label in {"confidential", "restricted"}:
        scopes.append("write")
    if access_label == "restricted":
        scopes.append("deploy")

    return {
        "subject_type": "user",
        "subject_id": payload.get("sub", "unknown"),
        "scopes": scopes,
        "tenant_id": payload.get("tenant_id") or payload.get("tenant", "default"),
        "access_label_max": access_label,
        "project_ids": payload.get("project_ids"),
        "site_ids": payload.get("site_ids"),
        "orgunit_ids": payload.get("orgunit_ids"),
        "source_ids": payload.get("source_ids"),
    }


def _roles_to_access_label(roles: List[str]) -> str:
    if any(r in roles for r in ("deployer", "admin", "restricted")):
        return "restricted"
    if any(r in roles for r in ("manager", "analyst", "confidential")):
        return "confidential"
    return "public_internal"


def _parse_list(value: Optional[str]) -> Optional[List[str]]:
    if not value:
        return None
    return [v.strip() for v in value.split(",") if v.strip()]

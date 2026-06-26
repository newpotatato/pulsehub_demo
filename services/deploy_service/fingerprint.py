"""Extract stack fingerprint tags from deploy information.

Tags are used by similarity_store to compute cross-project similarity.
Each tag is a lowercase string representing a technology or capability.
"""
from __future__ import annotations

from typing import List


def extract_stack_tags(image_tag: str, extra_env: dict | None = None) -> List[str]:
    """Derive stack tags from image tag and injected environment variables.

    image_tag: full Docker image tag (e.g. localhost:5000/email-agent:v1234567890)
    extra_env: dict of env vars injected into the container
    """
    tags: set[str] = set()
    image_lower = image_tag.lower()

    # Runtime / language — from common base image names in the tag
    _runtime_hints = {
        "python":  "python",
        "node":    "nodejs",
        "golang":  "go",
        "go-":     "go",
        "ruby":    "ruby",
        "java":    "java",
        "openjdk": "java",
        "nginx":   "nginx",
        "alpine":  "alpine",
    }
    for hint, tag in _runtime_hints.items():
        if hint in image_lower:
            tags.add(tag)

    # Framework hints from image name segment (last part before :tag)
    name_segment = image_tag.split("/")[-1].split(":")[0].lower()
    _name_hints = {
        "fastapi": "fastapi",
        "flask":   "flask",
        "django":  "django",
        "express": "nodejs",
        "next":    "nextjs",
        "agent":   "llm-agent",
        "bot":     "llm-agent",
        "chat":    "llm-agent",
        "analyst": "analytics",
        "report":  "analytics",
        "email":   "email",
        "mail":    "email",
        "crm":     "crm",
        "task":    "task-management",
    }
    for hint, tag in _name_hints.items():
        if hint in name_segment:
            tags.add(tag)

    # LLM provider hints from environment
    env = extra_env or {}
    if env.get("ANTHROPIC_API_KEY"):
        tags.add("anthropic")
        tags.add("llm-agent")
    if env.get("OPENAI_API_KEY"):
        tags.add("openai")
        tags.add("llm-agent")
    if env.get("GEMINI_API_KEY"):
        tags.add("gemini")
        tags.add("llm-agent")
    if env.get("GRAPH_MCP_URL") or env.get("GRAPH_BEARER_TOKEN"):
        tags.add("mcp-enabled")
        tags.add("pulsehub")

    # Fallback: always tag with pulsehub since this is the platform
    tags.add("pulsehub")

    return sorted(tags)

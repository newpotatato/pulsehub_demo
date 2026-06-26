"""Standalone tool catalog — no cross-service imports."""
from __future__ import annotations

from typing import Any, Dict, List

ACCESS_LABEL_ORDER: Dict[str, int] = {
    "public_internal": 1,
    "confidential": 2,
    "restricted": 3,
}

_DEPLOY_TOOLS: List[Dict[str, Any]] = [
    {
        "name": "deploy.createDomain",
        "mcp_name": "deploy__createDomain",
        "description": "Резервирует субдомен для проекта на pulsetracker.ru и создаёт nginx vhost.",
        "min_label": "confidential",
        "timeout_ms": 15000,
        "parameters": {
            "type": "object",
            "properties": {
                "project_id": {"type": "string", "description": "Уникальный ID проекта (субдомен)"},
                "image": {"type": "string", "description": "Docker image (registry/name:tag)"},
                "port": {"type": "integer", "description": "Порт сервиса внутри контейнера", "default": 8000},
            },
            "required": ["project_id", "image"],
        },
    },
    {
        "name": "deploy.status",
        "mcp_name": "deploy__status",
        "description": "Возвращает статус задеплоенного проекта: running, stopped, healthy, oom_killed.",
        "min_label": "confidential",
        "timeout_ms": 10000,
        "parameters": {
            "type": "object",
            "properties": {
                "project_id": {"type": "string", "description": "ID проекта"},
            },
            "required": ["project_id"],
        },
    },
    {
        "name": "deploy.push",
        "mcp_name": "deploy__push",
        "description": "Запускает Docker-контейнер из образа. Откат автоматически если /health не ответил за 60с.",
        "min_label": "restricted",
        "confirm": True,
        "timeout_ms": 120000,
        "parameters": {
            "type": "object",
            "properties": {
                "project_id": {"type": "string", "description": "ID проекта"},
                "image_tag": {"type": "string", "description": "Полный тег образа (registry/name:tag)"},
            },
            "required": ["project_id", "image_tag"],
        },
    },
    {
        "name": "deploy.update",
        "mcp_name": "deploy__update",
        "description": "Обновляет запущенный контейнер до нового тега. Откат если /health упал.",
        "min_label": "restricted",
        "confirm": True,
        "timeout_ms": 120000,
        "parameters": {
            "type": "object",
            "properties": {
                "project_id": {"type": "string", "description": "ID проекта"},
                "image_tag": {"type": "string", "description": "Новый тег образа"},
            },
            "required": ["project_id", "image_tag"],
        },
    },
    {
        "name": "deploy.rollback",
        "mcp_name": "deploy__rollback",
        "description": "Откатывает проект на предыдущий образ.",
        "min_label": "restricted",
        "confirm": True,
        "timeout_ms": 120000,
        "parameters": {
            "type": "object",
            "properties": {
                "project_id": {"type": "string", "description": "ID проекта"},
            },
            "required": ["project_id"],
        },
    },
]


def get_tools_for_agent(access_label: str, include_hidden: bool = False) -> List[Dict[str, Any]]:
    level = ACCESS_LABEL_ORDER.get(access_label, 0)
    return [
        t for t in _DEPLOY_TOOLS
        if ACCESS_LABEL_ORDER.get(t["min_label"], 99) <= level
        and (include_hidden or not t.get("hidden", False))
    ]

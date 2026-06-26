"""Pulse MCP Adapter — exposes deploy tools via MCP protocol.

Запуск (stdio — для Claude Code / Codex):
    python -m mcp_adapter

Запуск (HTTP-сервер):
    MCP_TRANSPORT=streamable-http MCP_PORT=8089 python -m mcp_adapter
"""
from __future__ import annotations

import inspect
import json
import logging
import os
from typing import Any

from mcp.server.fastmcp import FastMCP
from mcp.server.fastmcp.exceptions import ToolError as McpToolError

from .abac_jwt import build_access_context_from_env, build_access_context_from_jwt
from .deploy_auto import (
    BuildError,
    SecurityError,
    run_deploy_auto,
)
from .project_init import init_project, SUPPORTED_TYPES
from .tool_proxy_client import call_tool
from .codebase_search import search_codebase, format_search_results

from ._catalog import get_tools_for_agent, ACCESS_LABEL_ORDER

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
)
logger = logging.getLogger(__name__)

_host = os.environ.get("MCP_HOST", "127.0.0.1")
_port = int(os.environ.get("MCP_PORT", "8089"))
_transport = os.environ.get("MCP_TRANSPORT", "stdio")
_jwt_token = os.environ.get("PULSE_JWT_TOKEN", "")
_access_label = os.environ.get("PULSE_ACCESS_LABEL", "confidential")
_registry = os.environ.get("PULSE_REGISTRY", "registry.pulsetracker.ru")
_register_catalog = os.environ.get("PULSE_REGISTER_CATALOG", "true").lower() in {"1", "true", "yes", "on"}
_tool_proxy_url = os.environ.get("PULSE_TOOL_PROXY_URL", "")

mcp = FastMCP("pulse", host=_host, port=_port)


def _ctx() -> dict:
    if _jwt_token:
        return build_access_context_from_jwt(_jwt_token)
    return build_access_context_from_env()


def _proxy(tool_name: str, params: dict, timeout_ms: int = 5000) -> str:
    try:
        return call_tool(tool_name, params, _ctx(), timeout_ms=timeout_ms)
    except RuntimeError as exc:
        raise McpToolError(str(exc)) from exc


# ---------------------------------------------------------------------------
# Маппинг MCP-аргументов в формат Tool Proxy для каждого инструмента
# ---------------------------------------------------------------------------

def _build_params(tool_name: str, kwargs: dict) -> dict:
    if tool_name == "deploy.createDomain":
        return {
            "project_id": kwargs["project_id"],
            "image": kwargs["image"],
            "port": kwargs.get("port", 8000),
        }

    if tool_name in {"deploy.push", "deploy.update"}:
        return {"project_id": kwargs["project_id"], "image_tag": kwargs["image_tag"]}

    if tool_name == "deploy.rollback":
        return {"project_id": kwargs["project_id"]}

    if tool_name == "deploy.status":
        return {"project_id": kwargs["project_id"]}

    # Passthrough для неизвестных инструментов
    return dict(kwargs)


# ---------------------------------------------------------------------------
# Фабрика обработчиков — создаёт handler-функцию для каждого инструмента
# ---------------------------------------------------------------------------

_PY_TYPES = {"string": str, "integer": int, "number": float, "boolean": bool}


def _make_handler(tool_def: dict):
    """Динамически строит typed async функцию для FastMCP из определения в каталоге."""
    tool_name: str = tool_def["name"]
    timeout_ms: int = tool_def.get("timeout_ms", 5000)
    schema: dict = tool_def.get("parameters", {})
    props: dict = schema.get("properties", {})
    required: list = schema.get("required", [])

    params: list[inspect.Parameter] = []
    for param_name, spec in props.items():
        py_type = _PY_TYPES.get(spec.get("type", "string"), str)
        is_required = param_name in required
        default = spec.get("default", inspect.Parameter.empty if is_required else None)
        if not is_required and default is inspect.Parameter.empty:
            default = None
            py_type = py_type | None  # type: ignore[assignment]
        params.append(
            inspect.Parameter(
                param_name,
                inspect.Parameter.POSITIONAL_OR_KEYWORD,
                default=default,
                annotation=py_type,
            )
        )

    sig = inspect.Signature(params, return_annotation=str)

    async def handler(**kwargs: Any) -> str:
        proxy_params = _build_params(tool_name, kwargs)
        return _proxy(tool_name, proxy_params, timeout_ms=timeout_ms)

    handler.__name__ = tool_def["mcp_name"]
    handler.__doc__ = tool_def["description"]
    handler.__signature__ = sig
    return handler


# ---------------------------------------------------------------------------
# Регистрация инструментов по уровню доступа
# ---------------------------------------------------------------------------

def register_tools(access_label: str) -> int:
    if _register_catalog:
        visible = get_tools_for_agent(access_label)
        for tool_def in visible:
            handler = _make_handler(tool_def)
            mcp.add_tool(handler, name=tool_def["mcp_name"], description=tool_def["description"])
            logger.info("Registered tool: %s (min_label=%s)", tool_def["mcp_name"], tool_def["min_label"])
    else:
        visible = []
        logger.info("PULSE_REGISTER_CATALOG=false — data tools skipped (use remote MCP)")

    # project_init доступен начиная с confidential
    if ACCESS_LABEL_ORDER.get(access_label, 0) >= ACCESS_LABEL_ORDER["confidential"]:
        mcp.add_tool(
            _handle_project_init,
            name="project_init",
            description=(
                "Создаёт стартовый проект готовый к деплою на PulseHub.\n\n"
                "Генерирует правильную структуру:\n"
                "  - точку входа (main.py / index.js / main.go) с GET /health\n"
                "  - файл зависимостей (requirements.txt / package.json / go.mod)\n"
                "  - .dockerignore\n"
                "  - README.md с инструкцией по деплою\n\n"
                "Используй ПЕРЕД тем как начать писать бизнес-логику.\n"
                "После создания проекта — дописывай свои эндпоинты в main-файл.\n\n"
                f"Поддерживаемые типы: {', '.join(SUPPORTED_TYPES)}\n"
                "  agent — LLM-агент на Claude с автоматическим доступом к тулзам через MCP\n\n"
                "Требования PulseHub для деплоя:\n"
                "  1. GET /health возвращает HTTP 200 (обязательно)\n"
                "  2. Сервис слушает на 0.0.0.0:PORT\n"
                "  3. Зависимости в requirements.txt / package.json / go.mod\n\n"
                "graph_token: персональный GRAPH_BEARER_TOKEN для доступа к данным "
                "(graph.pulsetracker.ru/mcp), если он уже выдан тебе администратором платформы. "
                "Если не указать — проект будет использовать общий токен на всех (без изоляции "
                "данных от других проектов), пока ты не вызовешь deploy__set_secret с личным токеном."
            ),
        )
        logger.info("Registered tool: project_init (min_label=confidential)")

    # deploy_auto доступен только на уровне restricted — делает build+push+deploy одной командой
    if ACCESS_LABEL_ORDER.get(access_label, 0) >= ACCESS_LABEL_ORDER["restricted"]:
        mcp.add_tool(
            _handle_deploy_auto,
            name="deploy_auto",
            description=(
                "Полный деплой из исходного кода одной командой.\n\n"
                "Требования к проекту (проверяются автоматически):\n"
                "  1. GET /health — эндпоинт возвращающий HTTP 200 (обязательно)\n"
                "     Если не ответит за 60 сек после деплоя — откат на предыдущую версию\n"
                "  2. Файл зависимостей: requirements.txt / package.json / go.mod\n"
                "  3. Точка входа: main.py / app.py / index.js / main.go\n\n"
                "Если проект только начат — сначала вызови project_init.\n\n"
                "Что делает автоматически:\n"
                "  1. Определяет тип проекта (FastAPI, Node.js, Go...)\n"
                "  2. Генерирует Dockerfile если его нет\n"
                "  3. Проверяет безопасность (нет --privileged, нет curl|bash...)\n"
                "  4. docker build + docker push в registry\n"
                "  5. Деплоит на {name}.pulsetracker.ru\n"
                "  6. Ждёт GET /health → 200, при неудаче — откатывает\n\n"
                "Требует Docker на локальной машине."
            ),
        )
        logger.info("Registered tool: deploy_auto (min_label=restricted)")

        mcp.add_tool(
            _handle_deploy_preview,
            name="deploy_preview",
            description=(
                "Деплой preview-версии из исходного кода (не затрагивает продакшен).\n\n"
                "Делает то же самое что deploy_auto, но запускает контейнер\n"
                "в отдельном preview-слоте на поддомене {name}-preview.pulsetracker.ru.\n"
                "Продакшен при этом продолжает работать без изменений.\n\n"
                "Требует Docker на локальной машине."
            ),
        )
        logger.info("Registered tool: deploy_preview (min_label=restricted)")

    # Инструменты для логов, истории и секретов — начиная с confidential
    if ACCESS_LABEL_ORDER.get(access_label, 0) >= ACCESS_LABEL_ORDER["confidential"]:
        mcp.add_tool(
            _handle_deploy_logs,
            name="deploy__logs",
            description=(
                "Возвращает последние строки логов контейнера проекта.\n\n"
                "project_id: идентификатор проекта\n"
                "tail: количество последних строк (по умолчанию 100)\n"
                "slot: слот blue/green (по умолчанию — активный)"
            ),
        )
        logger.info("Registered tool: deploy__logs (min_label=confidential)")

        mcp.add_tool(
            _handle_deploy_history,
            name="deploy__history",
            description=(
                "Возвращает историю деплоев проекта.\n\n"
                "project_id: идентификатор проекта\n"
                "limit: максимальное число записей (по умолчанию 20)"
            ),
        )
        logger.info("Registered tool: deploy__history (min_label=confidential)")

        mcp.add_tool(
            _handle_deploy_set_secret,
            name="deploy__set_secret",
            description=(
                "Сохраняет секрет (env-переменную) для проекта.\n\n"
                "Секрет будет инжектирован в контейнер при следующем деплое.\n\n"
                "project_id: идентификатор проекта\n"
                "key: имя переменной (например DATABASE_URL)\n"
                "value: значение секрета"
            ),
        )
        logger.info("Registered tool: deploy__set_secret (min_label=confidential)")

        mcp.add_tool(
            _handle_deploy_list_secrets,
            name="deploy__list_secrets",
            description=(
                "Возвращает список имён секретов проекта (без значений).\n\n"
                "project_id: идентификатор проекта"
            ),
        )
        logger.info("Registered tool: deploy__list_secrets (min_label=confidential)")

    # Metrics, similarity, codebase search — начиная с confidential
    if ACCESS_LABEL_ORDER.get(access_label, 0) >= ACCESS_LABEL_ORDER["confidential"]:
        mcp.add_tool(
            _handle_deploy_metrics,
            name="deploy__metrics",
            description=(
                "Возвращает метрики контейнера: CPU, память, сетевой I/O.\n\n"
                "project_id: идентификатор проекта"
            ),
        )
        logger.info("Registered tool: deploy__metrics (min_label=confidential)")

        mcp.add_tool(
            _handle_project_similar,
            name="project__similar",
            description=(
                "Находит проекты похожие на указанный по стеку технологий и паттернам доступа к данным.\n\n"
                "Используй чтобы найти существующие проекты для форка вместо старта с нуля.\n\n"
                "project_id: идентификатор проекта\n"
                "threshold: минимальный коэффициент сходства 0.0–1.0 (по умолчанию 0.4)"
            ),
        )
        logger.info("Registered tool: project__similar (min_label=confidential)")

        mcp.add_tool(
            _handle_project_ask,
            name="project__ask",
            description=(
                "Ищет релевантный код в локальной папке проекта и возвращает контекст для ответа на вопрос.\n\n"
                "Полезно когда нужно понять как работает конкретная часть кодовой базы.\n\n"
                "directory: путь к папке проекта (по умолчанию текущая)\n"
                "question: вопрос о кодовой базе\n"
                "top_k: количество фрагментов для возврата (по умолчанию 8)"
            ),
        )
        logger.info("Registered tool: project__ask (min_label=confidential)")

    # Clusters — только на restricted (admin view)
    if ACCESS_LABEL_ORDER.get(access_label, 0) >= ACCESS_LABEL_ORDER["restricted"]:
        mcp.add_tool(
            _handle_platform_clusters,
            name="platform__clusters",
            description=(
                "Возвращает все кластеры похожих проектов на платформе.\n\n"
                "Показывает как проекты группируются по стеку и паттернам доступа к данным.\n\n"
                "min_similarity: минимальный коэффициент сходства для кластеризации (по умолчанию 0.4)"
            ),
        )
        logger.info("Registered tool: platform__clusters (min_label=restricted)")

    level = ACCESS_LABEL_ORDER.get(access_label, 0)
    extra = 0
    if level >= ACCESS_LABEL_ORDER["confidential"]:
        extra += 1  # project_init
        extra += 4  # deploy__logs, deploy__history, deploy__set_secret, deploy__list_secrets
        extra += 3  # deploy__metrics, project__similar, project__ask
    if level >= ACCESS_LABEL_ORDER["restricted"]:
        extra += 2  # deploy_auto, deploy_preview
        extra += 1  # platform__clusters
    total = len(visible) + extra
    logger.info("Access level '%s': %d tools visible", access_label, total)
    return total


async def _handle_project_init(
    directory: str = ".",
    name: str = "",
    project_type: str = "fastapi",
    port: int = 8000,
    graph_token: str = "",
) -> str:
    """Создаёт стартовый проект с правильной структурой для деплоя на PulseHub.

    directory: куда создать папку проекта (по умолчанию текущая директория)
    name: имя проекта / субдомен (только строчные буквы, цифры, дефис)
    project_type: fastapi | flask | node | go
    port: порт внутри контейнера
    graph_token: персональный GRAPH_BEARER_TOKEN (если уже выдан администратором платформы)
    """
    if not name:
        raise McpToolError("Укажи имя проекта (параметр name).")
    try:
        result = init_project(
            directory=directory or ".",
            name=name,
            project_type=project_type,
            port=port,
        )
    except ValueError as exc:
        raise McpToolError(str(exc)) from exc

    # graph_token — личный токен пользователя, выданный администратором graph.pulsetracker.ru/mcp
    # (с уже настроенным под него ClickHouse-пользователем и row policy на той стороне).
    # PulseHub НЕ генерирует токен сам — случайное значение здесь только сломало бы доступ
    # к данным, потому что graph-mcp его просто не узнает. См. roadmap 1.1.
    token_note = ""
    if graph_token:
        try:
            _deploy_svc_post(
                f"/deploy/secrets/{result['name']}",
                {"key": "GRAPH_BEARER_TOKEN", "value": graph_token},
            )
            token_note = (
                "\n✅ Личный GRAPH_BEARER_TOKEN сохранён для этого проекта — "
                "будет инжектирован вместо общего токена при следующем деплое."
            )
        except McpToolError as exc:
            token_note = (
                f"\n⚠️  Не удалось сохранить GRAPH_BEARER_TOKEN ({exc}) — "
                "повтори вызовом deploy__set_secret после того как Deploy Service будет доступен."
            )
    else:
        token_note = (
            "\n⚠️  GRAPH_BEARER_TOKEN не указан — проект будет использовать общий токен на всех "
            "(без изоляции данных от других проектов).\n"
            "    Если тебе выдан личный токен — вызови project_init с параметром graph_token, "
            "    или позже deploy__set_secret(project_id, \"GRAPH_BEARER_TOKEN\", \"...\")."
        )

    lines = [
        f"Проект создан: {result['path']}",
        "",
        "Файлы:",
        *[f"  {f}" for f in result["created_files"]],
        token_note,
        "",
        "Следующие шаги:",
        f"  1. Открой {result['main_file']} и добавь свою бизнес-логику",
        f"  2. Не удаляй GET /health — он обязателен для деплоя",
        f"  3. Когда готово — скажи: задеплой сервис как {result['name']}",
        "",
        f"После деплоя сервис будет на: https://{result['name']}.pulsetracker.ru",
    ]
    return "\n".join(lines)


async def _handle_deploy_auto(
    directory: str = ".",
    name: str = "",
    port: int = 8000,
) -> str:
    """Полный деплой из исходного кода.

    directory: путь к папке с кодом (по умолчанию текущая директория)
    name: имя проекта / субдомен (по умолчанию — имя папки)
    port: порт на котором слушает сервис внутри контейнера (по умолчанию 8000)
    """
    try:
        build_result = run_deploy_auto(
            directory=directory or ".",
            name=name or None,
            port=port,
            registry=_registry,
        )
    except SecurityError as exc:
        raise McpToolError(f"🚫 Деплой заблокирован по соображениям безопасности:\n{exc}") from exc
    except BuildError as exc:
        raise McpToolError(f"💥 Ошибка сборки:\n{exc}") from exc

    # После успешного build — вызываем deploy через Tool Proxy (если настроен)
    image_tag = build_result["image_tag"]
    project_name = image_tag.split("/")[-1].split(":")[0]

    steps = build_result["steps"]
    warnings = build_result.get("warnings", [])

    if not _tool_proxy_url:
        steps.append(f"Image ready: {image_tag}")
        steps.append("Deploy service not configured (PULSE_TOOL_PROXY_URL is empty)")
        output = "\n".join(steps)
        if warnings:
            output += "\n\nWarnings:\n" + "\n".join(warnings)
        return output

    try:
        # createDomain (идемпотентный)
        _proxy("deploy.createDomain", {
            "project_id": project_name,
            "image": image_tag,
            "port": port,
        }, timeout_ms=15000)
        steps.append("Subdomain reserved")

        # push — запускаем контейнер
        push_result = _proxy("deploy.push", {
            "project_id": project_name,
            "image_tag": image_tag,
        }, timeout_ms=120000)
        steps.append("Container started")

        import json as _json
        push_data = _json.loads(push_result)
        url = push_data.get("url", f"https://{project_name}.pulsetracker.ru")
        steps.append(f"URL: {url}")

    except McpToolError as exc:
        raise McpToolError(
            f"Image built and pushed to registry, but deploy failed:\n{exc}"
        ) from exc

    output = "\n".join(steps)
    if warnings:
        output += "\n\nПредупреждения:\n" + "\n".join(warnings)
    return output


_deploy_service_url = os.environ.get("PULSE_DEPLOY_SERVICE_URL", "http://127.0.0.1:8090")
_deploy_service_token = os.environ.get("PULSE_SERVICE_TOKEN", "")


def _deploy_svc_get(path: str, params: dict | None = None) -> dict:
    """GET-запрос к deploy service напрямую."""
    import httpx
    headers = {}
    if _deploy_service_token:
        headers["Authorization"] = f"Bearer {_deploy_service_token}"
    try:
        r = httpx.get(f"{_deploy_service_url}{path}", params=params, headers=headers, timeout=15)
        r.raise_for_status()
        return r.json()
    except Exception as exc:
        raise McpToolError(f"Deploy service error: {exc}") from exc


def _deploy_svc_post(path: str, body: dict) -> dict:
    """POST-запрос к deploy service напрямую."""
    import httpx
    headers = {}
    if _deploy_service_token:
        headers["Authorization"] = f"Bearer {_deploy_service_token}"
    try:
        r = httpx.post(f"{_deploy_service_url}{path}", json=body, headers=headers, timeout=15)
        r.raise_for_status()
        return r.json()
    except Exception as exc:
        raise McpToolError(f"Deploy service error: {exc}") from exc


def _deploy_svc_delete(path: str) -> dict:
    """DELETE-запрос к deploy service напрямую."""
    import httpx
    headers = {}
    if _deploy_service_token:
        headers["Authorization"] = f"Bearer {_deploy_service_token}"
    try:
        r = httpx.delete(f"{_deploy_service_url}{path}", headers=headers, timeout=15)
        r.raise_for_status()
        return r.json()
    except Exception as exc:
        raise McpToolError(f"Deploy service error: {exc}") from exc


async def _handle_deploy_logs(
    project_id: str,
    tail: int = 100,
    slot: str = "",
) -> str:
    """Возвращает последние строки логов контейнера проекта.

    project_id: идентификатор проекта
    tail: количество последних строк (по умолчанию 100)
    slot: слот blue/green (по умолчанию — активный)
    """
    params: dict = {"tail": tail}
    if slot:
        params["slot"] = slot
    data = _deploy_svc_get(f"/deploy/logs/{project_id}", params=params)
    logs = data.get("logs", "")
    effective_slot = data.get("slot", slot or "active")
    if not logs:
        return f"Логи пусты (проект={project_id}, слот={effective_slot})"
    return f"=== Логи {project_id} [{effective_slot}] (последние {tail} строк) ===\n{logs}"


async def _handle_deploy_history(
    project_id: str,
    limit: int = 20,
) -> str:
    """Возвращает историю деплоев проекта.

    project_id: идентификатор проекта
    limit: максимальное число записей (по умолчанию 20)
    """
    data = _deploy_svc_get(f"/deploy/history/{project_id}", params={"limit": limit})
    records = data if isinstance(data, list) else data.get("records", [])
    if not records:
        return f"История деплоев пуста для проекта {project_id!r}."
    lines = [f"История деплоев: {project_id} (последние {len(records)})"]
    for rec in records:
        ts = rec.get("deployed_at", rec.get("timestamp", rec.get("created_at", "?")))
        img = rec.get("image_tag", rec.get("image", "?"))
        st = rec.get("status", "?")
        sl = rec.get("slot", "?")
        by = rec.get("triggered_by", "")
        line = f"  [{ts}] {img} slot={sl} status={st}"
        if by:
            line += f" by={by}"
        lines.append(line)
    return "\n".join(lines)


async def _handle_deploy_set_secret(
    project_id: str,
    key: str,
    value: str,
) -> str:
    """Сохраняет секрет (env-переменную) для проекта. Секрет будет инжектирован при следующем деплое.

    project_id: идентификатор проекта
    key: имя переменной (например DATABASE_URL)
    value: значение секрета
    """
    _deploy_svc_post(f"/deploy/secrets/{project_id}", {"key": key, "value": value})
    return f"Секрет {key!r} сохранён для проекта {project_id!r}. Он будет применён при следующем деплое."


async def _handle_deploy_list_secrets(
    project_id: str,
) -> str:
    """Возвращает список имён секретов проекта (без значений).

    project_id: идентификатор проекта
    """
    data = _deploy_svc_get(f"/deploy/secrets/{project_id}")
    keys = data.get("keys", [])
    if not keys:
        return f"Секреты не настроены для проекта {project_id!r}."
    return f"Секреты проекта {project_id!r}:\n" + "\n".join(f"  - {k}" for k in keys)


async def _handle_deploy_metrics(
    project_id: str,
) -> str:
    """Возвращает метрики контейнера: CPU, память, сетевой I/O.

    project_id: идентификатор проекта
    """
    data = _deploy_svc_get(f"/deploy/metrics/{project_id}")
    active = data.get("active")
    if not active:
        return f"Метрики недоступны для проекта {project_id!r} (контейнер не запущен или docker stats недоступен)."
    lines = [
        f"Метрики проекта {project_id!r} (слот: {data.get('active_slot', '?')})",
        f"  CPU:     {active.get('cpu_percent', '?')}%",
        f"  Память:  {active.get('memory_usage', '?')} ({active.get('memory_percent', '?')}%)",
        f"  Сеть:    {active.get('network_io', '?')}",
        f"  Диск:    {active.get('block_io', '?')}",
        f"  PIDs:    {active.get('pids', '?')}",
    ]
    standby = data.get("standby")
    if standby:
        lines.append(f"\nРезерв (standby): CPU {standby.get('cpu_percent', '?')}%  RAM {standby.get('memory_percent', '?')}%")
    preview = data.get("preview")
    if preview:
        lines.append(f"Preview:           CPU {preview.get('cpu_percent', '?')}%  RAM {preview.get('memory_percent', '?')}%")
    return "\n".join(lines)


async def _handle_project_similar(
    project_id: str,
    threshold: float = 0.4,
) -> str:
    """Находит проекты похожие на указанный по стеку и паттернам данных.

    project_id: идентификатор проекта
    threshold: минимальный коэффициент сходства (0.0–1.0, по умолчанию 0.4)
    """
    data = _deploy_svc_get(f"/deploy/similar/{project_id}", params={"threshold": threshold})
    similar = data.get("similar", [])
    if not similar:
        return (
            f"Похожих проектов не найдено для {project_id!r} (threshold={threshold}).\n"
            "Попробуй снизить threshold до 0.2 или подожди пока будет больше деплоев на платформе."
        )
    lines = [f"Похожие проекты для {project_id!r} (threshold={threshold}):"]
    for s in similar:
        lines.append(
            f"\n  {s['project_id']}  similarity={s['similarity']}"
            f"  (stack={s['stack_similarity']}, data={s['data_similarity']})"
        )
        if s.get("shared_tags"):
            lines.append(f"    Общий стек:   {', '.join(s['shared_tags'])}")
        if s.get("shared_tables"):
            lines.append(f"    Общие таблицы: {', '.join(s['shared_tables'])}")
        if s.get("unique_tags"):
            lines.append(f"    Отличия:      {', '.join(s['unique_tags'])}")
    lines.append(
        f"\nЧтобы форкнуть похожий проект: скопируй его код и измени под свою задачу."
    )
    return "\n".join(lines)


async def _handle_platform_clusters(
    min_similarity: float = 0.4,
) -> str:
    """Возвращает все кластеры похожих проектов на платформе.

    min_similarity: минимальный коэффициент сходства для кластеризации (по умолчанию 0.4)
    """
    data = _deploy_svc_get("/deploy/clusters", params={"min_similarity": min_similarity})
    clusters = data.get("clusters", [])
    if not clusters:
        return "Кластеры пока не сформированы — нужно больше задеплоенных проектов."
    lines = [f"Кластеры проектов на платформе (min_similarity={min_similarity}):"]
    for i, c in enumerate(clusters, 1):
        lines.append(f"\n  Кластер #{i}  ({c['size']} проектов)")
        lines.append(f"    Проекты:     {', '.join(c['projects'])}")
        if c.get("common_stack_tags"):
            lines.append(f"    Стек:        {', '.join(c['common_stack_tags'])}")
        if c.get("common_data_tables"):
            lines.append(f"    Таблицы:     {', '.join(c['common_data_tables'])}")
    return "\n".join(lines)


async def _handle_project_ask(
    question: str,
    directory: str = ".",
    top_k: int = 8,
) -> str:
    """Ищет релевантный код в локальной папке проекта и возвращает контекст.

    question: вопрос о кодовой базе
    directory: путь к папке проекта (по умолчанию текущая директория)
    top_k: количество фрагментов кода для возврата
    """
    if not question:
        raise McpToolError("Укажи вопрос (параметр question).")
    results = search_codebase(directory=directory or ".", query=question, top_k=top_k)
    return format_search_results(results, question)


async def _handle_deploy_preview(
    directory: str = ".",
    name: str = "",
    port: int = 8000,
) -> str:
    """Деплой preview-версии из исходного кода (не затрагивает продакшен).

    directory: путь к папке с кодом (по умолчанию текущая директория)
    name: имя проекта / субдомен (по умолчанию — имя папки)
    port: порт на котором слушает сервис внутри контейнера (по умолчанию 8000)
    """
    try:
        build_result = run_deploy_auto(
            directory=directory or ".",
            name=name or None,
            port=port,
            registry=_registry,
        )
    except SecurityError as exc:
        raise McpToolError(f"🚫 Деплой заблокирован по соображениям безопасности:\n{exc}") from exc
    except BuildError as exc:
        raise McpToolError(f"💥 Ошибка сборки:\n{exc}") from exc

    image_tag = build_result["image_tag"]
    project_name = image_tag.split("/")[-1].split(":")[0]
    steps = build_result["steps"]
    warnings = build_result.get("warnings", [])

    if not _tool_proxy_url:
        steps.append(f"Image ready: {image_tag}")
        steps.append("Deploy service not configured (PULSE_TOOL_PROXY_URL is empty)")
        output = "\n".join(steps)
        if warnings:
            output += "\n\nWarnings:\n" + "\n".join(warnings)
        return output

    try:
        _proxy("deploy.createDomain", {
            "project_id": project_name,
            "image": image_tag,
            "port": port,
        }, timeout_ms=15000)
        steps.append("Subdomain reserved")

        # preview=True — деплой в preview-слот
        push_result = _proxy("deploy.push", {
            "project_id": project_name,
            "image_tag": image_tag,
            "preview": True,
        }, timeout_ms=120000)
        steps.append("Preview container started")

        import json as _json
        push_data = _json.loads(push_result)
        url = push_data.get("url", f"https://{project_name}-preview.pulsetracker.ru")
        steps.append(f"Preview URL: {url}")

    except McpToolError as exc:
        raise McpToolError(
            f"Image built and pushed to registry, but preview deploy failed:\n{exc}"
        ) from exc

    output = "\n".join(steps)
    if warnings:
        output += "\n\nПредупреждения:\n" + "\n".join(warnings)
    return output


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

def main() -> None:
    logger.info(
        "Starting Pulse MCP adapter  transport=%s  access_label=%s  tool_proxy=%s",
        _transport,
        _access_label,
        os.environ.get("PULSE_TOOL_PROXY_URL", "http://127.0.0.1:8080"),
    )
    count = register_tools(_access_label)
    if count == 0:
        logger.warning("No tools registered — check PULSE_ACCESS_LABEL")
    mcp.run(transport=_transport)


if __name__ == "__main__":
    main()

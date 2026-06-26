"""PulseHub CLI — основная бизнес-логика, без HTTP-сервера.

Те же функции, что раньше жили в console/app.py за FastAPI-эндпоинтами — теперь
это просто Python-функции, которые вызывает REPL (pulse_cli.py) напрямую, либо
оркестратор-LLM через tool-calling.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Iterator, Optional

import httpx
from anthropic import Anthropic, APIError as AnthropicAPIError
from dotenv import dotenv_values
from openai import APIError as OpenAIAPIError, OpenAI

ROOT = Path(__file__).resolve().parent
INFRA_ENV = ROOT.parent / "infra" / ".env"

# Выборочная загрузка: CLI не нужен GRAPH_BEARER_TOKEN (доступ к данным платформы) —
# берём из infra/.env только то, что реально нужно для build/push/deploy.
_infra = dotenv_values(INFRA_ENV)
REGISTRY_USER = _infra.get("REGISTRY_USER", "")
REGISTRY_PASSWORD = _infra.get("REGISTRY_PASSWORD", "")

sys.path.insert(0, str(ROOT.parent / "services" / "mcp_adapter"))
import project_init  # noqa: E402
import deploy_auto as deploy_auto_lib  # noqa: E402

DEPLOY_SERVICE_URL = os.getenv("PULSE_DEPLOY_SERVICE_URL", "http://127.0.0.1:8090")
REGISTRY = os.getenv("PULSE_REGISTRY", "localhost:5000")

CLAUDE_MODEL = os.getenv("CLAUDE_MODEL", "claude-sonnet-4-6")
GPT_MODEL = os.getenv("GPT_MODEL", "gpt-4o")

WORKSPACE = ROOT / "workspace"
WORKSPACE.mkdir(exist_ok=True)

SETTINGS_PATH = ROOT / "settings.json"


class CliError(Exception):
    """Ошибка, которую нужно показать пользователю как есть (не трейсбек)."""


# ---------------------------------------------------------------------------
# Настройки — ключи провайдеров
# ---------------------------------------------------------------------------

def load_settings() -> dict:
    if SETTINGS_PATH.exists():
        try:
            return json.loads(SETTINGS_PATH.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            return {}
    return {}


def save_settings(data: dict) -> None:
    current = load_settings()
    current.update({k: v for k, v in data.items() if v})
    SETTINGS_PATH.write_text(json.dumps(current, indent=2, ensure_ascii=False), encoding="utf-8")


def get_key(provider: str) -> str:
    s = load_settings()
    if provider == "anthropic":
        return s.get("anthropic_api_key") or os.getenv("ANTHROPIC_API_KEY", "")
    if provider == "openai":
        return s.get("openai_api_key") or os.getenv("OPENAI_API_KEY", "")
    return ""


# ---------------------------------------------------------------------------
# Создать агента из шаблона
# ---------------------------------------------------------------------------

def init_agent(name: str) -> dict:
    try:
        return project_init.init_project(directory=str(WORKSPACE), name=name, project_type="agent", port=8000)
    except ValueError as exc:
        raise CliError(str(exc)) from exc


# ---------------------------------------------------------------------------
# Деплой (preview / prod) — генератор печатает шаги по мере выполнения
# ---------------------------------------------------------------------------

def _is_unmodified_template(main_code: str) -> bool:
    """project_init создаёт main.py с этой заглушкой (echo) — если она дошла до деплоя
    нетронутой, значит generate_code либо не вызывался, либо упал, а оркестратор это
    проигнорировал. Деплоить эхо-заглушку как "готового агента" — не то, что хотел менеджер."""
    return 'ChatResponse(response=f"Echo: {req.message}")' in main_code


def deploy_agent(name: str, mode: str = "preview") -> Iterator[dict]:
    """Yields {"type": "step"|"done"|"fail", ...} по мере выполнения деплоя."""
    cwd = WORKSPACE / name
    preview = mode == "preview"

    if not cwd.is_dir():
        yield {"type": "fail", "message": f"Проект '{name}' не найден. Сначала создай его (init_agent)."}
        return

    main_py = cwd / "main.py"
    if main_py.exists() and _is_unmodified_template(main_py.read_text(encoding="utf-8")):
        yield {"type": "fail", "message": (
            f"main.py проекта '{name}' — нетронутый шаблон-заглушка (просто эхо), бизнес-логика "
            f"не сгенерирована. Сначала вызови generate_code для '{name}', потом деплой."
        )}
        return

    try:
        yield {"type": "step", "message": f"📦 Проект: {name} ({mode})"}

        deploy_auto_lib.ensure_dockerignore(cwd)
        yield {"type": "step", "message": "✅ .dockerignore проверен"}

        dockerfile_path = cwd / "Dockerfile"
        if not dockerfile_path.exists():
            dockerfile_path.write_text(deploy_auto_lib.generate_dockerfile("agent", 8000), encoding="utf-8")
        yield {"type": "step", "message": "📝 Dockerfile готов"}

        image_tag = f"{REGISTRY}/{name}:v{int(time.time())}"
        yield {"type": "step", "message": f"🏷️  Тег образа: {image_tag}"}

        yield {"type": "step", "message": "🔨 docker build..."}
        deploy_auto_lib.docker_build(image_tag, cwd)
        yield {"type": "step", "message": "✅ Образ собран"}

        if REGISTRY_USER:
            subprocess.run(
                ["docker", "login", REGISTRY, "-u", REGISTRY_USER, "--password-stdin"],
                input=REGISTRY_PASSWORD, capture_output=True, text=True, timeout=15,
            )
        yield {"type": "step", "message": "📤 docker push..."}
        deploy_auto_lib.docker_push(image_tag, REGISTRY)
        yield {"type": "step", "message": "✅ Образ отправлен в registry"}

        with httpx.Client(timeout=20) as client:
            yield {"type": "step", "message": "🌐 Резервируем проект в Deploy Service..."}
            r = client.post(f"{DEPLOY_SERVICE_URL}/deploy/create",
                             json={"project_id": name, "image": image_tag, "port": 8000})
            r.raise_for_status()
            yield {"type": "step", "message": f"✅ {r.json()['message']}"}

            yield {"type": "step", "message": f"🚀 Деплой ({'preview' if preview else 'blue/green прод'})..."}
            r = client.post(f"{DEPLOY_SERVICE_URL}/deploy/push",
                             params={"preview": "true"} if preview else None,
                             json={"project_id": name, "image_tag": image_tag},
                             timeout=120)
            if r.status_code >= 400:
                yield {"type": "fail", "message": r.json().get("detail", r.text)}
                return
            payload = r.json()
            yield {"type": "step", "message": f"✅ {payload['message']}"}
            yield {"type": "done", **payload}
    except deploy_auto_lib.BuildError as exc:
        yield {"type": "fail", "message": str(exc)}
    except deploy_auto_lib.SecurityError as exc:
        yield {"type": "fail", "message": str(exc)}
    except Exception as exc:  # noqa: BLE001 — показываем любую ошибку, не роняем REPL
        yield {"type": "fail", "message": str(exc)}


# ---------------------------------------------------------------------------
# Вайбкодинг — статический каталог MCP-инструментов платформы (см. console/app.py
# для истории решения убрать live-запрос с GRAPH_BEARER_TOKEN из памяти процесса)
# ---------------------------------------------------------------------------

_TOOL_RECIPE = '''```python
from mcp import ClientSession
from mcp.client.streamable_http import streamablehttp_client

GRAPH_MCP_URL = os.getenv("GRAPH_MCP_URL", "https://graph.pulsetracker.ru/mcp")
GRAPH_BEARER_TOKEN = os.getenv("GRAPH_BEARER_TOKEN", "")

async def call_platform_tool(name: str, args: dict) -> str:
    headers = {"Authorization": f"Bearer {GRAPH_BEARER_TOKEN}"} if GRAPH_BEARER_TOKEN else {}
    async with streamablehttp_client(GRAPH_MCP_URL, headers=headers) as (r, w, _):
        async with ClientSession(r, w) as session:
            await session.initialize()
            result = await session.call_tool(name, args)
            return result.content[0].text if result.content else ""
```
Имя pip-пакета для ОБОИХ этих импортов — `mcp` (это один пакет, не "mcp-sdk" и не
"streamablehttp-client" — таких пакетов не существует на PyPI).'''

_STATIC_TOOL_CATALOG: list[dict] = [
    {"name": "list_databases", "description": "List available ClickHouse databases",
     "input_schema": {"type": "object", "properties": {}}},
    {"name": "list_tables",
     "description": ("List available ClickHouse tables in a database, including schema, comment, "
                      "row count, and column count."),
     "input_schema": {"type": "object", "properties": {
         "database": {"type": "string"},
         "like": {"anyOf": [{"type": "string"}, {"type": "null"}], "default": None},
         "not_like": {"anyOf": [{"type": "string"}, {"type": "null"}], "default": None},
     }, "required": ["database"]}},
    {"name": "run_select_query", "description": "Run a SELECT query in a ClickHouse database",
     "input_schema": {"type": "object", "properties": {"query": {"type": "string"}}, "required": ["query"]}},
]

_CLAUDE_CALL_SNIPPET = '''```python
from anthropic import AsyncAnthropic
_client = AsyncAnthropic(api_key=os.environ["ANTHROPIC_API_KEY"])
resp = await _client.messages.create(
    model="{model}", max_tokens=1024,
    messages=[{{"role": "user", "content": message}}],
)
text = resp.content[0].text
```'''

_GPT_CALL_SNIPPET = '''```python
from openai import AsyncOpenAI
_client = AsyncOpenAI(api_key=os.environ["OPENAI_API_KEY"])
resp = await _client.chat.completions.create(
    model="{model}", max_tokens=1024,
    messages=[{{"role": "user", "content": message}}],
)
text = resp.choices[0].message.content
```'''

_CHAT_WIDGET_SNIPPET = '''```python
from fastapi.responses import HTMLResponse

_WIDGET_HTML = """<!DOCTYPE html>
<html><head><meta charset="utf-8"><title>{agent_title}</title>
<style>
body{font-family:-apple-system,sans-serif;max-width:640px;margin:40px auto;padding:0 16px;background:#0d1117;color:#e6edf3}
#log{border:1px solid #30363d;border-radius:8px;padding:12px;min-height:240px;margin-bottom:12px;overflow-y:auto;max-height:60vh}
.msg{margin:8px 0;padding:8px 12px;border-radius:8px;max-width:80%}
.user{background:#1f6feb33;margin-left:auto;text-align:right}
.bot{background:#161b22;border:1px solid #30363d}
#row{display:flex;gap:8px}
input{flex:1;padding:10px;border-radius:6px;border:1px solid #30363d;background:#161b22;color:#e6edf3}
button{padding:10px 18px;border-radius:6px;border:1px solid #388bfd;background:#1f6feb22;color:#e6edf3;cursor:pointer}
</style></head>
<body><h2>{agent_title}</h2><div id="log"></div>
<div id="row"><input id="msg" placeholder="Введите сообщение" autofocus><button onclick="send()">Отправить</button></div>
<script>
async function send(){
  const input = document.getElementById('msg');
  const text = input.value.trim();
  if(!text) return;
  const log = document.getElementById('log');
  log.innerHTML += `<div class="msg user">${text}</div>`;
  input.value = '';
  log.scrollTop = log.scrollHeight;
  try{
    const r = await fetch('/chat', {method:'POST', headers:{'Content-Type':'application/json'}, body: JSON.stringify({message: text})});
    const data = await r.json();
    log.innerHTML += `<div class="msg bot">${data.response || JSON.stringify(data)}</div>`;
  }catch(e){
    log.innerHTML += `<div class="msg bot">Ошибка: ${e}</div>`;
  }
  log.scrollTop = log.scrollHeight;
}
document.getElementById('msg').addEventListener('keydown', e => { if(e.key === 'Enter') send(); });
</script></body></html>"""

@app.get("/", response_class=HTMLResponse)
async def widget():
    return _WIDGET_HTML
```'''


def _gen_system_prompt(tools: list[dict], runtime_engine: str) -> str:
    engine_block = (
        f'Для рассуждений самого агента используй Anthropic SDK, ТОЧНО в этом виде '
        f'(НЕ выдумывай другой API):\n{_CLAUDE_CALL_SNIPPET.format(model=CLAUDE_MODEL)}'
        if runtime_engine == "claude" else
        f'Для рассуждений самого агента используй OpenAI SDK, ТОЧНО в этом виде:\n'
        f'{_GPT_CALL_SNIPPET.format(model=GPT_MODEL)}\n'
        f'ЗАПРЕЩЕНО (это старый SDK openai<1.0, он НЕ установлен и не работает): '
        f'`import openai` + `openai.api_key = ...`, `openai.ChatCompletion.create(...)`, '
        f'`openai.Completion.create(...)`. Используй ТОЛЬКО `from openai import AsyncOpenAI` '
        f'и метод `client.chat.completions.create(...)` как в примере выше.'
    )
    return f"""Ты — инженер платформы PulseHub. Пиши готовый к продакшену Python-код FastAPI-агента.

Обязательные требования:
- `GET /health` -> HTTP 200 (обязательно, иначе деплой откатится через 60 секунд)
- `POST /chat` принимает `{{"message": str}}`, ответ — JSON-объект, в котором ОБЯЗАТЕЛЬНО есть
  поле `response: str` с текстом ответа (можно добавлять и другие поля сверху)
- `GET /` отдаёт простой HTML чат-виджет — используй ТОЧНО этот готовый сниппет, вставь как
  есть и подставь своё название агента вместо `{{agent_title}}`:
{_CHAT_WIDGET_SNIPPET}
- Слушает `0.0.0.0:8000`
- {engine_block}
- Никаких TODO и заглушек — код должен реально работать и быть синтаксически верным Python.

Платформа даёт доступ к реальным MCP-инструментам с данными (graph.pulsetracker.ru).
Вот точный список инструментов, доступных ПРЯМО СЕЙЧАС:
{json.dumps(tools, ensure_ascii=False, indent=2)}

Чтобы вызвать любой из них, используй этот рабочий паттерн (можно вставить как есть):
{_TOOL_RECIPE}

Используй инструменты из списка только если задача менеджера реально требует данных платформы —
не вызывай их без необходимости.

Ответь СТРОГО в этом формате, без обёртки markdown вокруг самих маркеров:
===MAIN_PY===
<полный код main.py>
===REQUIREMENTS===
<requirements.txt построчно, без версий-комментариев>
"""


_KNOWN_IMPORT_TO_PACKAGE = {
    "mcp": "mcp", "openai": "openai", "anthropic": "anthropic",
    "httpx": "httpx", "fastapi": "fastapi", "pydantic": "pydantic", "uvicorn": "uvicorn",
}
_BOGUS_PACKAGES = {"mcp-sdk", "mcp-client", "streamablehttp-client", "streamable-http-client"}
_MANDATORY_PACKAGES = ["uvicorn[standard]"]


def _req_line_name(line: str) -> str:
    return re.split(r"[<>=\[\s;]", line.strip(), 1)[0].lower()


def _ensure_required_deps(main_code: str, req_code: str) -> str:
    used = set(re.findall(r"^\s*(?:from|import)\s+([a-zA-Z0-9_]+)", main_code, re.MULTILINE))
    lines = [l for l in req_code.splitlines() if l.strip()]
    lines = [l for l in lines if _req_line_name(l) not in _BOGUS_PACKAGES]
    present = {_req_line_name(l) for l in lines}
    missing = [pkg for mod, pkg in _KNOWN_IMPORT_TO_PACKAGE.items() if mod in used and pkg.lower() not in present]
    lines.extend(missing)
    present.update(p.lower() for p in missing)
    lines.extend(pkg for pkg in _MANDATORY_PACKAGES if _req_line_name(pkg) not in present)
    return "\n".join(lines)


def _strip_code_fence(code: str) -> str:
    code = code.strip()
    code = re.sub(r"^```[a-zA-Z0-9_+-]*\n", "", code)
    code = re.sub(r"\n```\s*$", "", code)
    code = "\n".join(line for line in code.split("\n") if line.strip() != "```")
    return code.strip()


def _parse_generated(text: str) -> tuple[str, str]:
    main_part = text.split("===MAIN_PY===", 1)[-1]
    main_code, _, req_part = main_part.partition("===REQUIREMENTS===")
    return _strip_code_fence(main_code), _strip_code_fence(req_part)


def generate_code(name: str, description: str, codegen_engine: str = "claude", runtime_engine: str = "claude") -> dict:
    cwd = WORKSPACE / name
    if not cwd.is_dir():
        raise CliError(f"Проект '{name}' не найден. Сначала создай его (init_agent).")
    if codegen_engine not in ("claude", "gpt") or runtime_engine not in ("claude", "gpt"):
        raise CliError("codegen_engine/runtime_engine должны быть 'claude' или 'gpt'")

    codegen_key = get_key("anthropic" if codegen_engine == "claude" else "openai")
    if not codegen_key:
        provider = "Anthropic" if codegen_engine == "claude" else "OpenAI"
        raise CliError(f"Ключ {provider} не настроен (нужен для генерации). Команда: /key {provider.lower()} <ключ>")

    runtime_key = get_key("anthropic" if runtime_engine == "claude" else "openai")
    if not runtime_key:
        provider = "Anthropic" if runtime_engine == "claude" else "OpenAI"
        raise CliError(f"Ключ {provider} не настроен (нужен для рантайма агента). Команда: /key {provider.lower()} <ключ>")

    tools = _STATIC_TOOL_CATALOG
    system = _gen_system_prompt(tools, runtime_engine)

    try:
        if codegen_engine == "claude":
            resp = Anthropic(api_key=codegen_key).messages.create(
                model=CLAUDE_MODEL, max_tokens=4096, system=system,
                messages=[{"role": "user", "content": description}],
            )
            text = resp.content[0].text
        else:
            resp = OpenAI(api_key=codegen_key).chat.completions.create(
                model=GPT_MODEL, max_tokens=4096,
                messages=[{"role": "system", "content": system}, {"role": "user", "content": description}],
            )
            text = resp.choices[0].message.content or ""
    except (AnthropicAPIError, OpenAIAPIError) as exc:
        provider = "Anthropic" if codegen_engine == "claude" else "OpenAI"
        raise CliError(f"{provider} API: {getattr(exc, 'message', exc)}") from exc

    main_code, req_code = _parse_generated(text)
    if not main_code:
        raise CliError("Модель не вернула код в ожидаемом формате.")

    req_code = _ensure_required_deps(main_code, req_code)
    (cwd / "main.py").write_text(main_code, encoding="utf-8")
    if req_code:
        (cwd / "requirements.txt").write_text(req_code + "\n", encoding="utf-8")

    syntax_error = None
    check = subprocess.run([sys.executable, "-m", "py_compile", str(cwd / "main.py")],
                            capture_output=True, text=True, timeout=10)
    if check.returncode != 0:
        syntax_error = check.stderr.strip()

    if runtime_engine == "gpt":
        bad_patterns = [
            (r"(?<!chat\.)\bcompletions\.create\(", "устаревший completions.create() вместо chat.completions.create()"),
            (r"openai\.ChatCompletion\b", "устаревший класс openai.ChatCompletion (SDK openai<1.0, не установлен)"),
            (r"openai\.Completion\b", "устаревший класс openai.Completion (SDK openai<1.0, не установлен)"),
            (r"^\s*openai\.api_key\s*=", "устаревшая инициализация openai.api_key (SDK openai<1.0)"),
        ]
        found = [msg for pattern, msg in bad_patterns if re.search(pattern, main_code, re.MULTILINE)]
        if found:
            syntax_error = (syntax_error + "\n" if syntax_error else "") + "Найден несовместимый API: " + "; ".join(found)

    widget_warning = None
    if not re.search(r'@app\.get\(\s*["\']/["\']', main_code):
        widget_warning = "Модель не добавила чат-виджет на GET / — конечный пользователь не сможет открыть бота в браузере."

    secret_key_name = "ANTHROPIC_API_KEY" if runtime_engine == "claude" else "OPENAI_API_KEY"
    secret_warning = None
    try:
        r = httpx.post(f"{DEPLOY_SERVICE_URL}/deploy/secrets/{name}",
                        json={"key": secret_key_name, "value": runtime_key}, timeout=10)
        r.raise_for_status()
    except httpx.HTTPError as exc:
        secret_warning = f"Не удалось сохранить {secret_key_name} в секреты проекта: {exc}"

    return {
        "main_py": main_code,
        "requirements_txt": req_code,
        "syntax_ok": syntax_error is None,
        "syntax_error": syntax_error,
        "tools_available": [t["name"] for t in tools],
        "secret_injected": secret_key_name if secret_warning is None else None,
        "secret_warning": secret_warning,
        "widget_warning": widget_warning,
    }


# ---------------------------------------------------------------------------
# Read-only статус/логи/метрики/история/похожесть/список проектов/тест-чат
# ---------------------------------------------------------------------------

_READ_ROUTES = {
    "status": "/deploy/status/{name}",
    "logs": "/deploy/logs/{name}",
    "metrics": "/deploy/metrics/{name}",
    "history": "/deploy/history/{name}",
    "similar": "/deploy/similar/{name}",
}


def read_info(kind: str, name: str) -> dict:
    if kind not in _READ_ROUTES:
        raise CliError(f"Неизвестный запрос: {kind}")
    path = _READ_ROUTES[kind].format(name=name)
    try:
        r = httpx.get(f"{DEPLOY_SERVICE_URL}{path}", timeout=15)
    except httpx.HTTPError as exc:
        raise CliError(f"Deploy Service недоступен: {exc}") from exc
    return r.json()


def get_logs(name: str, tail: int = 50) -> dict:
    try:
        r = httpx.get(f"{DEPLOY_SERVICE_URL}/deploy/logs/{name}", params={"tail": tail}, timeout=15)
    except httpx.HTTPError as exc:
        raise CliError(f"Deploy Service недоступен: {exc}") from exc
    return r.json()


def list_projects() -> list:
    r = httpx.get(f"{DEPLOY_SERVICE_URL}/deploy/projects", timeout=15)
    return r.json()


def test_chat(name: str, message: str) -> dict:
    try:
        status = httpx.get(f"{DEPLOY_SERVICE_URL}/deploy/status/{name}", timeout=10).json()
    except httpx.HTTPError as exc:
        raise CliError(f"Deploy Service недоступен: {exc}") from exc

    url = status.get("url")
    if not url or status.get("status") in ("not_found", "stopped"):
        raise CliError(f"Проект '{name}' не задеплоен (status={status.get('status')}).")

    try:
        r = httpx.post(f"{url}/chat", json={"message": message}, timeout=30)
    except httpx.HTTPError as exc:
        raise CliError(f"Бот недоступен по {url}: {exc}") from exc
    if r.status_code >= 400:
        raise CliError(f"Бот вернул ошибку {r.status_code}: {r.text}")
    return {"url": url, "result": r.json()}

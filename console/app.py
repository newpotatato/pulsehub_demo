"""PulseHub Console — демо-панель управления для нетехнического менеджера.

Тонкая обёртка над уже работающими сервисами: Deploy Service (:8090) и Tool Proxy (:8080).
Кнопки бьют напрямую в реальные API (детерминированно, без LLM в критическом пути).
Чат внизу — бонус: read-only мини-агент на OpenAI, который сам решает какой
инструмент статуса/логов/метрик вызвать. Деплоить из чата нельзя осознанно —
реальные деплои только через кнопки.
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
from anthropic import APIError as AnthropicAPIError, AsyncAnthropic
from dotenv import dotenv_values, load_dotenv
from fastapi import FastAPI, HTTPException
from fastapi.responses import StreamingResponse
from fastapi.staticfiles import StaticFiles
from openai import APIError as OpenAIAPIError, AsyncOpenAI
from pydantic import BaseModel

ROOT = Path(__file__).resolve().parent
INFRA_ENV = ROOT.parent / "infra" / ".env"

# Выборочная загрузка: консоли не нужен GRAPH_BEARER_TOKEN (доступ к данным платформы) —
# берём из infra/.env только то, что реально нужно для build/push/deploy, не через
# load_dotenv() (он пишет ВСЕ переменные файла в os.environ процесса).
_infra = dotenv_values(INFRA_ENV)
REGISTRY_USER = _infra.get("REGISTRY_USER", "")
REGISTRY_PASSWORD = _infra.get("REGISTRY_PASSWORD", "")
PULSE_KEY_DEPLOY = _infra.get("PULSE_KEY_DEPLOY", "")

load_dotenv(ROOT / ".env", override=False)  # OPENAI_API_KEY, OPENAI_MODEL (свои для консоли)

sys.path.insert(0, str(ROOT.parent / "services" / "mcp_adapter"))
import project_init  # noqa: E402
import deploy_auto as deploy_auto_lib  # noqa: E402

DEPLOY_SERVICE_URL = os.getenv("PULSE_DEPLOY_SERVICE_URL", "http://127.0.0.1:8090")
TOOL_PROXY_URL = os.getenv("PULSE_TOOL_PROXY_URL", "http://127.0.0.1:8080")
REGISTRY = os.getenv("PULSE_REGISTRY", "localhost:5000")

OPENAI_API_KEY = os.getenv("OPENAI_API_KEY", "")
OPENAI_MODEL = os.getenv("OPENAI_MODEL", "gpt-4o")
_openai = AsyncOpenAI(api_key=OPENAI_API_KEY) if OPENAI_API_KEY else None

CLAUDE_MODEL = os.getenv("CLAUDE_MODEL", "claude-sonnet-4-6")
GPT_MODEL = os.getenv("GPT_MODEL", "gpt-4o")

WORKSPACE = ROOT / "workspace"
WORKSPACE.mkdir(exist_ok=True)

SETTINGS_PATH = ROOT / "settings.json"

app = FastAPI(title="PulseHub Console")


class InitRequest(BaseModel):
    name: str


class ChatRequest(BaseModel):
    message: str


# ---------------------------------------------------------------------------
# Настройки — ключи провайдеров, редактируемые из UI без перезапуска сервера
# ---------------------------------------------------------------------------

def _load_settings() -> dict:
    if SETTINGS_PATH.exists():
        try:
            return json.loads(SETTINGS_PATH.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            return {}
    return {}


def _save_settings(data: dict) -> None:
    SETTINGS_PATH.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")


def _get_key(provider: str) -> str:
    s = _load_settings()
    if provider == "anthropic":
        return s.get("anthropic_api_key") or os.getenv("ANTHROPIC_API_KEY", "")
    if provider == "openai":
        return s.get("openai_api_key") or OPENAI_API_KEY
    return ""


class SettingsRequest(BaseModel):
    anthropic_api_key: Optional[str] = None
    openai_api_key: Optional[str] = None


@app.get("/api/settings")
def api_get_settings():
    return {
        "anthropic_configured": bool(_get_key("anthropic")),
        "openai_configured": bool(_get_key("openai")),
    }


@app.post("/api/settings")
def api_save_settings(req: SettingsRequest):
    s = _load_settings()
    if req.anthropic_api_key:
        s["anthropic_api_key"] = req.anthropic_api_key
    if req.openai_api_key:
        s["openai_api_key"] = req.openai_api_key
    _save_settings(s)
    return {
        "status": "saved",
        "anthropic_configured": bool(_get_key("anthropic")),
        "openai_configured": bool(_get_key("openai")),
    }


# ---------------------------------------------------------------------------
# Шаг 1 — создать проект из шаблона
# ---------------------------------------------------------------------------

@app.post("/api/init")
def api_init(req: InitRequest):
    try:
        result = project_init.init_project(
            directory=str(WORKSPACE), name=req.name, project_type="agent", port=8000,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    return result


# ---------------------------------------------------------------------------
# Шаг 2/3 — деплой (preview / prod), стримим шаги по SSE
# ---------------------------------------------------------------------------

def _sse(event: str, data: dict) -> str:
    return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"


def _deploy_steps(name: str, mode: str) -> Iterator[bytes]:
    cwd = WORKSPACE / name
    preview = mode == "preview"

    def step(msg: str):
        return _sse("step", {"message": msg}).encode("utf-8")

    def done(payload: dict):
        return _sse("done", payload).encode("utf-8")

    def fail(msg: str):
        # имя "error" зарезервировано в браузерном EventSource (конфликтует со
        # встроенной обработкой обрыва соединения) — используем "fail".
        # Печатаем в stdout (попадает в console.log) — иначе провал деплоя внутри
        # SSE-потока не кидает исключение и невидим для лог-мониторинга по ошибкам.
        print(f"DEPLOY_FAILED project={name} mode={mode}: {msg}", flush=True)
        return _sse("fail", {"message": msg}).encode("utf-8")

    if not cwd.is_dir():
        yield fail(f"Проект '{name}' не найден в workspace. Сначала создай его из шаблона.")
        return

    try:
        yield step(f"📦 Проект: {name} ({mode})")

        deploy_auto_lib.ensure_dockerignore(cwd)
        yield step("✅ .dockerignore проверен")

        dockerfile_path = cwd / "Dockerfile"
        if not dockerfile_path.exists():
            dockerfile_path.write_text(deploy_auto_lib.generate_dockerfile("agent", 8000), encoding="utf-8")
        yield step("📝 Dockerfile готов")

        image_tag = f"{REGISTRY}/{name}:v{int(time.time())}"
        yield step(f"🏷️  Тег образа: {image_tag}")

        yield step("🔨 docker build...")
        deploy_auto_lib.docker_build(image_tag, cwd)
        yield step("✅ Образ собран")

        if REGISTRY_USER:
            import subprocess
            subprocess.run(
                ["docker", "login", REGISTRY, "-u", REGISTRY_USER, "--password-stdin"],
                input=REGISTRY_PASSWORD, capture_output=True, text=True, timeout=15,
            )
        yield step("📤 docker push...")
        deploy_auto_lib.docker_push(image_tag, REGISTRY)
        yield step("✅ Образ отправлен в registry")

        with httpx.Client(timeout=20) as client:
            yield step("🌐 Резервируем проект в Deploy Service...")
            r = client.post(f"{DEPLOY_SERVICE_URL}/deploy/create",
                             json={"project_id": name, "image": image_tag, "port": 8000})
            r.raise_for_status()
            yield step(f"✅ {r.json()['message']}")

            yield step(f"🚀 Деплой ({'preview' if preview else 'blue/green прод'})...")
            r = client.post(f"{DEPLOY_SERVICE_URL}/deploy/push",
                             params={"preview": "true"} if preview else None,
                             json={"project_id": name, "image_tag": image_tag},
                             timeout=120)
            if r.status_code >= 400:
                yield fail(r.json().get("detail", r.text))
                return
            payload = r.json()
            yield step(f"✅ {payload['message']}")
            yield done(payload)
    except deploy_auto_lib.BuildError as exc:
        yield fail(str(exc))
    except deploy_auto_lib.SecurityError as exc:
        yield fail(str(exc))
    except Exception as exc:  # noqa: BLE001 — показываем любую ошибку в SSE, не роняем процесс
        yield fail(str(exc))


@app.get("/api/deploy")
def api_deploy(name: str, mode: str = "preview"):
    return StreamingResponse(_deploy_steps(name, mode), media_type="text/event-stream")


# ---------------------------------------------------------------------------
# Вайбкодинг — менеджер описывает задачу словами, LLM пишет main.py,
# ЗНАЯ реальный каталог MCP-инструментов платформы (graph.pulsetracker.ru).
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


# Статический снимок каталога graph.pulsetracker.ru/mcp (снят 2026-06-19 через list_tools()).
# Намеренно НЕ живой запрос: генератору кода нужны только имена/схемы тулзов, а не
# GRAPH_BEARER_TOKEN, которым деплоенные боты реально читают данные платформы — держать
# этот токен в памяти процесса консоли ради листинга схем избыточно. Если каталог
# изменится на платформе, обновить вручную (см. wiki "04 MCP инструменты").
_STATIC_TOOL_CATALOG: list[dict] = [
    {
        "name": "list_databases",
        "description": "List available ClickHouse databases",
        "input_schema": {"type": "object", "properties": {}},
    },
    {
        "name": "list_tables",
        "description": (
            "List available ClickHouse tables in a database, including schema, comment, "
            "row count, and column count."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "database": {"type": "string"},
                "like": {"anyOf": [{"type": "string"}, {"type": "null"}], "default": None},
                "not_like": {"anyOf": [{"type": "string"}, {"type": "null"}], "default": None},
            },
            "required": ["database"],
        },
    },
    {
        "name": "run_select_query",
        "description": "Run a SELECT query in a ClickHouse database",
        "input_schema": {"type": "object", "properties": {"query": {"type": "string"}}, "required": ["query"]},
    },
]


def _fetch_graph_tools() -> list[dict]:
    return _STATIC_TOOL_CATALOG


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


def _gen_system_prompt(tools: list[dict], engine: str) -> str:
    engine_block = (
        f'Для рассуждений самого агента используй Anthropic SDK, ТОЧНО в этом виде '
        f'(НЕ выдумывай другой API):\n{_CLAUDE_CALL_SNIPPET.format(model=CLAUDE_MODEL)}'
        if engine == "claude" else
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
  поле `response: str` с текстом ответа (можно добавлять и другие поля сверху, например
  `sentiment` или `word_count`, но `response` всегда должно быть)
- `GET /` отдаёт простой HTML чат-виджет (живой человек открывает ссылку в браузере и
  печатает сообщения) — используй ТОЧНО этот готовый сниппет, вставь как есть и подставь
  своё название агента вместо `{{agent_title}}`:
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

# модель иногда придумывает "правдоподобные" имена пакетов по путям импорта
# (mcp.client.streamable_http -> "streamablehttp-client") — таких пакетов на PyPI нет
_BOGUS_PACKAGES = {"mcp-sdk", "mcp-client", "streamablehttp-client", "streamable-http-client"}


def _req_line_name(line: str) -> str:
    return re.split(r"[<>=\[\s;]", line.strip(), 1)[0].lower()


# Dockerfile для project_type="agent" всегда запускает CMD ["uvicorn", "main:app", ...]
# (см. _DOCKERFILES["agent"] в mcp_adapter/deploy_auto.py) — uvicorn нужен как процесс
# запуска, а не как импорт в коде, поэтому сканированием импортов его не поймать.
# Без него контейнер падает сразу: "executable file not found in $PATH".
_MANDATORY_PACKAGES = ["uvicorn[standard]"]


def _ensure_required_deps(main_code: str, req_code: str) -> str:
    """LLM иногда импортирует модуль, но в requirements.txt пишет либо ничего,
    либо придуманное несуществующее имя пакета (по аналогии с путём импорта) —
    контейнер падает на старте: ImportError или pip "no matching distribution".
    Чистим выдуманные имена и дополняем настоящими по реально использованным импортам
    плюс обязательными для платформы (uvicorn как entrypoint)."""
    used = set(re.findall(r"^\s*(?:from|import)\s+([a-zA-Z0-9_]+)", main_code, re.MULTILINE))
    lines = [l for l in req_code.splitlines() if l.strip()]
    lines = [l for l in lines if _req_line_name(l) not in _BOGUS_PACKAGES]
    present = {_req_line_name(l) for l in lines}
    missing = [pkg for mod, pkg in _KNOWN_IMPORT_TO_PACKAGE.items() if mod in used and pkg.lower() not in present]
    lines.extend(missing)
    present.update(p.lower() for p in missing)
    lines.extend(pkg for pkg in _MANDATORY_PACKAGES if _req_line_name(pkg) not in present)
    req_code = "\n".join(lines)
    return req_code


def _strip_code_fence(code: str) -> str:
    # модель оборачивает блоки в markdown-фенс с разными языковыми тегами
    # (```python, ```plaintext, ```text, голый ``` и т.д.) — снимаем любой из них
    code = code.strip()
    code = re.sub(r"^```[a-zA-Z0-9_+-]*\n", "", code)
    code = re.sub(r"\n```\s*$", "", code)
    # страховка: если фенс остался где-то ещё (модель закрыла блок раньше/позже) —
    # вырезаем любую строку, которая целиком состоит из ```
    code = "\n".join(line for line in code.split("\n") if line.strip() != "```")
    return code.strip()


def _parse_generated(text: str) -> tuple[str, str]:
    main_part = text.split("===MAIN_PY===", 1)[-1]
    main_code, _, req_part = main_part.partition("===REQUIREMENTS===")
    return _strip_code_fence(main_code), _strip_code_fence(req_part)


class GenerateRequest(BaseModel):
    name: str
    description: str
    codegen_engine: str = "claude"   # кто ПИШЕТ код
    runtime_engine: str = "claude"   # какая модель будет МОЗГОМ задеплоенного агента


@app.post("/api/generate")
async def api_generate(req: GenerateRequest):
    cwd = WORKSPACE / req.name
    if not cwd.is_dir():
        raise HTTPException(status_code=404, detail=f"Проект '{req.name}' не найден. Сначала создай его.")
    if req.codegen_engine not in ("claude", "gpt") or req.runtime_engine not in ("claude", "gpt"):
        raise HTTPException(status_code=400, detail="codegen_engine/runtime_engine должны быть 'claude' или 'gpt'")

    codegen_key = _get_key("anthropic" if req.codegen_engine == "claude" else "openai")
    if not codegen_key:
        provider = "Anthropic" if req.codegen_engine == "claude" else "OpenAI"
        raise HTTPException(status_code=400, detail=f"Ключ {provider} не настроен (нужен для генерации). Добавь его в Настройках.")

    runtime_key = _get_key("anthropic" if req.runtime_engine == "claude" else "openai")
    if not runtime_key:
        provider = "Anthropic" if req.runtime_engine == "claude" else "OpenAI"
        raise HTTPException(status_code=400, detail=f"Ключ {provider} не настроен (нужен для рантайма агента). Добавь его в Настройках.")

    tools = _fetch_graph_tools()
    system = _gen_system_prompt(tools, req.runtime_engine)

    try:
        if req.codegen_engine == "claude":
            client = AsyncAnthropic(api_key=codegen_key)
            resp = await client.messages.create(
                model=CLAUDE_MODEL, max_tokens=4096, system=system,
                messages=[{"role": "user", "content": req.description}],
            )
            text = resp.content[0].text
        else:
            client = AsyncOpenAI(api_key=codegen_key)
            resp = await client.chat.completions.create(
                model=GPT_MODEL, max_tokens=4096,
                messages=[{"role": "system", "content": system}, {"role": "user", "content": req.description}],
            )
            text = resp.choices[0].message.content or ""
    except (AnthropicAPIError, OpenAIAPIError) as exc:
        provider = "Anthropic" if req.codegen_engine == "claude" else "OpenAI"
        raise HTTPException(status_code=502, detail=f"{provider} API: {exc.message if hasattr(exc, 'message') else exc}")

    main_code, req_code = _parse_generated(text)
    if not main_code:
        raise HTTPException(status_code=502, detail="Модель не вернула код в ожидаемом формате.")

    req_code = _ensure_required_deps(main_code, req_code)

    # Валидируем во временном файле — рабочий main.py не трогаем до прохождения всех проверок.
    syntax_error = None
    tmp_py = cwd / "_main_candidate.py"
    try:
        tmp_py.write_text(main_code, encoding="utf-8")
        check = subprocess.run(
            [sys.executable, "-m", "py_compile", str(tmp_py)],
            capture_output=True, text=True, timeout=10,
        )
        if check.returncode != 0:
            syntax_error = check.stderr.strip().replace(str(tmp_py), "main.py")
    finally:
        tmp_py.unlink(missing_ok=True)

    # Доп. страховка сверх промпта: LLM иногда пишет код под старый openai<1.0 SDK
    if req.runtime_engine == "gpt":
        bad_patterns = [
            (r"(?<!chat\.)\bcompletions\.create\(", "устаревший completions.create() вместо chat.completions.create()"),
            (r"openai\.ChatCompletion\b", "устаревший класс openai.ChatCompletion (SDK openai<1.0, не установлен)"),
            (r"openai\.Completion\b", "устаревший класс openai.Completion (SDK openai<1.0, не установлен)"),
            (r"^\s*openai\.api_key\s*=", "устаревшая инициализация openai.api_key (SDK openai<1.0)"),
        ]
        found = [msg for pattern, msg in bad_patterns if re.search(pattern, main_code, re.MULTILINE)]
        if found:
            syntax_error = (syntax_error + "\n" if syntax_error else "") + "Найден несовместимый API: " + "; ".join(found)

    # Записываем только если всё чисто — не рушим рабочий бот плохой генерацией.
    if syntax_error is None:
        (cwd / "main.py").write_text(main_code, encoding="utf-8")
        if req_code:
            (cwd / "requirements.txt").write_text(req_code + "\n", encoding="utf-8")

    widget_warning = None
    if not re.search(r'@app\.get\(\s*["\']/["\']', main_code):
        widget_warning = "Модель не добавила чат-виджет на GET / — конечный пользователь не сможет открыть бота в браузере."

    # Менеджер не должен знать про deploy__set_secret — кладём ключ для рантайм-модели
    # агента в секреты проекта автоматически, тем же ключом, что настроен в консоли.
    secret_key_name = "ANTHROPIC_API_KEY" if req.runtime_engine == "claude" else "OPENAI_API_KEY"
    secret_warning = None
    try:
        r = httpx.post(
            f"{DEPLOY_SERVICE_URL}/deploy/secrets/{req.name}",
            json={"key": secret_key_name, "value": runtime_key}, timeout=10,
        )
        r.raise_for_status()
    except httpx.HTTPError as exc:
        secret_warning = f"Не удалось сохранить {secret_key_name} в секреты проекта: {exc}"

    return {
        "main_py": main_code,
        "requirements_txt": req_code,
        "syntax_ok": syntax_error is None,
        "syntax_error": syntax_error,
        "tools_available": [t["name"] for t in tools if "name" in t],
        "secret_injected": secret_key_name if secret_warning is None else None,
        "secret_warning": secret_warning,
        "widget_warning": widget_warning,
    }


# ---------------------------------------------------------------------------
# Read-only проксирование статуса/логов/метрик/истории/похожести
# ---------------------------------------------------------------------------

_READ_ROUTES = {
    "status": "/deploy/status/{name}",
    "logs": "/deploy/logs/{name}",
    "metrics": "/deploy/metrics/{name}",
    "history": "/deploy/history/{name}",
    "similar": "/deploy/similar/{name}",
}


@app.get("/api/{kind}/{name}")
def api_read(kind: str, name: str):
    if kind not in _READ_ROUTES:
        raise HTTPException(status_code=404, detail="unknown endpoint")
    path = _READ_ROUTES[kind].format(name=name)
    try:
        r = httpx.get(f"{DEPLOY_SERVICE_URL}{path}", timeout=15)
    except httpx.HTTPError as exc:
        raise HTTPException(status_code=502, detail=str(exc))
    return r.json()


@app.get("/api/projects")
def api_projects():
    r = httpx.get(f"{DEPLOY_SERVICE_URL}/deploy/projects", timeout=15)
    return r.json()


# ---------------------------------------------------------------------------
# Тест чата — поговорить с любым задеплоенным ботом прямо из консоли,
# без необходимости открывать вторую вкладку/curl.
# ---------------------------------------------------------------------------

class TestChatRequest(BaseModel):
    name: str
    message: str


@app.post("/api/test-chat")
def api_test_chat(req: TestChatRequest):
    try:
        status = httpx.get(f"{DEPLOY_SERVICE_URL}/deploy/status/{req.name}", timeout=10).json()
    except httpx.HTTPError as exc:
        raise HTTPException(status_code=502, detail=f"Deploy Service недоступен: {exc}")

    url = status.get("url")
    if not url or status.get("status") in ("not_found", "stopped"):
        raise HTTPException(status_code=404, detail=f"Проект '{req.name}' не задеплоен (status={status.get('status')}).")

    try:
        r = httpx.post(f"{url}/chat", json={"message": req.message}, timeout=30)
    except httpx.HTTPError as exc:
        raise HTTPException(status_code=502, detail=f"Бот недоступен по {url}: {exc}")
    if r.status_code >= 400:
        raise HTTPException(status_code=502, detail=f"Бот вернул ошибку {r.status_code}: {r.text}")
    return {"url": url, "result": r.json()}


# ---------------------------------------------------------------------------
# Чат-бонус — read-only мини-агент через Tool Proxy (deploy.status / напрямую остальное)
# ---------------------------------------------------------------------------

_CHAT_TOOLS = [
    {"type": "function", "function": {
        "name": "deploy_status", "description": "Статус деплоя проекта (running/healthy/stopped/not_found).",
        "parameters": {"type": "object", "properties": {"project_id": {"type": "string"}}, "required": ["project_id"]},
    }},
    {"type": "function", "function": {
        "name": "deploy_logs", "description": "Последние строки логов проекта.",
        "parameters": {"type": "object", "properties": {
            "project_id": {"type": "string"}, "tail": {"type": "integer", "default": 50},
        }, "required": ["project_id"]},
    }},
    {"type": "function", "function": {
        "name": "deploy_metrics", "description": "CPU/RAM/network метрики проекта.",
        "parameters": {"type": "object", "properties": {"project_id": {"type": "string"}}, "required": ["project_id"]},
    }},
    {"type": "function", "function": {
        "name": "deploy_history", "description": "История деплоев проекта.",
        "parameters": {"type": "object", "properties": {"project_id": {"type": "string"}}, "required": ["project_id"]},
    }},
    {"type": "function", "function": {
        "name": "deploy_similar", "description": "Похожие проекты на платформе по стеку и данным.",
        "parameters": {"type": "object", "properties": {"project_id": {"type": "string"}}, "required": ["project_id"]},
    }},
    {"type": "function", "function": {
        "name": "list_projects", "description": "Список всех проектов на платформе с их статусом.",
        "parameters": {"type": "object", "properties": {}},
    }},
]

_CHAT_SYSTEM = (
    "Ты ассистент менеджера платформы PulseHub. У тебя есть read-only инструменты "
    "для проверки статуса, логов, метрик, истории и похожести проектов. "
    "Деплоить ты не можешь — если просят задеплоить, скажи что это делается кнопками в интерфейсе. "
    "Отвечай кратко и по-русски."
)


async def _call_chat_tool(name: str, args: dict[str, Any]) -> str:
    if name == "list_projects":
        r = httpx.get(f"{DEPLOY_SERVICE_URL}/deploy/projects", timeout=15)
        return r.text
    project_id = args.get("project_id", "")
    route_map = {
        "deploy_status": "status", "deploy_logs": "logs",
        "deploy_metrics": "metrics", "deploy_history": "history", "deploy_similar": "similar",
    }
    kind = route_map.get(name)
    if not kind:
        return json.dumps({"error": f"unknown tool {name}"})
    path = _READ_ROUTES[kind].format(name=project_id)
    params = {"tail": args["tail"]} if name == "deploy_logs" and "tail" in args else {}
    r = httpx.get(f"{DEPLOY_SERVICE_URL}{path}", params=params, timeout=15)
    return r.text


@app.post("/api/chat")
async def api_chat(req: ChatRequest):
    if not _openai:
        raise HTTPException(status_code=503, detail="OPENAI_API_KEY не настроен для консоли")

    messages: list[dict[str, Any]] = [
        {"role": "system", "content": _CHAT_SYSTEM},
        {"role": "user", "content": req.message},
    ]
    tool_log: list[str] = []

    for _ in range(6):
        response = await _openai.chat.completions.create(
            model=OPENAI_MODEL, messages=messages, tools=_CHAT_TOOLS, max_tokens=1024,
        )
        choice = response.choices[0]
        msg = choice.message

        if choice.finish_reason == "tool_calls" and msg.tool_calls:
            messages.append({
                "role": "assistant",
                "content": msg.content,
                "tool_calls": [
                    {"id": tc.id, "type": "function",
                     "function": {"name": tc.function.name, "arguments": tc.function.arguments}}
                    for tc in msg.tool_calls
                ],
            })
            for tc in msg.tool_calls:
                args = json.loads(tc.function.arguments or "{}")
                tool_log.append(f"{tc.function.name}({args})")
                result = await _call_chat_tool(tc.function.name, args)
                messages.append({"role": "tool", "tool_call_id": tc.id, "content": result})
            continue

        return {"response": msg.content or "", "tools_used": tool_log}

    return {"response": "Не удалось получить ответ (слишком много шагов).", "tools_used": tool_log}


# ---------------------------------------------------------------------------
# Dev dashboard — infra health + batched project overview
# ---------------------------------------------------------------------------

_INFRA_SERVICES = [
    ("deploy_service", DEPLOY_SERVICE_URL + "/health"),
    ("tool_proxy",     TOOL_PROXY_URL + "/"),
    ("registry",       "http://localhost:5000/v2/"),
    ("traefik",        "http://localhost:8888/"),
    ("grafana",        "http://localhost:3000/api/health"),
    ("loki",           "http://localhost:3100/ready"),
]


@app.get("/api/infra")
def api_infra():
    result = {}
    for name, url in _INFRA_SERVICES:
        try:
            r = httpx.get(url, timeout=3, follow_redirects=True)
            result[name] = "ok" if r.status_code < 500 else "error"
        except Exception:
            result[name] = "down"
    return result


@app.get("/api/overview")
def api_overview():
    try:
        projects: list = httpx.get(f"{DEPLOY_SERVICE_URL}/deploy/projects", timeout=10).json()
    except Exception:
        projects = []
    if not isinstance(projects, list):
        projects = []
    return {"projects": projects}


app.mount("/", StaticFiles(directory=str(ROOT / "static"), html=True), name="static")

"""project_init — создаёт стартовый проект готовый к деплою на PulseHub."""
from __future__ import annotations

import re
from pathlib import Path

PROJECT_ID_RE = re.compile(r"^[a-z0-9][a-z0-9-]{1,50}[a-z0-9]$")

SUPPORTED_TYPES = ("fastapi", "flask", "node", "go", "agent")


def _render(template: str, name: str, port: int) -> str:
    return template.replace("{name}", name).replace("{port}", str(port))


# ---------------------------------------------------------------------------
# Agent main.py (full MCP + Claude loop)
# ---------------------------------------------------------------------------

_AGENT_MAIN_PY = '''\
"""PulseHub Agent — стартовый шаблон.

POST /chat   {"message": "...", "system": "..."}  -> {"response": "..."}
GET  /health -> {"status": "ok"} (обязателен для деплоя)

Добавь свою LLM-библиотеку в requirements.txt и реализуй логику в POST /chat.

Env vars (задаются при деплое автоматически):
  GRAPH_MCP_URL      -- MCP сервер с тулзами платформы
  GRAPH_BEARER_TOKEN -- Bearer токен для MCP сервера
"""
from __future__ import annotations

import os

from fastapi import FastAPI
from pydantic import BaseModel

GRAPH_MCP_URL      = os.getenv("GRAPH_MCP_URL",      "https://graph.pulsetracker.ru/mcp")
GRAPH_BEARER_TOKEN = os.getenv("GRAPH_BEARER_TOKEN",  "")

app = FastAPI(title="{name}")


class ChatRequest(BaseModel):
    message: str
    system: str = "You are a helpful AI assistant."


class ChatResponse(BaseModel):
    response: str


@app.get("/health")
def health():
    # PulseHub deploy: этот эндпоинт обязателен -- по нему проверяется запуск
    return {"status": "ok"}


@app.post("/chat", response_model=ChatResponse)
async def chat(req: ChatRequest):
    # Реализуй здесь логику агента.
    # Добавь в requirements.txt нужный SDK: anthropic, openai, litellm и т.д.
    # Для доступа к тулзам платформы используй GRAPH_MCP_URL + GRAPH_BEARER_TOKEN.
    return ChatResponse(response=f"Echo: {req.message}")
'''

_README_AGENT = """\
# {name}

Стартовый шаблон агента на PulseHub. Реализуй логику в `main.py` и добавь нужные зависимости.

## Endpoints

- `POST /chat` --- отправить запрос агенту
- `GET  /health` --- статус сервиса (обязателен для деплоя)

## Пример

```bash
curl -X POST https://{name}.pulsetracker.ru/chat \\
  -H "Content-Type: application/json" \\
  -d '{"message": "Привет!"}'
```

## Выбор LLM

Добавь нужный SDK в `requirements.txt` и подключи в `main.py`:

```
# Anthropic
anthropic>=0.50

# OpenAI
openai>=1.0

# Любой провайдер через единый интерфейс
litellm>=1.40
```

## Доступ к тулзам платформы

Env vars задаются при деплое автоматически:

- `GRAPH_MCP_URL` --- адрес MCP сервера (`https://graph.pulsetracker.ru/mcp`)
- `GRAPH_BEARER_TOKEN` --- Bearer токен для MCP сервера

## Деплой

Когда логика готова --- скажи агенту:

```
задеплой сервис как {name}
```
"""

# ---------------------------------------------------------------------------
# Non-agent main files
# ---------------------------------------------------------------------------

_MAIN_FILES: dict[str, tuple[str, str]] = {

    "agent": ("main.py", _AGENT_MAIN_PY),

    "fastapi": ("main.py", """\
from fastapi import FastAPI

app = FastAPI(title="{name}")


@app.get("/health")
def health():
    # PulseHub deploy: этот эндпоинт обязателен -- по нему проверяется запуск
    return {"status": "ok"}


@app.get("/")
def root():
    return {"message": "Hello from {name}!"}
"""),

    "flask": ("main.py", """\
from flask import Flask, jsonify

app = Flask(__name__)


@app.get("/health")
def health():
    # PulseHub deploy: этот эндпоинт обязателен -- по нему проверяется запуск
    return jsonify(status="ok")


@app.get("/")
def root():
    return jsonify(message="Hello from {name}!")


if __name__ == "__main__":
    import os
    app.run(host="0.0.0.0", port=int(os.getenv("PORT", "{port}")))
"""),

    "node": ("index.js", """\
const express = require('express');

const app = express();
const PORT = process.env.PORT || {port};

app.use(express.json());

// PulseHub deploy: этот эндпоинт обязателен -- по нему проверяется запуск
app.get('/health', (req, res) => res.json({ status: 'ok' }));

app.get('/', (req, res) => res.json({ message: 'Hello from {name}!' }));

app.listen(PORT, '0.0.0.0', () => {
  console.log('{name} running on port ' + PORT);
});
"""),

    "go": ("main.go", """\
package main

import (
\t"encoding/json"
\t"log"
\t"net/http"
\t"os"
)

func main() {
\tport := os.Getenv("PORT")
\tif port == "" {
\t\tport = "{port}"
\t}

\t// PulseHub deploy: этот эндпоинт обязателен -- по нему проверяется запуск
\thttp.HandleFunc("/health", func(w http.ResponseWriter, r *http.Request) {
\t\tw.Header().Set("Content-Type", "application/json")
\t\tjson.NewEncoder(w).Encode(map[string]string{"status": "ok"})
\t})

\thttp.HandleFunc("/", func(w http.ResponseWriter, r *http.Request) {
\t\tw.Header().Set("Content-Type", "application/json")
\t\tjson.NewEncoder(w).Encode(map[string]string{"message": "Hello from {name}!"})
\t})

\tlog.Printf("{name} listening on :%s", port)
\tlog.Fatal(http.ListenAndServe(":"+port, nil))
}
"""),
}

# ---------------------------------------------------------------------------
# Dependencies
# ---------------------------------------------------------------------------

_DEP_FILES: dict[str, tuple[str, str]] = {
    "agent":   ("requirements.txt", "fastapi>=0.110\nuvicorn[standard]>=0.29\nhttpx>=0.27\n# Добавь свой LLM SDK:\n# anthropic>=0.50\n# openai>=1.0\n# litellm>=1.40\n"),
    "fastapi": ("requirements.txt", "fastapi>=0.110\nuvicorn[standard]>=0.29\nmcp>=1.3\nhttpx>=0.27\n"),
    "flask":   ("requirements.txt", "flask>=3.0\ngunicorn>=21.2\nmcp>=1.3\nhttpx>=0.27\n"),
    "node":    ("package.json", """\
{
  "name": "{name}",
  "version": "1.0.0",
  "main": "index.js",
  "scripts": {
    "start": "node index.js"
  },
  "dependencies": {
    "express": "^4.18.0",
    "@modelcontextprotocol/sdk": "^1.10.0"
  }
}
"""),
    "go": ("go.mod", "module {name}\n\ngo 1.22\n"),
}

# ---------------------------------------------------------------------------
# graph_client templates — MCP client to graph.pulsetracker.ru
# ---------------------------------------------------------------------------

_GRAPH_CLIENT_PY = '''\
"""graph_client.py — клиент для инструментов graph.pulsetracker.ru через MCP.

Использование в FastAPI (async):
    result = await call_tool_async("tool_name", {"param": "value"})

Использование во Flask (sync):
    result = call_tool("tool_name", {"param": "value"})

Env vars (задаются при деплое автоматически):
  GRAPH_MCP_URL      -- адрес MCP сервера
  GRAPH_BEARER_TOKEN -- Bearer токен
"""
from __future__ import annotations
import asyncio
import os
from typing import Any

from mcp import ClientSession
from mcp.client.streamable_http import streamablehttp_client

GRAPH_MCP_URL      = os.getenv("GRAPH_MCP_URL",      "https://graph.pulsetracker.ru/mcp")
GRAPH_BEARER_TOKEN = os.getenv("GRAPH_BEARER_TOKEN",  "")


def _headers() -> dict:
    return {"Authorization": f"Bearer {GRAPH_BEARER_TOKEN}"} if GRAPH_BEARER_TOKEN else {}


async def call_tool_async(tool_name: str, arguments: dict[str, Any] = {}) -> str:
    """Вызвать инструмент (async -- для FastAPI)."""
    async with streamablehttp_client(GRAPH_MCP_URL, headers=_headers()) as (r, w, _):
        async with ClientSession(r, w) as session:
            await session.initialize()
            result = await session.call_tool(tool_name, arguments)
            return result.content[0].text if result.content else ""


def call_tool(tool_name: str, arguments: dict[str, Any] = {}) -> str:
    """Вызвать инструмент (sync -- для Flask)."""
    return asyncio.run(call_tool_async(tool_name, arguments))


async def list_tools_async() -> list[dict]:
    """Список доступных инструментов на MCP сервере."""
    async with streamablehttp_client(GRAPH_MCP_URL, headers=_headers()) as (r, w, _):
        async with ClientSession(r, w) as session:
            await session.initialize()
            resp = await session.list_tools()
            return [{"name": t.name, "description": t.description} for t in resp.tools]
'''

_GRAPH_CLIENT_JS = '''\
/**
 * graph_client.js -- клиент для graph.pulsetracker.ru через MCP.
 *
 * Использование:
 *   const { callTool, listTools } = require('./graph_client');
 *   const result = await callTool('tool_name', { param: 'value' });
 *
 * Env vars (задаются при деплое автоматически):
 *   GRAPH_MCP_URL      -- адрес MCP сервера
 *   GRAPH_BEARER_TOKEN -- Bearer токен
 */
const { Client } = require('@modelcontextprotocol/sdk/client/index.js');
const { StreamableHTTPClientTransport } = require('@modelcontextprotocol/sdk/client/streamableHttp.js');

const GRAPH_MCP_URL      = process.env.GRAPH_MCP_URL      || 'https://graph.pulsetracker.ru/mcp';
const GRAPH_BEARER_TOKEN = process.env.GRAPH_BEARER_TOKEN || '';

function _headers() {
  return GRAPH_BEARER_TOKEN ? { Authorization: `Bearer ${GRAPH_BEARER_TOKEN}` } : {};
}

async function _connect() {
  const client = new Client({ name: '{name}', version: '1.0' });
  const transport = new StreamableHTTPClientTransport(
    new URL(GRAPH_MCP_URL),
    { requestInit: { headers: _headers() } },
  );
  await client.connect(transport);
  return client;
}

/**
 * Вызвать инструмент на MCP сервере.
 * @param {string} toolName
 * @param {object} args
 * @returns {Promise<string>}
 */
async function callTool(toolName, args = {}) {
  const client = await _connect();
  try {
    const result = await client.callTool({ name: toolName, arguments: args });
    return result.content?.[0]?.text ?? '';
  } finally {
    await client.close();
  }
}

/**
 * Список доступных инструментов.
 * @returns {Promise<Array<{name: string, description: string}>>}
 */
async function listTools() {
  const client = await _connect();
  try {
    const result = await client.listTools();
    return result.tools.map(t => ({ name: t.name, description: t.description }));
  } finally {
    await client.close();
  }
}

module.exports = { callTool, listTools };
'''

_GRAPH_CLIENT_GO = '''\
// graph_client.go -- клиент для graph.pulsetracker.ru через MCP (Streamable HTTP).
//
// Использование:
//
//	text, err := CallTool("tool_name", map[string]any{"param": "value"})
//
// Env vars (задаются при деплое автоматически):
//
//	GRAPH_MCP_URL      -- адрес MCP сервера
//	GRAPH_BEARER_TOKEN -- Bearer токен
package main

import (
\t"bytes"
\t"encoding/json"
\t"fmt"
\t"io"
\t"net/http"
\t"os"
\t"time"
)

var (
\tgraphMCPURL      = getenvOr("GRAPH_MCP_URL", "https://graph.pulsetracker.ru/mcp")
\tgraphBearerToken = os.Getenv("GRAPH_BEARER_TOKEN")
\tgraphHTTPClient  = &http.Client{Timeout: 30 * time.Second}
)

type mcpEnvelope struct {
\tJSONRPC string `json:"jsonrpc"`
\tID      int    `json:"id"`
\tMethod  string `json:"method"`
\tParams  any    `json:"params,omitempty"`
}

type mcpReply struct {
\tResult json.RawMessage `json:"result,omitempty"`
\tError  *struct {
\t\tCode    int    `json:"code"`
\t\tMessage string `json:"message"`
\t} `json:"error,omitempty"`
}

func graphPost(sessionID string, env mcpEnvelope) (mcpReply, string, error) {
\tbody, _ := json.Marshal(env)
\treq, _ := http.NewRequest("POST", graphMCPURL, bytes.NewReader(body))
\treq.Header.Set("Content-Type", "application/json")
\treq.Header.Set("Accept", "application/json")
\tif graphBearerToken != "" {
\t\treq.Header.Set("Authorization", "Bearer "+graphBearerToken)
\t}
\tif sessionID != "" {
\t\treq.Header.Set("Mcp-Session-Id", sessionID)
\t}
\tresp, err := graphHTTPClient.Do(req)
\tif err != nil {
\t\treturn mcpReply{}, "", err
\t}
\tdefer resp.Body.Close()
\tnewSession := resp.Header.Get("Mcp-Session-Id")
\traw, _ := io.ReadAll(resp.Body)
\tvar reply mcpReply
\tif err := json.Unmarshal(raw, &reply); err != nil {
\t\treturn mcpReply{}, newSession, fmt.Errorf("MCP parse: %w", err)
\t}
\tif reply.Error != nil {
\t\treturn reply, newSession, fmt.Errorf("MCP %d: %s", reply.Error.Code, reply.Error.Message)
\t}
\treturn reply, newSession, nil
}

// CallTool вызывает инструмент на MCP сервере и возвращает текстовый результат.
func CallTool(toolName string, arguments map[string]any) (string, error) {
\t_, sessionID, err := graphPost("", mcpEnvelope{
\t\tJSONRPC: "2.0", ID: 1, Method: "initialize",
\t\tParams: map[string]any{
\t\t\t"protocolVersion": "2025-03-26",
\t\t\t"capabilities":    map[string]any{},
\t\t\t"clientInfo":      map[string]any{"name": "{name}", "version": "1.0"},
\t\t},
\t})
\tif err != nil {
\t\treturn "", fmt.Errorf("MCP init: %w", err)
\t}
\treply, _, err := graphPost(sessionID, mcpEnvelope{
\t\tJSONRPC: "2.0", ID: 2, Method: "tools/call",
\t\tParams:  map[string]any{"name": toolName, "arguments": arguments},
\t})
\tif err != nil {
\t\treturn "", err
\t}
\tvar out struct {
\t\tContent []struct {
\t\t\tType string `json:"type"`
\t\t\tText string `json:"text"`
\t\t} `json:"content"`
\t}
\tif err := json.Unmarshal(reply.Result, &out); err != nil {
\t\treturn string(reply.Result), nil
\t}
\tfor _, c := range out.Content {
\t\tif c.Type == "text" {
\t\t\treturn c.Text, nil
\t\t}
\t}
\treturn "", nil
}

func getenvOr(key, def string) string {
\tif v := os.Getenv(key); v != "" {
\t\treturn v
\t}
\treturn def
}
'''

_CLIENT_EXAMPLES = {
    "fastapi": """\
from graph_client import call_tool_async

# FastAPI (async):
result = await call_tool_async("clickhouse_query", {"sql": "SELECT count() FROM events"})
""",
    "flask": """\
from graph_client import call_tool

# Flask (sync):
result = call_tool("clickhouse_query", {"sql": "SELECT count() FROM events"})
""",
    "node": """\
const { callTool } = require('./graph_client');

const result = await callTool('clickhouse_query', { sql: 'SELECT count() FROM events' });
""",
    "go": """\
text, err := CallTool("clickhouse_query", map[string]any{"sql": "SELECT count() FROM events"})
""",
    "agent": "# Агент получает тулзы автоматически через MCP при каждом запросе к POST /chat",
}

_CLIENT_FILES = {
    "fastapi": "graph_client.py",
    "flask":   "graph_client.py",
    "node":    "graph_client.js",
    "go":      "graph_client.go",
    "agent":   "",
}

_CLIENT_TEMPLATES = {
    "fastapi": _GRAPH_CLIENT_PY,
    "flask":   _GRAPH_CLIENT_PY,
    "node":    _GRAPH_CLIENT_JS,
    "go":      _GRAPH_CLIENT_GO,
    "agent":   "",
}

_DOCKERIGNORE = """\
.env
.env.*
*.env
.git
.gitignore
__pycache__
*.pyc
*.pyo
node_modules
.DS_Store
*.log
*.key
*.pem
*.p12
*.pfx
id_rsa
id_ed25519
"""

_README = """\
# {name}

Сервис на **{project_type}**, готов к деплою на PulseHub.

## Структура проекта

- `{main_file}` --- точка входа, уже содержит обязательный `GET /health`
- `{dep_file}` --- зависимости
- `{client_file}` --- клиент для вызова инструментов через `graph.pulsetracker.ru/mcp`
- `.dockerignore` --- исключения для Docker образа

## Правила для деплоя (обязательно)

1. **`GET /health`** должен возвращать HTTP 200
   PulseHub проверяет его после деплоя. Не ответит за 60 сек --- откат.

2. Сервис слушает на `0.0.0.0:{port}` (или читает порт из `$PORT`)

3. Зависимости прописаны в `{dep_file}`

## Доступ к данным через MCP

Используй `{client_file}` для вызова инструментов `graph.pulsetracker.ru/mcp`:

```
{client_example}
```

Переменные окружения (задаются при деплое автоматически):
- `GRAPH_MCP_URL` --- адрес MCP сервера
- `GRAPH_BEARER_TOKEN` --- Bearer токен

## Деплой

Когда бизнес-логика готова --- скажи агенту:

```
задеплой сервис как {name}
```
"""


# ---------------------------------------------------------------------------
# Main function
# ---------------------------------------------------------------------------

def init_project(
    directory: str,
    name: str,
    project_type: str = "fastapi",
    port: int = 8000,
) -> dict:
    name = name.lower().strip().replace("_", "-").replace(" ", "-")
    if not PROJECT_ID_RE.match(name):
        raise ValueError(
            f"Недопустимое имя '{name}'. "
            "Только строчные буквы, цифры, дефис. Длина 3-52 символа."
        )

    if project_type not in _MAIN_FILES:
        project_type = "fastapi"

    target = Path(directory).resolve() / name
    if target.exists():
        existing = list(target.iterdir())
        if existing:
            raise ValueError(
                f"Директория '{target}' уже существует и не пустая. "
                "Укажи другое имя проекта."
            )
    target.mkdir(parents=True, exist_ok=True)

    created: list[str] = []

    # Entry point
    main_name, main_tpl = _MAIN_FILES[project_type]
    (target / main_name).write_text(_render(main_tpl, name, port), encoding="utf-8")
    created.append(main_name)

    # Dependencies
    dep_name, dep_tpl = _DEP_FILES[project_type]
    (target / dep_name).write_text(_render(dep_tpl, name, port), encoding="utf-8")
    created.append(dep_name)

    # graph_client — skip for agent (has MCP built into main.py directly)
    client_name = _CLIENT_FILES[project_type]
    if client_name:
        client_src = _render(_CLIENT_TEMPLATES[project_type], name, port)
        (target / client_name).write_text(client_src, encoding="utf-8")
        created.append(client_name)

    # .dockerignore
    (target / ".dockerignore").write_text(_DOCKERIGNORE, encoding="utf-8")
    created.append(".dockerignore")

    # README
    if project_type == "agent":
        readme = _render(_README_AGENT, name, port)
    else:
        readme = _render(
            _README
                .replace("{main_file}", main_name)
                .replace("{dep_file}", dep_name)
                .replace("{client_file}", client_name)
                .replace("{client_example}", _CLIENT_EXAMPLES[project_type])
                .replace("{project_type}", project_type),
            name, port,
        )
    (target / "README.md").write_text(readme, encoding="utf-8")
    created.append("README.md")

    return {
        "path": str(target),
        "name": name,
        "project_type": project_type,
        "port": port,
        "created_files": created,
        "main_file": main_name,
        "dep_file": dep_name,
        "client_file": client_name,
    }

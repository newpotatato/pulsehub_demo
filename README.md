# PulseHub

**Платформа для создания и деплоя AI-агентов.** Менеджер описывает задачу словами в терминале — платформа генерирует код агента, собирает Docker-образ и деплоит его в изолированный контейнер с blue/green переключением.

## Как это работает

```
$ ./pulse.ps1          # или ./pulse.sh на Linux/Mac

=== PulseHub CLI ===
Оркестратор: gpt. /help для списка команд.

> создай агента для классификации обращений в поддержку и задеплой в preview

  🔧 init_agent({"name": "support-classifier"})
  🔧 generate_code({"name": "support-classifier", "description": "...", "codegen_engine": "gpt", "runtime_engine": "gpt"})
  🔧 deploy_agent({"name": "support-classifier", "mode": "preview"})
    📦 Проект: support-classifier (preview)
    🔨 docker build...
    ✅ Образ собран
    📤 docker push...
    🚀 Деплой (preview)...
    ✅ Preview: http://localhost:12019

Агент задеплоен. Для теста: "протестируй support-classifier с сообщением ..."
```

Один запрос на естественном языке → LLM-оркестратор вызывает нужные функции платформы → агент в воздухе.

## Архитектура

```
Менеджер (terminal)
    └── CLI REPL (cli/)
         ├── Оркестратор (Claude/GPT) — понимает задачу, решает что вызвать
         └── core.py — прямые вызовы платформенных сервисов

Платформа (Docker)
    ├── Deploy Service (:8090)  — build / push / blue-green deploy / secrets
    ├── Tool Proxy (:8080)      — MCP-инструменты: данные ClickHouse, деплой, метрики
    ├── MCP Adapter             — ABAC-авторизация, маршрутизация MCP-запросов
    ├── Docker Registry (:5000) — хранение образов агентов
    ├── Traefik                 — маршрутизация {name}.pulsetracker.ru → контейнер
    ├── Loki + Grafana          — централизованные логи агентов
    └── cAdvisor                — метрики CPU/RAM каждого контейнера

Задеплоенный агент (контейнер)
    ├── POST /chat              — принимает запрос, запускает LLM-цикл
    ├── GET  /health            — health check (обязателен, иначе автоматический rollback)
    └── MCP-клиент → Tool Proxy → ClickHouse, история деплоев, похожие проекты
```

## Что умеет CLI

| Что сказать | Что произойдёт |
|---|---|
| «создай агента X и задеплой» | `init_agent` → `generate_code` → `deploy_agent` |
| «покажи статус X» | `get_status` — running/healthy/stopped |
| «покажи логи X» | `get_logs` — последние N строк из Loki |
| «протестируй X с сообщением "..."» | `test_chat` — POST /chat на живой контейнер |
| «список всех проектов» | `list_projects` — все агенты с портами и статусами |
| «покажи метрики X» | `get_metrics` — CPU/RAM/network из cAdvisor |
| «найди похожие на X» | `get_similar` — векторный поиск по стеку и паттернам |

## Безопасность

- Кодогенерирующая модель **не имеет доступа к инструментам платформы** — видит только статичный каталог тулзов как текст, чтобы написать правильный код. `GRAPH_BEARER_TOKEN` отсутствует в памяти CLI-процесса полностью.
- Каждый агент работает в **изолированном контейнере**; токен для доступа к данным инжектируется Deploy Service'ом при деплое и недоступен снаружи.
- Развёрнутые агенты получают только свои секреты (write-only, прочитать нельзя).

## Быстрый старт (локально)

**Требования:** Docker Desktop, Python 3.11+

```bash
# 1. Поднять инфраструктуру
.\dev.ps1          # Windows
# ./dev.sh         # Linux/Mac

# 2. Добавить GRAPH_BEARER_TOKEN в infra/.env (токен для доступа к данным платформы)

# 3. Запустить CLI
.\pulse.ps1        # Windows
# ./pulse.sh       # Linux/Mac
```

При первом запуске `pulse.ps1/pulse.sh` автоматически создаёт Python venv и ставит зависимости.

### Настройка ключа (один раз)

При первом запуске CLI спросит ключ провайдера, или добавь вручную:

```
/key openai sk-proj-...
/key anthropic sk-ant-...
```

Ключи сохраняются локально в `cli/settings.json` (в `.gitignore`).

## Структура репозитория

```
cli/                — CLI REPL (pulse_cli.py) + бизнес-логика (core.py)
services/
  deploy_service/   — HTTP API: build, push, blue/green deploy, secrets, metrics
  mcp_adapter/      — MCP-сервер: ABAC-авторизация, инструменты для Claude/Cursor/VS Code
  tool_proxy/       — HTTP-прокси для MCP-инструментов (данные, деплой, аналитика)
infra/              — docker-compose, Traefik, Loki, Grafana, cAdvisor конфиги
tasks-agent/        — пример задеплоенного агента (OpenAI + MCP)
wiki/               — детальная документация архитектуры
console/            — веб-версия (legacy, заменена CLI)
```

## MCP-интеграция с AI-редакторами

Помимо CLI, платформа подключается как MCP-сервер в Claude Code, Cursor, VS Code, Windsurf — `dev.ps1` автоматически записывает конфиги во все найденные редакторы.

```bash
.\dev.ps1   # → .mcp.json, .cursor/mcp.json, .vscode/mcp.json, .windsurf/mcp.json
```

После этого `deploy_auto`, `deploy__logs`, `project__similar` и другие инструменты доступны прямо в чате с ИИ-ассистентом.

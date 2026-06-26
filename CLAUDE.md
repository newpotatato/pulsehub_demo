# PulseHub — инструкции для Claude Code

## Что это

PulseHub — платформа для быстрого создания и деплоя AI-агентов.
Ты (Claude Code) занимаешься **только кодом и деплоем** через MCP-инструменты `pulse`.
Данные и внешние тулзы живут в задеплоенных контейнерах — ты их не видишь напрямую.

## Обязательный порядок работы

1. **`project_init`** — создаёт папку проекта с `/health` endpoint и зависимостями
2. **Пишешь бизнес-логику** в сгенерированный main-файл
3. **`deploy_preview`** — деплоишь в preview-слот для проверки (не трогает прод)
4. **`deploy_auto`** — деплоишь в продакшен (blue/green, zero downtime)

> Не пиши код до `project_init` — он создаёт структуру с `/health`, без которого деплой невозможен.

## MCP-инструменты (сервер `pulse`)

### Инициализация и деплой

| Инструмент | Уровень | Что делает |
|---|---|---|
| `project_init` | confidential | Создаёт стартовый проект (FastAPI/Flask/Node/Go/agent) |
| `deploy_auto` | restricted | build → push → blue/green deploy → health check → rollback |
| `deploy_preview` | restricted | build → push → preview слот (не затрагивает прод) |
| `deploy__createDomain` | confidential | Резервирует субдомен |
| `deploy__push` | restricted | Деплоит образ (с blue/green) |
| `deploy__rollback` | restricted | Откат на предыдущую версию |

### Мониторинг

| Инструмент | Уровень | Что делает |
|---|---|---|
| `deploy__status` | confidential | Статус контейнера: running/healthy/stopped/oom_killed |
| `deploy__logs` | confidential | Последние N строк логов (параметры: project_id, tail, slot) |
| `deploy__metrics` | confidential | CPU, RAM, network I/O из docker stats |
| `deploy__history` | confidential | История деплоев с timestamp, image tag, статусом |

### Секреты

| Инструмент | Уровень | Что делает |
|---|---|---|
| `deploy__set_secret` | confidential | Сохраняет env-переменную (инжектируется при следующем деплое) |
| `deploy__list_secrets` | confidential | Список имён секретов (без значений) |

### Понимание кодовой базы

| Инструмент | Уровень | Что делает |
|---|---|---|
| `project__ask` | confidential | Ищет релевантный код в локальной папке, возвращает контекст |
| `project__similar` | confidential | Находит похожие проекты по стеку и паттернам данных |
| `platform__clusters` | restricted | Все кластеры похожих проектов на платформе (admin) |

## Требования к любому сервису

- `GET /health` → HTTP 200 (обязательно, иначе деплой откатится через 60 сек)
- Сервис слушает на `0.0.0.0:PORT`
- Зависимости в `requirements.txt` / `package.json` / `go.mod`

## Типы проектов (project_init)

| Тип | Технология | Порт по умолчанию |
|---|---|---|
| `fastapi` | Python FastAPI + uvicorn | 8000 |
| `flask` | Python Flask + gunicorn | 8000 |
| `node` | Node.js + Express | 3000 |
| `go` | Go HTTP server | 8080 |
| `agent` | FastAPI + MCP-клиент для graph.pulsetracker.ru | 8000 |

## Агенты типа `agent`

При `project_type=agent` создаётся LLM-агент с:
- `POST /chat` — принимает `{"message": "..."}`, запускает агентный цикл
- `GET /health` — статус

Env vars задаются при деплое автоматически:
- `GRAPH_MCP_URL` — адрес MCP сервера с данными (`https://graph.pulsetracker.ru/mcp`)
- `GRAPH_BEARER_TOKEN` — токен для MCP сервера
- `ANTHROPIC_API_KEY` / `OPENAI_API_KEY` — ключи LLM-провайдера

## Секреты проекта

Секреты — переменные которые не хочешь хардкодить в коде (API ключи, строки подключения к БД):

```
deploy__set_secret("email-agent", "GMAIL_API_KEY", "AIza...")
deploy__set_secret("email-agent", "DATABASE_URL", "postgresql://...")
```

Секреты инжектируются в контейнер при следующем `deploy_auto`. Значения **write-only** — прочитать нельзя.

## Полный пример (агент для анализа писем)

```
1. project_init(name="email-agent", project_type="agent")
2. [пишешь логику в email-agent/main.py]
3. deploy__set_secret("email-agent", "GMAIL_API_KEY", "...")
4. deploy_preview(name="email-agent")   → email-agent-preview.pulsetracker.ru
5. [тестируешь preview]
6. deploy_auto(name="email-agent")      → email-agent.pulsetracker.ru
7. deploy__logs("email-agent")          → смотришь логи если что-то пошло не так
8. deploy__metrics("email-agent")       → проверяешь потребление ресурсов
9. project__similar("email-agent")      → находишь похожие проекты для референса
```

## Инфраструктура (локальная разработка)

| Сервис | URL |
|---|---|
| Docker Registry | `localhost:5000` |
| Tool Proxy | `localhost:8080` |
| Deploy Service | `localhost:8090` |
| Traefik dashboard | `localhost:8888` |
| Grafana | `localhost:3000` |
| Loki | `localhost:3100` |
| cAdvisor | `localhost:8082` |

Запуск: `.\dev.ps1` (Windows) / `./dev.sh` (Linux/Mac)

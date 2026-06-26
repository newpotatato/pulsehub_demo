# PulseHub

Пользователь отправляет код — платформа собирает образ, запускает сервис, возвращает URL. Docker на клиенте не нужен.

---

## Два способа взаимодействия


```
Claude Code                          CLI (pulse)
───────────                          ───────────
project_init → пишешь код            pulse ./my-bot
deploy_auto → Docker build локально  нормализует код: синтаксис,
           → push в реестр           /health, зависимости
           → POST /deploy/push        → POST /deploy/build
                │                            │
                └────────────────────────────┘
                                     │
                              Deploy Service
                          
```

**Разница принципиальная:**
- `deploy_auto` (Claude Code) — Docker билд происходит **на твоей машине**, нужен локальный Docker
- `POST /deploy/build` (CLI) — файлы улетают на сервер, Docker билд происходит **там**

---

## Deploy Service — что внутри

Это FastAPI-сервис на `:8090`. Все операции через него.

### Деплой

| Эндпоинт | Что делает |
|---|---|
| `POST /deploy/build` | Принимает `{project_id, files: {имя: контент}, port}` → билдит образ → деплоит |
| `POST /deploy/push` | Принимает готовый `image_tag` → деплоит (используется `deploy_auto` после локального билда) |
| `POST /deploy/rollback/{id}` | Откат на предыдущий образ из истории |

### Мониторинг

| Эндпоинт | Что возвращает |
|---|---|
| `GET /deploy/status/{id}` | `running` / `healthy` / `stopped` / `oom_killed` |
| `GET /deploy/logs/{id}?tail=N` | Последние N строк stdout контейнера |
| `GET /deploy/metrics/{id}` | CPU %, RAM MB, network I/O |
| `GET /deploy/history/{id}` | История деплоев: timestamp, image tag, статус |
| `GET /deploy/slots/{id}` | Что сейчас в blue-слоте, что в green |

### Проекты и секреты

| Эндпоинт | Что делает |
|---|---|
| `GET /deploy/projects` | Список всех проектов с их статусом |
| `DELETE /deploy/projects/{id}` | Удалить проект и все его контейнеры |
| `POST /deploy/secrets/{id}` | Сохранить env-переменную (write-only) |
| `GET /deploy/secrets/{id}` | Список имён переменных (без значений) |
| `DELETE /deploy/secrets/{id}/{key}` | Удалить переменную |

### Похожие проекты

| Эндпоинт | Что делает |
|---|---|
| `GET /deploy/similar/{id}` | Проекты с похожим стеком и паттернами данных (Jaccard по тегам) |
| `GET /deploy/clusters` | Все кластеры похожих проектов на платформе (admin) |

---

## MCP Adapter — инструменты для вайбкодилок

MCP Adapter (`services/mcp_adapter/`) — прослойка между вайбкод-моделями и Deploy Service. Работает через stdio (стандарт MCP-протокола). Модель вызывает инструменты, адаптер транслирует их в вызовы Deploy Service.

```
Claude Code
    │  MCP-протокол (stdio)
    ▼
MCP Adapter
    │  HTTP
    ▼
Deploy Service :8090
```

### Инструменты (что видит Вайбкод-модель)

| Инструмент | Уровень | Что делает |
|---|---|---|
| `project_init` | confidential | Создаёт локальную структуру проекта с `/health` и зависимостями |
| `deploy_auto` | restricted | Локальный Docker build → push в реестр → деплой через `deploy__push` |
| `deploy__createDomain` | confidential | Резервирует субдомен |
| `deploy__push` | restricted | Деплоит готовый образ |
| `deploy__rollback` | restricted | Откат |
| `deploy__status` | confidential | Статус контейнера |
| `deploy__logs` | confidential | Логи |
| `deploy__metrics` | confidential | CPU / RAM / сеть |
| `deploy__history` | confidential | История деплоев |
| `deploy__set_secret` | confidential | Сохранить env-переменную |
| `deploy__list_secrets` | confidential | Список имён переменных |
| `project__ask` | confidential | Поиск по коду проекта |
| `project__similar` | confidential | Похожие проекты |
| `platform__clusters` | restricted | Все кластеры (admin) |

**Уровни доступа:** `confidential` — стандартный доступ, `restricted` — деструктивные или деплой-операции. Уровень определяется JWT-токеном при запуске адаптера — Claude видит только инструменты своего уровня и ниже.

---

## Что происходит внутри Deploy Service при деплое

```
Получил запрос (build или push)
  │
  ├─ auth: Bearer token
  ├─ reserved names check: api, grafana, deploy… → 422
  ├─ rate limit: 10 деплоев / час / проект
  ├─ code_scanner.scan_files() → блокирует eval/exec/os.system/subprocess(shell=True)/
  │                               ctypes/raw sockets/169.254.169.254
  ├─ удаляет пользовательский Dockerfile (если есть)
  ├─ detect_project_type() → generate_dockerfile()
  ├─ docker build → при ошибке: последние 30 строк лога
  ├─ docker push → реестр (:5000)
  ├─ docker run (--read-only, --cap-drop ALL, --no-new-privileges,
  │              --memory 512m, --cpus 1.0, --pids-limit 128)
  ├─ health check: GET /health каждые 3 сек, таймаут 60 сек
  │    ├─ 200 OK → blue/green swap, старый слот в резерве 10 мин
  │    └─ timeout → удалить новый контейнер, старый продолжает работать
  └─ вернуть {url, port, active_slot}
```

---

## Агенты и Tool Proxy

Задеплоенный агент — это контейнер который при старте получает:
- `GRAPH_MCP_URL` — адрес MCP-сервера с данными
- `GRAPH_BEARER_TOKEN` — токен доступа к данным
- `ANTHROPIC_API_KEY` / `OPENAI_API_KEY` — из секретов проекта

Агент сидит в изолированной сети. Если в коде есть обращения к MCP (`mcp`, `graph`, `tool_proxy`) — `needs_proxy_network()` детектирует это и подключает контейнер к `pultrekker-proxy` сети с доступом к Tool Proxy на `:8080`. Он проксирует вызовы к `graph.pulsetracker.ru/mcp`.


---

## Инфраструктура

Linux-сервер с Docker. Всё поднимается через `docker compose up`.

- Wildcard DNS: `*.pulsetracker.ru → IP`
- DNS API-ключ для автоматического TLS (DNS-01 challenge)
- Ключи LLM-провайдера (нужны для агентов с LLM-логикой)

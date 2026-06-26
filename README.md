# PulseHub

Платформа деплоя AI-агентов и сервисов. Отправляешь код — получаешь HTTPS URL. Docker на клиенте не нужен.

```
pulse ./my-bot  →  https://my-bot.pulsetracker.ru
```

→ [Архитектура](ARCHITECTURE.md) · [Сценарии использования](SCENARIOS.md)

---

## Структура репозитория

```
pulsehub_demo/
├── services/
│   ├── deploy_service/     # Основной сервис: сборка, деплой, blue/green, API
│   ├── mcp_adapter/        # MCP-сервер: инструменты деплоя для Claude Code
│   └── tool_proxy/         # Прокси MCP-вызовов для запущенных агентов
├── pulse_client/           # CLI-клиент (pip install pulsehub)
├── infra/                  # Docker Compose, Traefik, Grafana/Loki конфиги
├── tests/                  # Smoke-тесты
├── scripts/                # Утилиты для настройки
├── dev.sh / dev.ps1        # Запуск локального окружения
├── ARCHITECTURE.md         # Архитектура системы
└── SCENARIOS.md            # Сценарии: свой код и LLM-агент
```

---

## Быстрый старт (локально)

**Linux / macOS**
```bash
./dev.sh
```

**Windows**
```powershell
.\dev.ps1
```

Скрипт:
1. Генерирует API-ключи в `infra/.env`
2. Устанавливает MCP-адаптер
3. Поднимает Docker-сервисы (реестр, Tool Proxy, Deploy Service)
4. Настраивает `.mcp.json` для Claude Code

После этого — открыть Claude Code в этой папке. MCP-инструменты подключаются автоматически.

---

## Использование

### Через CLI

```bash
pip install pulsehub

pulse config --server http://localhost:8090 --token localdev-token
pulse ./my-project
```

### Через Claude Code (MCP)

```
project_init(name="my-bot", project_type="fastapi")
# → пишешь бизнес-логику в my-bot/main.py
deploy_auto(name="my-bot")
# → https://my-bot.pulsetracker.ru
```

---

## Smoke-тесты

```bash
python tests/smoke_test.py                          # локально
python tests/smoke_test.py https://xyz.ngrok.dev    # remote
```

---

## Продакшен

```bash
cp infra/.env.example infra/.env   # заполни домен, ключи
docker compose -f infra/docker-compose.prod.yml up -d
```

Нужно: Linux-сервер с Docker, wildcard DNS (`*.домен → IP`), API-ключ DNS-провайдера для TLS.

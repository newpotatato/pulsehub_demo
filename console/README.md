# PulseHub Console

Демо-панель для нетехнического менеджера: те же реальные действия, что и через MCP/чат с
IDE-агентом, но кнопками. Кнопки бьют напрямую в Deploy Service (:8090) и Tool Proxy (:8080) —
никакого LLM в критическом пути деплоя. Чат внизу справа — read-only бонус (статус/логи/метрики),
сам он не деплоит.

## Запуск

Требуется уже поднятый стек (`../dev.ps1` / `../dev.sh`).

```bash
cd console
pip install -r requirements.txt
uvicorn app:app --host 0.0.0.0 --port 7000
```

Открыть `http://localhost:7000`.

## Сценарий демо

1. Вписать имя проекта → **«Создать проект (agent template)»** — генерирует скелет в `console/workspace/<name>/`
2. **«Deploy Preview»** — build → push → preview-слот, шаги стримятся в реальном времени
3. **«Deploy в прод»** — blue/green деплой того же проекта
4. Кнопки статуса/логов/метрик/истории/похожести — читают реальные данные с Deploy Service
5. Справа — живой audit feed Tool Proxy (iframe на встроенный дашборд) и чат с read-only мини-агентом

## Env

- `console/.env` — `OPENAI_API_KEY`, `OPENAI_MODEL` (для чат-бонуса)
- `../infra/.env` — переиспользуются `PULSE_KEY_DEPLOY`, `REGISTRY_USER`/`REGISTRY_PASSWORD`

# Tool Proxy (tool_proxy_service.py)

← [[00 Индекс]]

Файл `services/tool_proxy/pulse_agent/tool_proxy_service.py`. Маршрутизатор на порту `:8080` между MCP Adapter и Deploy Service.

## Что добавляет

| Функция | Детали |
|---------|--------|
| API key → access level | `PULSE_KEY_READ` → `confidential`, `PULSE_KEY_DEPLOY` → `restricted` |
| Audit log | JSONL-файл, 90 дней. Каждый вызов: timestamp, tool, user_id, результат |
| Rate limit | 120 вызовов/мин на одного пользователя |
| Retry | Автоматический retry при 5xx от Deploy Service |

## Тройной маршрут (по факту в server.py)

Не все инструменты идут через Tool Proxy — это важно понимать для аудита и безопасности.

| Маршрут | Инструменты | Комментарий |
|---------|-------------|-------------|
| Локально, без сети | `project_init`, `project__ask` | Работают с файлами на диске разработчика — ни Tool Proxy, ни Deploy Service не задействованы |
| `M → Tool Proxy (:8080) → DS` | `deploy_auto`, `deploy_preview` (внутри дёргают `deploy.createDomain` / `deploy.push`), `deploy__createDomain`, `deploy__push`, `deploy__rollback`, `deploy__status` | Только эти вызовы попадают в audit log и считаются в rate limit |
| `M → DS напрямую` (минуя Tool Proxy) | `deploy__logs`, `deploy__history`, `deploy__metrics`, `deploy__set_secret`, `deploy__list_secrets`, `project__similar`, `platform__clusters` | Используют `PULSE_DEPLOY_SERVICE_URL` напрямую — audit log и rate limit Tool Proxy их не видят |

> Мониторинг, секреты и поиск похожих проектов идут напрямую к Deploy Service. Их единственная защита — `PULSE_SERVICE_TOKEN` на самом Deploy Service (если задан), без ABAC-проверки Tool Proxy. Это осознанный пробел, см. [[17 Известные проблемы и упрощения]].

## Связанные заметки

- [[03 ABAC и JWT]]
- [[04 MCP инструменты]]
- [[06 Deploy Service]]

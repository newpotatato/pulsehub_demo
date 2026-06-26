# Уровни доступа (ABAC) и JWT

← [[00 Индекс]]

## Три уровня

Строго по возрастанию — каждый следующий включает всё что есть на предыдущем.

| Уровень | Порядок | Скоупы | Назначение |
|---------|---------|--------|------------|
| `public_internal` | 1 | `read` | только чтение данных |
| `confidential` | 2 | `read`, `write` | разработка и мониторинг |
| `restricted` | 3 | `read`, `write`, `deploy` | деплой и администрирование |

## Как задаётся уровень

- **Dev-режим** — `PULSE_ACCESS_LABEL` в `.mcp.json`. По умолчанию `restricted` (в разработке доступно всё).
- **JWT-режим** — уровень читается из поля `roles` в JWT-токене:

| Роли в токене | Уровень |
|--------------|---------|
| `deployer`, `admin`, `restricted` | `restricted` |
| `manager`, `analyst`, `confidential` | `confidential` |
| всё остальное | `public_internal` |

## JWT и проверка подписи (`abac_jwt.py`)

Файл `services/mcp_adapter/abac_jwt.py`.

**Два режима:**

1. **Env-режим** (`build_access_context_from_env`) — уровень доступа читается из переменных окружения. Используется в dev и stdio-транспорте.
2. **JWT-режим** (`build_access_context_from_jwt`) — парсится JWT-токен из переменной `PULSE_JWT_TOKEN`. Уровень определяется по полю `roles` в payload.

**Проверка подписи:**

Если `PULSE_JWT_SECRET` установлен — проверяется HMAC-SHA256 подпись (алгоритм HS256):

```python
signing_input = f"{header}.{payload}".encode()
actual_sig = hmac.new(secret.encode(), signing_input, hashlib.sha256).digest()
# константное сравнение против timing attacks
return hmac.compare_digest(expected_sig, actual_sig)
```

Если `PULSE_JWT_SECRET` не установлен — подпись не проверяется (полагаемся на gateway).

**AccessContext, который строится из JWT:**

| Поле | Источник в JWT |
|------|----------------|
| `subject_id` | `sub` |
| `tenant_id` | `tenant_id` или `tenant` |
| `access_label_max` | из `roles` через маппинг |
| `project_ids` | `project_ids` |
| `site_ids` | `site_ids` |

## Связанные заметки

- [[05 Tool Proxy]] — там добавляется второй слой проверки через API key
- [[04 MCP инструменты]] — какой уровень нужен для каждого тулза

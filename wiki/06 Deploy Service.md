# Deploy Service (main.py)

← [[00 Индекс]]

Файл `services/deploy_service/deploy_service/main.py`. FastAPI-сервис на порту `:8090`.

## Аутентификация

Если `DEPLOY_SERVICE_TOKEN` установлен — все запросы проверяются через `Authorization: Bearer`. Без токена — всё принимается (dev-режим).

## Rate limiting

Не более 10 деплоев в час на один `project_id`. Хранится в памяти (`defaultdict[str, list[float]]`), сбрасывается при рестарте.

## Endpoints

| Метод | Путь | Описание |
|-------|------|----------|
| `GET` | `/health` | Проверка живости сервиса |
| `POST` | `/deploy/create` | Зарезервировать субдомен, записать в registry |
| `POST` | `/deploy/push` | Запустить контейнер (blue/green или preview) |
| `POST` | `/deploy/update` | Обновить до нового image tag (alias push) |
| `POST` | `/deploy/rollback/{project_id}` | Откат на предыдущую версию |
| `GET` | `/deploy/status/{project_id}` | Статус контейнера |
| `GET` | `/deploy/logs/{project_id}` | Логи контейнера |
| `GET` | `/deploy/history/{project_id}` | История деплоев |
| `GET` | `/deploy/slots/{project_id}` | Информация о blue/green слотах |
| `GET` | `/deploy/projects` | Список всех проектов |
| `DELETE` | `/deploy/projects/{project_id}` | Удалить проект и все контейнеры |
| `POST` | `/deploy/secrets/{project_id}` | Сохранить секрет |
| `GET` | `/deploy/secrets/{project_id}` | Список имён секретов |
| `DELETE` | `/deploy/secrets/{project_id}/{key}` | Удалить секрет |
| `GET` | `/deploy/metrics/{project_id}` | Метрики контейнера |
| `GET` | `/deploy/similar/{project_id}` | Похожие проекты |
| `GET` | `/deploy/clusters` | Все кластеры проектов |
| `POST` | `/deploy/similarity/data_access` | Записать факт обращения к таблице данных (вспомогательный сигнал для `data_sim`) |

## Blue/Green деплой

Центральный механизм обновлений. Обеспечивает zero downtime и мгновенный откат.

**Слоты:**

| Слот | Имя контейнера | Роль |
|------|----------------|------|
| `blue` | `pultrekker-{id}-blue` | обычно текущая версия |
| `green` | `pultrekker-{id}-green` | обычно новая версия |
| `preview` | `pultrekker-{id}-preview` | изолированный preview, не затрагивает прод |

**Последовательность деплоя:**

```
1. pull нового образа
2. Остановить предыдущий {next_slot} если он был
3. Запустить {next_slot} на свободном порту
4. Ждать GET /health → 200 до 60 сек (интервал 3 сек)
5. Если health check провален:
     → stop_and_remove({next_slot})
     → записать статус "failed" в историю
     → вернуть HTTP 502
6. Если health check прошёл:
     → переключить Traefik labels / nginx на новый порт
     → обновить active_slot в registry
     → записать статус "success" в историю
     → запустить таймер 600 сек: через 10 минут убить {old_slot}
7. Записать fingerprint для кластеризации
```

**Логика откатa:**

```
Если {standby_slot} ещё работает (горячий резерв):
    → переключить трафик обратно — мгновенно, без пересборки
    → старый active убить через 30 сек

Если горячий резерв уже убит:
    → смотрим deploy_history: последний успешный деплой
    → docker pull предыдущего image_tag
    → запустить, health check, переключить
```

## Preview-деплой

Запускается через `POST /deploy/push?preview=true` (или MCP-тулз `deploy_preview`).

**Отличия от продового деплоя:**
- Отдельный слот `preview`, не трогает `blue` и `green`
- Traefik host: `{name}-preview.pulsetracker.ru`
- Выделяется отдельный порт из `preview_port` в registry
- При следующем preview-деплое предыдущий preview-контейнер сначала останавливается

**Жизненный цикл preview:**

```
deploy_preview("email-agent")
  → email-agent-preview.pulsetracker.ru (отдельный контейнер)
  → прод продолжает работать без изменений

[пользователь тестирует]

deploy_auto("email-agent")
  → blue/green swap на email-agent.pulsetracker.ru
  → preview можно оставить или удалить вручную
```

## Связанные заметки

- [[07 Docker Manager]] — как именно запускаются контейнеры
- [[08 Хранилища данных]] — registry, secrets, history
- [[05 Tool Proxy]] — через что идут вызовы к этому сервису

# Управление контейнерами (docker_manager.py)

← [[00 Индекс]]

Файл `services/deploy_service/deploy_service/docker_manager.py`.

## Именование

```python
def container_name(project_id: str, slot: str = "") -> str:
    if slot:
        return f"pultrekker-{project_id}-{slot}"   # pultrekker-email-agent-blue
    return f"pultrekker-{project_id}"               # legacy / single-slot
```

## Сеть

Каждый проект получает отдельную `--internal` Docker-сеть `pultrekker-{project_id}`.

`--internal` означает: нет исходящего интернета из контейнера. Наружу только через `proxy network`, куда контейнер подключается вторым адаптером (`docker network connect`).

```
pultrekker-email-agent (internal) ←→ контейнер ←→ pultrekker-proxy (с выходом)
```

## Ресурсные лимиты

| Параметр | Значение | Зачем |
|----------|----------|-------|
| `--memory 512m` | 512 MB | один агент не кладёт сервер |
| `--memory-swap 512m` | = memory (swap = 0) | предсказуемое поведение при OOM |
| `--cpus 1.0` | 1 ядро | честный раздел CPU |
| `--pids-limit 128` | 128 процессов | форк-бомба невозможна |

## Флаги безопасности

| Флаг | Что даёт |
|------|----------|
| `--cap-drop ALL` | удаляем все Linux capabilities |
| `--cap-add NET_BIND_SERVICE` | разрешаем только слушать порт |
| `--security-opt no-new-privileges` | процесс не может получить больше прав через SUID |
| `--read-only` | файловая система только для чтения |
| `--tmpfs /tmp:size=64m,noexec,nosuid` | единственная writeable директория, без исполнения бинарей |
| `--tmpfs /var/tmp:size=32m,noexec,nosuid` | то же для /var/tmp |
| `--ipc private` | изолированное IPC-пространство |
| `-p 127.0.0.1:{port}:{port}` | порт только на localhost (dev) или через Traefik (prod) |

## Loki log driver

Если `LOKI_URL` установлен — все контейнеры запускаются с:

```
--log-driver loki
--log-opt loki-url={LOKI_URL}/loki/api/v1/push
--log-opt loki-external-labels=project={project_id},container={container_name}
--log-opt mode=non-blocking
--log-opt max-buffer-size=4m
```

Логи автоматически попадают в Loki — никакого sidecar, никакого агента внутри контейнера.

**Зачем `mode=non-blocking` (добавлено 2026-06-18, после реального бага):** по умолчанию Docker logging-драйверы блокирующие — если Loki недоступен, `docker stop`/`rm`/`kill` контейнера **виснет навсегда**, пока не достучится. Проверено эмпирически: словил живое зависание именно так. С `non-blocking` + `max-buffer-size` логи буферизуются в памяти и теряются при переполнении буфера, если Loki недоступен, но операции с контейнером (а значит — деплои, роллбэки, blue/green teardown) никогда не блокируются. Подробности и контекст бага — [[11 Инфраструктура Traefik Loki Grafana]].

## Traefik labels

В продакшен-режиме (`traefik_host` задан) добавляются labels:

```
traefik.enable=true
traefik.http.routers.{svc}.rule=Host(`{name}.pulsetracker.ru`)
traefik.http.routers.{svc}.entrypoints=websecure
traefik.http.routers.{svc}.tls=true
traefik.http.services.{svc}.loadbalancer.server.port={container_port}
```

Без своего `certresolver` — домен покрывается общим wildcard-сертификатом `*.pulsetracker.ru`, который Traefik получает один раз через DNS-01 (см. [[11 Инфраструктура Traefik Loki Grafana]]). `tls=true` просто включает TLS на роутере; конкретный сертификат Traefik подбирает сам по SNI.

Traefik читает labels в реальном времени — новый контейнер сразу получает маршрут без перезагрузки.

## Связанные заметки

- [[06 Deploy Service]]
- [[11 Инфраструктура Traefik Loki Grafana]]
- [[12 Безопасность при деплое]]

# Инфраструктура (docker-compose.yml)

← [[00 Индекс]]

## Traefik

**Версия:** Traefik v3.

**Почему Traefik вместо nginx:**
- Читает Docker labels в реальном времени — новый контейнер сразу получает маршрут без `nginx -s reload`
- Wildcard SSL через Let's Encrypt (ACME) из коробки
- Поддержка blue/green через weighted load balancing

**Конфигурация** (`infra/traefik/traefik.yml`):

```yaml
entryPoints:
  web:
    address: ":80"
    http:
      redirections:
        entrypoint:
          to: websecure
          scheme: https
  websecure:
    address: ":443"
    http:
      tls:
        certResolver: letsencrypt
        domains:
          - main: "pulsetracker.ru"
            sans:
              - "*.pulsetracker.ru"

certificatesResolvers:
  letsencrypt:
    acme:
      email: "admin@pulsetracker.ru"
      storage: "/acme/acme.json"
      dnsChallenge:
        provider: regru
        delayBeforeCheck: 30s
```

В dev — Traefik запускается без реального ACME-результата (нет публичного DNS на dev-машину), только dashboard на `:8888`.

**Как получается wildcard-сертификат:** домен `pulsetracker.ru` управляется через reg.ru (`ns1/ns2.reg.ru`). У встроенной в Traefik библиотеки `lego` есть готовый DNS-01 провайдер `regru` — он сам прописывает и удаляет TXT-запись `_acme-challenge.pulsetracker.ru` через reg.ru API. Credentials передаются через env контейнера: `REGRU_USERNAME` / `REGRU_PASSWORD` (см. `.env`, заполняются вручную после настройки API-доступа в личном кабинете reg.ru). Сертификат запрашивается **один раз** при старте (через `domains` на entrypoint `websecure`) и покрывает все поддомены — задеплоенные агенты в `docker_manager.py` ставят только `tls=true`, без своего `certresolver`, и получают этот же сертификат по SNI.

> ⚠️ **Не проверено end-to-end.** Эта схема настроена, но никогда не запускалась на реальном сервере (см. [[17 Известные проблемы и упрощения]] — там список конкретных моментов, в которых нет уверенности: IP whitelist в reg.ru, версия Traefik для entrypoint-domains, и т.д.). До первого реального запуска считать это «должно работать по документации», не «проверено».
>
> Старая версия этого раздела описывала несвязанную пару `httpChallenge` (в Traefik) + ручной `certbot --preferred-challenges dns` (в `setup_server.sh`) — два механизма, которые не были соединены друг с другом. Это исправлено: теперь только один механизм (Traefik + regru DNS-01), certbot убран из `setup_server.sh` полностью.

## Loki

Grafana Loki — индексирует и хранит логи контейнеров. Конфигурация `infra/loki/loki-config.yml` — single-node режим.

Логи пишутся через Docker log driver (`grafana/loki-docker-driver`). Устанавливается на сервере (в dev — **вручную, `dev.ps1`/`dev.sh` этот шаг не делают** — см. [[13 Дев окружение]]):

```
docker plugin install grafana/loki-docker-driver:3.0.0 --alias loki --grant-all-permissions
```

Без этого шага `deploy_auto`/`deploy_preview` падают сразу при старте контейнера: `error looking up logging plugin loki: plugin "loki" not found`.

### Реальные баги, найденные при первом живом прогоне (2026-06-18)

Раньше этот раздел не был проверен запуском — теория выглядела рабочей. На практике при первом `docker compose up` всплыли подряд три проблемы:

**1. `loki-config.yml` не подходил под Loki 3.0.** Конфиг был написан под более старую схему — упал в краш-луп с ошибками `field shared_store not found`, затем `schema v13 is required...`, затем `creating WAL folder at "/wal": permission denied`. Починено: убран устаревший `shared_store`, добавлены `compactor.working_directory`, `limits_config.allow_structured_metadata: false`, и `ingester.wal.dir: /loki/wal` (дефолтный `/wal` не пишется в смонтированный volume).

**2. Логи не доходили до Loki даже после того, как контейнер Loki запустился.** Причина — Docker logging-плагин (`grafana/loki-docker-driver`) не резолвит `loki` как DNS-имя сервиса docker-compose. Это не обычный контейнер на user-defined сети — это отдельный daemon-level процесс, который не подключается к compose-сетям через `networks:` (проверено: добавление `loki` в `pultrekker-proxy` сеть ничего не дало). Рабочим оказался `host.docker.internal` — проверено эмпирически на Docker Desktop.

> ⚠️ **Прод (Linux) не проверен.** `host.docker.internal` подтверждён только на Docker Desktop. На native Linux Docker Engine поведение плагина может отличаться. `docker-compose.prod.yml` сохраняет `http://loki:3100` как и было — нужно перепроверить при первом реальном деплое (задеплоить любой контейнер, дёрнуть `GET /loki/api/v1/labels`, убедиться что project там есть).

**3. Если Loki недоступен — `docker stop/rm/kill` контейнера зависает навсегда.** Это нашлось случайно при отладке проблемы №2: Docker logging-драйверы по умолчанию блокирующие. Починено добавлением `--log-opt mode=non-blocking --log-opt max-buffer-size=4m` в `docker_manager.py` (см. [[07 Docker Manager]]) — это не специфично для dev/prod, чинит реальный риск зависания деплоя/роллбэка при любом сбое Loki, на любой платформе.

## cAdvisor

Google cAdvisor (`gcr.io/cadvisor/cadvisor:v0.49.1`) — собирает метрики использования ресурсов per-container.

Требует `privileged: true` для доступа к cgroup. Отдаёт Prometheus-метрики на `:8080`.

## Grafana

Grafana 10 — дашборды для Loki (логи) и cAdvisor (метрики).

Datasources автоматически провижионятся из `infra/grafana/provisioning/datasources/datasources.yml`:
- Loki — `http://loki:3100` (isDefault: true)
- Prometheus → cAdvisor — `http://cadvisor:8080`

В dev: анонимный доступ с ролью viewer (`GF_AUTH_ANONYMOUS_ENABLED=true`).
В prod: Grafana за Traefik на `grafana.pulsetracker.ru` с базовой аутентификацией.

## Связанные заметки

- [[07 Docker Manager]] — как контейнеры получают Traefik labels и Loki log driver
- [[15 Запуск на сервере]]
- [[17 Известные проблемы и упрощения]]

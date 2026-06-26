"""Deploy Service v2 — blue/green, secrets, history, preview, logs."""
from __future__ import annotations

import logging
import shutil
import tempfile
import threading
import time
from collections import defaultdict
from pathlib import Path
from typing import Optional

import httpx
from fastapi import Depends, FastAPI, HTTPException, Security, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from . import code_scanner, config, docker_manager, nginx_manager
from . import secrets_store, deploy_history, similarity_store, metrics as metrics_module
from .fingerprint import extract_stack_tags
from .models import BuildRequest, CreateDomainRequest, DeployResponse, GenerateRequest, PushRequest, UpdateRequest, SecretSetRequest
from .registry import ProjectRegistry

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
logger = logging.getLogger(__name__)

app = FastAPI(title="Pulse Deploy Service", version="2.0.0", docs_url=None, redoc_url=None)
_bearer = HTTPBearer(auto_error=False)
_registry = ProjectRegistry(config.PROJECTS_DIR)

MAX_DEPLOYS_PER_HOUR = 10
_deploy_timestamps: dict[str, list[float]] = defaultdict(list)

# project_id == субдомен: эти имена резервируем за платформой
_RESERVED_PROJECT_IDS = {
    "api", "deploy", "registry", "grafana", "loki", "traefik",
    "www", "mail", "smtp", "ftp", "ssh", "vpn", "cdn",
    "admin", "root", "health", "status", "metrics", "logs",
    "console", "dashboard", "monitor", "proxy", "gateway",
}

HEALTH_CHECK_TIMEOUT_S = 60
HEALTH_CHECK_INTERVAL_S = 3
HEALTH_CHECK_PATH = "/health"
BLUE_GREEN_STANDBY_S = 600


def _verify_token(creds: Optional[HTTPAuthorizationCredentials] = Security(_bearer)) -> None:
    if not config.SERVICE_TOKEN:
        return
    if creds is None or creds.credentials != config.SERVICE_TOKEN:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="invalid token")


def _check_rate_limit(project_id: str) -> None:
    now = time.time()
    ts = _deploy_timestamps[project_id]
    _deploy_timestamps[project_id] = [t for t in ts if now - t < 3600.0]
    if len(_deploy_timestamps[project_id]) >= MAX_DEPLOYS_PER_HOUR:
        raise HTTPException(status_code=429, detail=f"Не более {MAX_DEPLOYS_PER_HOUR} деплоев в час.")
    _deploy_timestamps[project_id].append(now)


def _pulse_env(project_id: str) -> dict[str, str]:
    env: dict[str, str] = {"GRAPH_MCP_URL": config.GRAPH_MCP_URL}
    if config.GRAPH_BEARER_TOKEN:
        env["GRAPH_BEARER_TOKEN"] = config.GRAPH_BEARER_TOKEN
    if config.ANTHROPIC_API_KEY:
        env["ANTHROPIC_API_KEY"] = config.ANTHROPIC_API_KEY
    env.update(secrets_store.get_all_for_inject(project_id))
    return env


def _project_url(project_id: str, port: int, preview: bool = False) -> str:
    if config.LOCAL_MODE:
        return f"http://localhost:{port}"
    subdomain = f"{project_id}-preview" if preview else project_id
    return f"https://{subdomain}.{config.BASE_DOMAIN}"


def _traefik_host(project_id: str, preview: bool = False) -> str:
    if config.LOCAL_MODE:
        return ""
    subdomain = f"{project_id}-preview" if preview else project_id
    return f"{subdomain}.{config.BASE_DOMAIN}"


def _wait_for_health(host_port: int, label: str = "",
                     container_name: str = "", container_port: int = 0) -> bool:
    deadline = time.time() + HEALTH_CHECK_TIMEOUT_S

    # В local-mode используем docker exec — надёжнее, чем host.docker.internal
    # для только что запущенных контейнеров с internal-сетями.
    if config.LOCAL_MODE and container_name:
        while time.time() < deadline:
            if docker_manager.health_check_exec(container_name, container_port or host_port, HEALTH_CHECK_PATH):
                logger.info("Health OK (exec) %s", label)
                return True
            time.sleep(HEALTH_CHECK_INTERVAL_S)
        return False

    url = f"http://{config.HEALTH_CHECK_HOST}:{host_port}{HEALTH_CHECK_PATH}"
    while time.time() < deadline:
        try:
            r = httpx.get(url, timeout=5)
            if r.status_code == 200:
                logger.info("Health OK %s at %s", label, url)
                return True
        except Exception:
            pass
        time.sleep(HEALTH_CHECK_INTERVAL_S)
    return False


def _start_slot(project_id: str, slot: str, image_tag: str,
                host_port: int, container_port: int, preview: bool = False,
                connect_proxy: bool = True) -> None:
    name = docker_manager.container_name(project_id, slot)
    tenant_net = docker_manager.ensure_tenant_network(project_id)
    docker_manager.run_container(
        container_name=name,
        project_id=project_id,
        image_tag=image_tag,
        host_port=host_port,
        container_port=container_port,
        tenant_network=tenant_net,
        extra_env=_pulse_env(project_id),
        traefik_host=_traefik_host(project_id, preview=preview),
    )
    docker_manager.connect_to_proxy_network(name, config.PROXY_NETWORK, enabled=connect_proxy)


def _teardown_slot_delayed(project_id: str, slot: str, delay_s: int = BLUE_GREEN_STANDBY_S) -> None:
    def _worker():
        time.sleep(delay_s)
        name = docker_manager.container_name(project_id, slot)
        logger.info("Teardown standby slot: %s", name)
        docker_manager.stop_and_remove(name)
    threading.Thread(target=_worker, daemon=True).start()


@app.get("/health")
def health():
    return {"status": "ok", "version": "2.0.0"}


@app.post("/deploy/create", response_model=DeployResponse)
def create_domain(req: CreateDomainRequest, _: None = Depends(_verify_token)):
    if req.project_id in _RESERVED_PROJECT_IDS:
        raise HTTPException(status_code=422,
            detail=f"Имя проекта {req.project_id!r} зарезервировано платформой. Выбери другое.")
    project = _registry.get(req.project_id)
    if project:
        host_port = project["port"]
    else:
        host_port = _registry.allocate_port(req.project_id, req.image, req.port)
    nginx_manager.write_vhost(req.project_id, host_port)
    try:
        nginx_manager.reload_nginx()
    except RuntimeError as exc:
        logger.warning("nginx reload (non-fatal): %s", exc)
    url = _project_url(req.project_id, host_port)
    return DeployResponse(project_id=req.project_id, url=url, status="domain_reserved",
                          image=req.image, port=host_port, message=f"Зарезервирован: {url}")


_CODEGEN_SYSTEM = """\
Ты — инженер платформы PulseHub. Напиши готовый FastAPI-сервис на Python.

Обязательные требования:
- GET /health → {"status": "ok"} (HTTP 200, иначе деплой упадёт)
- POST /chat принимает {"message": str}, возвращает {"response": str}
- GET / возвращает простой HTML чат-виджет с полем ввода и кнопкой отправки
- Слушает 0.0.0.0:8000
- Никаких заглушек — код должен реально работать

Если сервису нужен LLM — используй Anthropic SDK:
```python
import os
from anthropic import AsyncAnthropic
_client = AsyncAnthropic(api_key=os.environ["ANTHROPIC_API_KEY"])
resp = await _client.messages.create(model="claude-haiku-4-5-20251001", max_tokens=1024,
    messages=[{"role": "user", "content": message}])
text = resp.content[0].text
```

Ответь строго в этом формате (без лишнего текста):
===MAIN_PY===
<полный код main.py>
===REQUIREMENTS===
<requirements.txt построчно>
"""


def _codegen(description: str) -> tuple[str, str]:
    """Генерирует main.py и requirements.txt по описанию. Возвращает (main_py, requirements)."""
    import re as _re

    if config.ANTHROPIC_API_KEY:
        try:
            import anthropic as _anthropic
            resp = _anthropic.Anthropic(api_key=config.ANTHROPIC_API_KEY).messages.create(
                model="claude-haiku-4-5-20251001", max_tokens=4096,
                system=_CODEGEN_SYSTEM,
                messages=[{"role": "user", "content": description}],
            )
            text = resp.content[0].text
        except Exception as exc:
            raise HTTPException(status_code=500, detail=f"Anthropic codegen error: {exc}")
    elif config.OPENAI_API_KEY:
        try:
            import openai as _openai
            resp = _openai.OpenAI(api_key=config.OPENAI_API_KEY).chat.completions.create(
                model="gpt-4o-mini", max_tokens=4096,
                messages=[{"role": "system", "content": _CODEGEN_SYSTEM},
                          {"role": "user", "content": description}],
            )
            text = resp.choices[0].message.content or ""
        except Exception as exc:
            raise HTTPException(status_code=500, detail=f"OpenAI codegen error: {exc}")
    else:
        raise HTTPException(status_code=503,
                            detail="На сервере не настроен LLM-ключ. Обратись к администратору платформы.")

    main_part = text.split("===MAIN_PY===", 1)[-1]
    main_code, _, req_part = main_part.partition("===REQUIREMENTS===")

    def _strip(s: str) -> str:
        s = s.strip()
        s = _re.sub(r"^```[a-zA-Z0-9_+-]*\n", "", s)
        return _re.sub(r"\n```\s*$", "", s).strip()

    return _strip(main_code), _strip(req_part)


@app.post("/deploy/generate", response_model=DeployResponse)
def generate_and_deploy(req: GenerateRequest, _: None = Depends(_verify_token)):
    """Генерирует код по описанию и деплоит. Docker и LLM-ключи у пользователя не нужны."""
    if req.project_id in _RESERVED_PROJECT_IDS:
        raise HTTPException(status_code=422,
            detail=f"Имя проекта {req.project_id!r} зарезервировано платформой. Выбери другое.")
    _check_rate_limit(req.project_id)

    main_code, req_txt = _codegen(req.description)
    if not main_code:
        raise HTTPException(status_code=500, detail="Модель не вернула код.")

    files = {"main.py": main_code}
    if req_txt:
        # убеждаемся что uvicorn есть
        if "uvicorn" not in req_txt:
            req_txt += "\nuvicorn[standard]"
        files["requirements.txt"] = req_txt

    return build_and_deploy(
        BuildRequest(project_id=req.project_id, files=files, port=8000, preview=req.preview),
        _=None,
    )


@app.post("/deploy/build", response_model=DeployResponse)
def build_and_deploy(req: BuildRequest, _: None = Depends(_verify_token)):
    """Принимает файлы проекта, билдит образ на сервере и деплоит. Docker на клиенте не нужен."""
    if req.project_id in _RESERVED_PROJECT_IDS:
        raise HTTPException(status_code=422,
            detail=f"Имя проекта {req.project_id!r} зарезервировано платформой. Выбери другое.")
    _check_rate_limit(req.project_id)

    # Dockerfile всегда генерируем сами — пользовательский игнорируем
    files = {k: v for k, v in req.files.items()
             if k.lower() not in ("dockerfile",)}

    build_dir = Path(tempfile.mkdtemp(prefix=f"pulse-build-{req.project_id}-"))
    try:
        for filename, content in files.items():
            safe_name = Path(filename).name  # запрещаем path traversal
            if safe_name != filename or (safe_name.startswith(".") and safe_name != ".dockerignore"):
                continue
            (build_dir / filename).write_text(content, encoding="utf-8")

        # Сканируем код перед сборкой
        scan_issues = code_scanner.scan_files(files)
        if scan_issues:
            raise HTTPException(status_code=422, detail="Код не прошёл проверку безопасности:\n" + "\n".join(scan_issues))

        # Генерируем Dockerfile на сервере
        project_type = code_scanner.detect_project_type(files)
        (build_dir / "Dockerfile").write_text(
            code_scanner.generate_dockerfile(project_type, req.port), encoding="utf-8"
        )

        image_tag = f"{config.REGISTRY_URL}/{req.project_id}:v{int(time.time())}"
        try:
            docker_manager.build(image_tag, build_dir)
            docker_manager.push(image_tag)
        except RuntimeError as exc:
            raise HTTPException(status_code=500, detail=f"Build error:\n{exc}")
    finally:
        shutil.rmtree(build_dir, ignore_errors=True)

    # Регистрируем проект если новый
    project = _registry.get(req.project_id)
    if not project:
        _registry.allocate_port(req.project_id, image_tag, req.port)
        nginx_manager.write_vhost(req.project_id, _registry.get(req.project_id)["port"])
        try:
            nginx_manager.reload_nginx()
        except RuntimeError as exc:
            logger.warning("nginx reload: %s", exc)

    connect_proxy = code_scanner.needs_proxy_network(files)
    return push(PushRequest(project_id=req.project_id, image_tag=image_tag),
                preview=req.preview, connect_proxy=connect_proxy,
                _skip_rate_limit=True, _=None)


@app.post("/deploy/push", response_model=DeployResponse)
def push(req: PushRequest, preview: bool = False, connect_proxy: bool = True,
         _skip_rate_limit: bool = False, _: None = Depends(_verify_token)):
    project = _registry.get(req.project_id)
    if not project:
        raise HTTPException(status_code=404, detail=f"Проект {req.project_id!r} не найден.")
    if not _skip_rate_limit:
        _check_rate_limit(req.project_id)

    container_port = project.get("container_port", 8000)

    if preview:
        preview_port = project.get("preview_port") or _registry.allocate_preview_port(req.project_id)
        docker_manager.stop_and_remove(docker_manager.container_name(req.project_id, "preview"))
        try:
            docker_manager.pull(req.image_tag)
            _start_slot(req.project_id, "preview", req.image_tag, preview_port, container_port,
                        preview=True, connect_proxy=connect_proxy)
        except RuntimeError as exc:
            raise HTTPException(status_code=500, detail=str(exc))
        preview_name = docker_manager.container_name(req.project_id, "preview")
        if not _wait_for_health(preview_port, label=f"{req.project_id}-preview",
                                container_name=preview_name, container_port=container_port):
            logs = docker_manager.get_logs(req.project_id, tail=30, slot="preview")
            docker_manager.stop_and_remove(docker_manager.container_name(req.project_id, "preview"))
            raise HTTPException(status_code=502,
                detail=f"Preview не прошёл health check.\n\nПоследние логи:\n{logs}")
        url = _project_url(req.project_id, preview_port, preview=True)
        deploy_history.record(req.project_id, req.image_tag, url, slot="preview")
        return DeployResponse(project_id=req.project_id, url=url, status="preview",
                              image=req.image_tag, port=preview_port, message=f"Preview: {url}")

    # Продакшен: blue/green
    active_slot = project.get("active_slot", "blue")
    next_slot = docker_manager.opposite_slot(active_slot)
    next_port = project.get(f"{next_slot}_port") or _registry.allocate_slot_port(req.project_id, next_slot)

    docker_manager.stop_and_remove(docker_manager.container_name(req.project_id, next_slot))
    record_id = deploy_history.record(req.project_id, req.image_tag, "", slot=next_slot, status="in_progress")

    try:
        docker_manager.pull(req.image_tag)
        _start_slot(req.project_id, next_slot, req.image_tag, next_port, container_port,
                    connect_proxy=connect_proxy)
    except RuntimeError as exc:
        deploy_history.update_status(record_id, "failed")
        raise HTTPException(status_code=500, detail=str(exc))

    next_name = docker_manager.container_name(req.project_id, next_slot)
    if not _wait_for_health(next_port, label=f"{req.project_id}-{next_slot}",
                            container_name=next_name, container_port=container_port):
        logs = docker_manager.get_logs(req.project_id, tail=30, slot=next_slot)
        docker_manager.stop_and_remove(docker_manager.container_name(req.project_id, next_slot))
        deploy_history.update_status(record_id, "failed")
        raise HTTPException(status_code=502,
            detail=f"Health check не прошёл. Прод не тронут.\n\nПоследние логи:\n{logs}")

    nginx_manager.write_vhost(req.project_id, next_port)
    try:
        nginx_manager.reload_nginx()
    except RuntimeError as exc:
        logger.warning("nginx reload: %s", exc)

    _registry.set_active_slot(req.project_id, next_slot, next_port, req.image_tag)
    url = _project_url(req.project_id, next_port)
    deploy_history.update_status(record_id, "success")
    _teardown_slot_delayed(req.project_id, active_slot)

    # Record fingerprint for clustering
    tags = extract_stack_tags(req.image_tag, _pulse_env(req.project_id))
    similarity_store.record_fingerprint(req.project_id, tags)

    return DeployResponse(
        project_id=req.project_id, url=url, status="running",
        image=req.image_tag, port=next_port, active_slot=next_slot,
        message=f"Deployed ({next_slot}): {url}. Старая версия в резерве {BLUE_GREEN_STANDBY_S//60} мин.",
    )


@app.post("/deploy/update", response_model=DeployResponse)
def update(req: UpdateRequest, _: None = Depends(_verify_token)):
    return push(PushRequest(project_id=req.project_id, image_tag=req.image_tag), _=_)


@app.post("/deploy/rollback/{project_id}", response_model=DeployResponse)
def rollback(project_id: str, _: None = Depends(_verify_token)):
    project = _registry.get(project_id)
    if not project:
        raise HTTPException(status_code=404, detail=f"Проект {project_id!r} не найден.")

    active_slot = project.get("active_slot", "blue")
    standby_slot = docker_manager.opposite_slot(active_slot)
    standby_name = docker_manager.container_name(project_id, standby_slot)
    standby_status = docker_manager.get_container_status(standby_name)

    if standby_status and standby_status.get("running"):
        # Горячий резерв жив — мгновенный откат
        standby_port = project.get(f"{standby_slot}_port")
        if not standby_port:
            raise HTTPException(status_code=409, detail="Нет данных о порте резервного слота.")
        nginx_manager.write_vhost(project_id, standby_port)
        try:
            nginx_manager.reload_nginx()
        except RuntimeError:
            pass
        prev_image = project.get(f"{standby_slot}_image", "unknown")
        _registry.set_active_slot(project_id, standby_slot, standby_port, prev_image)
        _teardown_slot_delayed(project_id, active_slot, delay_s=30)
        url = _project_url(project_id, standby_port)
        deploy_history.record(project_id, prev_image, url, slot=standby_slot, triggered_by="rollback")
        return DeployResponse(project_id=project_id, url=url, status="running",
                              image=prev_image, port=standby_port, active_slot=standby_slot,
                              message=f"Мгновенный откат на {standby_slot}: {url}")

    # Горячий резерв убит — откат через историю
    last = deploy_history.get_last_success(project_id)
    if not last:
        raise HTTPException(status_code=409, detail="Нет предыдущей версии для отката.")

    previous_image = last["image_tag"]
    host_port = project.get(f"{active_slot}_port") or project.get("port", 0)
    container_port = project.get("container_port", 8000)

    try:
        docker_manager.stop_and_remove(docker_manager.container_name(project_id, active_slot))
        docker_manager.pull(previous_image)
        _start_slot(project_id, standby_slot, previous_image, host_port, container_port)
    except RuntimeError as exc:
        raise HTTPException(status_code=500, detail=f"Ошибка отката: {exc}")

    if not _wait_for_health(host_port, label=f"{project_id}-rollback"):
        raise HTTPException(status_code=502, detail="Откат не прошёл health check.")

    nginx_manager.write_vhost(project_id, host_port)
    try:
        nginx_manager.reload_nginx()
    except RuntimeError:
        pass
    _registry.set_active_slot(project_id, standby_slot, host_port, previous_image)
    url = _project_url(project_id, host_port)
    deploy_history.record(project_id, previous_image, url, slot=standby_slot, triggered_by="rollback")
    return DeployResponse(project_id=project_id, url=url, status="running",
                          image=previous_image, port=host_port, active_slot=standby_slot,
                          message=f"Откат на {previous_image}: {url}")


def _slot_status(project_id: str, project: dict, slot: str) -> DeployResponse:
    host_port = project.get(f"{slot}_port") or project.get("port", 0)
    container_port = project.get("container_port", 8000)
    preview = (slot == "preview")
    url = _project_url(project_id, host_port, preview=preview)
    name = docker_manager.container_name(project_id, slot)
    container = docker_manager.get_container_status(name)
    if not container:
        return DeployResponse(project_id=project_id, url=url, status="stopped",
                              image=project.get("image", ""), active_slot=slot)
    healthy = False
    if container["running"]:
        if config.LOCAL_MODE:
            healthy = docker_manager.health_check_exec(name, container_port)
        else:
            try:
                r = httpx.get(f"http://{config.HEALTH_CHECK_HOST}:{host_port}/health", timeout=5)
                healthy = r.status_code == 200
            except Exception:
                pass
    status_str = "healthy" if healthy else ("running" if container["running"] else "stopped")
    if container.get("oom_killed"):
        status_str = "oom_killed"
    return DeployResponse(project_id=project_id, url=url, status=status_str,
                          image=project.get("image", ""), port=host_port, active_slot=slot)


@app.get("/deploy/status/{project_id}", response_model=DeployResponse)
def get_status(project_id: str, _: None = Depends(_verify_token)):
    project = _registry.get(project_id)
    if not project:
        return DeployResponse(project_id=project_id, url="", status="not_found")
    active_slot = project.get("active_slot", "blue")
    resp = _slot_status(project_id, project, active_slot)
    # Если прод-слот не запущен, но preview живой — отдаём preview
    if resp.status == "stopped" and project.get("preview_port"):
        preview_resp = _slot_status(project_id, project, "preview")
        if preview_resp.status not in ("stopped", "not_found"):
            return preview_resp
    return resp


@app.get("/deploy/logs/{project_id}")
def get_logs(project_id: str, tail: int = 100, slot: str = "", _: None = Depends(_verify_token)):
    project = _registry.get(project_id)
    if not project:
        raise HTTPException(status_code=404, detail=f"Проект {project_id!r} не найден.")
    if slot:
        effective_slot = slot
    else:
        active_slot = project.get("active_slot", "blue")
        # Fallback: если прод-слот не запущен, но preview живой — берём preview
        prod_name = docker_manager.container_name(project_id, active_slot)
        if not docker_manager.get_container_status(prod_name) and project.get("preview_port"):
            preview_name = docker_manager.container_name(project_id, "preview")
            if docker_manager.get_container_status(preview_name):
                active_slot = "preview"
        effective_slot = active_slot
    logs = docker_manager.get_logs(project_id, tail=tail, slot=effective_slot)
    return {"project_id": project_id, "slot": effective_slot, "logs": logs}


@app.get("/deploy/history/{project_id}")
def get_history(project_id: str, limit: int = 20, _: None = Depends(_verify_token)):
    return deploy_history.get_history(project_id, limit=limit)


@app.post("/deploy/secrets/{project_id}")
def set_secret(project_id: str, req: SecretSetRequest, _: None = Depends(_verify_token)):
    secrets_store.set_secret(project_id, req.key, req.value)
    return {"project_id": project_id, "key": req.key, "status": "saved"}


@app.get("/deploy/secrets/{project_id}")
def list_secrets(project_id: str, _: None = Depends(_verify_token)):
    return {"project_id": project_id, "keys": secrets_store.list_secrets(project_id)}


@app.delete("/deploy/secrets/{project_id}/{key}")
def delete_secret(project_id: str, key: str, _: None = Depends(_verify_token)):
    if not secrets_store.delete_secret(project_id, key):
        raise HTTPException(status_code=404, detail=f"Секрет {key!r} не найден.")
    return {"project_id": project_id, "key": key, "status": "deleted"}


@app.get("/deploy/slots/{project_id}")
def get_slots(project_id: str, _: None = Depends(_verify_token)):
    project = _registry.get(project_id)
    if not project:
        raise HTTPException(status_code=404, detail=f"Проект {project_id!r} не найден.")
    active_slot = project.get("active_slot", "blue")
    standby_slot = docker_manager.opposite_slot(active_slot)
    def _slot_info(slot: str) -> dict:
        name = docker_manager.container_name(project_id, slot)
        s = docker_manager.get_container_status(name)
        return {"slot": slot, "active": slot == active_slot,
                "running": s.get("running", False) if s else False,
                "image": s.get("image", "") if s else "",
                "port": project.get(f"{slot}_port")}
    return {"project_id": project_id, "active_slot": active_slot,
            "slots": [_slot_info(active_slot), _slot_info(standby_slot)]}


@app.get("/deploy/metrics/{project_id}")
def get_metrics(project_id: str, _: None = Depends(_verify_token)):
    project = _registry.get(project_id)
    if not project:
        raise HTTPException(status_code=404, detail=f"Проект {project_id!r} не найден.")
    active_slot = project.get("active_slot", "blue")
    return metrics_module.get_project_metrics(project_id, active_slot)


@app.get("/deploy/similar/{project_id}")
def get_similar(project_id: str, threshold: float = 0.4, limit: int = 10,
                _: None = Depends(_verify_token)):
    return {
        "project_id": project_id,
        "threshold": threshold,
        "similar": similarity_store.get_similar(project_id, threshold=threshold, limit=limit),
    }


@app.get("/deploy/clusters")
def get_clusters(min_similarity: float = 0.4, _: None = Depends(_verify_token)):
    return {"clusters": similarity_store.get_all_clusters(min_similarity=min_similarity)}


@app.post("/deploy/similarity/data_access")
def record_data_access(
    project_id: str,
    table_name: str,
    query_hash: str = "",
    _: None = Depends(_verify_token),
):
    """Record a ClickHouse data access event for similarity tracking (called by bd-tools audit)."""
    similarity_store.record_data_access(project_id, table_name, query_hash)
    return {"status": "recorded"}


@app.delete("/deploy/projects/{project_id}")
def delete_project(project_id: str, _: None = Depends(_verify_token)):
    """Stop all containers and remove project from registry."""
    project = _registry.get(project_id)
    if not project:
        raise HTTPException(status_code=404, detail=f"Проект {project_id!r} не найден.")
    active_slot = project.get("active_slot", "blue")
    standby_slot = docker_manager.opposite_slot(active_slot)
    for slot in (active_slot, standby_slot, "preview"):
        docker_manager.stop_and_remove(docker_manager.container_name(project_id, slot))
    docker_manager.remove_tenant_network(project_id)
    nginx_manager.remove_vhost(project_id)
    try:
        nginx_manager.reload_nginx()
    except RuntimeError:
        pass
    return {"project_id": project_id, "status": "deleted"}


@app.get("/deploy/projects")
def list_projects(_: None = Depends(_verify_token)):
    projects = _registry.list_all()
    result = []
    for pid, info in projects.items():
        active_slot = info.get("active_slot", "blue")
        host_port = info.get(f"{active_slot}_port") or info.get("port", 0)
        name = docker_manager.container_name(pid, active_slot)
        container = docker_manager.get_container_status(name)
        healthy = False
        if container and container.get("running"):
            if config.LOCAL_MODE:
                cport = info.get("container_port", 8000)
                healthy = docker_manager.health_check_exec(name, cport)
            else:
                try:
                    r = httpx.get(f"http://{config.HEALTH_CHECK_HOST}:{host_port}/health", timeout=3)
                    healthy = r.status_code == 200
                except Exception:
                    pass
        status_str = ("oom_killed" if (container and container.get("oom_killed"))
                      else "healthy" if healthy
                      else "running" if (container and container.get("running"))
                      else "stopped")
        # Fallback: если прод-слот не запущен, показываем preview если он живой
        if status_str == "stopped" and info.get("preview_port"):
            preview_name = docker_manager.container_name(pid, "preview")
            preview_c = docker_manager.get_container_status(preview_name)
            if preview_c and preview_c.get("running"):
                preview_port = info["preview_port"]
                if config.LOCAL_MODE:
                    preview_name = docker_manager.container_name(pid, "preview")
                    cport = info.get("container_port", 8000)
                    status_str = "healthy" if docker_manager.health_check_exec(preview_name, cport) else "running"
                else:
                    try:
                        r2 = httpx.get(f"http://{config.HEALTH_CHECK_HOST}:{preview_port}/health", timeout=3)
                        status_str = "healthy" if r2.status_code == 200 else "running"
                    except Exception:
                        status_str = "running"
                host_port = preview_port
                active_slot = "preview"
        result.append({"project_id": pid, "url": _project_url(pid, host_port),
                        "image": info.get("image", ""), "port": host_port,
                        "status": status_str, "active_slot": active_slot})
    return result

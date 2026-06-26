from __future__ import annotations

import json
import logging
import os
import subprocess
from typing import Optional

logger = logging.getLogger(__name__)

_REGISTRY_USER = os.environ.get("REGISTRY_USER", "")
_REGISTRY_PASSWORD = os.environ.get("REGISTRY_PASSWORD", "")
_logged_in: set[str] = set()

_LOCAL_MODE = os.environ.get("DEPLOY_LOCAL_MODE", "false").lower() in {"1", "true", "yes", "on"}
_PORT_BIND_HOST = "0.0.0.0" if _LOCAL_MODE else "127.0.0.1"
_LOKI_URL = os.environ.get("LOKI_URL", "")

CONTAINER_MEMORY_LIMIT = "512m"
CONTAINER_CPU_LIMIT = "1.0"
CONTAINER_PIDS_LIMIT = "128"


def _run(cmd: list[str], timeout: int = 120) -> str:
    logger.debug("Running: %s", " ".join(cmd))
    result = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    if result.returncode != 0:
        raise RuntimeError(result.stderr.strip() or result.stdout.strip())
    return result.stdout.strip()


def _ensure_logged_in(registry_host: str) -> None:
    if not _REGISTRY_USER or registry_host in _logged_in:
        return
    result = subprocess.run(
        ["docker", "login", registry_host, "-u", _REGISTRY_USER, "--password-stdin"],
        input=_REGISTRY_PASSWORD,
        capture_output=True, text=True, timeout=15,
    )
    if result.returncode == 0:
        _logged_in.add(registry_host)
    else:
        logger.warning("docker login warning: %s", result.stderr.strip())


def build(image_tag: str, build_dir: "Path") -> None:
    logger.info("Building image: %s from %s", image_tag, build_dir)
    result = subprocess.run(
        ["docker", "build", "-t", image_tag, str(build_dir)],
        capture_output=True, text=True, timeout=300,
    )
    if result.returncode != 0:
        # Последние 30 строк stdout+stderr для диагностики
        output = (result.stdout + result.stderr).strip()
        tail = "\n".join(output.splitlines()[-30:])
        raise RuntimeError(tail)
    logger.info("Image built: %s", image_tag)


def push(image_tag: str) -> None:
    _ensure_logged_in(image_tag.split("/")[0])
    logger.info("Pushing image: %s", image_tag)
    _run(["docker", "push", image_tag], timeout=300)


def pull(image_tag: str) -> None:
    _ensure_logged_in(image_tag.split("/")[0])
    logger.info("Pulling image: %s", image_tag)
    _run(["docker", "pull", image_tag], timeout=300)


def stop_and_remove(container_name: str) -> None:
    """Stop and remove container by full name (not project_id)."""
    try:
        _run(["docker", "stop", "--time", "15", container_name], timeout=30)
        _run(["docker", "rm", container_name], timeout=15)
        logger.info("Stopped and removed: %s", container_name)
    except RuntimeError:
        pass


def ensure_tenant_network(project_id: str) -> str:
    net = f"pultrekker-{project_id}"
    try:
        _run(["docker", "network", "inspect", net], timeout=5)
    except RuntimeError:
        cmd = ["docker", "network", "create"]
        if not _LOCAL_MODE:
            # Internal flag isolates containers from internet in production.
            # Skipped in local dev because Docker Desktop WSL2 blocks port publishing
            # when a container is on an --internal network.
            cmd.append("--internal")
        cmd.append(net)
        _run(cmd, timeout=15)
        logger.info("Created tenant network: %s (internal=%s)", net, not _LOCAL_MODE)
    return net


def connect_to_proxy_network(container_name: str, proxy_network: str, enabled: bool = True) -> None:
    if not proxy_network or not enabled:
        return
    try:
        _run(["docker", "network", "connect", proxy_network, container_name], timeout=10)
    except RuntimeError as exc:
        logger.debug("connect_to_proxy_network skipped: %s", exc)


def remove_tenant_network(project_id: str) -> None:
    try:
        _run(["docker", "network", "rm", f"pultrekker-{project_id}"], timeout=10)
    except RuntimeError:
        pass


def run_container(
    container_name: str,
    project_id: str,
    image_tag: str,
    host_port: int,
    container_port: int,
    tenant_network: str = "bridge",
    extra_env: dict[str, str] | None = None,
    traefik_host: str = "",
) -> str:
    """Запускает контейнер с жёсткими ограничениями безопасности.

    container_name позволяет запускать blue/green слоты:
      pultrekker-{id}-blue / pultrekker-{id}-green / pultrekker-{id}-preview
    traefik_host задаёт Traefik-маршрут (если пустой — метки не добавляются).
    """
    cmd = [
        "docker", "run", "-d",
        "--name", container_name,
        "--restart", "unless-stopped",

        "--label", f"pultrekker.project_id={project_id}",
        "--label", "pultrekker.managed=true",

        "-p", f"{_PORT_BIND_HOST}:{host_port}:{container_port}",

        "--memory", CONTAINER_MEMORY_LIMIT,
        "--memory-swap", CONTAINER_MEMORY_LIMIT,
        "--cpus", CONTAINER_CPU_LIMIT,
        "--pids-limit", CONTAINER_PIDS_LIMIT,

        "--security-opt", "no-new-privileges",
        "--cap-drop", "ALL",
        "--cap-add", "NET_BIND_SERVICE",
        "--read-only",
        "--tmpfs", "/tmp:size=64m,noexec,nosuid",
        "--tmpfs", "/var/tmp:size=32m,noexec,nosuid",
        "--ipc", "private",
        "--network", tenant_network,
    ]

    # Traefik labels — только в продакшен-режиме с Traefik
    if traefik_host:
        svc = container_name.replace("-", "_")
        cmd += [
            "--label", "traefik.enable=true",
            "--label", f"traefik.http.routers.{svc}.rule=Host(`{traefik_host}`)",
            "--label", f"traefik.http.routers.{svc}.entrypoints=websecure",
            # Нет своего certresolver: домен покрыт wildcard-сертификатом
            # *.pulsetracker.ru, который Traefik получает один раз через DNS-01 (см. traefik.yml).
            "--label", f"traefik.http.routers.{svc}.tls=true",
            "--label", f"traefik.http.services.{svc}.loadbalancer.server.port={container_port}",
        ]

    # Loki log driver — если настроен LOKI_URL
    if _LOKI_URL:
        cmd += [
            "--log-driver", "loki",
            "--log-opt", f"loki-url={_LOKI_URL}/loki/api/v1/push",
            "--log-opt", f"loki-external-labels=project={project_id},container={container_name}",
            # non-blocking: если Loki недоступен (упал, перегружен, недостижим по сети),
            # это не должно вешать docker stop/rm/kill контейнера — логи в таком случае
            # просто теряются после переполнения буфера, а не блокируют деплой/роллбэк.
            "--log-opt", "mode=non-blocking",
            "--log-opt", "max-buffer-size=4m",
        ]

    for k, v in (extra_env or {}).items():
        cmd.extend(["--env", f"{k}={v}"])

    cmd.append(image_tag)

    container_id = _run(cmd, timeout=60)
    logger.info("Started %s (%s) port=%d", container_name, container_id[:12], host_port)
    return container_id


def get_container_status(container_name: str) -> Optional[dict]:
    try:
        raw = _run(["docker", "inspect", "--format", "{{json .}}", container_name], timeout=10)
        data = json.loads(raw)
        state = data.get("State", {})
        cfg = data.get("Config", {})
        return {
            "running": state.get("Running", False),
            "status": state.get("Status", "unknown"),
            "image": cfg.get("Image", ""),
            "started_at": state.get("StartedAt", ""),
            "oom_killed": state.get("OOMKilled", False),
        }
    except (RuntimeError, json.JSONDecodeError):
        return None


def health_check_exec(container_name: str, container_port: int, path: str = "/health") -> bool:
    """Health check via docker exec — works without network access or port mapping."""
    result = subprocess.run(
        [
            "docker", "exec", container_name,
            "python", "-c",
            f"import urllib.request,sys; r=urllib.request.urlopen('http://localhost:{container_port}{path}',timeout=4); sys.exit(0 if r.status==200 else 1)",
        ],
        capture_output=True, text=True, timeout=10,
    )
    return result.returncode == 0


def get_logs(project_id: str, tail: int = 100, slot: str = "") -> str:
    """Возвращает логи контейнера. slot = 'blue' | 'green' | 'preview' | '' (активный)."""
    name = container_name(project_id, slot)
    try:
        result = subprocess.run(
            ["docker", "logs", "--tail", str(tail), "--timestamps", name],
            capture_output=True, text=True, timeout=15,
        )
        # docker logs пишет в stderr по умолчанию для большинства драйверов
        output = (result.stdout + result.stderr).strip()
        return output or "(логи пусты)"
    except Exception as exc:
        return f"Логи недоступны: {exc}"


# ---------------------------------------------------------------------------
# Именование контейнеров и слотов
# ---------------------------------------------------------------------------

def container_name(project_id: str, slot: str = "") -> str:
    """
    slot = ""        → pultrekker-{id}          (legacy / simple)
    slot = "blue"    → pultrekker-{id}-blue
    slot = "green"   → pultrekker-{id}-green
    slot = "preview" → pultrekker-{id}-preview
    """
    if slot:
        return f"pultrekker-{project_id}-{slot}"
    return f"pultrekker-{project_id}"


def opposite_slot(slot: str) -> str:
    return "green" if slot == "blue" else "blue"

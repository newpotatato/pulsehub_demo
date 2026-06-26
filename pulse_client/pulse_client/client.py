"""HTTP-клиент для PulseHub deploy_service."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Iterator

import httpx

CONFIG_PATH = Path.home() / ".pulse" / "config.json"
DEFAULT_SERVER = "https://deploy.pulsetracker.ru"

_IGNORED = {".git", "__pycache__", "node_modules", ".env", ".DS_Store"}


class ConfigError(Exception):
    pass


class DeployError(Exception):
    pass


# ---------------------------------------------------------------------------
# Конфигурация
# ---------------------------------------------------------------------------

def load_config() -> dict:
    if CONFIG_PATH.exists():
        return json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
    return {}


def save_config(data: dict) -> None:
    CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
    current = load_config()
    current.update({k: v for k, v in data.items() if v is not None})
    CONFIG_PATH.write_text(json.dumps(current, indent=2), encoding="utf-8")


def get_server() -> str:
    return load_config().get("server", DEFAULT_SERVER)


def get_token() -> str:
    return load_config().get("token", "")


def _headers() -> dict:
    token = get_token()
    h = {"ngrok-skip-browser-warning": "1"}
    if token:
        h["Authorization"] = f"Bearer {token}"
    return h


# ---------------------------------------------------------------------------
# Сбор файлов проекта
# ---------------------------------------------------------------------------

def collect_files(project_dir: Path) -> dict[str, str]:
    files: dict[str, str] = {}
    for f in project_dir.iterdir():
        if f.name in _IGNORED or f.name.startswith(".") and f.name != ".dockerignore":
            continue
        if f.is_file():
            try:
                files[f.name] = f.read_text(encoding="utf-8")
            except (UnicodeDecodeError, PermissionError):
                pass
    return files


# ---------------------------------------------------------------------------
# API
# ---------------------------------------------------------------------------

def deploy(project_id: str, files: dict[str, str], port: int = 8000,
           preview: bool = True) -> dict:
    server = get_server()
    try:
        r = httpx.post(
            f"{server}/deploy/build",
            json={"project_id": project_id, "files": files, "port": port, "preview": preview},
            headers=_headers(),
            timeout=300,
        )
    except httpx.ConnectError:
        raise DeployError(f"Не удалось подключиться к {server}. Проверь адрес сервера: pulse config --server <url>")
    if r.status_code == 401:
        raise DeployError("Неверный токен. Обнови: pulse config --token <token>")
    if r.status_code >= 400:
        detail = r.json().get("detail", r.text) if r.headers.get("content-type", "").startswith("application/json") else r.text
        raise DeployError(f"Ошибка деплоя: {detail}")
    return r.json()


def generate_and_deploy(project_id: str, description: str, preview: bool = True) -> dict:
    server = get_server()
    try:
        r = httpx.post(
            f"{server}/deploy/generate",
            json={"project_id": project_id, "description": description, "preview": preview},
            headers=_headers(),
            timeout=300,
        )
    except httpx.ConnectError:
        raise DeployError(f"Не удалось подключиться к {server}.")
    if r.status_code == 401:
        raise DeployError("Неверный токен. Обнови: pulse config --token <token>")
    if r.status_code >= 400:
        detail = r.json().get("detail", r.text) if "application/json" in r.headers.get("content-type", "") else r.text
        raise DeployError(f"Ошибка: {detail}")
    return r.json()


def get_status(project_id: str) -> dict:
    r = httpx.get(f"{get_server()}/deploy/status/{project_id}", headers=_headers(), timeout=15)
    if r.status_code >= 400:
        raise DeployError(r.text)
    return r.json()


def get_logs(project_id: str, tail: int = 50) -> str:
    r = httpx.get(f"{get_server()}/deploy/logs/{project_id}",
                  params={"tail": tail}, headers=_headers(), timeout=15)
    if r.status_code >= 400:
        raise DeployError(r.text)
    return r.json().get("logs", "")

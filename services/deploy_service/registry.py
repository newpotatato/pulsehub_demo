from __future__ import annotations

import json
import threading
from pathlib import Path
from typing import Optional

from . import config

# Блокировка для безопасного конкурентного доступа из thread pool FastAPI
_lock = threading.Lock()


class ProjectRegistry:
    """Хранит конфигурацию задеплоенных проектов в JSON-файле на диске."""

    def __init__(self, projects_dir: Path) -> None:
        self._path = projects_dir / "port_registry.json"

    def _load(self) -> dict:
        if self._path.exists():
            return json.loads(self._path.read_text(encoding="utf-8"))
        return {}

    def _save(self, data: dict) -> None:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        self._path.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")

    def get(self, project_id: str) -> Optional[dict]:
        with _lock:
            return self._load().get(project_id)

    def allocate_port(self, project_id: str, image: str, container_port: int) -> int:
        with _lock:
            data = self._load()
            # Проект уже зарегистрирован — возвращаем существующий порт (идемпотентность)
            if project_id in data:
                return data[project_id]["port"]
            used = {v["port"] for v in data.values()}
            for port in range(config.PORT_RANGE_START, config.PORT_RANGE_END + 1):
                if port not in used:
                    data[project_id] = {
                        "image": image,
                        "port": port,
                        "container_port": container_port,
                        "previous_image": None,
                    }
                    self._save(data)
                    return port
            raise RuntimeError("Нет свободных портов в диапазоне.")

    def update_image(self, project_id: str, image_tag: str) -> None:
        """Обновляет текущий образ, сохраняя предыдущий для возможности rollback."""
        with _lock:
            data = self._load()
            if project_id in data:
                data[project_id]["previous_image"] = data[project_id].get("image")
                data[project_id]["image"] = image_tag
                self._save(data)

    def set_active_slot(self, project_id: str, slot: str, port: int, image: str) -> None:
        """Сохраняет активный слот, порт слота, образ слота и текущий образ проекта."""
        with _lock:
            data = self._load()
            if project_id in data:
                data[project_id]["active_slot"] = slot
                data[project_id][f"{slot}_port"] = port
                data[project_id][f"{slot}_image"] = image
                data[project_id]["image"] = image
                self._save(data)

    def allocate_preview_port(self, project_id: str) -> int:
        """Выделяет порт для preview-слота и сохраняет его в реестре."""
        with _lock:
            data = self._load()
            all_used: set[int] = set()
            for v in data.values():
                for key in ("port", "blue_port", "green_port", "preview_port"):
                    if v.get(key):
                        all_used.add(v[key])
            for port in range(config.PORT_RANGE_START, config.PORT_RANGE_END + 1):
                if port not in all_used:
                    if project_id in data:
                        data[project_id]["preview_port"] = port
                    self._save(data)
                    return port
            raise RuntimeError("Нет свободных портов для preview.")

    def allocate_slot_port(self, project_id: str, slot: str) -> int:
        """Выделяет порт для указанного blue/green слота и сохраняет его в реестре."""
        with _lock:
            data = self._load()
            all_used: set[int] = set()
            for v in data.values():
                for key in ("port", "blue_port", "green_port", "preview_port"):
                    if v.get(key):
                        all_used.add(v[key])
            for port in range(config.PORT_RANGE_START, config.PORT_RANGE_END + 1):
                if port not in all_used:
                    if project_id in data:
                        data[project_id][f"{slot}_port"] = port
                    self._save(data)
                    return port
            raise RuntimeError(f"Нет свободных портов для слота {slot}.")

    def list_all(self) -> dict:
        with _lock:
            return self._load()

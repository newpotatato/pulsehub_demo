"""deploy_auto — полный флоу деплоя из исходного кода.

Запускается на машине разработчика (внутри MCP адаптера).
Делает: валидация → Dockerfile → docker build → docker push → createDomain → push → health check.
"""
from __future__ import annotations

import os
import re
import subprocess
import time
from pathlib import Path
from typing import Optional

import httpx

# ---------------------------------------------------------------------------
# Константы безопасности
# ---------------------------------------------------------------------------

PROJECT_ID_RE = re.compile(r"^[a-z0-9][a-z0-9-]{1,50}[a-z0-9]$")

# Допустимые базовые образы (все остальные — предупреждение, не блок)
APPROVED_BASE_IMAGES = {
    "python", "node", "golang", "go", "alpine", "ubuntu", "debian",
    "nginx", "ruby", "openjdk", "eclipse-temurin",
}

# Паттерны в Dockerfile которые блокируем полностью
DOCKERFILE_BLOCKED_PATTERNS: list[tuple[str, str]] = [
    (r"--privileged", "привилегированный режим запрещён"),
    (r"--cap-add\s+SYS_ADMIN", "SYS_ADMIN capability запрещена"),
    (r"--network\s+host", "host network запрещён"),
    (r"\bchmod\s+777\b", "chmod 777 запрещён"),
    (r"curl\s+[^|]+\|\s*(ba)?sh", "curl | bash запрещён"),
    (r"wget\s+[^|]+\|\s*(ba)?sh", "wget | bash запрещён"),
]

# Файлы которые не должны попасть в образ
SENSITIVE_FILE_PATTERNS = [
    r"^\.env$",
    r"^\.env\.",
    r"id_rsa",
    r"id_ed25519",
    r"\.pem$",
    r"\.key$",
    r"secret",
    r"credential",
    r"password",
    r"\.p12$",
    r"\.pfx$",
]

MAX_PROJECT_SIZE_MB = 500
MAX_FILE_COUNT = 10_000
BUILD_TIMEOUT_S = 600      # 10 минут
PUSH_TIMEOUT_S = 300       # 5 минут
HEALTH_TIMEOUT_S = 120     # 2 минуты ждём старт
HEALTH_INTERVAL_S = 5


class SecurityError(Exception):
    """Блокирующая проблема безопасности — деплой остановлен."""


class BuildError(Exception):
    """Ошибка сборки образа."""


# ---------------------------------------------------------------------------
# Определение типа проекта
# ---------------------------------------------------------------------------

def detect_project_type(directory: Path) -> str:
    files = {f.name.lower() for f in directory.iterdir() if f.is_file()}
    content = {}

    def _read(name: str) -> str:
        p = directory / name
        if p.exists():
            try:
                return p.read_text(encoding="utf-8", errors="ignore").lower()
            except OSError:
                return ""
        return ""

    req = _read("requirements.txt") + _read("pyproject.toml") + _read("setup.py")
    pkg = _read("package.json")

    if "anthropic" in req and "mcp" in req:
        return "agent"
    if "fastapi" in req or "uvicorn" in req:
        return "fastapi"
    if "flask" in req:
        return "flask"
    if "django" in req:
        return "django"
    if req and ("requirements.txt" in files or "pyproject.toml" in files):
        return "python"
    if "next" in pkg and "package.json" in files:
        return "nextjs"
    if "express" in pkg or "fastify" in pkg:
        return "node"
    if "package.json" in files:
        return "node"
    if "go.mod" in files:
        return "go"
    if "gemfile" in files:
        return "ruby"
    if "pom.xml" in files or "build.gradle" in files:
        return "java"

    return "unknown"


# ---------------------------------------------------------------------------
# Генерация безопасного Dockerfile
# ---------------------------------------------------------------------------

_DOCKERFILES: dict[str, str] = {

    "agent": """\
FROM python:3.12-slim
WORKDIR /app
RUN groupadd -r app && useradd -r -g app app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY . .
RUN find /app -name ".env*" -delete
RUN chown -R app:app /app
USER app
EXPOSE {port}
HEALTHCHECK --interval=30s --timeout=15s --start-period=60s --retries=3 \\
    CMD python -c "import urllib.request; urllib.request.urlopen('http://localhost:{port}/health')"
CMD ["uvicorn", "main:app", "--host", "0.0.0.0", "--port", "{port}"]
""",

    "fastapi": """\
FROM python:3.11-slim
WORKDIR /app
RUN groupadd -r app && useradd -r -g app app
COPY requirements*.txt ./
RUN pip install --no-cache-dir -r requirements.txt
COPY . .
# Не копируем .env файлы в образ
RUN find /app -name ".env*" -delete
RUN chown -R app:app /app
USER app
EXPOSE {port}
HEALTHCHECK --interval=30s --timeout=10s --start-period=40s --retries=3 \\
    CMD python -c "import urllib.request; urllib.request.urlopen('http://localhost:{port}/health')"
CMD ["uvicorn", "main:app", "--host", "0.0.0.0", "--port", "{port}"]
""",

    "flask": """\
FROM python:3.11-slim
WORKDIR /app
RUN groupadd -r app && useradd -r -g app app
COPY requirements*.txt ./
RUN pip install --no-cache-dir -r requirements.txt
COPY . .
RUN find /app -name ".env*" -delete
RUN chown -R app:app /app
USER app
EXPOSE {port}
HEALTHCHECK --interval=30s --timeout=10s --start-period=40s --retries=3 \\
    CMD python -c "import urllib.request; urllib.request.urlopen('http://localhost:{port}/health')"
CMD ["python", "main.py"]
""",

    "django": """\
FROM python:3.11-slim
WORKDIR /app
RUN groupadd -r app && useradd -r -g app app
COPY requirements*.txt ./
RUN pip install --no-cache-dir -r requirements.txt
COPY . .
RUN find /app -name ".env*" -delete
RUN chown -R app:app /app
USER app
EXPOSE {port}
HEALTHCHECK --interval=30s --timeout=10s --start-period=40s --retries=3 \\
    CMD python -c "import urllib.request; urllib.request.urlopen('http://localhost:{port}/health')"
CMD ["python", "manage.py", "runserver", "0.0.0.0:{port}"]
""",

    "python": """\
FROM python:3.11-slim
WORKDIR /app
RUN groupadd -r app && useradd -r -g app app
COPY requirements*.txt ./
RUN pip install --no-cache-dir -r requirements.txt
COPY . .
RUN find /app -name ".env*" -delete
RUN chown -R app:app /app
USER app
EXPOSE {port}
HEALTHCHECK --interval=30s --timeout=10s --start-period=40s --retries=3 \\
    CMD python -c "import urllib.request; urllib.request.urlopen('http://localhost:{port}/health')"
CMD ["python", "main.py"]
""",

    "node": """\
FROM node:20-alpine
WORKDIR /app
RUN addgroup -S app && adduser -S app -G app
COPY package*.json ./
RUN npm ci --only=production && npm cache clean --force
COPY . .
RUN find /app -name ".env*" -delete
RUN chown -R app:app /app
USER app
EXPOSE {port}
HEALTHCHECK --interval=30s --timeout=10s --start-period=40s --retries=3 \\
    CMD node -e "require('http').get('http://localhost:{port}/health',r=>process.exit(r.statusCode===200?0:1))"
CMD ["node", "index.js"]
""",

    "nextjs": """\
FROM node:20-alpine AS builder
WORKDIR /app
COPY package*.json ./
RUN npm ci
COPY . .
RUN npm run build

FROM node:20-alpine
WORKDIR /app
RUN addgroup -S app && adduser -S app -G app
COPY --from=builder /app/.next ./.next
COPY --from=builder /app/node_modules ./node_modules
COPY --from=builder /app/package.json .
RUN chown -R app:app /app
USER app
EXPOSE {port}
HEALTHCHECK --interval=30s --timeout=10s --start-period=40s --retries=3 \\
    CMD node -e "require('http').get('http://localhost:{port}/health',r=>process.exit(r.statusCode===200?0:1))"
CMD ["npm", "start"]
""",

    "go": """\
FROM golang:1.22-alpine AS builder
WORKDIR /app
COPY go.mod go.sum ./
RUN go mod download
COPY . .
RUN CGO_ENABLED=0 GOOS=linux go build -trimpath -ldflags="-s -w" -o server .

FROM alpine:3.19
RUN apk add --no-cache ca-certificates && \\
    addgroup -S app && adduser -S app -G app
WORKDIR /app
COPY --from=builder /app/server .
RUN chown -R app:app /app
USER app
EXPOSE {port}
HEALTHCHECK --interval=30s --timeout=10s --start-period=10s --retries=3 \\
    CMD wget -qO- http://localhost:{port}/health || exit 1
CMD ["./server"]
""",

    "ruby": """\
FROM ruby:3.3-slim
WORKDIR /app
RUN groupadd -r app && useradd -r -g app app
COPY Gemfile Gemfile.lock ./
RUN bundle install --without development test
COPY . .
RUN find /app -name ".env*" -delete
RUN chown -R app:app /app
USER app
EXPOSE {port}
HEALTHCHECK --interval=30s --timeout=10s --start-period=40s --retries=3 \\
    CMD ruby -e "require 'net/http'; exit Net::HTTP.get_response(URI('http://localhost:{port}/health')).code == '200' ? 0 : 1"
CMD ["ruby", "app.rb"]
""",

    "unknown": """\
# Тип проекта не определён — используй как шаблон и замени CMD
FROM ubuntu:22.04
WORKDIR /app
RUN groupadd -r app && useradd -r -g app app
COPY . .
RUN find /app -name ".env*" -delete
RUN chown -R app:app /app
USER app
EXPOSE {port}
HEALTHCHECK --interval=30s --timeout=10s --start-period=40s --retries=3 \\
    CMD curl -f http://localhost:{port}/health || exit 1
CMD ["echo", "Замени эту команду на запуск твоего сервиса"]
""",
}


def generate_dockerfile(project_type: str, port: int) -> str:
    template = _DOCKERFILES.get(project_type, _DOCKERFILES["unknown"])
    return template.format(port=port)


# ---------------------------------------------------------------------------
# Валидация
# ---------------------------------------------------------------------------

def validate_project_id(name: str) -> str:
    name = name.lower().strip()
    if not PROJECT_ID_RE.match(name):
        raise SecurityError(
            f"Недопустимое имя проекта '{name}'. "
            "Только строчные буквы, цифры, дефис. Длина 3–52 символа."
        )
    return name


def check_project_size(directory: Path) -> None:
    total_size = 0
    file_count = 0
    for p in directory.rglob("*"):
        if p.is_file():
            file_count += 1
            total_size += p.stat().st_size
            if file_count > MAX_FILE_COUNT:
                raise SecurityError(
                    f"Слишком много файлов в проекте (>{MAX_FILE_COUNT}). "
                    "Добавь ненужные директории в .dockerignore."
                )
    size_mb = total_size / 1024 / 1024
    if size_mb > MAX_PROJECT_SIZE_MB:
        raise SecurityError(
            f"Размер проекта {size_mb:.0f}MB превышает лимит {MAX_PROJECT_SIZE_MB}MB. "
            "Добавь большие файлы в .dockerignore."
        )


def check_sensitive_files(directory: Path) -> list[str]:
    """Возвращает список предупреждений о чувствительных файлах."""
    warnings = []
    patterns = [re.compile(p, re.IGNORECASE) for p in SENSITIVE_FILE_PATTERNS]
    for p in directory.rglob("*"):
        if p.is_file():
            name = p.name
            if any(pat.search(name) for pat in patterns):
                # Проверяем нет ли .dockerignore который их исключает
                dockerignore = directory / ".dockerignore"
                if not dockerignore.exists():
                    warnings.append(
                        f"⚠️  Найден чувствительный файл: {p.relative_to(directory)}\n"
                        f"   Добавь в .dockerignore или убедись что он не содержит секретов."
                    )
    return warnings


def validate_existing_dockerfile(dockerfile_path: Path) -> list[str]:
    """Проверяет Dockerfile на опасные паттерны. Возвращает список проблем."""
    issues = []
    content = dockerfile_path.read_text(encoding="utf-8", errors="ignore")

    for pattern, reason in DOCKERFILE_BLOCKED_PATTERNS:
        if re.search(pattern, content, re.IGNORECASE):
            issues.append(f"🚫 БЛОКИРОВАНО: {reason}")

    # Предупреждения (не блокируем)
    if re.search(r"^USER\s+root", content, re.MULTILINE | re.IGNORECASE):
        issues.append("⚠️  Контейнер запускается от root. Рекомендуется создать отдельного пользователя.")

    # Проверяем базовый образ
    for line in content.splitlines():
        line = line.strip()
        if line.upper().startswith("FROM") and "scratch" not in line.lower():
            parts = line.split()
            if len(parts) >= 2:
                image = parts[1].split(":")[0].split("/")[-1].lower()
                if image not in APPROVED_BASE_IMAGES and not line.endswith("AS builder"):
                    issues.append(
                        f"⚠️  Базовый образ '{image}' не из одобренного списка. "
                        f"Одобренные: {', '.join(sorted(APPROVED_BASE_IMAGES))}"
                    )

    return issues


def ensure_dockerignore(directory: Path) -> None:
    """Создаёт .dockerignore если его нет, добавляет базовые исключения."""
    path = directory / ".dockerignore"
    base_ignores = [
        ".env", ".env.*", "*.env",
        ".git", ".gitignore",
        "__pycache__", "*.pyc", "*.pyo",
        "node_modules",
        ".DS_Store",
        "*.log",
        "*.key", "*.pem", "*.p12", "*.pfx",
        "id_rsa", "id_ed25519",
    ]
    if not path.exists():
        path.write_text("\n".join(base_ignores) + "\n", encoding="utf-8")
    else:
        # Добавляем только отсутствующие строки
        existing = set(path.read_text().splitlines())
        missing = [line for line in base_ignores if line not in existing]
        if missing:
            with path.open("a") as f:
                f.write("\n" + "\n".join(missing) + "\n")


# ---------------------------------------------------------------------------
# Pre-deploy статический анализ
# ---------------------------------------------------------------------------

_SOURCE_EXTS: dict[str, tuple[str, ...]] = {
    "agent":   (".py",),
    "fastapi": (".py",),
    "flask":   (".py",),
    "django":  (".py",),
    "python":  (".py",),
    "node":    (".js", ".ts", ".mjs", ".cjs"),
    "nextjs":  (".js", ".ts", ".jsx", ".tsx"),
    "go":      (".go",),
    "ruby":    (".rb",),
    "java":    (".java",),
    "unknown": (".py", ".js", ".ts", ".go", ".rb"),
}

# Паттерны для поиска /health endpoint
_HEALTH_PATTERNS: dict[str, list[str]] = {
    "agent":   [r'@\w+\.get\(.*["\']\/health["\']', r'["\']\/health["\']'],
    "fastapi": [r'@\w+\.get\(.*["\']\/health["\']', r'["\']\/health["\']'],
    "flask":   [r'@\w+\.route\(.*["\']\/health["\']', r'["\']\/health["\']'],
    "django":  [r'path\(.*health', r'url\(.*health'],
    "python":  [r'["\']\/health["\']'],
    "node":    [r'\.(get|all|use)\(.*["\']\/health["\']'],
    "nextjs":  [r'["\']\/health["\']'],
    "go":      [r'["\']\/health["\']', r'HandleFunc\(.*health'],
    "ruby":    [r"(get|map)\s+['\"]\/health['\"]"],
    "java":    [r'["\']\/health["\']', r'@GetMapping.*health'],
    "unknown": [r'["\']\/health["\']'],
}

# Ожидаемые точки входа (предупреждаем если нет)
_ENTRY_FILES: dict[str, list[str]] = {
    "agent":   ["main.py"],
    "fastapi": ["main.py", "app.py", "server.py", "api.py"],
    "flask":   ["main.py", "app.py", "server.py", "wsgi.py"],
    "django":  ["manage.py"],
    "python":  ["main.py", "app.py", "server.py", "run.py"],
    "go":      ["main.go"],
    "ruby":    ["app.rb", "config.ru", "server.rb"],
    "node":    [],  # определяется из package.json
    "nextjs":  [],
    "java":    [],
    "unknown": [],
}

# Файлы зависимостей per project type
_DEPENDENCY_FILES: dict[str, list[str]] = {
    "agent":   ["requirements.txt"],
    "fastapi": ["requirements.txt", "pyproject.toml"],
    "flask":   ["requirements.txt", "pyproject.toml"],
    "django":  ["requirements.txt", "pyproject.toml"],
    "python":  ["requirements.txt", "pyproject.toml"],
    "node":    ["package.json"],
    "nextjs":  ["package.json"],
    "go":      ["go.mod"],
    "ruby":    ["Gemfile"],
}

# Захардкоженные секреты в исходниках
_SECRET_RE: list[tuple[re.Pattern, str]] = [
    (re.compile(r'(?i)password\s*=\s*["\'][^"\'${\s]{8,}["\']'), "захардкоженный пароль"),
    (re.compile(r'(?i)secret_key\s*=\s*["\'][^"\'${\s]{8,}["\']'), "захардкоженный secret_key"),
    (re.compile(r'(?i)api_key\s*=\s*["\'][^"\'${\s]{8,}["\']'), "захардкоженный API ключ"),
    (re.compile(r'sk-[a-zA-Z0-9]{20,}'), "похоже на ключ OpenAI/Anthropic"),
    (re.compile(r'AKIA[0-9A-Z]{16}'), "похоже на ключ AWS"),
    (re.compile(r'(?i)database_url\s*=\s*["\']postgresql://[^"\']{8,}["\']'), "строка подключения к БД"),
]

_SKIP_DIRS = {
    "node_modules", ".git", "__pycache__", ".venv", "venv",
    "vendor", "dist", "build", ".next", "target",
}


def _source_files(directory: Path, project_type: str):
    exts = _SOURCE_EXTS.get(project_type, ())
    for p in directory.rglob("*"):
        if any(part in _SKIP_DIRS for part in p.parts):
            continue
        if p.is_file() and p.suffix in exts:
            yield p


def _check_dependency_file(directory: Path, project_type: str, errors: list[str]) -> None:
    expected = _DEPENDENCY_FILES.get(project_type, [])
    if not expected:
        return
    found = [(directory / f) for f in expected if (directory / f).exists()]
    if not found:
        errors.append(
            f"Файл зависимостей не найден. Ожидается один из: {', '.join(expected)}.\n"
            f"Создай его перед деплоем."
        )
        return
    content = found[0].read_text(encoding="utf-8", errors="ignore").strip()
    if not content:
        errors.append(f"{found[0].name} пустой. Добавь зависимости проекта.")


def _check_entry_point(
    directory: Path, project_type: str,
    errors: list[str], warnings: list[str],
) -> None:
    expected = _ENTRY_FILES.get(project_type, [])
    if not expected:
        return
    if not any((directory / f).exists() for f in expected):
        warnings.append(
            f"⚠️  Точка входа не найдена. Ожидается один из: {', '.join(expected)}.\n"
            f"   Убедись что CMD в Dockerfile запускает правильный файл."
        )


def _check_health_endpoint(
    directory: Path, project_type: str, warnings: list[str],
) -> None:
    """Ищет /health endpoint в исходниках. Предупреждает если не найден."""
    # NextJS: специальные пути
    if project_type == "nextjs":
        nextjs_health_paths = [
            directory / "pages" / "api" / "health.js",
            directory / "pages" / "api" / "health.ts",
            directory / "app" / "health" / "route.ts",
            directory / "app" / "health" / "route.js",
        ]
        if any(p.exists() for p in nextjs_health_paths):
            return

    patterns = [re.compile(p, re.IGNORECASE) for p in _HEALTH_PATTERNS.get(project_type, [])]
    if not patterns:
        return

    for src in _source_files(directory, project_type):
        try:
            text = src.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        if any(pat.search(text) for pat in patterns):
            return

    warnings.append(
        "⚠️  Эндпоинт GET /health не найден в исходниках.\n"
        "   Деплой ждёт HTTP 200 от /health для подтверждения успешного запуска.\n"
        "   Если /health не ответит за 60 секунд — контейнер откатится.\n"
        "   Пример (FastAPI):\n"
        "     @app.get('/health')\n"
        "     def health(): return {'status': 'ok'}"
    )


def _check_python_syntax(directory: Path, errors: list[str]) -> None:
    # Проверяем только файлы в корне и на один уровень вглубь (быстро)
    py_files = [
        f for f in _source_files(directory, "python")
        if len(f.relative_to(directory).parts) <= 2
    ][:20]
    bad: list[str] = []
    for f in py_files:
        try:
            r = subprocess.run(
                ["python", "-m", "py_compile", str(f)],
                capture_output=True, text=True, timeout=10,
            )
            if r.returncode != 0:
                bad.append(f"  {f.relative_to(directory)}: {r.stderr.strip()}")
        except (subprocess.TimeoutExpired, FileNotFoundError):
            break  # python недоступен — пропускаем тихо
    if bad:
        errors.append("Синтаксические ошибки Python:\n" + "\n".join(bad))


def _check_hardcoded_secrets(
    directory: Path, project_type: str, warnings: list[str],
) -> None:
    found: list[str] = []
    for src in _source_files(directory, project_type):
        name_lower = src.name.lower()
        if any(x in name_lower for x in ("test", "spec", "example", "sample")):
            continue
        try:
            text = src.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        for pattern, label in _SECRET_RE:
            if pattern.search(text):
                found.append(f"  {src.relative_to(directory)}: {label}")
                break  # одно предупреждение на файл
        if len(found) >= 5:
            break
    if found:
        warnings.append(
            "⚠️  Возможные захардкоженные секреты в исходниках:\n"
            + "\n".join(found)
            + "\n   Используй переменные окружения вместо значений в коде."
        )


def pre_deploy_validate(
    directory: Path, project_type: str, port: int,
) -> tuple[list[str], list[str]]:
    """
    Статический анализ проекта перед сборкой Docker образа.
    Возвращает (errors, warnings).
    errors  — блокируют деплой.
    warnings — добавляются к результату, не блокируют.
    """
    errors: list[str] = []
    warnings: list[str] = []

    _check_dependency_file(directory, project_type, errors)
    _check_entry_point(directory, project_type, errors, warnings)
    _check_health_endpoint(directory, project_type, warnings)

    if project_type in ("fastapi", "flask", "django", "python"):
        _check_python_syntax(directory, errors)

    _check_hardcoded_secrets(directory, project_type, warnings)

    return errors, warnings


# ---------------------------------------------------------------------------
# Docker build / push
# ---------------------------------------------------------------------------

def _run_cmd(cmd: list[str], timeout_s: int, step: str) -> str:
    try:
        result = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=timeout_s,
        )
    except subprocess.TimeoutExpired:
        raise BuildError(f"{step} превысил таймаут {timeout_s}с.")
    if result.returncode != 0:
        raise BuildError(f"{step} завершился с ошибкой:\n{result.stderr.strip()}")
    return result.stdout.strip()


def docker_build(tag: str, directory: Path) -> None:
    _run_cmd(
        ["docker", "build", "--platform", "linux/amd64", "-t", tag, str(directory)],
        BUILD_TIMEOUT_S,
        "docker build",
    )


def docker_push(tag: str, registry: str) -> None:
    # Принудительно проверяем что тег ведёт на наш registry
    if not tag.startswith(registry.rstrip("/")):
        raise SecurityError(
            f"Образ '{tag}' не принадлежит registry '{registry}'. "
            f"Деплой возможен только из доверенного registry."
        )
    _run_cmd(["docker", "push", tag], PUSH_TIMEOUT_S, "docker push")


# ---------------------------------------------------------------------------
# Health check после деплоя
# ---------------------------------------------------------------------------

def wait_for_health(url: str, timeout_s: int = HEALTH_TIMEOUT_S) -> bool:
    deadline = time.time() + timeout_s
    while time.time() < deadline:
        try:
            r = httpx.get(url, timeout=5)
            if r.status_code == 200:
                return True
        except Exception:
            pass
        time.sleep(HEALTH_INTERVAL_S)
    return False


# ---------------------------------------------------------------------------
# Главная функция — полный флоу
# ---------------------------------------------------------------------------

def run_deploy_auto(
    directory: str,
    name: Optional[str],
    port: int,
    registry: str,
) -> dict:
    """
    Полный флоу деплоя из исходного кода.
    Возвращает словарь с результатами каждого шага и итоговым URL.
    """
    result: dict = {
        "steps": [],
        "warnings": [],
        "blocked": [],
        "image_tag": None,
        "url": None,
        "status": "pending",
    }

    def step(msg: str):
        result["steps"].append(msg)

    cwd = Path(directory).resolve()
    if not cwd.is_dir():
        raise SecurityError(f"Директория не найдена: {directory}")

    # --- 1. Определяем имя проекта ---
    if not name:
        name = cwd.name.lower().replace("_", "-").replace(" ", "-")
    name = validate_project_id(name)
    step(f"📦 Проект: {name}")

    # --- 2. Проверяем размер ---
    step("🔍 Проверка размера проекта...")
    check_project_size(cwd)

    # --- 3. Проверяем чувствительные файлы ---
    sensitive_warnings = check_sensitive_files(cwd)
    result["warnings"].extend(sensitive_warnings)

    # --- 4. Убеждаемся что .dockerignore есть ---
    ensure_dockerignore(cwd)
    step("✅ .dockerignore проверен")

    # --- 5. Определяем тип проекта ---
    project_type = detect_project_type(cwd)
    step(f"🔎 Тип проекта: {project_type}")

    # --- 5.5 Статический анализ перед сборкой ---
    step("🔬 Анализ проекта...")
    pre_errors, pre_warnings = pre_deploy_validate(cwd, project_type, port)
    result["warnings"].extend(pre_warnings)
    if pre_errors:
        result["status"] = "validation_failed"
        raise SecurityError(
            "Проект не готов к деплою:\n\n" + "\n\n".join(pre_errors)
        )
    step("✅ Анализ пройден")

    # --- 6. Dockerfile ---
    dockerfile_path = cwd / "Dockerfile"
    if dockerfile_path.exists():
        step("📄 Dockerfile найден — проверяем безопасность...")
        issues = validate_existing_dockerfile(dockerfile_path)
        blocked = [i for i in issues if i.startswith("🚫")]
        warnings = [i for i in issues if i.startswith("⚠️")]
        result["warnings"].extend(warnings)
        if blocked:
            result["blocked"].extend(blocked)
            result["status"] = "blocked"
            raise SecurityError(
                "Dockerfile содержит запрещённые инструкции:\n" + "\n".join(blocked)
            )
    else:
        step(f"📝 Dockerfile не найден — генерирую для {project_type}...")
        content = generate_dockerfile(project_type, port)
        dockerfile_path.write_text(content, encoding="utf-8")
        step("✅ Dockerfile создан")

    # --- 7. Тег образа ---
    timestamp = int(time.time())
    image_tag = f"{registry.rstrip('/')}/{name}:v{timestamp}"
    result["image_tag"] = image_tag
    step(f"🏷️  Тег: {image_tag}")

    # --- 8. docker build ---
    step("🔨 docker build...")
    docker_build(image_tag, cwd)
    step("✅ Образ собран")

    # --- 9. docker push ---
    step("📤 docker push...")
    docker_push(image_tag, registry)
    step("✅ Образ отправлен в registry")

    result["status"] = "built"
    return result

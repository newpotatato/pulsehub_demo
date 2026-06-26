"""Нормализация проекта перед деплоем — без LLM, без Docker.

Что делает:
  1. Определяет тип проекта (fastapi / flask / node / go)
  2. Добавляет GET /health если нет
  3. Генерирует Dockerfile если нет
  4. Дополняет requirements.txt если неполный
"""
from __future__ import annotations

import ast
import re
from pathlib import Path


# ---------------------------------------------------------------------------
# Pre-flight: проверка синтаксиса Python
# ---------------------------------------------------------------------------

def check_syntax(project_dir: Path) -> list[str]:
    """Проверяет синтаксис всех .py файлов. Возвращает список ошибок."""
    errors: list[str] = []
    for f in sorted(project_dir.glob("*.py")):
        try:
            ast.parse(f.read_text(encoding="utf-8", errors="ignore"))
        except SyntaxError as e:
            errors.append(f"{f.name} строка {e.lineno}: {e.msg}")
    return errors

# ---------------------------------------------------------------------------
# Определение типа проекта
# ---------------------------------------------------------------------------

def detect_type(project_dir: Path) -> str:
    if (project_dir / "package.json").exists():
        return "node"
    if list(project_dir.glob("*.go")):
        return "go"
    for f in project_dir.glob("*.py"):
        text = f.read_text(encoding="utf-8", errors="ignore").lower()
        if "fastapi" in text:
            return "fastapi"
        if "flask" in text:
            return "flask"
    if list(project_dir.glob("*.py")):
        return "fastapi"
    return "fastapi"


def find_main_file(project_dir: Path, project_type: str) -> Path | None:
    candidates = {
        "fastapi": ["main.py", "app.py", "server.py"],
        "flask":   ["main.py", "app.py", "server.py"],
        "node":    ["index.js", "server.js", "app.js", "main.js"],
        "go":      ["main.go"],
    }
    for name in candidates.get(project_type, []):
        p = project_dir / name
        if p.exists():
            return p
    ext = {"fastapi": ".py", "flask": ".py", "node": ".js", "go": ".go"}.get(project_type, ".py")
    files = list(project_dir.glob(f"*{ext}"))
    return files[0] if files else None


# ---------------------------------------------------------------------------
# Проверка /health
# ---------------------------------------------------------------------------

_HEALTH_PATTERNS = {
    "fastapi": r'@\w+\.(get|route)\s*\(\s*["\']\/health["\']',
    "flask":   r'@\w+\.(get|route)\s*\(\s*["\']\/health["\']',
    "node":    r'\w+\.(get|all)\s*\(\s*["\']\/health["\']',
    "go":      r'HandleFunc\s*\(\s*["\']\/health["\']',
}


def has_health(project_dir: Path, project_type: str) -> bool:
    pattern = _HEALTH_PATTERNS.get(project_type, r"/health")
    ext = {"fastapi": ".py", "flask": ".py", "node": ".js", "go": ".go"}.get(project_type, ".py")
    for f in project_dir.glob(f"*{ext}"):
        if re.search(pattern, f.read_text(encoding="utf-8", errors="ignore")):
            return True
    return False


# ---------------------------------------------------------------------------
# Добавление /health (append в конец файла — безопасно для всех фреймворков)
# ---------------------------------------------------------------------------

_HEALTH_SNIPPETS = {
    "fastapi": '''

@app.get("/health")
def _health():
    return {"status": "ok"}
''',
    "flask": '''

@app.get("/health")
def _health():
    return {"status": "ok"}
''',
    "node": '''

// PulseHub health check
app.get('/health', (_req, res) => res.json({ status: 'ok' }));
''',
    "go": '''

// PulseHub health check
func _pulseHealth(w http.ResponseWriter, r *http.Request) {
\tw.Header().Set("Content-Type", "application/json")
\tw.Write([]byte(`{"status":"ok"}`))
}
''',
}


def inject_health(main_file: Path, project_type: str) -> None:
    snippet = _HEALTH_SNIPPETS.get(project_type, "")
    if not snippet:
        return
    code = main_file.read_text(encoding="utf-8")
    main_file.write_text(code.rstrip() + "\n" + snippet, encoding="utf-8")


# ---------------------------------------------------------------------------
# Dockerfile
# ---------------------------------------------------------------------------

_DOCKERFILES = {
    "fastapi": """\
FROM python:3.11-slim
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY . .
EXPOSE {port}
CMD ["uvicorn", "main:app", "--host", "0.0.0.0", "--port", "{port}"]
""",
    "flask": """\
FROM python:3.11-slim
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY . .
EXPOSE {port}
CMD ["gunicorn", "main:app", "--bind", "0.0.0.0:{port}"]
""",
    "node": """\
FROM node:20-slim
WORKDIR /app
COPY package*.json ./
RUN npm ci --omit=dev
COPY . .
EXPOSE {port}
CMD ["node", "index.js"]
""",
    "go": """\
FROM golang:1.22-alpine AS builder
WORKDIR /app
COPY go.* ./
RUN go mod download
COPY . .
RUN go build -o server .

FROM alpine:3.19
WORKDIR /app
COPY --from=builder /app/server .
EXPOSE {port}
CMD ["./server"]
""",
}

_DEFAULT_PORTS = {"fastapi": 8000, "flask": 8000, "node": 3000, "go": 8080}


def detect_port(project_dir: Path, project_type: str) -> int:
    ext = {"fastapi": ".py", "flask": ".py", "node": ".js", "go": ".go"}.get(project_type, ".py")
    for f in project_dir.glob(f"*{ext}"):
        m = re.search(r"port\s*[=:]\s*(\d{4,5})", f.read_text(encoding="utf-8", errors="ignore"), re.IGNORECASE)
        if m:
            return int(m.group(1))
    return _DEFAULT_PORTS.get(project_type, 8000)


def generate_dockerfile(project_type: str, port: int) -> str:
    template = _DOCKERFILES.get(project_type, _DOCKERFILES["fastapi"])
    return template.replace("{port}", str(port))


# ---------------------------------------------------------------------------
# requirements.txt
# ---------------------------------------------------------------------------

_KNOWN = {"fastapi": "fastapi", "uvicorn": "uvicorn", "flask": "flask",
          "httpx": "httpx", "pydantic": "pydantic", "openai": "openai",
          "anthropic": "anthropic", "mcp": "mcp"}
_MANDATORY = {"fastapi": ["fastapi", "uvicorn[standard]"],
              "flask":   ["flask", "gunicorn"]}


def fix_requirements(project_dir: Path, main_file: Path, project_type: str) -> None:
    if project_type not in ("fastapi", "flask"):
        return
    req_path = project_dir / "requirements.txt"
    existing = req_path.read_text(encoding="utf-8") if req_path.exists() else ""
    present = {re.split(r"[<>=\[\s;]", l.strip(), 1)[0].lower() for l in existing.splitlines() if l.strip()}

    code = main_file.read_text(encoding="utf-8", errors="ignore")
    imports = set(re.findall(r"^\s*(?:from|import)\s+([a-zA-Z0-9_]+)", code, re.MULTILINE))
    lines = [l for l in existing.splitlines() if l.strip()]
    for mod, pkg in _KNOWN.items():
        if mod in imports and pkg.lower().split("[")[0] not in present:
            lines.append(pkg)
            present.add(pkg.lower().split("[")[0])
    for pkg in _MANDATORY.get(project_type, []):
        if pkg.lower().split("[")[0] not in present:
            lines.append(pkg)
    req_path.write_text("\n".join(lines) + "\n", encoding="utf-8")


# ---------------------------------------------------------------------------
# Главная функция
# ---------------------------------------------------------------------------

def normalize(project_dir: Path) -> list[str]:
    """Приводит проект к виду пригодному для деплоя. Возвращает список изменений."""
    syntax_errors = check_syntax(project_dir)
    if syntax_errors:
        raise ValueError("Синтаксические ошибки в коде:\n" + "\n".join(syntax_errors))

    changes: list[str] = []
    project_type = detect_type(project_dir)
    main_file = find_main_file(project_dir, project_type)
    port = detect_port(project_dir, project_type)

    if not has_health(project_dir, project_type):
        if main_file is None:
            raise ValueError(f"Не найден основной файл проекта в {project_dir}")
        inject_health(main_file, project_type)
        changes.append(f"добавлен GET /health в {main_file.name}")

    if not (project_dir / "Dockerfile").exists():
        (project_dir / "Dockerfile").write_text(generate_dockerfile(project_type, port), encoding="utf-8")
        changes.append(f"создан Dockerfile ({project_type}, порт {port})")

    if main_file and project_type in ("fastapi", "flask"):
        fix_requirements(project_dir, main_file, project_type)
        changes.append("requirements.txt обновлён")

    dockerignore = project_dir / ".dockerignore"
    if not dockerignore.exists():
        dockerignore.write_text(
            ".env\n.env.*\n__pycache__\n*.pyc\nnode_modules\n.git\n*.log\n", encoding="utf-8"
        )
        changes.append("создан .dockerignore")

    return changes

"""Статический анализ кода и генерация Dockerfile перед деплоем."""
from __future__ import annotations

import ast
import re

# ---------------------------------------------------------------------------
# Паттерны безопасности
# ---------------------------------------------------------------------------

_HARD_BLOCK: list[tuple[str, str]] = [
    (r'\beval\s*\(',                          "eval() запрещён"),
    (r'\bexec\s*\(',                          "exec() запрещён"),
    (r'\b__import__\s*\(',                    "__import__() запрещён"),
    (r'os\.system\s*\(',                      "os.system() запрещён"),
    (r'os\.popen\s*\(',                       "os.popen() запрещён"),
    (r'subprocess\.[^\n]*shell\s*=\s*True',   "subprocess с shell=True запрещён"),
    (r'\bctypes\b',                           "ctypes запрещён"),
    (r'importlib\.import_module',             "importlib.import_module() запрещён"),
    (r'socket\.[A-Z_]*SOCK_RAW',              "raw sockets запрещены"),
    (r'pty\.spawn',                           "pty.spawn() запрещён"),
    # попытки достучаться до метадаты облака
    (r'169\.254\.169\.254',                   "обращение к cloud metadata endpoint запрещено"),
]


def scan_python(filename: str, code: str) -> list[str]:
    issues: list[str] = []

    try:
        ast.parse(code)
    except SyntaxError as e:
        issues.append(f"SyntaxError в {filename}: {e}")
        return issues  # дальше не анализируем сломанный файл

    for pattern, msg in _HARD_BLOCK:
        if re.search(pattern, code, re.IGNORECASE):
            issues.append(f"{msg} (файл: {filename})")

    return issues


def scan_files(files: dict[str, str]) -> list[str]:
    """Сканирует все файлы проекта. Возвращает список нарушений (пустой = OK)."""
    issues: list[str] = []
    for filename, code in files.items():
        if filename.endswith(".py"):
            issues.extend(scan_python(filename, code))
    return issues


# ---------------------------------------------------------------------------
# Определение типа проекта и генерация Dockerfile
# ---------------------------------------------------------------------------

def detect_project_type(files: dict[str, str]) -> str:
    if "package.json" in files:
        return "node"
    if any(f.endswith(".go") for f in files):
        return "go"
    for name, code in files.items():
        if name.endswith(".py"):
            low = code.lower()
            if "fastapi" in low:
                return "fastapi"
            if "flask" in low:
                return "flask"
    if any(f.endswith(".py") for f in files):
        return "fastapi"
    return "fastapi"


_DOCKERFILES: dict[str, str] = {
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


def generate_dockerfile(project_type: str, port: int) -> str:
    return _DOCKERFILES.get(project_type, _DOCKERFILES["fastapi"]).replace("{port}", str(port))


# ---------------------------------------------------------------------------
# Нужен ли прокси-доступ (MCP / graph.pulsetracker.ru)
# ---------------------------------------------------------------------------

def needs_proxy_network(files: dict[str, str]) -> bool:
    content = " ".join(files.values())
    return any(kw in content for kw in ("GRAPH_MCP_URL", "graph_client", "streamablehttp", "mcp"))

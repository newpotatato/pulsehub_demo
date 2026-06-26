"""
PulseHub smoke tests.

Usage:
    python tests/smoke_test.py                          # local (http://localhost:8090)
    python tests/smoke_test.py https://xyz.ngrok-free.dev

Env vars (optional):
    PULSE_SERVER   — override server URL
    PULSE_TOKEN    — deploy service token (default: localdev-token)
"""
from __future__ import annotations

import os
import sys
import time
import httpx

SERVER = os.environ.get("PULSE_SERVER") or (sys.argv[1] if len(sys.argv) > 1 else "http://localhost:8090")
TOKEN  = os.environ.get("PULSE_TOKEN", "localdev-token")
HEADERS = {
    "Authorization": f"Bearer {TOKEN}",
    "ngrok-skip-browser-warning": "1",
}

PROJECT_ID = f"smoke-{int(time.time())}"
_client = httpx.Client(base_url=SERVER, headers=HEADERS, timeout=180)

PASS = "\033[32m✓\033[0m"
FAIL = "\033[31m✗\033[0m"
results: list[tuple[str, bool, str]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    results.append((name, ok, detail))
    icon = PASS if ok else FAIL
    print(f"  {icon}  {name}" + (f"  — {detail}" if detail else ""))


def section(title: str) -> None:
    print(f"\n{'─' * 55}")
    print(f"  {title}")
    print('─' * 55)


# ── 1. Инфраструктура ────────────────────────────────────────────

section("1. Infrastructure")

try:
    r = _client.get("/health")
    check("deploy-service /health", r.status_code == 200, r.text[:60])
except Exception as e:
    check("deploy-service /health", False, str(e))
    print("\n  Сервер недоступен — дальнейшие тесты прерваны.")
    sys.exit(1)


# ── 2. Auth ──────────────────────────────────────────────────────

section("2. Auth")

r = httpx.get(f"{SERVER}/deploy/status/any", headers={"ngrok-skip-browser-warning": "1"}, timeout=5)
check("Нет токена → 401", r.status_code == 401)

r = httpx.get(f"{SERVER}/deploy/status/any",
              headers={"Authorization": "Bearer wrong-token", "ngrok-skip-browser-warning": "1"}, timeout=5)
check("Неверный токен → 401", r.status_code == 401)


# ── 3. Code scanner ──────────────────────────────────────────────

section("3. Code scanner (security gates)")

def _build(files: dict, project: str | None = None) -> httpx.Response:
    return _client.post("/deploy/build", json={
        "project_id": project or PROJECT_ID,
        "files": files,
        "port": 8000,
        "preview": False,
    })

EVIL = {
    "eval()":                   "eval(input())",
    "exec()":                   "exec('import os')",
    "os.system()":              "import os; os.system('ls')",
    "subprocess shell=True":    "import subprocess; subprocess.run('ls', shell=True)",
    "ctypes":                   "import ctypes",
    "cloud metadata IP":        "import requests; requests.get('http://169.254.169.254')",
}

for label, bad_code in EVIL.items():
    r = _build({"main.py": bad_code}, project=f"smoke-evil-{int(time.time())}")
    check(f"Блокирует {label}", r.status_code == 422,
          r.json().get("detail", "")[:60] if r.status_code == 422 else f"got {r.status_code}")


# ── 4. Деплой нормального проекта ────────────────────────────────

section("4. Deploy — FastAPI project")

GOOD_MAIN = """\
from fastapi import FastAPI
app = FastAPI()

@app.get("/")
def root():
    return {"service": "smoke-test", "status": "ok"}

@app.get("/health")
def health():
    return {"status": "ok"}
"""

GOOD_REQS = "fastapi\nuvicorn[standard]\n"

r = _build({"main.py": GOOD_MAIN, "requirements.txt": GOOD_REQS})
deploy_ok = r.status_code == 200
check("POST /deploy/build → 200", deploy_ok, f"status={r.status_code}")

deployed_url: str | None = None
deployed_port: int | None = None

if deploy_ok:
    data = r.json()
    deployed_url  = data.get("url")
    deployed_port = data.get("port")
    check("Ответ содержит url",  bool(deployed_url),  deployed_url or "")
    check("Ответ содержит port", bool(deployed_port), str(deployed_port))
    check("active_slot = blue или green",
          data.get("active_slot") in ("blue", "green"), data.get("active_slot", ""))


# ── 5. Задеплоенный контейнер отвечает ───────────────────────────

section("5. Deployed container")

if deployed_port:
    time.sleep(1)
    for path, expected_key in [("/health", "status"), ("/", "service")]:
        try:
            r = httpx.get(f"http://localhost:{deployed_port}{path}", timeout=10)
            body = r.json()
            check(f"GET {path} → 200 + JSON", r.status_code == 200 and expected_key in body,
                  str(body)[:60])
        except Exception as e:
            check(f"GET {path}", False, str(e))
else:
    check("Контейнер (пропущен, деплой не удался)", False)


# ── 6. Status + Logs API ─────────────────────────────────────────

section("6. Status & Logs API")

r = _client.get(f"/deploy/status/{PROJECT_ID}")
check("GET /deploy/status → 200", r.status_code == 200, str(r.json())[:60])

if r.status_code == 200:
    s = r.json()
    check("status = running или healthy", s.get("status") in ("running", "healthy"), s.get("status", ""))

r = _client.get(f"/deploy/logs/{PROJECT_ID}", params={"tail": 10})
check("GET /deploy/logs → 200", r.status_code == 200)
if r.status_code == 200:
    logs = r.json().get("logs", "")
    check("Логи содержат uvicorn", "uvicorn" in logs.lower() or "application" in logs.lower(),
          logs[:80].replace("\n", " "))


# ── 7. Secrets API ───────────────────────────────────────────────

section("7. Secrets API")

r = _client.post(f"/deploy/secrets/{PROJECT_ID}", json={"key": "TEST_KEY", "value": "test-value-123"})
check("POST /deploy/secrets → 200", r.status_code == 200)

r = _client.get(f"/deploy/secrets/{PROJECT_ID}")
check("GET /deploy/secrets (список ключей)", r.status_code == 200)
if r.status_code == 200:
    keys = r.json().get("keys", [])
    check("TEST_KEY в списке", "TEST_KEY" in keys, str(keys))
    check("Значение не возвращается", all(isinstance(k, str) for k in keys))


# ── 8. History API ───────────────────────────────────────────────

section("8. Deploy history")

r = _client.get(f"/deploy/history/{PROJECT_ID}")
check("GET /deploy/history → 200", r.status_code == 200)
if r.status_code == 200:
    history = r.json()  # список напрямую
    if not isinstance(history, list):
        history = history.get("history", [])
    check("История не пуста", len(history) > 0, f"{len(history)} записей")
    if history:
        check("Запись содержит image_tag + status",
              "image_tag" in history[0] and "status" in history[0], str(history[0])[:60])


# ── 9. Rate limit ────────────────────────────────────────────────

section("9. Rate limit")

# Не деплоим реально — просто дёргаем несуществующий проект чтобы
# не тратить ресурсы. Если rate limit работает, на 11-м вызове будет 429.
rate_project = f"smoke-rate-{int(time.time())}"
got_429 = False
for i in range(12):
    r = _client.post("/deploy/build", json={
        "project_id": rate_project,
        "files": {"main.py": "x"},
        "port": 8000, "preview": False,
    })
    if r.status_code == 429:
        got_429 = True
        check(f"Rate limit 429 на попытке {i+1}", True, r.json().get("detail", "")[:60])
        break
check("Rate limit сработал", got_429)


# ── 10. Normalizer (клиентский, без сервера) ─────────────────────

section("10. Client normalizer (unit)")

import sys, pathlib
sys.path.insert(0, str(pathlib.Path(__file__).parent.parent / "pulse_client"))
from pulse_client import normalizer
import tempfile

with tempfile.TemporaryDirectory() as tmp:
    d = pathlib.Path(tmp)
    (d / "main.py").write_text("from fastapi import FastAPI\napp = FastAPI()\n")
    (d / "requirements.txt").write_text("fastapi\n")
    changes = normalizer.normalize(d)
    check("normalize() добавляет /health", any("health" in c for c in changes), str(changes))
    check("/health есть в файле после normalize",
          "@app.get(\"/health\")" in (d / "main.py").read_text() or
          "@app.get('/health')" in (d / "main.py").read_text())

# Синтаксическая ошибка
with tempfile.TemporaryDirectory() as tmp:
    d = pathlib.Path(tmp)
    (d / "main.py").write_text("def broken(\n")  # SyntaxError
    try:
        normalizer.normalize(d)
        check("SyntaxError → ValueError", False, "исключение не выброшено")
    except ValueError as e:
        check("SyntaxError → ValueError", True, str(e)[:60])


# ── Итог ─────────────────────────────────────────────────────────

section("Summary")

total  = len(results)
passed = sum(1 for _, ok, _ in results if ok)
failed = total - passed

print(f"\n  {PASS} {passed}/{total} passed", end="")
if failed:
    print(f"   {FAIL} {failed} failed:")
    for name, ok, detail in results:
        if not ok:
            print(f"       • {name}" + (f": {detail}" if detail else ""))
else:
    print("  — all good")
print()

sys.exit(0 if failed == 0 else 1)

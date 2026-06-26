#!/usr/bin/env bash
# PulseHub CLI launcher
# Usage: ./pulse.sh
#
# Первый запуск создаёт venv и ставит зависимости, дальше запускается мгновенно.
# Стек платформы (./dev.sh) должен быть поднят.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
CLI="$ROOT/cli"
VENV="$CLI/.venv"
PY="$VENV/bin/python"

if [ ! -x "$PY" ]; then
    echo "Первый запуск — ставим окружение CLI..."
    command -v python3 >/dev/null || { echo "python3 не найден — поставь Python 3.11+"; exit 1; }
    python3 -m venv "$VENV"
    "$PY" -m pip install -q -r "$CLI/requirements.txt"
    echo "Готово."
fi

export PYTHONIOENCODING=utf-8
cd "$CLI"
exec "$PY" pulse_cli.py

# PulseHub CLI launcher
# Usage: .\pulse.ps1
#
# Первый запуск создаёт venv и ставит зависимости (несколько секунд),
# дальше запускается мгновенно. Стек платформы (.\dev.ps1) должен быть поднят.

$ErrorActionPreference = "Stop"
$Root = $PSScriptRoot
$Cli  = "$Root\cli"
$Venv = "$Cli\.venv"
$Py   = "$Venv\Scripts\python.exe"

if (-not (Test-Path $Py)) {
    Write-Host "Первый запуск — ставим окружение CLI..." -ForegroundColor Cyan
    if (-not (Get-Command py -EA SilentlyContinue)) { Write-Host "Python не найден — поставь Python 3.11+" -ForegroundColor Red; exit 1 }
    py -3.11 -m venv $Venv
    & $Py -m pip install -q -r "$Cli\requirements.txt"
    Write-Host "Готово." -ForegroundColor Green
}

$env:PYTHONIOENCODING = "utf-8"
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8

Push-Location $Cli
& $Py pulse_cli.py
Pop-Location

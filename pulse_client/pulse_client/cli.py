"""PulseHub CLI — деплой без Docker."""
from __future__ import annotations

import re
import sys
from pathlib import Path

import click

from . import client, normalizer


def _slugify(name: str) -> str:
    slug = re.sub(r"[^a-z0-9-]", "-", name.lower()).strip("-")
    slug = re.sub(r"-+", "-", slug)
    return slug[:52]


def _print_ok(msg: str) -> None:
    click.echo(click.style("✓ ", fg="green") + msg)


def _print_step(msg: str) -> None:
    click.echo(click.style("  → ", fg="cyan") + msg)


def _print_err(msg: str) -> None:
    click.echo(click.style("✗ ", fg="red") + msg, err=True)


def _ensure_token() -> None:
    """Если токен не настроен — спросить интерактивно и сохранить."""
    if client.get_token():
        return
    click.echo("Для подключения к серверу нужен токен доступа.")
    click.echo(f"Сервер: {client.get_server()}\n")
    token = click.prompt("Токен", hide_input=True)
    if not token:
        _print_err("Токен не введён.")
        sys.exit(1)
    client.save_config({"token": token})
    _print_ok("Токен сохранён.\n")


def _do_deploy(path_or_desc: str, name: str | None, prod: bool, skip_normalize: bool) -> None:
    _ensure_token()

    project_dir = Path(path_or_desc)
    is_description = not project_dir.exists() or not project_dir.is_dir()

    if is_description:
        project_id = _slugify(name or "pulse-app")
        click.echo(f"\nПроект : {click.style(project_id, bold=True)}")
        click.echo("Режим  : генерация по описанию\n")
        _print_step("Генерируем и деплоим (до ~1 минуты)...")
        try:
            result = client.generate_and_deploy(project_id, path_or_desc, preview=not prod)
        except client.DeployError as e:
            _print_err(str(e))
            sys.exit(1)
    else:
        project_dir = project_dir.resolve()
        project_id = _slugify(name or project_dir.name)

        if not re.match(r"^[a-z0-9][a-z0-9\-]{1,62}[a-z0-9]$", project_id):
            _print_err(f"Имя '{project_id}' некорректно (латиница, цифры, дефис).")
            sys.exit(1)

        click.echo(f"\nПроект : {click.style(project_id, bold=True)}")
        click.echo(f"Папка  : {project_dir}")
        click.echo(f"Режим  : {'прод' if prod else 'preview'}\n")

        if not skip_normalize:
            _print_step("Нормализуем проект...")
            try:
                changes = normalizer.normalize(project_dir)
            except ValueError as e:
                _print_err(str(e))
                sys.exit(1)
            for ch in changes:
                _print_step(ch)
            if not changes:
                _print_step("Проект уже готов")

        _print_step(f"Отправляем файлы на сервер...")
        try:
            result = client.deploy(project_id, client.collect_files(project_dir), preview=not prod)
        except client.DeployError as e:
            _print_err(str(e))
            sys.exit(1)

    click.echo()
    _print_ok("Готово! Доступно по адресу:")
    click.echo(f"\n  {click.style(result.get('url', ''), fg='bright_blue', bold=True)}\n")


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

@click.group(invoke_without_command=True)
@click.argument("path_or_description", required=False, default=None)
@click.option("--name", "-n", default=None, help="Имя проекта")
@click.option("--prod", is_flag=True, default=False, help="Деплой в прод (blue/green)")
@click.option("--skip-normalize", is_flag=True, default=False)
@click.pass_context
def main(ctx: click.Context, path_or_description: str | None,
         name: str | None, prod: bool, skip_normalize: bool) -> None:
    """PulseHub — деплой твоего проекта без Docker.

    \b
    Примеры:
      pulse "сделай чат-бота для поддержки"
      pulse ./my-project
      pulse ./my-project --name my-bot --prod
    """
    if ctx.invoked_subcommand is None:
        if path_or_description is None:
            click.echo(ctx.get_help())
            return
        _do_deploy(path_or_description, name, prod, skip_normalize)


@main.command()
@click.option("--server", default=None, help="URL сервера")
@click.option("--token",  default=None, help="Токен доступа")
def config(server: str | None, token: str | None) -> None:
    """Настройка подключения."""
    if not server and not token:
        cfg = client.load_config()
        click.echo(f"server : {cfg.get('server', client.DEFAULT_SERVER)}")
        click.echo(f"token  : {'***' if cfg.get('token') else '(не задан)'}")
        return
    client.save_config({"server": server, "token": token})
    _print_ok("Сохранено в ~/.pulse/config.json")


@main.command()
@click.argument("name")
def status(name: str) -> None:
    """Статус проекта."""
    _ensure_token()
    try:
        s = client.get_status(name)
    except client.DeployError as e:
        _print_err(str(e))
        sys.exit(1)
    color = {"healthy": "green", "running": "yellow", "stopped": "red"}.get(s.get("status", ""), "white")
    click.echo(f"Статус : {click.style(s.get('status', '?'), fg=color, bold=True)}")
    if s.get("url"):
        click.echo(f"URL    : {s['url']}")


@main.command()
@click.argument("name")
@click.option("--tail", "-n", default=50)
def logs(name: str, tail: int) -> None:
    """Логи проекта."""
    _ensure_token()
    try:
        click.echo(client.get_logs(name, tail=tail))
    except client.DeployError as e:
        _print_err(str(e))
        sys.exit(1)

"""PulseHub CLI — интерактивный REPL для менеджера.

Менеджер пишет словами что хочет ("создай бота для классификации обращений
в поддержку и задеплой его"), оркестратор-LLM сам решает какие функции
платформы вызвать (init_agent / generate_code / deploy_agent / get_status / ...).

Деплой и генерация выполняются напрямую как Python-функции (core.py) — без
веб-сервера, без браузера. Требует уже поднятый стек платформы (../dev.ps1).

Запуск:
    python pulse_cli.py
"""
from __future__ import annotations

import json
import sys
from typing import Any

# Консоль Windows по умолчанию в локальной кодовой странице (cp1251 и т.п.) —
# не может вывести эмодзи/кириллицу в одном потоке без падения. Принудительно UTF-8.
for _stream in (sys.stdout, sys.stderr, sys.stdin):
    if _stream.encoding and _stream.encoding.lower() != "utf-8":
        _stream.reconfigure(encoding="utf-8", errors="replace")

import core

try:
    from anthropic import Anthropic
except ImportError:
    Anthropic = None
try:
    from openai import OpenAI
except ImportError:
    OpenAI = None


# ---------------------------------------------------------------------------
# Каталог тулзов оркестратора (provider-agnostic, конвертируется под Claude/GPT)
# ---------------------------------------------------------------------------

TOOL_DEFS: list[dict] = [
    {"name": "init_agent",
     "description": "Создать нового агента из шаблона. Делай это первым шагом для нового проекта.",
     "parameters": {"type": "object",
                     "properties": {"name": {"type": "string", "description": "slug имени, латиница/цифры/дефис, 3-52 символа"}},
                     "required": ["name"]}},
    {"name": "generate_code",
     "description": "Сгенерировать main.py агента по описанию задачи. Агент должен быть создан (init_agent) до этого.",
     "parameters": {"type": "object",
                     "properties": {
                         "name": {"type": "string"},
                         "description": {"type": "string", "description": "что должен делать агент, подробно, на русском"},
                         "codegen_engine": {"type": "string", "enum": ["claude", "gpt"], "description": "какая модель пишет код (по умолчанию claude)"},
                         "runtime_engine": {"type": "string", "enum": ["claude", "gpt"], "description": "какая модель будет мозгом задеплоенного агента (по умолчанию claude)"},
                     }, "required": ["name", "description"]}},
    {"name": "deploy_agent",
     "description": "Задеплоить агента (preview или prod blue/green). Код должен быть сгенерирован (generate_code) до этого.",
     "parameters": {"type": "object",
                     "properties": {"name": {"type": "string"}, "mode": {"type": "string", "enum": ["preview", "prod"]}},
                     "required": ["name"]}},
    {"name": "get_status", "description": "Статус деплоя проекта (running/healthy/stopped/not_found).",
     "parameters": {"type": "object", "properties": {"name": {"type": "string"}}, "required": ["name"]}},
    {"name": "get_logs", "description": "Последние строки логов проекта.",
     "parameters": {"type": "object", "properties": {"name": {"type": "string"}, "tail": {"type": "integer"}}, "required": ["name"]}},
    {"name": "get_metrics", "description": "CPU/RAM/network метрики проекта.",
     "parameters": {"type": "object", "properties": {"name": {"type": "string"}}, "required": ["name"]}},
    {"name": "get_history", "description": "История деплоев проекта.",
     "parameters": {"type": "object", "properties": {"name": {"type": "string"}}, "required": ["name"]}},
    {"name": "get_similar", "description": "Похожие проекты на платформе по стеку и данным.",
     "parameters": {"type": "object", "properties": {"name": {"type": "string"}}, "required": ["name"]}},
    {"name": "list_projects", "description": "Список всех проектов на платформе с их статусом.",
     "parameters": {"type": "object", "properties": {}}},
    {"name": "test_chat", "description": "Отправить тестовое сообщение уже задеплоенному боту и получить ответ.",
     "parameters": {"type": "object", "properties": {"name": {"type": "string"}, "message": {"type": "string"}}, "required": ["name", "message"]}},
]

SYSTEM_PROMPT = (
    "Ты ассистент-оркестратор платформы PulseHub в терминале. Менеджер описывает что хочет "
    "словами, ты вызываешь нужные функции платформы (создание агента, генерация кода, деплой, "
    "статус/логи/метрики, тест-чат). Обычный порядок для нового агента: init_agent -> "
    "generate_code -> deploy_agent. Не пропускай шаги и не выдумывай результаты — только то, "
    "что вернули функции. Отвечай кратко и по-русски."
)


def _run_deploy_tool(name: str, mode: str = "preview") -> dict:
    print(f"\n  ⚙ deploy({name}, {mode})")
    final: dict | None = None
    for event in core.deploy_agent(name, mode):
        if event["type"] == "step":
            print(f"    {event['message']}")
        elif event["type"] == "fail":
            print(f"    ❌ {event['message']}")
            final = {"status": "failed", "message": event["message"]}
        elif event["type"] == "done":
            final = event
    return final or {"status": "unknown"}


def execute_tool(name: str, args: dict[str, Any]) -> dict:
    try:
        if name == "init_agent":
            return core.init_agent(args["name"])
        if name == "generate_code":
            return core.generate_code(args["name"], args["description"],
                                       args.get("codegen_engine", "claude"), args.get("runtime_engine", "claude"))
        if name == "deploy_agent":
            return _run_deploy_tool(args["name"], args.get("mode", "preview"))
        if name == "get_status":
            return core.read_info("status", args["name"])
        if name == "get_logs":
            return core.get_logs(args["name"], args.get("tail", 50))
        if name == "get_metrics":
            return core.read_info("metrics", args["name"])
        if name == "get_history":
            return core.read_info("history", args["name"])
        if name == "get_similar":
            return core.read_info("similar", args["name"])
        if name == "list_projects":
            return {"projects": core.list_projects()}
        if name == "test_chat":
            return core.test_chat(args["name"], args["message"])
        return {"error": f"неизвестная функция {name}"}
    except core.CliError as exc:
        return {"error": str(exc)}
    except KeyError as exc:
        return {"error": f"не хватает обязательного параметра: {exc}"}
    except Exception as exc:  # noqa: BLE001 — ошибка инструмента не должна обрывать весь ход диалога
        return {"error": f"инструмент {name} упал: {exc}"}


# ---------------------------------------------------------------------------
# Провайдер-специфичные обёртки tool-calling
# ---------------------------------------------------------------------------

def _claude_tools() -> list[dict]:
    return [{"name": t["name"], "description": t["description"], "input_schema": t["parameters"]} for t in TOOL_DEFS]


def _openai_tools() -> list[dict]:
    return [{"type": "function", "function": {"name": t["name"], "description": t["description"], "parameters": t["parameters"]}}
            for t in TOOL_DEFS]


def _run_turn_claude(client, model: str, messages: list[dict]) -> str:
    for _ in range(8):
        resp = client.messages.create(model=model, max_tokens=4096, system=SYSTEM_PROMPT,
                                       messages=messages, tools=_claude_tools())
        messages.append({"role": "assistant", "content": resp.content})
        if resp.stop_reason != "tool_use":
            return "".join(b.text for b in resp.content if hasattr(b, "text"))

        tool_results = []
        for block in resp.content:
            if block.type == "tool_use":
                print(f"  🔧 {block.name}({json.dumps(block.input, ensure_ascii=False)})")
                result = execute_tool(block.name, block.input)
                tool_results.append({"type": "tool_result", "tool_use_id": block.id,
                                      "content": json.dumps(result, ensure_ascii=False)})
        messages.append({"role": "user", "content": tool_results})
    return "Не удалось завершить (слишком много шагов)."


def _run_turn_gpt(client, model: str, messages: list[dict]) -> str:
    for _ in range(8):
        resp = client.chat.completions.create(model=model, max_tokens=4096, messages=messages, tools=_openai_tools())
        choice = resp.choices[0]
        msg = choice.message

        if choice.finish_reason != "tool_calls" or not msg.tool_calls:
            messages.append({"role": "assistant", "content": msg.content or ""})
            return msg.content or ""

        messages.append({"role": "assistant", "content": msg.content,
                          "tool_calls": [{"id": tc.id, "type": "function",
                                          "function": {"name": tc.function.name, "arguments": tc.function.arguments}}
                                         for tc in msg.tool_calls]})
        for tc in msg.tool_calls:
            args = json.loads(tc.function.arguments or "{}")
            print(f"  🔧 {tc.function.name}({json.dumps(args, ensure_ascii=False)})")
            result = execute_tool(tc.function.name, args)
            messages.append({"role": "tool", "tool_call_id": tc.id, "content": json.dumps(result, ensure_ascii=False)})
    return "Не удалось завершить (слишком много шагов)."


# ---------------------------------------------------------------------------
# REPL
# ---------------------------------------------------------------------------

HELP = """Команды:
  /key anthropic <ключ>   — сохранить ключ Anthropic
  /key openai <ключ>      — сохранить ключ OpenAI
  /engine claude|gpt      — выбрать модель-оркестратор (решает какие функции звать)
  /help                   — это сообщение
  /exit                   — выход

Просто опиши словами что хочешь, например:
  создай агента support-bot, который классифицирует обращения по срочности и задеплой в preview
"""


def _pick_orchestrator() -> str:
    if core.get_key("anthropic"):
        return "claude"
    if core.get_key("openai"):
        return "gpt"
    return ""


def _ensure_key_interactively() -> None:
    if core.get_key("anthropic") or core.get_key("openai"):
        return
    print("Не настроен ни один ключ (Anthropic/OpenAI). Нужен хотя бы один, чтобы оркестратор работал.")
    provider = input("Какой провайдер настроить — anthropic/openai? ").strip().lower()
    if provider not in ("anthropic", "openai"):
        print("Не понял провайдер, выходим. Запусти снова и используй /key.")
        sys.exit(1)
    key = input(f"Ключ {provider}: ").strip()
    if key:
        core.save_settings({f"{provider}_api_key": key})
        print(f"Ключ {provider} сохранён в cli/settings.json.\n")


def _check_stack() -> None:
    import httpx
    try:
        httpx.get(f"{core.DEPLOY_SERVICE_URL}/health", timeout=3).raise_for_status()
    except Exception:
        print("⚠️  Deploy Service недоступен — сначала запусти стек платформы:")
        print("     Windows: .\\dev.ps1")
        print("     Linux:   ./dev.sh\n")


def main() -> None:
    print("=== PulseHub CLI ===")
    _check_stack()
    _ensure_key_interactively()

    engine = _pick_orchestrator()
    if not engine:
        print("Ключи не настроены, выходим.")
        return
    print(f"Оркестратор: {engine}. /help для списка команд.\n")

    messages: list[dict] = []

    while True:
        try:
            line = input("> ").strip()
        except (EOFError, KeyboardInterrupt):
            print()
            break
        if not line:
            continue

        if line == "/exit":
            break
        if line == "/help":
            print(HELP)
            continue
        if line.startswith("/key "):
            parts = line.split(maxsplit=2)
            if len(parts) != 3 or parts[1] not in ("anthropic", "openai"):
                print("Использование: /key anthropic|openai <ключ>")
                continue
            core.save_settings({f"{parts[1]}_api_key": parts[2]})
            print(f"Ключ {parts[1]} сохранён.")
            continue
        if line.startswith("/engine"):
            parts = line.split()
            if len(parts) != 2 or parts[1] not in ("claude", "gpt"):
                print("Использование: /engine claude|gpt")
                continue
            if not core.get_key("anthropic" if parts[1] == "claude" else "openai"):
                print(f"Ключ для {parts[1]} не настроен (/key).")
                continue
            engine = parts[1]
            print(f"Оркестратор переключён на {engine}.")
            continue

        snapshot_len = len(messages)
        messages.append({"role": "user", "content": line})
        try:
            if engine == "claude":
                reply = _run_turn_claude(Anthropic(api_key=core.get_key("anthropic")), core.CLAUDE_MODEL, messages)
            else:
                reply = _run_turn_gpt(OpenAI(api_key=core.get_key("openai")), core.GPT_MODEL, messages)
        except Exception as exc:  # noqa: BLE001 — не роняем REPL на ошибке API
            print(f"❌ Ошибка: {exc}")
            # откатываем ВСЕ сообщения этого хода (могло быть несколько шагов
            # tool-calling до сбоя), а не только последнее — иначе в истории
            # остаётся незакрытый tool_use/tool_result и следующий запрос к API
            # будет отклонён как невалидный
            del messages[snapshot_len:]
            continue

        print(f"\n{reply}\n")


if __name__ == "__main__":
    main()

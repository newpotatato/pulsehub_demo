"""
Синк папки wiki/ в Notion как дерево подстраниц с рабочими ссылками.

Подготовка (один раз):
  1. https://www.notion.so/my-integrations -> New integration -> скопировать Internal Integration Token.
  2. В Notion открыть страницу, под которой должна появиться вики -> "..." -> Connections -> подключить
     созданную интеграцию (без этого шага API вернёт 404 "Could not find page").
  3. Скопировать ID этой страницы (последние 32 символа в URL страницы, без дефисов или с ними - оба формата подходят).

Запуск:
  python sync_to_notion.py --token secret_xxx --parent 1a2b3c4d...
  (или через переменные окружения NOTION_TOKEN / NOTION_PARENT_PAGE_ID)

Что делает:
  - Pass 1: создаёт все страницы (только заголовок), чтобы получить их Notion page_id.
    Уже существующие (по заголовку) — не дублирует, берёт их id.
  - Pass 2: парсит markdown каждой заметки (заголовки, таблицы, код, цитаты/баги-callout,
    списки, **bold**, `code`) и заливает как блоки; [[Имя заметки]] становится настоящим
    Notion-mention на соответствующую страницу. Страницы, где уже есть контент, по
    умолчанию пропускаются (не перезаливаются).

Принудительное обновление уже залитых страниц:
  python sync_to_notion.py --force "00,07,11"     # конкретные заметки (по номеру файла)
  python sync_to_notion.py --force all            # все
  Удаляет все блоки страницы и заливает заново из текущего markdown.
"""

import argparse
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request

NOTION_VERSION = "2022-06-28"

LANGUAGE_MAP = {
    "bash": "bash", "sh": "shell", "shell": "shell", "yaml": "yaml", "yml": "yaml",
    "json": "json", "python": "python", "py": "python", "ini": "plain text",
    "env": "plain text", "text": "plain text", "": "plain text",
}


def notion_request(token, method, path, body=None):
    url = "https://api.notion.com" + path
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req = urllib.request.Request(url, data=data, method=method)
    req.add_header("Authorization", f"Bearer {token}")
    req.add_header("Notion-Version", NOTION_VERSION)
    req.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(req) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        err_body = e.read().decode("utf-8")
        if e.code == 429:
            retry_after = float(e.headers.get("Retry-After", "1"))
            time.sleep(retry_after + 0.5)
            return notion_request(token, method, path, body)
        raise RuntimeError(f"Notion API error {e.code} on {method} {path}: {err_body}") from e


def make_text(content, bold=False, code=False):
    return {
        "type": "text",
        "text": {"content": content},
        "annotations": {
            "bold": bold, "italic": False, "strikethrough": False,
            "underline": False, "code": code, "color": "default",
        },
    }


INLINE_PATTERN = re.compile(r"\[\[([^\]]+)\]\]|\*\*([^*]+)\*\*|`([^`]+)`")


def parse_inline(text, link_map):
    result = []
    pos = 0
    for m in INLINE_PATTERN.finditer(text):
        if m.start() > pos:
            plain = text[pos:m.start()]
            if plain:
                result.append(make_text(plain))
        if m.group(1) is not None:
            name = m.group(1)
            page_id = link_map.get(name)
            if page_id:
                result.append({"type": "mention", "mention": {"type": "page", "page": {"id": page_id}}})
            else:
                result.append(make_text(f"[[{name}]]"))
        elif m.group(2) is not None:
            result.append(make_text(m.group(2), bold=True))
        elif m.group(3) is not None:
            result.append(make_text(m.group(3), code=True))
        pos = m.end()
    if pos < len(text):
        remainder = text[pos:]
        if remainder:
            result.append(make_text(remainder))
    return result or [make_text("")]


def code_block(content, lang):
    lang = LANGUAGE_MAP.get(lang.lower().strip(), "plain text")
    chunks = [content[i:i + 1900] for i in range(0, len(content), 1900)] or [""]
    rich = [make_text(c) for c in chunks]
    return {"object": "block", "type": "code", "code": {"rich_text": rich, "language": lang}}


def split_table_row(line):
    placeholder = "\x00"
    line = line.replace("\\|", placeholder)
    cells = [c.replace(placeholder, "|").strip() for c in line.strip("|").split("|")]
    return cells


def table_block(table_lines, link_map):
    rows = []
    for idx, line in enumerate(table_lines):
        if idx == 1:
            continue  # separator row "|---|---|"
        rows.append(split_table_row(line))
    width = max((len(r) for r in rows), default=0)
    for r in rows:
        while len(r) < width:
            r.append("")
    table_rows = [
        {"object": "block", "type": "table_row",
         "table_row": {"cells": [parse_inline(c, link_map) for c in r]}}
        for r in rows
    ]
    return {
        "object": "block", "type": "table",
        "table": {"table_width": width, "has_column_header": True,
                  "has_row_header": False, "children": table_rows},
    }


def quote_or_callout_block(lines, link_map):
    is_warning = any("⚠" in l or "Известный баг" in l for l in lines)
    rich = []
    for idx, l in enumerate(lines):
        if idx > 0:
            rich.append(make_text("\n"))
        rich.extend(parse_inline(l, link_map))
    if is_warning:
        return {"object": "block", "type": "callout",
                "callout": {"rich_text": rich, "icon": {"type": "emoji", "emoji": "⚠️"}}}
    return {"object": "block", "type": "quote", "quote": {"rich_text": rich}}


def markdown_to_blocks(lines, link_map):
    blocks = []
    i, n = 0, len(lines)
    while i < n:
        stripped = lines[i].strip()
        if not stripped:
            i += 1
            continue
        if stripped.startswith("```"):
            lang = stripped[3:].strip()
            i += 1
            code_lines = []
            while i < n and not lines[i].strip().startswith("```"):
                code_lines.append(lines[i])
                i += 1
            i += 1
            blocks.append(code_block("\n".join(code_lines), lang))
            continue
        if stripped.startswith("|"):
            table_lines = []
            while i < n and lines[i].strip().startswith("|"):
                table_lines.append(lines[i].strip())
                i += 1
            blocks.append(table_block(table_lines, link_map))
            continue
        if stripped.startswith(">"):
            quote_lines = []
            while i < n and lines[i].strip().startswith(">"):
                quote_lines.append(lines[i].strip()[1:].strip())
                i += 1
            blocks.append(quote_or_callout_block(quote_lines, link_map))
            continue
        if stripped.startswith("#"):
            level = min(len(stripped) - len(stripped.lstrip("#")), 3)
            text = stripped.lstrip("#").strip()
            htype = {1: "heading_1", 2: "heading_2", 3: "heading_3"}[level]
            blocks.append({"object": "block", "type": htype, htype: {"rich_text": parse_inline(text, link_map)}})
            i += 1
            continue
        if stripped.startswith("- "):
            blocks.append({"object": "block", "type": "bulleted_list_item",
                            "bulleted_list_item": {"rich_text": parse_inline(stripped[2:], link_map)}})
            i += 1
            continue
        if stripped == "---":
            blocks.append({"object": "block", "type": "divider", "divider": {}})
            i += 1
            continue
        blocks.append({"object": "block", "type": "paragraph",
                        "paragraph": {"rich_text": parse_inline(stripped, link_map)}})
        i += 1
    return blocks


def load_dotenv(path):
    if not os.path.exists(path):
        return
    with open(path, encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, _, value = line.partition("=")
            os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


def create_page(token, parent_id, title):
    body = {
        "parent": {"type": "page_id", "page_id": parent_id},
        "properties": {"title": {"title": [{"type": "text", "text": {"content": title}}]}},
    }
    return notion_request(token, "POST", "/v1/pages", body)["id"]


def append_children(token, page_id, blocks):
    for i in range(0, len(blocks), 90):
        notion_request(token, "PATCH", f"/v1/blocks/{page_id}/children", {"children": blocks[i:i + 90]})
        time.sleep(0.35)


def existing_child_pages(token, parent_id):
    titles = {}
    cursor = None
    while True:
        path = f"/v1/blocks/{parent_id}/children?page_size=100"
        if cursor:
            path += f"&start_cursor={cursor}"
        resp = notion_request(token, "GET", path)
        for block in resp.get("results", []):
            if block.get("type") == "child_page":
                titles[block["child_page"]["title"]] = block["id"]
        if not resp.get("has_more"):
            break
        cursor = resp.get("next_cursor")
    return titles


def page_has_content(token, page_id):
    resp = notion_request(token, "GET", f"/v1/blocks/{page_id}/children?page_size=1")
    return len(resp.get("results", [])) > 0


def clear_page_content(token, page_id):
    """Удаляет (архивирует) все дочерние блоки страницы — Notion DELETE каскадно убирает вложенные."""
    cursor = None
    while True:
        path = f"/v1/blocks/{page_id}/children?page_size=100"
        if cursor:
            path += f"&start_cursor={cursor}"
        resp = notion_request(token, "GET", path)
        for block in resp.get("results", []):
            notion_request(token, "DELETE", f"/v1/blocks/{block['id']}")
            time.sleep(0.35)
        if not resp.get("has_more"):
            break
        cursor = resp.get("next_cursor")


def main():
    load_dotenv(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env"))
    ap = argparse.ArgumentParser()
    ap.add_argument("--token", default=os.environ.get("NOTION_TOKEN"))
    ap.add_argument("--parent", default=os.environ.get("NOTION_PARENT_PAGE_ID"))
    ap.add_argument("--wiki-dir", default=os.path.dirname(os.path.abspath(__file__)))
    ap.add_argument("--force", default="",
                     help="comma-separated note stems ('00,07,11') или 'all' — "
                          "стереть текущий контент этих страниц и залить заново")
    args = ap.parse_args()

    if not args.token or not args.parent:
        print("Нужны --token и --parent (или env NOTION_TOKEN / NOTION_PARENT_PAGE_ID). См. докстринг файла.")
        sys.exit(1)

    files = sorted(f for f in os.listdir(args.wiki_dir) if f.endswith(".md"))
    titles, bodies = {}, {}
    for fname in files:
        with open(os.path.join(args.wiki_dir, fname), encoding="utf-8") as fh:
            lines = fh.read().splitlines()
        stem = fname[:-3]
        titles[stem] = lines[0].lstrip("#").strip() if lines else stem
        bodies[stem] = lines[1:]

    print(f"Найдено {len(files)} заметок. Проверяю уже существующие страницы...")
    existing = existing_child_pages(args.token, args.parent)
    link_map = {}
    for stem, title in titles.items():
        if title in existing:
            link_map[stem] = existing[title]
            print(f"  = {stem} уже существует -> {existing[title]}")
        else:
            page_id = create_page(args.token, args.parent, title)
            link_map[stem] = page_id
            print(f"  + {stem} -> {page_id}")
            time.sleep(0.35)

    if args.force.strip().lower() == "all":
        force_nums = set(s.split(" ", 1)[0] for s in titles.keys())
    else:
        force_nums = {s.strip() for s in args.force.split(",") if s.strip()}

    print("Заполняю содержимое и резолвлю [[ссылки]]...")
    for stem, lines in bodies.items():
        page_id = link_map[stem]
        if stem.split(" ", 1)[0] in force_nums:
            print(f"  ~ {stem}: принудительное обновление — чищу старые блоки...")
            clear_page_content(args.token, page_id)
        elif page_has_content(args.token, page_id):
            print(f"  = {stem}: контент уже есть, пропускаю")
            continue
        blocks = markdown_to_blocks(lines, link_map)
        append_children(args.token, page_id, blocks)
        print(f"  + {stem}: {len(blocks)} блоков")

    print("Готово. Откройте родительскую страницу в Notion.")


if __name__ == "__main__":
    main()

"""Local codebase search for project__ask MCP tool.

Searches source files in a local directory for relevant code snippets.
Returns context chunks that the IDE AI (Claude/Codex) uses to answer questions.

No server-side indexing required — works on the developer's local code.
"""
from __future__ import annotations

import re
from pathlib import Path
from typing import List

_SOURCE_EXTENSIONS = {
    ".py", ".js", ".ts", ".jsx", ".tsx", ".go", ".rb", ".java",
    ".rs", ".cpp", ".c", ".h", ".sh", ".yaml", ".yml", ".json",
    ".toml", ".md",
}

_SKIP_DIRS = {
    "node_modules", ".git", "__pycache__", ".venv", "venv",
    "vendor", "dist", "build", ".next", "target", ".mypy_cache",
    "htmlcov", ".pytest_cache", "*.egg-info",
}

SNIPPET_LINES = 30
CONTEXT_BEFORE = 3


def _is_skipped(path: Path) -> bool:
    return any(part in _SKIP_DIRS or part.endswith(".egg-info") for part in path.parts)


def _tokenize_query(query: str) -> List[str]:
    """Extract significant tokens from a natural-language query."""
    # Remove common stop words and keep meaningful tokens (3+ chars)
    stop_words = {
        "как", "что", "где", "когда", "почему", "зачем", "делает", "работает",
        "the", "how", "what", "where", "when", "why", "does", "work", "is", "are",
        "a", "an", "to", "for", "in", "of", "on", "at", "by", "with", "and", "or",
    }
    tokens = re.findall(r"[a-zа-яё_][a-zа-яё0-9_]{2,}", query.lower())
    return [t for t in tokens if t not in stop_words]


def _score_chunk(content: str, tokens: List[str]) -> float:
    """Score a text chunk by how many query tokens it contains."""
    content_lower = content.lower()
    hits = sum(1 for t in tokens if t in content_lower)
    return hits / max(len(tokens), 1)


def search_codebase(
    directory: str,
    query: str,
    top_k: int = 8,
    extensions: set | None = None,
) -> List[dict]:
    """Search local source files for code relevant to the query.

    Returns up to top_k snippets sorted by relevance score.
    Each snippet: {file, start_line, end_line, score, content}
    """
    base = Path(directory).resolve()
    if not base.is_dir():
        return [{"error": f"Directory not found: {directory}"}]

    exts = extensions or _SOURCE_EXTENSIONS
    tokens = _tokenize_query(query)
    if not tokens:
        return [{"error": "Query is too short or contains only stop words."}]

    candidates: List[dict] = []

    for src in base.rglob("*"):
        if not src.is_file():
            continue
        if _is_skipped(src):
            continue
        if src.suffix.lower() not in exts:
            continue

        try:
            lines = src.read_text(encoding="utf-8", errors="ignore").splitlines()
        except OSError:
            continue

        # Sliding window: score overlapping SNIPPET_LINES chunks
        step = max(SNIPPET_LINES // 2, 10)
        for start in range(0, max(len(lines), 1), step):
            end = min(start + SNIPPET_LINES, len(lines))
            chunk = "\n".join(lines[start:end])
            score = _score_chunk(chunk, tokens)
            if score > 0:
                candidates.append({
                    "file": str(src.relative_to(base)),
                    "start_line": start + 1,
                    "end_line": end,
                    "score": score,
                    "content": chunk,
                })

    if not candidates:
        return [{"message": f"No relevant code found for query: {query!r}"}]

    # Sort by score desc, deduplicate by file (keep best window per file)
    candidates.sort(key=lambda x: x["score"], reverse=True)
    seen_files: set = set()
    result: List[dict] = []
    for c in candidates:
        key = (c["file"], c["start_line"])
        if c["file"] not in seen_files:
            seen_files.add(c["file"])
            result.append(c)
        if len(result) >= top_k:
            break

    return result


def format_search_results(results: List[dict], query: str) -> str:
    """Format search results as a readable context block for the LLM."""
    if not results:
        return f"Код не найден для запроса: {query!r}"

    first = results[0]
    if "error" in first or "message" in first:
        return first.get("error") or first.get("message", "")

    lines = [
        f"Найдено {len(results)} релевантных фрагментов для: {query!r}",
        "",
    ]
    for i, r in enumerate(results, 1):
        lines.append(f"--- [{i}] {r['file']} (строки {r['start_line']}–{r['end_line']}) ---")
        lines.append(r["content"])
        lines.append("")

    return "\n".join(lines)

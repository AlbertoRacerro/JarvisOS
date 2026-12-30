"""The local data folder of the library: `draft` entries, searches with no result and reported problems.

Plain JSON lines, never in the repository. Only search WORDS are kept for missing searches (no case values, no names).
"""

from __future__ import annotations

import json
import re
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from .search import normalize, stem

MAX_TEXT = 400
_FILES = {"missing": "missing.jsonl", "drafts": "drafts.jsonl", "problems": "problems.jsonl"}


def _path(folder: Path, kind: str) -> Path:
    return folder / _FILES[kind]


def _append(folder: Path, kind: str, row: dict[str, Any]) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    row["at"] = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    with _path(folder, kind).open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(row, ensure_ascii=False) + "\n")


def _read(folder: Path, kind: str) -> list[dict[str, Any]]:
    path = _path(folder, kind)
    if not path.is_file():
        return []
    rows = []
    for line in path.read_text(encoding="utf-8").splitlines():
        try:
            rows.append(json.loads(line))
        except ValueError:
            continue
    return rows


def words_only(text: str) -> str:
    """Search words with numbers, units and anything that is not a plain word removed."""
    return " ".join(w for w in normalize(text).split() if w.isalpha() and 2 < len(w) < 24)[:MAX_TEXT]


def record_missing(folder: Path, query: str) -> None:
    words = words_only(query)
    if words:
        _append(folder, "missing", {"words": words})


def missing_list(folder: Path) -> list[dict[str, Any]]:
    return _read(folder, "missing")


def save_draft(folder: Path, title: str, source: str, words: str = "") -> dict[str, Any]:
    row = {"title": re.sub(r"\s+", " ", title)[:200], "source": re.sub(r"\s+", " ", source)[:MAX_TEXT],
           "words": words_only(words or title)}
    _append(folder, "drafts", row)
    return row


def find_drafts(folder: Path, query_tokens: list[str]) -> list[dict[str, Any]]:
    """Drafts that share words with the request. They are only ever reported as 'already found, source X'."""
    wanted = set(query_tokens)
    found = []
    for row in _read(folder, "drafts"):
        bag = {stem(t) for t in normalize(f"{row.get('title', '')} {row.get('words', '')}").split()}
        if len(wanted & bag) >= 2:
            found.append({"title": row["title"], "source": row["source"], "level": "draft"})
    return found


def report_problem(folder: Path, entry_id: str, text: str) -> None:
    _append(folder, "problems", {"id": entry_id, "text": re.sub(r"\s+", " ", text)[:MAX_TEXT]})


def open_problems(folder: Path) -> list[dict[str, Any]]:
    return _read(folder, "problems")

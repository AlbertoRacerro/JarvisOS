"""Per-turn file evidence. Only counts cross the broker, never full records or ID lists."""
from __future__ import annotations

import json
import re
import threading
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

_LIMIT = 50_000


def _markdown_ids(text: str) -> Iterator[dict[str, str]]:
    """Only tables explicitly headed ID. Other tables may be totals or examples."""
    active = False
    header = 0
    fence = ""
    for line in text.splitlines():
        stripped = line.strip()
        if fence:
            if stripped.startswith(fence) and not stripped.strip(fence[0]):
                fence = ""
            continue
        if marker := re.match(r"`{3,}|~{3,}", stripped):
            fence = marker[0]
        if not stripped.startswith("|"):
            active = False
            header = 0
            continue
        cells = stripped[1:].removesuffix("|").split("|")
        if header:
            if len(cells) != header or not all(re.fullmatch(r":?-{3,}:?", c.strip()) for c in cells):
                raise ValueError
            active = True
            header = 0
        elif active:
            first = cells[0].strip()
            if first.endswith("\\") or len(cells) < 2:
                raise ValueError
            yield {"id": first.removeprefix("`").removesuffix("`")}
        elif cells[0].strip().casefold() == "id":
            header = len(cells)


def _unique_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError
    return obj


def _records(text: str, suffix: str) -> tuple[str, list[Any]]:
    if suffix in (".md", ".markdown"):
        return "Markdown tables headed ID", list(_markdown_ids(text))
    if suffix in (".jsonl", ".ndjson"):
        return "JSON lines", [json.loads(line, object_pairs_hook=_unique_keys) for line in text.splitlines() if line.strip()]
    value = json.loads(text, object_pairs_hook=_unique_keys)
    if isinstance(value, list):
        return "JSON array", value
    if isinstance(value, dict) and isinstance(value.get("items"), list):
        return "JSON items", value["items"]
    raise ValueError


class DocumentCounts:
    """Compare literal identifiers within this attempt only, bounded even over many reads."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.previous: dict[str, set[str | int]] = {}

    def measure(self, path: str, text: str, safe: Callable[[str], bool]) -> dict[str, Any]:
        # A model step may dispatch several reads in parallel.
        with self._lock:
            self.previous.pop(path, None)
            return self._measure(path, text, safe)

    def _measure(self, path: str, text: str, safe: Callable[[str], bool]) -> dict[str, Any]:
        suffix = Path(path).suffix.lower()
        if suffix not in {".json", ".jsonl", ".ndjson", ".md", ".markdown"}:
            return {}
        if len(text) > 4_000_000 or text.count("\n") > 100_000 or "\ufffd" in text:
            return {"counts_unavailable": True}
        try:
            unit, rows = _records(text, suffix)
        except (ValueError, RecursionError):
            return {"counts_unavailable": True}
        if not rows and unit.startswith("Markdown"):
            return {}
        if len(rows) > _LIMIT:
            return {"counts_unavailable": True}
        grouped = any(isinstance(row, dict) and "source_ids" in row for row in rows)
        field = "source_ids" if grouped else "id"
        ids: set[str | int] = set()
        missing = occurrences = multi = 0
        for row in rows:
            value = row.get(field) if isinstance(row, dict) else None
            values = value if grouped else [value]
            if not isinstance(values, list) or not values:
                missing += 1
                continue
            if len(values) > 1:
                multi += 1
            invalid = False
            for key in values:
                if type(key) is int or (isinstance(key, str) and key.strip() and len(key) <= 128 and safe(key)):
                    ids.add(key)
                    occurrences += 1
                else:
                    invalid = True
            missing += int(invalid)
        counts: dict[str, Any] = dict(unit=unit, rows=len(rows), field=field, distinct_ids=len(ids),
                                      duplicate_occurrences=occurrences - len(ids), incomplete_rows=missing)
        if grouped and not missing:
            counts["multiple_id_rows"] = multi
            group_key = next((name for name in ("group_id", "id", "cid") if any(name in r for r in rows)), None)
            counts["group_unit"] = group_key or "one group per row (assumed)"
            groups = [row.get(group_key) for row in rows] if group_key else []
            if group_key and not all(type(k) is int or (isinstance(k, str) and k.strip()) for k in groups):
                counts["incomplete_group_ids"] = True
            elif group_key and len(set(groups)) != len(rows):
                counts["distinct_groups"] = len(set(groups))
            elif occurrences == len(ids):
                counts["id_to_group_reduction"] = len(ids) - len(rows)
        if ids and not missing and len(ids) <= _LIMIT and len(path) <= 200:
            counts["literal_id_matches"] = [
                {"other": name, "intersection": len(ids & other), "union": len(ids | other)}
                for name, other in self.previous.items()
            ]
            if len(self.previous) < 4:
                self.previous[path] = ids
        return {"whole_file": counts}


_COUNT_COMPARISON_RE = re.compile(
    r"\b(?:confront\w*|differenz\w*|duplicat\w*|intersez\w*|sovrappos\w*|somma\w*|tornano|contegg\w*|"
    r"quanti\s+id|compare|overlap|reconcil\w*|dedup\w*|intersection|reduction|riduzion\w*|riclassific\w*)\b",
    re.I,
)


def comparison_check(answer: str, outputs: list[dict[str, Any]], *, question: str | None = None) -> str | None:
    """Use the existing one-pass repair only when the user actually asked to compare/reconcile file counts."""
    if question is not None and not _COUNT_COMPARISON_RE.search(question):
        return None
    if not re.search(r"\d", answer):
        return None
    facts = [out["whole_file"] for out in outputs if "whole_file" in out]
    matches = [match for fact in facts for match in fact.get("literal_id_matches", [])]
    if not matches:
        return None
    reductions = [fact["id_to_group_reduction"] for fact in facts if "id_to_group_reduction" in fact]
    numbers = set(re.findall(r"\d+", answer))
    if (all(str(n) in numbers for n in reductions)
            and all(str(m["intersection"]) in numbers for m in matches)):
        return None
    intersections = [m["intersection"] for m in matches]
    return (
        "Check your draft against whole_file concisely: report the measured intersection counts "
        f"{intersections} and ID-to-group reductions {reductions} without equating equal-sized sets. "
        "Keep the response brief and start with Answer: if the requested format requires it."
    )

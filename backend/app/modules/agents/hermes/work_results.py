"""Private, read-only associations between work and documents. A locator never grants access."""
from __future__ import annotations

import json
import os
import re
import stat
from pathlib import Path
from typing import Any

from app.modules.agents.hermes.document_counts import _unique_keys
from app.modules.agents.hermes.local_documents import _SUFFIXES, _allowed, _directory, _text

_MAX_REPORTS = 16
_MAX_FILES = 8


def _reports() -> dict[str, dict[str, Any]]:
    """Operator mappings for work outside the job service. No paths from the model."""
    raw = os.getenv("JARVISOS_WORK_REPORTS", "{}")
    if len(raw) > 16_000:
        return {}
    try:
        data = json.loads(raw, object_pairs_hook=_unique_keys)
    except (ValueError, RecursionError):
        return {}
    if not isinstance(data, dict) or len(data) > _MAX_REPORTS:
        return {}
    reports = {}
    for name, entry in data.items():
        if not re.fullmatch(r"[\w -]{3,72}", name) or not _allowed(name) or not isinstance(entry, dict):
            continue
        files = entry.get("files")
        if not isinstance(files, list) or not 1 <= len(files) <= _MAX_FILES:
            continue
        if not all(isinstance(ref, str) for ref in files):
            continue
        if "progress" in entry and entry["progress"] not in files:
            continue
        if "expected" in entry and (type(entry["expected"]) is not int or not 0 < entry["expected"] <= 1_000_000):
            continue
        reports[name] = entry
    return reports


def named_report(text: str) -> bool:
    return any(re.search(rf"(?<!\w){re.escape(name.casefold())}(?!\w)", text) for name in _reports())


def _invalid_constant(value: str) -> None:
    raise ValueError


def _progress(text: str) -> dict[str, Any]:
    """Count complete JSON objects. A malformed record or a partial tail cannot prove completion."""
    rows = 0
    partial = False
    for line in text.split("\n"):
        if not line.strip():
            continue
        try:
            if not isinstance(json.loads(line, object_pairs_hook=_unique_keys, parse_constant=_invalid_constant), dict):
                raise ValueError
        except (ValueError, RecursionError):
            partial = True
            break
        rows += 1
        if rows >= 50_000:
            partial = True
            break
    return {"observed_records": rows, "partial": partial}


def _location(roots: dict[str, Path], ref: str, *, progress: bool = False) -> dict[str, Any]:
    alias, *parts = ref.split("/")
    if (len(ref) > 200 or not parts or alias not in roots or not _allowed(alias) or not all(_allowed(p) for p in parts)
            or Path(ref).suffix.lower() not in _SUFFIXES):
        return {"available": False}
    try:
        with _directory(roots[alias], parts[:-1]) as fd:
            info = os.stat(parts[-1], dir_fd=fd, follow_symlinks=False)
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                return {"available": False}
            result: dict[str, Any] = {"path": ref, "present": True}
            if progress and Path(ref).suffix.lower() in {".jsonl", ".ndjson"}:
                _, _, _, raw = _text(fd, parts[-1], 4_000_000)
                result.update(_progress(raw))
            return result
    except (OSError, ValueError):
        return {"path": ref, "available": False}


def work_results(roots: dict[str, Path], snapshot: dict[str, Any], question: str) -> dict[str, Any]:
    """Revalidate locators on each turn. The snapshot is freshly built and owned by this turn."""
    ordered = sorted(snapshot["work_items"], key=lambda item: item["id"].casefold() not in question.casefold())
    items = ordered[:12]
    remaining = 20
    for item in items:
        if "declared_outputs" in item:
            refs = item["declared_outputs"]
            item["declared_outputs"] = [_location(roots, ref, progress=True) for ref in refs[:remaining]]
            if len(refs) > remaining:
                item["outputs_partial"] = True
            remaining = max(0, remaining - len(refs))
    snapshot["work_items_partial"] = len(snapshot["work_items"]) > 12
    snapshot["work_items"] = items
    reports = _reports()
    words = set(re.findall(r"\w+", question.casefold()))
    ranked = sorted(reports, key=lambda n: -len(words.intersection(re.findall(r"\w+", n.casefold()))))
    snapshot["external_reports"] = []
    for name in ranked[:3]:
        entry = reports[name]
        report: dict[str, Any] = {
            "name": name, "process_state": "unknown",
            "files": [_location(roots, ref, progress=ref == entry.get("progress")) for ref in entry["files"]],
        }
        if "expected" in entry:
            report["expected_records"] = entry["expected"]
        snapshot["external_reports"].append(report)
    snapshot["other_report_names"] = ranked[3:]
    return snapshot

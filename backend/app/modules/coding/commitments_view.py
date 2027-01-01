"""Read-only, bounded Italian projection of the append-only commitment register."""
from __future__ import annotations

import importlib.util
import json
import os
import re
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

_SCRIPT = Path(__file__).resolve().parents[4] / "scripts" / "commitments.py"
_ID_RE = re.compile(r"\b(?:R-[\w-]+|L20[\w-]+|req-[0-9a-f]{6,})\b|#\d+\b")
_PATH_RE = re.compile(r"(?<![:/\w])(?:~|/)(?:[\w.-]+/)*[\w.-]+|(?:[\w.-]+/)+[\w.-]+")
_MAX_EVENTS_BYTES = 16 * 1024 * 1024
_MAX_ITEMS = 200


def _plain(value: Any) -> str:
    text = re.sub(r"\s+", " ", str(value or "")).strip()
    text = _PATH_RE.sub("", _ID_RE.sub("", text))
    return text[:200].strip(" ,;:-") or "Descrizione non disponibile"


def _empty() -> dict[str, Any]:
    return {"available": False, "counts": {key: 0 for key in ("open", "done", "reopened", "stale", "rules")},
            "open_items": [], "done_items": [], "reopened_items": [], "stale_items": [],
            "intake_disagreements": 0, "untraced_count": 0}


def _earliest_event(path: Path) -> str | None:
    earliest: datetime | None = None
    with path.open(encoding="utf-8", errors="replace") as handle:
        for line in handle:
            try:
                raw = json.loads(line)
                ts = datetime.fromisoformat(raw["ts"])
            except (ValueError, KeyError, TypeError):
                continue
            ts = ts.replace(tzinfo=UTC) if ts.tzinfo is None else ts.astimezone(UTC)
            if earliest is None or ts < earliest:
                earliest = ts
    return earliest.isoformat() if earliest is not None else None


def _register(control: Path | None) -> tuple[Path, Path, Any]:
    if control is None:
        raw = os.environ.get("JARVIS_CONTROL_DIR", "").strip()
        if not raw:
            raise ValueError("register unavailable")
        control = Path(raw).expanduser()
    path = control / "commitments" / "events.jsonl"
    if not path.is_file() or path.stat().st_size > _MAX_EVENTS_BYTES:
        raise ValueError("register unavailable")
    spec = importlib.util.spec_from_file_location("commitments", _SCRIPT)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return control, path, module


def local_counts() -> dict[str, Any]:
    """Only recorded dispositions. No Git trace, new verification or directive text."""
    try:
        _, path, module = _register(None)
        with path.open("rb") as handle:
            raw = handle.read(_MAX_EVENTS_BYTES + 1)
        if len(raw) > _MAX_EVENTS_BYTES:
            return {"available": False}
        events, warnings = module._parse_events_lines(raw.decode("utf-8"))
        state = module.replay(events)
        if not state["requirements"] and not state["intakes"]:
            return {"available": False}
        tasks = dict.fromkeys(("open", "unverified", "done", "superseded"), 0)
        paused = 0
        rules = dict.fromkeys(("open", "superseded"), 0)
        for item in state["requirements"].values():
            if item["kind"] == "task":
                if item["status"] == "open" and item.get("queue_state") == "paused":
                    paused += 1
                else:
                    tasks[item["status"]] += 1
            else:
                rules[item["status"]] += 1
        result = {
            "available": True, "partial": bool(warnings), "intakes": len(state["intakes"]),
            "tasks_by_status": tasks, "rules_by_status": rules,
            "scope": "Recorded states by distinct requirement ID. Active queue is tasks_by_status.open.",
        }
        if paused:
            result["paused_tasks"] = paused
        return result
    except Exception:  # noqa: BLE001 - malformed or unreadable local evidence contributes no counts
        return {"available": False}


def projection(control: Path | None = None, repo: Path | None = None, *, now: datetime | None = None) -> dict[str, Any]:
    repo = repo or _SCRIPT.parents[1]
    try:
        control, path, module = _register(control)
        state, _ = module.load_state(control)
        if not state["requirements"] and not state["intakes"]:
            return _empty()
        stale = {item["id"]: item["proposal"] for item in module.stale_tasks(control, repo, now=now or datetime.now(UTC))}
        out = _empty()
        out["available"] = True
        for req in state["requirements"].values():
            if req["status"] == "superseded":
                continue
            if req["kind"] == "rule":
                out["counts"]["rules"] += 1
                continue
            status = req["status"]
            reopened = bool(req.get("reopen_reason")) and status in ("open", "unverified")
            item = {"summary": _plain(req["text"]), "lane_label": _plain(req.get("lane") or "generale"),
                    "status_label": "Chiusa con prova" if status == "done" else "Riaperta" if reopened else "Aperta",
                    "proof_summary": "Prova registrata" if status == "done" else "Prova da verificare" if status == "unverified" else "Nessuna prova conclusiva",
                    "stale_proposal": _plain(stale[req["id"]]) if req["id"] in stale else None}
            if status == "done":
                if len(out["done_items"]) < _MAX_ITEMS:
                    out["done_items"].append(item)
                out["counts"]["done"] += 1
            else:
                if len(out["open_items"]) < _MAX_ITEMS:
                    out["open_items"].append(item)
                out["counts"]["open"] += 1
                if reopened:
                    if len(out["reopened_items"]) < _MAX_ITEMS:
                        out["reopened_items"].append(item)
                    out["counts"]["reopened"] += 1
            if req["id"] in stale:
                out["counts"]["stale"] += 1
                if len(out["stale_items"]) < _MAX_ITEMS:
                    out["stale_items"].append(item)
        out["intake_disagreements"] = sum(1 for review in state["reviews"] if review.get("verdict") == "disagree"
                                              for d in review.get("disagreements", [])
                                              if not d.get("new_id") or state["requirements"].get(d["new_id"], {}).get("status") in ("open", "unverified"))
        since = _earliest_event(path)
        out["untraced_count"] = len(module.trace_check(control, repo, since=since)) if since else 0
        return out
    except (OSError, ValueError, TypeError, RuntimeError):
        return _empty()

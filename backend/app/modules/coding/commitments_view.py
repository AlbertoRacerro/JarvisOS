"""Read-only, bounded Italian projection of the append-only commitment register."""
from __future__ import annotations

import importlib.util
import os
import re
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

_SCRIPT = Path(__file__).resolve().parents[4] / "scripts" / "commitments.py"
_ID_RE = re.compile(r"\b(?:R-[\w-]+|L20[\w-]+)\b|#\d+\b")
_PATH_RE = re.compile(r"(?<!\w)(?:~|/)(?:home|tmp|mnt|root|var|etc|run)/\S+|(?:[\w.-]+/)+[\w.-]+")


def _plain(value: Any) -> str:
    text = re.sub(r"\s+", " ", str(value or "")).strip()
    text = _PATH_RE.sub("", _ID_RE.sub("", text))
    return text[:200].strip(" ,;:-") or "Descrizione non disponibile"


def _empty() -> dict[str, Any]:
    return {"available": False, "counts": {key: 0 for key in ("open", "done", "reopened", "stale", "rules")},
            "open_items": [], "done_items": [], "reopened_items": [], "stale_items": [],
            "intake_disagreements": 0, "untraced_count": 0}


def projection(control: Path | None = None, repo: Path | None = None, *, now: datetime | None = None) -> dict[str, Any]:
    control = control or Path(os.environ.get("JARVIS_CONTROL_DIR", Path.home() / "jarvis-control/work")).expanduser()
    repo = repo or _SCRIPT.parents[1]
    path = control / "commitments" / "events.jsonl"
    try:
        if not path.is_file():
            return _empty()
        spec = importlib.util.spec_from_file_location("commitments", _SCRIPT)
        assert spec and spec.loader
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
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
                out["done_items"].append(item)
                out["counts"]["done"] += 1
            else:
                out["open_items"].append(item)
                out["counts"]["open"] += 1
                if reopened:
                    out["reopened_items"].append(item)
                    out["counts"]["reopened"] += 1
            if req["id"] in stale:
                out["counts"]["stale"] += 1
                out["stale_items"].append(item)
        out["intake_disagreements"] = sum(1 for review in state["reviews"] if review.get("verdict") == "disagree"
                                              for d in review.get("disagreements", [])
                                              if not d.get("new_id") or state["requirements"].get(d["new_id"], {}).get("status") in ("open", "unverified"))
        out["untraced_count"] = len(module.trace_check(control, repo))
        return out
    except (OSError, ValueError, TypeError, RuntimeError):
        return _empty()

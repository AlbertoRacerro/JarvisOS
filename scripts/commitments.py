#!/usr/bin/env python3
"""Append-only commitment register for maintainer requirements (spec 493).

Stores events in `<control>/commitments/events.jsonl` under an exclusive `fcntl.flock`
and derives current state by pure replay. Standard library only.
"""
from __future__ import annotations

import argparse
import ast
import copy
import fcntl
import hashlib
import importlib.util
import io
import json
import math
import os
import re
import secrets
import subprocess
import sys
import tempfile
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path, PurePosixPath
from typing import Any

SCHEMA = "commitments.v1"
V2_ROOT = "991641988a9080ad78fd6c2d0d255c3e03a965dc"
KINDS = ("task", "rule")
SURFACES = ("non-ui", "ui")
STATUSES = ("open", "unverified", "done", "superseded")
QUEUE_STATES = ("active", "paused")
DEFAULT_LANE = "default"
UI_LANES = frozenset({"ui", "frontend"})
_STATUS_ROW = re.compile(r"^\| (\w+) \| (\w+) \| ([^|]*) \| ([^|]*) \| ([^|]*) \|")
_MODULE_CAP_ROW = re.compile(r"^\| `([^`]+)` \| [^|]+ \| [^|]* \| [^|]* \| ([^|]*) \|")

_STOPWORDS = frozenset({
    "the", "and", "for", "with", "that", "this", "from", "are", "was", "were", "will",
    "have", "has", "had", "not", "but", "all", "any", "can", "may", "into", "onto",
    "only", "must", "shall", "should", "when", "where", "which", "while", "each",
    "per", "una", "uno", "gli", "del", "dei", "delle", "dello", "alla", "alle", "allo",
    "con", "che", "non", "solo", "deve", "devono", "ogni", "come", "sono", "tra", "fra",
})

_TEST_FILE_RE = re.compile(
    r"(?:^|/)(?:tests|e2e)/|/(?:test_[^/]+|[^/]+_test)\.(?:py|mjs|js|ts|tsx)$"
    r"|^(?:test_[^/]+|[^/]+_test)\.(?:py|mjs|js|ts|tsx)$"
    r"|\.(?:test|spec)\.(?:mjs|js|ts|tsx)$"
)
_GUARD_FILE_RE = re.compile(
    r"(?:^|/)(?:tests|e2e)/|(?:^|/)scripts/check_[^/]+\.py$"
    r"|/(?:test_[^/]+|[^/]+_test|check_[^/]+)\.(?:py|mjs|js|ts|tsx)$"
    r"|^(?:test_[^/]+|[^/]+_test|check_[^/]+)\.(?:py|mjs|js|ts|tsx)$"
    r"|\.(?:test|spec)\.(?:mjs|js|ts|tsx)$"
)


def _load_script(name: str) -> Any:
    if name in sys.modules:
        return sys.modules[name]
    path = Path(__file__).resolve().parent / f"{name}.py"
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"cannot load {name} from {path}")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


devctx = _load_script("devctx")


def now_utc() -> datetime:
    return datetime.now(UTC)


def iso(ts: datetime) -> str:
    return ts.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def default_control_dir() -> Path:
    return Path(os.environ.get("JARVIS_CONTROL_DIR", Path.home() / "jarvis-control/work")).expanduser()


def events_path(control: Path) -> Path:
    return control / "commitments" / "events.jsonl"


def _is_nonempty_str(val: Any) -> bool:
    return isinstance(val, str) and bool(val.strip())


def _is_str_list(val: Any) -> bool:
    return isinstance(val, list) and all(isinstance(x, str) for x in val)


def _done_evidence(event: dict[str, Any]) -> dict[str, Any]:
    # Transaction framing is assigned after validation.
    return {key: value for key, value in event.items() if key != "tx"}


def _validated_done(control: Path, event: dict[str, Any]) -> dict[str, Any]:
    """Only call after proof validation, under the events lock."""
    devctx.record_evidence(control, "commitments/validated-done", _done_evidence(event),
                           json.dumps(event["proof"], sort_keys=True))
    return event


def _validate_event(item: Any) -> str | None:
    """Return None when `item` is structurally valid, else a short reason string."""
    if not isinstance(item, dict):
        return "event must be a JSON object"
    if item.get("schema") != SCHEMA:
        return f"invalid or missing 'schema' {item.get('schema')!r}"
    op = item.get("op")
    if not _is_nonempty_str(op):
        return "missing or empty 'op'"
    if "tx" in item and not _is_nonempty_str(item["tx"]):
        return "invalid 'tx'"
    if "actor" in item and item["actor"] is not None and not _is_nonempty_str(item["actor"]):
        return "invalid 'actor'"

    if op == "add":
        if not _is_nonempty_str(item.get("id")):
            return "add missing 'id'"
        if item.get("kind") not in KINDS:
            return f"add has invalid kind {item.get('kind')!r}"
        if not _is_nonempty_str(item.get("text")):
            return "add missing 'text'"
        if "origins" in item and not _is_str_list(item["origins"]):
            return "add has invalid 'origins'"
        if "specs" in item and not _is_str_list(item["specs"]):
            return "add has invalid 'specs'"
        if "lane" in item and not _is_nonempty_str(item["lane"]):
            return f"add has invalid lane {item.get('lane')!r}"
        if "after" in item and item["after"] is not None and not _is_nonempty_str(item["after"]):
            return f"add has invalid after {item.get('after')!r}"
        if "done_criterion" in item and not isinstance(item["done_criterion"], str):
            return "add has invalid 'done_criterion'"
        if "surface" in item and item["surface"] not in SURFACES:
            return f"add has invalid surface {item.get('surface')!r}"
        if "status" in item:
            st = item["status"]
            if item.get("kind") == "rule":
                if st != "open":
                    return f"add rule has invalid status {st!r}"
            elif st not in ("open", "unverified"):
                return f"add has invalid status {st!r}"
        for opt_key in ("group", "migration_batch", "mapping_digest"):
            if opt_key in item and item[opt_key] is not None and not _is_nonempty_str(item[opt_key]):
                return f"add has invalid {opt_key!r}"
        if "evidence_hint" in item and item["evidence_hint"] is not None and not isinstance(
            item["evidence_hint"], (str, dict, list)
        ):
            return "add has invalid 'evidence_hint'"
        if "claimed_done" in item and item["claimed_done"] is not None and not isinstance(
            item["claimed_done"], (bool, str, dict)
        ):
            return "add has invalid 'claimed_done'"
        return None
    if op == "done":
        if not _is_nonempty_str(item.get("id")):
            return "done missing 'id'"
        if "proof" in item and not isinstance(item["proof"], dict):
            return "done has invalid 'proof'"
        return None
    if op in ("reopen", "unverify"):
        return None if _is_nonempty_str(item.get("id")) else f"{op} missing 'id'"
    if op == "supersede":
        if not _is_nonempty_str(item.get("new_id")):
            return "supersede missing 'new_id'"
        replaces = item.get("replaces")
        if not isinstance(replaces, list) or not replaces or not all(_is_nonempty_str(r) for r in replaces):
            return "supersede missing non-empty 'replaces' list"
        return None
    if op == "move":
        if not _is_nonempty_str(item.get("id")) or not _is_nonempty_str(item.get("lane")):
            return "move missing 'id' or 'lane'"
        if "after" in item and item["after"] is not None and not _is_nonempty_str(item["after"]):
            return f"move has invalid after {item.get('after')!r}"
        if "first" in item and not isinstance(item["first"], bool):
            return "move has invalid 'first'"
        if "reason" in item and not _is_nonempty_str(item["reason"]):
            return "move has invalid 'reason'"
        return None
    if op == "queue_state":
        if not _is_nonempty_str(item.get("id")):
            return "queue_state missing 'id'"
        if item.get("queue_state") not in QUEUE_STATES:
            return f"queue_state has invalid state {item.get('queue_state')!r}"
        if "reason" in item and item["reason"] is not None and not isinstance(item["reason"], str):
            return "queue_state has invalid 'reason'"
        return None
    if op == "link_origin":
        if not _is_nonempty_str(item.get("id")) or not _is_nonempty_str(item.get("origin")):
            return "link_origin missing 'id' or 'origin'"
        return None
    if op == "intake":
        if not _is_nonempty_str(item.get("directive_id")):
            return "intake missing 'directive_id'"
        if "points" in item and not _is_str_list(item["points"]):
            return "intake has invalid 'points'"
        if "entries" in item and (not isinstance(item["entries"], list) or not all(
            isinstance(entry, dict) and _is_nonempty_str(entry.get("point"))
            and entry.get("link") in ("new", "covered", "replaces") for entry in item["entries"]
        )):
            return "intake has invalid 'entries'"
        for opt_key in ("group", "migration_batch", "mapping_digest", "mapping_sha256"):
            if opt_key in item and item[opt_key] is not None and not _is_nonempty_str(item[opt_key]):
                return f"intake has invalid {opt_key!r}"
        return None
    if op == "contradiction":
        if not _is_nonempty_str(item.get("id")):
            return "contradiction missing 'id'"
        if not _is_nonempty_str(item.get("kind")):
            return "contradiction missing 'kind'"
        if not _is_nonempty_str(item.get("summary_it")):
            return "contradiction missing 'summary_it'"
        for opt_key in ("req_id", "directive_id", "group"):
            if opt_key in item and item[opt_key] is not None and not _is_nonempty_str(item[opt_key]):
                return f"contradiction has invalid {opt_key!r}"
        return None
    if op == "intake_review":
        if not _is_nonempty_str(item.get("directive_id")) or item.get("verdict") not in ("agree", "disagree"):
            return "intake_review missing directive or verdict"
        if not _is_nonempty_str(item.get("reviewer_model")) or not _is_nonempty_str(item.get("reviewer_family")):
            return "intake_review missing reviewer"
        if not isinstance(item.get("disagreements"), list) or not all(
            isinstance(disagreement, dict) for disagreement in item["disagreements"]
        ):
            return "intake_review missing disagreements"
        return None
    if op == "commit":
        if not _is_nonempty_str(item.get("tx")):
            return "commit missing 'tx'"
        count = item.get("count")
        if not isinstance(count, int) or isinstance(count, bool) or count < 1:
            return "commit has invalid 'count'"
        return None
    if op == "restore_snapshot":
        if not _is_nonempty_str(item.get("id")):
            return "restore_snapshot missing 'id'"
        snapshot = item.get("snapshot")
        if not isinstance(snapshot, dict):
            return "restore_snapshot missing 'snapshot' object"
        if snapshot.get("status") not in STATUSES:
            return f"restore_snapshot has invalid status {snapshot.get('status')!r}"
        if "lane" in snapshot and snapshot["lane"] is not None and not _is_nonempty_str(snapshot["lane"]):
            return f"restore_snapshot has invalid lane {snapshot['lane']!r}"
        if "position" in snapshot and snapshot["position"] is not None:
            pos = snapshot["position"]
            if isinstance(pos, bool) or not isinstance(pos, int) or pos < 1:
                return f"restore_snapshot has invalid position {pos!r}"
        if "origins" in snapshot and not _is_str_list(snapshot["origins"]):
            return "restore_snapshot has invalid 'origins'"
        if (
            "superseded_by" in snapshot
            and snapshot["superseded_by"] is not None
            and not _is_nonempty_str(snapshot["superseded_by"])
        ):
            return f"restore_snapshot has invalid superseded_by {snapshot['superseded_by']!r}"
        if (
            "superseded_reason" in snapshot
            and snapshot["superseded_reason"] is not None
            and not isinstance(snapshot["superseded_reason"], str)
        ):
            return "restore_snapshot has invalid 'superseded_reason'"
        if (
            "queue_state" in snapshot
            and snapshot["queue_state"] is not None
            and snapshot["queue_state"] not in QUEUE_STATES
        ):
            return f"restore_snapshot has invalid queue_state {snapshot['queue_state']!r}"
        if (
            "queue_state_reason" in snapshot
            and snapshot["queue_state_reason"] is not None
            and not isinstance(snapshot["queue_state_reason"], str)
        ):
            return "restore_snapshot has invalid 'queue_state_reason'"
        if "proof" in snapshot and snapshot["proof"] is not None and not isinstance(snapshot["proof"], dict):
            return "restore_snapshot has invalid 'proof'"
        if "done_at" in snapshot and snapshot["done_at"] is not None and not isinstance(snapshot["done_at"], str):
            return "restore_snapshot has invalid 'done_at'"
        if (
            "reopen_reason" in snapshot
            and snapshot["reopen_reason"] is not None
            and not isinstance(snapshot["reopen_reason"], str)
        ):
            return "restore_snapshot has invalid 'reopen_reason'"
        expected_rev = item.get("expected_revision")
        if isinstance(expected_rev, bool) or not isinstance(expected_rev, int) or expected_rev < 1:
            return "restore_snapshot has invalid 'expected_revision'"
        if not _is_nonempty_str(item.get("reason")):
            return "restore_snapshot missing 'reason'"
        if not _is_nonempty_str(item.get("actor")):
            return "restore_snapshot missing 'actor'"
        return None
    return f"unknown op {op!r}"


def _filter_committed_tx(events: list[dict[str, Any]], warnings: list[str] | None = None) -> list[dict[str, Any]]:
    """Keep standalone events and fully committed multi-event transactions."""
    tx_seen: dict[str, int] = {}
    tx_commits: dict[str, int] = {}
    for ev in events:
        op = ev.get("op")
        tx = ev.get("tx")
        if op == "commit" and isinstance(tx, str):
            tx_commits[tx] = ev["count"]
        elif isinstance(tx, str):
            tx_seen[tx] = tx_seen.get(tx, 0) + 1

    valid_txs = {tx for tx, expected in tx_commits.items() if tx_seen.get(tx, 0) == expected}
    if warnings is not None:
        for tx, seen in tx_seen.items():
            if tx not in valid_txs:
                expected = tx_commits.get(tx)
                exp_str = str(expected) if expected is not None else "uncommitted"
                warnings.append(f"commitments: ignoring incomplete transaction {tx!r} ({seen}/{exp_str} events)")
        for tx, expected in tx_commits.items():
            if tx not in valid_txs and tx not in tx_seen:
                warnings.append(f"commitments: ignoring orphan commit for {tx!r} (0/{expected} events)")

    out: list[dict[str, Any]] = []
    for ev in events:
        if ev.get("op") == "commit":
            continue
        tx = ev.get("tx")
        if tx is not None:
            if tx not in valid_txs:
                continue
            ev = {k: v for k, v in ev.items() if k != "tx"}
        out.append(ev)
    return out


def _parse_events_lines(text: str) -> tuple[list[dict[str, Any]], list[str]]:
    raw_events: list[dict[str, Any]] = []
    warnings: list[str] = []
    for lineno, raw in enumerate(text.splitlines(), start=1):
        if not raw.strip():
            continue
        try:
            item = json.loads(raw)
        except json.JSONDecodeError as exc:
            warnings.append(f"commitments: skipping malformed event line {lineno}: {exc}")
            continue
        if err := _validate_event(item):
            warnings.append(f"commitments: skipping invalid event line {lineno}: {err}")
            continue
        raw_events.append(item)
    return _filter_committed_tx(raw_events, warnings), warnings


def read_events(control: Path) -> tuple[list[dict[str, Any]], list[str]]:
    path = events_path(control)
    if not path.exists():
        return [], []
    return _parse_events_lines(path.read_text(encoding="utf-8", errors="replace"))


def replay(events: list[dict[str, Any]], *, control: Path | None = None) -> dict[str, Any]:
    """Derive state from committed events. Without the validation store, done cannot be restored."""
    requirements: dict[str, dict[str, Any]] = {}
    revisions: dict[str, int] = {}
    lanes: dict[str, list[str]] = {}
    intakes: dict[str, dict[str, Any]] = {}
    reviews: list[dict[str, Any]] = []
    verified_done: dict[str, list[str]] = {}
    contradictions: list[dict[str, Any]] = []
    moves: list[dict[str, Any]] = []
    seen_contradictions: set[tuple[str | None, str, str]] = set()

    legacy_reopens: set[str] = set()
    for ev in _filter_committed_tx(events):
        if _validate_event(ev) is not None:
            continue
        op = ev.get("op")
        if op == "add":
            req_id = ev["id"]
            verified_done.pop(req_id, None)
            kind = ev["kind"]
            lane = ev.get("lane") if kind == "task" else None
            lane_key = (lane or DEFAULT_LANE) if kind == "task" else None
            surface = (
                ev.get("surface")
                if kind == "task" and ev.get("surface") in SURFACES
                else ("ui" if kind == "task" and (lane_key in UI_LANES) else ("non-ui" if kind == "task" else None))
            )
            raw_status = ev.get("status", "open")
            initial_status = "open" if kind == "rule" else raw_status
            req: dict[str, Any] = {
                "id": req_id,
                "kind": kind,
                "text": ev["text"],
                "origins": list(ev.get("origins") or []),
                "lane": lane_key,
                "position": None,
                "surface": surface,
                "done_criterion": ev.get("done_criterion", "") if kind == "task" else None,
                "specs": list(ev.get("specs") or []),
                "status": initial_status,
                "queue_state": "active" if kind == "task" else None,
                "queue_state_reason": "",
                "created_at": ev.get("ts", ""),
                "touched_at": ev.get("ts", ""),
                "proof": None,
                "done_at": None,
                "superseded_by": None,
                "superseded_reason": None,
                "reopen_reason": None,
                "revision": 1,
            }
            for prov_key in ("group", "migration_batch", "mapping_digest", "evidence_hint", "claimed_done"):
                if ev.get(prov_key) is not None:
                    req[prov_key] = copy.deepcopy(ev[prov_key])
            requirements[req_id] = req
            revisions[req_id] = 1
            if kind == "task" and lane_key is not None:
                lane_list = lanes.setdefault(lane_key, [])
                after = ev.get("after")
                if isinstance(after, str) and after in lane_list:
                    lane_list.insert(lane_list.index(after) + 1, req_id)
                else:
                    lane_list.append(req_id)

        elif op == "done":
            req_id = ev.get("id", "")
            req = requirements.get(req_id)
            if req and req["kind"] == "task" and (
                req["status"] in ("open", "unverified")
                or (req["status"] == "done" and req_id in legacy_reopens)
            ):
                legacy_reopens.discard(req_id)
                receipt = devctx.read_evidence(control, "commitments/validated-done", _done_evidence(ev))
                if receipt is not None and receipt == json.dumps(ev.get("proof"), sort_keys=True):
                    verified_done.setdefault(req_id, []).append(json.dumps(
                        [ev["proof"], ev["ts"]], sort_keys=True
                    ))
                req["status"] = "done"
                req["proof"] = dict(ev.get("proof") or {})
                req["done_at"] = ev.get("ts")
                req["touched_at"] = ev.get("ts", req["touched_at"])
                revisions[req_id] = revisions.get(req_id, 0) + 1
                req["revision"] = revisions[req_id]

        elif op == "reopen":
            req_id = ev.get("id", "")
            req = requirements.get(req_id)
            if req and req["kind"] == "task" and req["status"] in ("done", "unverified"):
                if (
                    req["status"] == "done"
                    and ev.get("reopened_by") == "nightly_guard_check"
                    and ev.get("reason") == "guard missing: "
                    and req["proof"]
                    and "guard" not in req["proof"]
                ):
                    # Keep the original completion visible, but accept the next
                    # completion written while the old reducer considered it open.
                    legacy_reopens.add(req["id"])
                    continue
                legacy_reopens.discard(req["id"])
                req["status"] = "open"
                req["reopen_reason"] = ev.get("reason", "")
                req["touched_at"] = ev.get("ts", req["touched_at"])
                revisions[req_id] = revisions.get(req_id, 0) + 1
                req["revision"] = revisions[req_id]

        elif op == "unverify":
            req_id = ev.get("id", "")
            req = requirements.get(req_id)
            if req and req["kind"] == "task" and req["status"] == "done":
                req["status"] = "unverified"
                req["touched_at"] = ev.get("ts", req["touched_at"])
                revisions[req_id] = revisions.get(req_id, 0) + 1
                req["revision"] = revisions[req_id]

        elif op == "supersede":
            new_id = ev.get("new_id")
            reason = ev.get("reason", "")
            for old_id in ev.get("replaces") or []:
                old = requirements.get(old_id)
                if not old:
                    continue
                old["status"] = "superseded"
                old["superseded_by"] = new_id
                old["superseded_reason"] = reason
                old["touched_at"] = ev.get("ts", old["touched_at"])
                revisions[old_id] = revisions.get(old_id, 0) + 1
                old["revision"] = revisions[old_id]
                if old["kind"] == "task":
                    lane_list = lanes.get(old.get("lane") or "")
                    if lane_list and old_id in lane_list:
                        lane_list.remove(old_id)
                    old["position"] = None

        elif op == "move":
            req_id = ev.get("id", "")
            req = requirements.get(req_id)
            target_lane = ev.get("lane")
            if req and req["kind"] == "task" and req["status"] != "superseded" and target_lane:
                old_lane = req.get("lane")
                if old_lane and old_lane in lanes and req_id in lanes[old_lane]:
                    lanes[old_lane].remove(req_id)
                req["lane"] = target_lane
                req["touched_at"] = ev.get("ts", req["touched_at"])
                if req.get("surface") != "ui" and target_lane in UI_LANES:
                    req["surface"] = "ui"
                lane_list = lanes.setdefault(target_lane, [])
                after = ev.get("after")
                if ev.get("first"):
                    lane_list.insert(0, req_id)
                elif isinstance(after, str) and after in lane_list:
                    lane_list.insert(lane_list.index(after) + 1, req_id)
                else:
                    lane_list.append(req_id)
                if ev.get("reason"):
                    moves.append({"id": req_id, "ts": ev.get("ts", ""), "reason": ev["reason"]})
                revisions[req_id] = revisions.get(req_id, 0) + 1
                req["revision"] = revisions[req_id]

        elif op == "queue_state":
            req_id = ev.get("id", "")
            req = requirements.get(req_id)
            if req and req["kind"] == "task" and req["status"] != "superseded":
                req["queue_state"] = ev["queue_state"]
                req["queue_state_reason"] = str(ev.get("reason") or "").strip()
                req["touched_at"] = ev.get("ts", req["touched_at"])
                revisions[req_id] = revisions.get(req_id, 0) + 1
                req["revision"] = revisions[req_id]

        elif op == "link_origin":
            req_id = ev.get("id", "")
            req = requirements.get(req_id)
            origin = ev.get("origin")
            if req and origin and origin not in req["origins"]:
                req["origins"].append(origin)
                revisions[req_id] = revisions.get(req_id, 0) + 1
                req["revision"] = revisions[req_id]

        elif op == "restore_snapshot":
            req_id = ev["id"]
            req = requirements.get(req_id)
            current_rev = revisions.get(req_id, 0)
            if not req or current_rev != ev["expected_revision"]:
                continue
            snap = ev["snapshot"]
            if req["kind"] == "rule" and snap["status"] not in ("open", "superseded"):
                continue
            if snap["status"] == "done" and json.dumps(
                [snap.get("proof"), snap.get("done_at")], sort_keys=True
            ) not in verified_done.get(req_id, []):
                continue
            req["status"] = snap["status"]
            if "origins" in snap:
                req["origins"] = list(snap["origins"])
            if "superseded_by" in snap:
                req["superseded_by"] = snap["superseded_by"]
            else:
                req["superseded_by"] = None
            if "superseded_reason" in snap:
                req["superseded_reason"] = snap["superseded_reason"]
            elif snap["status"] != "superseded":
                req["superseded_reason"] = None
            if "proof" in snap:
                req["proof"] = copy.deepcopy(snap["proof"])
            if "done_at" in snap:
                req["done_at"] = snap["done_at"]
            if "reopen_reason" in snap:
                req["reopen_reason"] = snap["reopen_reason"]
            req["touched_at"] = ev.get("ts", req["touched_at"])
            if req["kind"] == "task":
                if "queue_state" in snap:
                    req["queue_state"] = snap["queue_state"]
                if "queue_state_reason" in snap:
                    req["queue_state_reason"] = snap["queue_state_reason"] or ""
                old_lane = req.get("lane")
                if old_lane and old_lane in lanes and req_id in lanes[old_lane]:
                    lanes[old_lane].remove(req_id)
                if snap["status"] == "superseded":
                    if "lane" in snap:
                        req["lane"] = snap["lane"]
                    req["position"] = None
                else:
                    target_lane = snap.get("lane") if snap.get("lane") is not None else (old_lane or DEFAULT_LANE)
                    req["lane"] = target_lane
                    lane_list = lanes.setdefault(target_lane, [])
                    pos = snap.get("position")
                    if isinstance(pos, int) and pos >= 1:
                        lane_list.insert(min(pos - 1, len(lane_list)), req_id)
                    else:
                        lane_list.append(req_id)
            revisions[req_id] = current_rev + 1
            req["revision"] = revisions[req_id]

        elif op == "intake":
            did = ev.get("directive_id", "")
            if did and did not in intakes:
                rec: dict[str, Any] = {
                    "directive_id": did,
                    "points": list(ev.get("points") or []),
                    "entries": [dict(e) for e in (ev.get("entries") or [])],
                    "ts": ev.get("ts", ""),
                }
                for prov_key in ("group", "migration_batch", "mapping_digest", "mapping_sha256",
                                 "evidence_hint", "claimed_done"):
                    if ev.get(prov_key) is not None:
                        rec[prov_key] = copy.deepcopy(ev[prov_key])
                intakes[did] = rec
        elif op == "intake_review":
            reviews.append(ev)
        elif op == "contradiction":
            sig = (ev.get("req_id"), str(ev.get("kind", "")), str(ev.get("summary_it", "")))
            if sig not in seen_contradictions:
                seen_contradictions.add(sig)
                contradictions.append({
                    "id": ev["id"],
                    "req_id": ev.get("req_id"),
                    "directive_id": ev.get("directive_id"),
                    "group": ev.get("group"),
                    "kind": ev["kind"],
                    "summary_it": ev["summary_it"],
                    "ts": ev.get("ts", ""),
                    "resolved": False,
                })

    for lane_ids in lanes.values():
        for idx, req_id in enumerate(lane_ids, start=1):
            requirements[req_id]["position"] = idx

    for item in contradictions:
        rid = item.get("req_id")
        if rid and rid in requirements and requirements[rid]["status"] in ("done", "superseded"):
            item["resolved"] = True

    return {
        "requirements": requirements,
        "revisions": revisions,
        "lanes": lanes,
        "intakes": intakes,
        "reviews": reviews,
        "contradictions": contradictions,
        "moves": moves,
        "verified_done": verified_done,
    }


def load_state(control: Path) -> tuple[dict[str, Any], list[str]]:
    events, warnings = read_events(control)
    return replay(events, control=control), warnings


def write_rules_copies(control: Path, repo: Path | None = None) -> None:
    """Keep the rules in force readable by every assistant the maintainer talks to, outside this repository too.

    `<control>/commitments/rules-copies.txt` names one file per line. Each is rewritten whole whenever the register or the
    ledger takes a new directive, so what is said in one place is known in the others at the next start."""
    targets = events_path(control).parent / "rules-copies.txt"
    if not targets.is_file():
        return
    state, _ = load_state(control)
    rules = [r for r in state["requirements"].values() if r["kind"] == "rule" and r["status"] != "superseded"]
    directives, _, replaced = _read_ledger_directives(control, repo=repo) if (control / "ledger.jsonl").is_file() else ([], {}, set())
    waiting = [d for d in directives if d["id"] not in state["intakes"] and d["id"] not in replaced]
    lines = [f"# Rules in force: {len(rules)} (written by scripts/commitments.py at {iso(now_utc())}; do not edit)", ""]
    lines += [f"- {' / '.join(r['text'].splitlines())} [{r['id']}, {', '.join(r.get('origins') or [])}]" for r in reversed(rules)]
    if waiting:
        lines += ["", f"## Directives not yet turned into rules or tasks: {len(waiting)}. Read them whole.", ""]
        lines += [f"- {d['id']}: {(d.get('directive') or {}).get('path')}: {d.get('text', '')}" for d in reversed(waiting)]
    lines += ["", f"END OF RULES: {len(rules)}. If you do not see this line, read the file again in parts."]
    for name in filter(None, (line.strip() for line in targets.read_text(encoding="utf-8").splitlines())):
        target = Path(name)
        partial = target.with_name(f".{target.name}.{os.getpid()}")
        try:
            partial.write_text("\n".join(lines) + "\n", encoding="utf-8")
            partial.replace(target)
        except OSError as exc:  # the register itself is written: a copy out of reach is said, not hidden
            print(f"warning: rules not copied to {target}: {type(exc).__name__}", file=sys.stderr)


def refresh_rules_copies(control: Path, repo: Path | None = None) -> bool:
    """Rewrite the copies when the register or the ledger is newer than one of them. The supervisor records directives from
    a sandbox that does not see the folders outside: the observer on the host calls this at each round."""
    targets = events_path(control).parent / "rules-copies.txt"
    if not targets.is_file():
        return False
    names = [Path(line.strip()) for line in targets.read_text(encoding="utf-8").splitlines() if line.strip()]
    written = [p.stat().st_mtime for p in (events_path(control), control / "ledger.jsonl", targets) if p.is_file()]
    copied = [p.stat().st_mtime if p.is_file() else 0.0 for p in names]
    if not copied or min(copied) > max(written):
        return False
    write_rules_copies(control, repo=repo)
    return True


def _locked_mutate(
    control: Path,
    fn: Callable[[dict[str, Any]], list[dict[str, Any]]],
    *,
    repo: Path | None = None,
) -> tuple[list[dict[str, Any]], list[str]]:
    changed = _append_locked(control, fn)
    if changed[0]:
        write_rules_copies(control, repo=repo)
    return changed


def _append_locked(
    control: Path,
    fn: Callable[[dict[str, Any]], list[dict[str, Any]]],
) -> tuple[list[dict[str, Any]], list[str]]:
    path = events_path(control)
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a+b") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        try:
            handle.seek(0)
            raw_bytes = handle.read()
            events, warnings = _parse_events_lines(raw_bytes.decode("utf-8", errors="replace"))
            state = replay(events, control=control)
            new_events = fn(state)
            if new_events:
                if len(new_events) > 1:
                    tx_id = f"tx-{secrets.token_hex(6)}"
                    tx_events = [dict(ev, tx=tx_id) for ev in new_events]
                    commit_ev = {
                        "schema": SCHEMA,
                        "op": "commit",
                        "tx": tx_id,
                        "count": len(tx_events),
                        "ts": tx_events[-1].get("ts") or iso(now_utc()),
                    }
                    to_write = [*tx_events, commit_ev]
                    returned = tx_events
                else:
                    to_write = new_events
                    returned = new_events

                prefix = b""
                if raw_bytes and not raw_bytes.endswith(b"\n"):
                    # Append-only tail repair: terminate an interrupted line without modifying prior bytes.
                    prefix = b"\n"
                    warnings.append("commitments: repaired missing trailing newline before appending")

                payload = "".join(
                    json.dumps(ev, ensure_ascii=False, sort_keys=True) + "\n"
                    for ev in to_write
                ).encode("utf-8")
                handle.seek(0, os.SEEK_END)
                handle.write(prefix + payload)
                handle.flush()
                os.fsync(handle.fileno())
                return returned, warnings
            return [], warnings
        finally:
            fcntl.flock(handle, fcntl.LOCK_UN)


def _reject_secret(value: str, field_name: str) -> str:
    if value and (hit := devctx.find_secret(value)):
        raise ValueError(f"{field_name} matches a secret pattern ({hit}); refusing to store")
    return value


def _validate_text(text: str) -> str:
    cleaned = text.strip()
    if not cleaned:
        raise ValueError("requirement text must not be empty")
    return _reject_secret(cleaned, "requirement text")


def _validate_origins(origins: list[str]) -> list[str]:
    clean = list(dict.fromkeys(o.strip() for o in origins if isinstance(o, str) and o.strip()))
    if not clean:
        raise ValueError("at least one origin directive/decision id is required")
    for origin in clean:
        _reject_secret(origin, "origin")
    return clean


def _validate_specs(specs: list[str] | None) -> list[str]:
    if not specs:
        return []
    return list(dict.fromkeys(s.strip() for s in specs if isinstance(s, str) and s.strip()))


def _new_req_id(existing: dict[str, Any], reserved: set[str] | None = None) -> str:
    taken = set(existing) | (reserved or set())
    for _ in range(32):
        candidate = f"req-{secrets.token_hex(4)}"
        if candidate not in taken:
            return candidate
    raise RuntimeError("failed to allocate unique requirement id")


def _build_add_event(
    state: dict[str, Any],
    *,
    kind: str,
    text: str,
    origins: list[str],
    lane: str | None = None,
    after: str | None = None,
    done_criterion: str = "",
    specs: list[str] | None = None,
    surface: str | None = None,
    status: str = "open",
    group: str | None = None,
    migration_batch: str | None = None,
    mapping_digest: str | None = None,
    evidence_hint: Any = None,
    claimed_done: Any = None,
    ts: str,
    reserved_ids: set[str] | None = None,
) -> dict[str, Any]:
    if kind not in KINDS:
        raise ValueError(f"kind must be one of {KINDS}, got {kind!r}")
    if kind == "rule":
        if status != "open":
            raise ValueError(f"rules must start with status 'open', got {status!r}")
    elif status not in ("open", "unverified"):
        raise ValueError(f"invalid initial status {status!r} for task")
    if surface is not None and surface not in SURFACES:
        raise ValueError(f"surface must be one of {SURFACES}, got {surface!r}")
    cleaned_text = _validate_text(text)
    clean_origins = _validate_origins(origins)
    clean_specs = _validate_specs(specs)
    for sp in clean_specs:
        _reject_secret(sp, "spec")
    req_id = _new_req_id(state["requirements"], reserved_ids)
    ev: dict[str, Any] = {
        "schema": SCHEMA,
        "op": "add",
        "id": req_id,
        "kind": kind,
        "text": cleaned_text,
        "origins": clean_origins,
        "specs": clean_specs,
        "status": status,
        "ts": ts,
    }
    if kind == "task":
        target_lane = _reject_secret((lane or DEFAULT_LANE).strip() or DEFAULT_LANE, "lane")
        if after:
            target = state["requirements"].get(after)
            if not target or target["kind"] != "task" or target["status"] == "superseded":
                raise ValueError(f"--after target {after!r} is not a live task")
            if target.get("lane") != target_lane:
                raise ValueError(f"--after target {after!r} is in lane {target.get('lane')!r}, not {target_lane!r}")
        ev["lane"] = target_lane
        ev["surface"] = surface if surface in SURFACES else ("ui" if target_lane in UI_LANES else "non-ui")
        if after:
            ev["after"] = after
        ev["done_criterion"] = _reject_secret((done_criterion or "").strip(), "done_criterion")
    else:
        if lane:
            raise ValueError("rules do not sit in lanes (--lane is only for tasks)")
        if surface is not None:
            raise ValueError("rules do not have a task surface (--surface is only for tasks)")
    if group is not None:
        clean_group = _reject_secret(str(group).strip(), "group")
        if not clean_group:
            raise ValueError("group must not be empty")
        ev["group"] = clean_group
    if migration_batch is not None:
        clean_batch = _reject_secret(str(migration_batch).strip(), "migration_batch")
        if not clean_batch:
            raise ValueError("migration_batch must not be empty")
        ev["migration_batch"] = clean_batch
    if mapping_digest is not None:
        clean_digest = _reject_secret(str(mapping_digest).strip(), "mapping_digest")
        if not clean_digest:
            raise ValueError("mapping_digest must not be empty")
        ev["mapping_digest"] = clean_digest
    if evidence_hint is not None:
        _reject_secret(json.dumps(evidence_hint, ensure_ascii=False), "evidence_hint")
        ev["evidence_hint"] = copy.deepcopy(evidence_hint)
    if claimed_done is not None:
        _reject_secret(json.dumps(claimed_done, ensure_ascii=False), "claimed_done")
        ev["claimed_done"] = copy.deepcopy(claimed_done)
    return ev


def add_requirement(
    control: Path,
    *,
    kind: str,
    text: str,
    origins: list[str],
    lane: str | None = None,
    after: str | None = None,
    done_criterion: str = "",
    specs: list[str] | None = None,
    surface: str | None = None,
    now: datetime | None = None,
) -> tuple[dict[str, Any], list[str]]:
    ts = iso(now or now_utc())

    def _op(state: dict[str, Any]) -> list[dict[str, Any]]:
        return [_build_add_event(
            state, kind=kind, text=text, origins=origins, lane=lane,
            after=after, done_criterion=done_criterion, specs=specs, surface=surface, ts=ts,
        )]

    events, warnings = _locked_mutate(control, _op)
    return events[0], warnings


# ---------------------------------------------------------------------------
# Independent directive point extraction and legacy source coverage


def _strip_fenced_code(text: str) -> str:
    lines: list[str] = []
    in_fence = False
    for line in text.splitlines():
        if line.strip().startswith("```"):
            in_fence = not in_fence
            continue
        if not in_fence:
            lines.append(line)
    return "\n".join(lines)


_LINE_MARKER_PATTERNS = (
    re.compile(r"^\s*(?:[-*]\s+|#{1,4}\s+)?([DR]\d{1,2}[a-z]?)(?:\s*[:.)—–]\s*|\s+-\s+|\s+)(.+)$"),
    re.compile(r"^\s*(?:[-*]\s+|#{1,4}\s+)?(§\s*\d{1,2}[a-z]?)(?:\s*[:.)—–]\s*|\s+-\s+|\s+)(.+)$"),
    re.compile(
        r"^\s*(?:[-*]\s+|#{1,4}\s+)?(?:item|point|punto)\s+(\d{1,2}[a-z]?)(?:\s*[:.)—–]\s*|\s+-\s+|\s+)(.+)$",
        re.IGNORECASE,
    ),
    re.compile(r"^\s*(?:[-*]\s+|#{1,4}\s+)?(?:\((\d{1,2}[a-z]?)\)\s*|(\d{1,2}[a-z]?)[.)]\s+)(.+)$"),
)
_INLINE_NUM_RE = re.compile(r"(?:^|(?<=\s))(?:\((\d{1,2})\)\s*|(\d{1,2})[.)]\s+)[A-Za-zÀ-ÿ]")
_INLINE_D_RE = re.compile(r"(?:^|(?<=\s|;))(D\d{1,2})(?:\s*[:.)—–]\s*|\s+-\s+|\s+)[A-Za-zÀ-ÿ]")
_INLINE_R_RE = re.compile(r"(?:^|(?<=\s|;))(R\d{1,2})(?:\s*[:.)—–]\s*|\s+-\s+|\s+)[A-Za-zÀ-ÿ]")
_INLINE_SEC_RE = re.compile(r"(?:^|(?<=\s|;))(§\s*\d{1,2})(?:\s*[:.)—–]\s*|\s+-\s+|\s+)[A-Za-zÀ-ÿ]")


def extract_numbered_points_with_text(text: str) -> list[tuple[str, str]]:
    """Extract ordered `(point_label, source_text)` pairs from a directive's full text."""
    body = _strip_fenced_code(text)
    items: list[tuple[str, list[str]]] = []
    seen_idx: dict[str, int] = {}
    current_idx: int | None = None

    for line in body.splitlines():
        matched = False
        for pat in _LINE_MARKER_PATTERNS:
            match = pat.match(line)
            if match:
                groups = match.groups()
                raw_label = next(g for g in groups[:-1] if g is not None)
                point_body = groups[-1].strip()
                clean = re.sub(r"\s+", "", raw_label)
                if clean in seen_idx:
                    current_idx = seen_idx[clean]
                    items[current_idx][1].append(point_body)
                elif clean:
                    seen_idx[clean] = len(items)
                    items.append((clean, [point_body]))
                    current_idx = seen_idx[clean]
                matched = True
                break
        if matched:
            continue
        if not line.strip():
            current_idx = None
        elif current_idx is not None:
            items[current_idx][1].append(line.strip())

    points = [(label, " ".join(parts).strip()) for label, parts in items]
    if len(points) <= 1:
        # Handle single-line inline numbering like "1. Do X 2. Do Y" or "D1: Do X; D2: Do Y"
        for inline_re, prefix in (
            (_INLINE_D_RE, "D"),
            (_INLINE_R_RE, "R"),
            (_INLINE_SEC_RE, "§"),
            (_INLINE_NUM_RE, ""),
        ):
            matches = list(inline_re.finditer(body))
            if len(matches) >= 2:
                found = [
                    re.sub(r"\s+", "", next(g for g in m.groups() if g is not None))
                    for m in matches
                ]
                nums = [int(re.sub(r"\D", "", item)) for item in found if re.search(r"\d", item)]
                if nums and nums[0] == 1 and nums == sorted(nums) and len(set(nums)) == len(nums):
                    inline_points: list[tuple[str, str]] = []
                    for idx, m in enumerate(matches):
                        label = found[idx]
                        norm = label if (not prefix or label.startswith(prefix)) else f"{prefix}{label}"
                        end_pos = matches[idx + 1].start() if idx + 1 < len(matches) else len(body)
                        seg = body[m.end() - 1 : end_pos].strip().rstrip(";").strip()
                        if norm not in {p[0] for p in inline_points}:
                            inline_points.append((norm, seg))
                    return inline_points

    return points


def extract_numbered_points(text: str) -> list[str]:
    """Extract ordered unique numbered point markers from a directive's full text."""
    return [label for label, _ in extract_numbered_points_with_text(text)]


def _normalize_token(word: str) -> str:
    w = word.lower()
    if len(w) > 4 and w.endswith("es"):
        return w[:-2]
    if len(w) > 4 and w.endswith("s"):
        return w[:-1]
    return w


def _content_tokens(text: str) -> set[str]:
    tokens = {
        _normalize_token(m.group(0))
        for m in re.finditer(r"[A-Za-z0-9_À-ÿ]{3,}", text)
    }
    return {t for t in tokens if t not in _STOPWORDS}


def extract_legacy_units(text: str) -> tuple[list[str], bool]:
    """Return `(units, requires_per_unit_entry)` for an unnumbered legacy directive."""
    body = _strip_fenced_code(text).strip()
    if not body:
        return [], False

    bullets: list[str] = []
    paragraphs: list[str] = []
    current_para: list[str] = []

    for line in body.splitlines():
        stripped = line.strip()
        bullet_match = re.match(r"^[-*•]\s+(.+)$", stripped)
        if bullet_match:
            if current_para:
                paragraphs.append(" ".join(current_para))
                current_para = []
            bullets.append(bullet_match.group(1).strip())
        elif not stripped:
            if current_para:
                paragraphs.append(" ".join(current_para))
                current_para = []
        else:
            current_para.append(stripped)
    if current_para:
        paragraphs.append(" ".join(current_para))

    if len(bullets) >= 2:
        units = [*bullets, *[p for p in paragraphs if _content_tokens(p)]]
        return units, True

    if len(paragraphs) >= 2:
        substantive = [p for p in paragraphs if _content_tokens(p)]
        if len(substantive) >= 2:
            return substantive, True

    # Single paragraph or single bullet: split into substantive sentences for conservative coverage.
    full_units: list[str] = []
    for chunk in (bullets or paragraphs):
        sentences = [s.strip() for s in re.split(r"(?<=[.!?])\s+", chunk) if s.strip()]
        substantive_sentences = [s for s in sentences if len(_content_tokens(s)) >= 2]
        if len(substantive_sentences) >= 2:
            full_units.extend(substantive_sentences)
        elif chunk.strip():
            full_units.append(chunk.strip())
    return full_units, False


def _load_ledger_directive(control: Path, directive_id: str) -> tuple[dict[str, Any], str]:
    """Load and verify a directive entry and its full text from `<control>/ledger.jsonl`."""
    ledger_path = control / "ledger.jsonl"
    if not ledger_path.exists():
        raise ValueError(f"directive {directive_id!r} cannot be verified: missing source ledger {ledger_path}")
    entry: dict[str, Any] | None = None
    ledger_entries: list[dict[str, Any]] = []
    for line in ledger_path.read_text(encoding="utf-8", errors="replace").splitlines():
        try:
            item = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(item, dict) and item.get("schema") == devctx.SCHEMA and item.get("id") == directive_id:
            entry = item
        if isinstance(item, dict) and item.get("schema") == devctx.SCHEMA:
            ledger_entries.append(item)
    if entry is None or entry.get("kind") != "directive":
        raise ValueError(f"directive {directive_id!r} not found in source ledger")
    if directive_id in devctx.retracted_directive_ids(ledger_entries):
        raise ValueError(f"directive {directive_id!r} is retracted")
    meta = entry.get("directive")
    if not isinstance(meta, dict) or not _is_nonempty_str(meta.get("path")):
        raise ValueError(f"directive {directive_id!r} is missing full-text path metadata")
    path = Path(meta["path"])
    if not path.is_file():
        raise ValueError(f"directive {directive_id!r} full-text file missing: {path}")
    raw_bytes = path.read_bytes()
    expected_sha = meta.get("sha256")
    if expected_sha and hashlib.sha256(raw_bytes).hexdigest() != expected_sha:
        raise ValueError(f"directive {directive_id!r} full-text sha256 mismatch")
    verbatim_header = b"## maintainer_verbatim\n"
    advisory_marker = b"\n\n---\n## assistant_advisory\n"
    if raw_bytes.startswith(verbatim_header):
        after_header = raw_bytes[len(verbatim_header):]
        byte_count = meta.get("verbatim_bytes")
        if byte_count is not None:
            if not isinstance(byte_count, int) or isinstance(byte_count, bool) or byte_count < 0:
                raise ValueError(f"directive {directive_id!r} has invalid verbatim_bytes metadata")
            if byte_count > len(after_header):
                raise ValueError(f"directive {directive_id!r} verbatim_bytes exceeds directive file length")
            body_bytes = after_header[:byte_count]
            remainder = after_header[byte_count:]
            if remainder and not remainder.startswith(advisory_marker):
                raise ValueError(f"directive {directive_id!r} has an invalid assistant_advisory boundary")
            expected_vsha = meta.get("verbatim_sha256")
            if expected_vsha is not None and hashlib.sha256(body_bytes).hexdigest() != expected_vsha:
                raise ValueError(f"directive {directive_id!r} verbatim_sha256 mismatch")
        else:
            body_bytes = after_header.split(advisory_marker, 1)[0]
        full_text = body_bytes.decode("utf-8", errors="replace")
    else:
        full_text = raw_bytes.decode("utf-8", errors="replace")
    if not full_text.strip():
        raise ValueError(f"directive {directive_id!r} full-text file is empty")
    return entry, full_text


def _canonical_point_map(extracted: list[str], candidate_points: list[str]) -> dict[str, str] | None:
    """Map caller points to canonical extracted points (handling e.g. `1` -> `§1` when unambiguous)."""
    extracted_set = set(extracted)
    if set(candidate_points) == extracted_set:
        return {p: p for p in candidate_points}
    if all(p.startswith("§") for p in extracted):
        stripped_map = {p.lstrip("§"): p for p in extracted}
        mapped: dict[str, str] = {}
        for pt in candidate_points:
            if pt in extracted_set:
                mapped[pt] = pt
            elif pt in stripped_map:
                mapped[pt] = stripped_map[pt]
            else:
                return None
        if set(mapped.values()) == extracted_set:
            return mapped
    return None


def _entry_anchor_text(entry: dict[str, Any], reqs: dict[str, dict[str, Any]]) -> str:
    """Return the linked requirement text used to anchor an intake entry (never source_quote/reason)."""
    parts: list[str] = []
    link = entry.get("link")
    if link in ("new", "replaces") and isinstance(entry.get("requirement"), dict):
        req_obj = entry["requirement"]
        parts.append(str(req_obj.get("text", "")))
        parts.append(str(req_obj.get("done_criterion", "")))
        if link == "replaces" and isinstance(entry.get("replaces"), list):
            for rid in entry["replaces"]:
                if str(rid) in reqs:
                    parts.append(reqs[str(rid)].get("text", ""))
                    parts.append(reqs[str(rid)].get("done_criterion") or "")
    elif link == "covered":
        cov_id = str(entry.get("covered_by", "")).strip()
        if cov_id in reqs:
            parts.append(reqs[cov_id].get("text", ""))
            parts.append(reqs[cov_id].get("done_criterion") or "")
    return " ".join(parts)


def _has_anchor_overlap(src_text: str, target_text: str) -> bool:
    """Check whether target_text shares domain tokens with src_text.

    Deterministic anchor check only; semantic judgement remains with the coordinator.
    """
    src_tokens = _content_tokens(src_text)
    if not src_tokens:
        return True
    target_tokens = _content_tokens(target_text)
    if not target_tokens:
        return False
    needed = 2 if min(len(src_tokens), len(target_tokens)) >= 3 else 1
    return len(src_tokens & target_tokens) >= needed


def _verify_legacy_coverage(
    units: list[str],
    require_per_unit_entry: bool,
    entries: list[dict[str, Any]],
    reqs: dict[str, dict[str, Any]],
) -> None:
    if require_per_unit_entry and len(entries) < len(units):
        raise ValueError(
            f"legacy directive has {len(units)} distinct source units/bullets, "
            f"but intake has only {len(entries)} entry/entries"
        )
    entry_anchors = [_entry_anchor_text(entry, reqs) for entry in entries]
    pool_tokens: set[str] = set()
    for anchor in entry_anchors:
        pool_tokens |= _content_tokens(anchor)

    uncovered: list[str] = []
    for unit in units:
        u_tokens = _content_tokens(unit)
        if not u_tokens:
            continue
        matched = u_tokens & pool_tokens
        needed = max(1, math.ceil(0.5 * len(u_tokens)))
        if len(matched) < needed:
            uncovered.append(unit)
    if uncovered:
        raise ValueError(
            "intake does not conservatively cover legacy directive unit(s): "
            + "; ".join(repr(u) for u in uncovered)
        )
    if require_per_unit_entry:
        for idx, anchor in enumerate(entry_anchors):
            if not any(_has_anchor_overlap(unit, anchor) for unit in units):
                raise ValueError(
                    f"legacy intake entry {idx} is not anchored in any directive unit "
                    "(lexical anchor check; semantic judgement remains with coordinator)"
                )


def _prepare_intake_plan(
    full_text: str,
    intake_data: Any,
    *,
    declared_points: list[str] | None = None,
) -> tuple[list[dict[str, Any]], dict[str, str], list[str], list[str], bool, dict[str, str]]:
    if isinstance(intake_data, dict):
        raw_points = intake_data.get("declared_points") if "declared_points" in intake_data else intake_data.get("points")
        entries = intake_data.get("entries") if "entries" in intake_data else intake_data.get("items")
        if declared_points is None and raw_points is not None:
            if not isinstance(raw_points, list):
                raise TypeError("intake 'declared_points' must be a list")
            declared_points = [str(p).strip() for p in raw_points]
    elif isinstance(intake_data, list):
        entries = intake_data
    else:
        raise TypeError("intake JSON must be a list of entries or an object with 'entries'")

    if not isinstance(entries, list):
        raise TypeError("intake entries must be a list")

    entry_points: list[str] = []
    for idx, entry in enumerate(entries):
        if not isinstance(entry, dict):
            raise TypeError(f"intake entry {idx} must be an object")
        pt = str(entry.get("point", "")).strip()
        if not pt:
            raise ValueError(f"intake entry {idx} is missing 'point'")
        if pt in entry_points:
            raise ValueError(f"duplicate point {pt!r} in intake")
        entry_points.append(pt)

    if not entry_points:
        raise ValueError("intake must contain at least one entry")

    extracted_pairs = extract_numbered_points_with_text(full_text)
    extracted_points = [label for label, _ in extracted_pairs]
    point_texts = dict(extracted_pairs)

    if extracted_points:
        if declared_points is not None:
            declared_clean = [p.strip() for p in declared_points if str(p).strip()]
            if _canonical_point_map(extracted_points, declared_clean) is None:
                raise ValueError(
                    f"declared points {declared_clean} do not match independent directive points {extracted_points}"
                )
        point_map = _canonical_point_map(extracted_points, entry_points)
        if point_map is None:
            missing = [p for p in extracted_points if p not in set(entry_points)]
            extra = [p for p in entry_points if p not in set(extracted_points)]
            raise ValueError(
                f"intake points do not match directive numbered points "
                f"(expected={extracted_points}, missing={missing}, extra={extra})"
            )
        recorded_points = list(extracted_points)
        legacy_units: list[str] = []
        legacy_strict_count = False
    else:
        if declared_points is not None:
            declared_set = {p.strip() for p in declared_points if str(p).strip()}
            if not declared_set:
                raise ValueError("declared points set must not be empty")
            if set(entry_points) != declared_set:
                missing = sorted(declared_set - set(entry_points))
                extra = sorted(set(entry_points) - declared_set)
                raise ValueError(f"intake points mismatch (missing={missing}, extra={extra})")
        point_map = {p: p for p in entry_points}
        recorded_points = list(entry_points)
        legacy_units, legacy_strict_count = extract_legacy_units(full_text)
    return entries, point_map, recorded_points, legacy_units, legacy_strict_count, point_texts


def _build_intake_events(
    state: dict[str, Any],
    did: str,
    entries: list[dict[str, Any]],
    point_map: dict[str, str],
    recorded_points: list[str],
    legacy_units: list[str],
    legacy_strict_count: bool,
    point_texts: dict[str, str],
    *,
    ts: str,
) -> list[dict[str, Any]]:
    if did in state["intakes"]:
        raise ValueError(f"directive {did!r} already has an intake record; duplicate intake rejected")

    reqs = state["requirements"]
    pending_events: list[dict[str, Any]] = []
    reserved: set[str] = set()

    def _is_live(rid: str) -> bool:
        return rid in reqs and reqs[rid]["status"] != "superseded"

    for entry in entries:
        link = entry.get("link")
        pt = point_map[str(entry["point"]).strip()]
        if link == "new":
            spec_obj = entry.get("requirement")
            if not isinstance(spec_obj, dict):
                raise ValueError(f"point {pt!r}: link='new' requires 'requirement' object")
            origins = [did, *(spec_obj.get("origins") or [])]
            add_ev = _build_add_event(
                state,
                kind=spec_obj.get("kind", "task"),
                text=spec_obj.get("text", ""),
                origins=origins,
                lane=spec_obj.get("lane"),
                after=spec_obj.get("after"),
                done_criterion=spec_obj.get("done_criterion", ""),
                specs=spec_obj.get("specs"),
                surface=spec_obj.get("surface"),
                ts=ts,
                reserved_ids=reserved,
            )
            reserved.add(add_ev["id"])
            pending_events.append(add_ev)

        elif link == "covered":
            cov_id = str(entry.get("covered_by", "")).strip()
            if not cov_id or not _is_live(cov_id):
                raise ValueError(f"point {pt!r}: covered_by {cov_id!r} is not an existing live requirement")
            pending_events.append({
                "schema": SCHEMA,
                "op": "link_origin",
                "id": cov_id,
                "origin": did,
                "point": pt,
                "ts": ts,
            })

        elif link == "replaces":
            replaces = entry.get("replaces")
            reason = _reject_secret(str(entry.get("reason", "")).strip(), f"point {pt!r} replaces reason")
            spec_obj = entry.get("requirement")
            if not isinstance(replaces, list) or not replaces:
                raise ValueError(f"point {pt!r}: link='replaces' requires non-empty 'replaces' list")
            if not reason:
                raise ValueError(f"point {pt!r}: link='replaces' requires non-empty 'reason'")
            if not isinstance(spec_obj, dict):
                raise ValueError(f"point {pt!r}: link='replaces' requires 'requirement' object")
            bad = [rid for rid in replaces if not _is_live(str(rid))]
            if bad:
                raise ValueError(f"point {pt!r}: replaces cites non-existent/non-live requirement(s): {bad}")
            origins = [did, *(spec_obj.get("origins") or [])]
            add_ev = _build_add_event(
                state,
                kind=spec_obj.get("kind", "task"),
                text=spec_obj.get("text", ""),
                origins=origins,
                lane=spec_obj.get("lane"),
                after=spec_obj.get("after"),
                done_criterion=spec_obj.get("done_criterion", ""),
                specs=spec_obj.get("specs"),
                surface=spec_obj.get("surface"),
                ts=ts,
                reserved_ids=reserved,
            )
            reserved.add(add_ev["id"])
            pending_events.append(add_ev)
            pending_events.append({
                "schema": SCHEMA,
                "op": "supersede",
                "new_id": add_ev["id"],
                "replaces": [str(rid) for rid in replaces],
                "reason": reason,
                "ts": ts,
            })
        else:
            raise ValueError(f"point {pt!r}: invalid link {link!r} (expected 'new', 'covered', or 'replaces')")

    if not point_texts:
        _verify_legacy_coverage(legacy_units, legacy_strict_count, entries, reqs)
    else:
        for entry in entries:
            pt = point_map[str(entry["point"]).strip()]
            anchor = _entry_anchor_text(entry, reqs)
            if not _has_anchor_overlap(point_texts[pt], anchor):
                raise ValueError(
                    f"point {pt!r} link is not anchored in the directive point's content "
                    "(lexical anchor check; semantic judgement remains with coordinator)"
                )

    pending_events.append({
        "schema": SCHEMA,
        "op": "intake",
        "directive_id": did,
        "points": recorded_points,
        "entries": [{"point": point_map[str(e["point"]).strip()], "link": e["link"]} for e in entries],
        "ts": ts,
    })
    return pending_events


def validate_intake_for_text(
    control: Path,
    full_text: str,
    intake_data: Any,
    *,
    declared_points: list[str] | None = None,
) -> None:
    """Validate an intake proposal against live commitment state without mutating either store."""
    if not full_text.strip():
        raise ValueError("directive text must not be empty")
    entries, point_map, recorded_points, legacy_units, legacy_strict_count, point_texts = _prepare_intake_plan(
        full_text, intake_data, declared_points=declared_points,
    )
    state, _ = load_state(control)
    _build_intake_events(
        state,
        "pending-validation",
        entries,
        point_map,
        recorded_points,
        legacy_units,
        legacy_strict_count,
        point_texts,
        ts=iso(now_utc()),
    )


def _snapshot_from_req(req: dict[str, Any]) -> dict[str, Any]:
    snap: dict[str, Any] = {
        "id": str(req["id"]),
        "status": str(req["status"]),
        "lane": req.get("lane"),
        "position": req.get("position"),
        "origins": list(req.get("origins") or []),
        "superseded_by": req.get("superseded_by"),
        "superseded_reason": req.get("superseded_reason"),
    }
    for opt_key in ("queue_state", "queue_state_reason", "proof", "done_at", "reopen_reason"):
        if opt_key in req:
            snap[opt_key] = copy.deepcopy(req[opt_key])
    return snap


def _superseded_snapshot_for_created(req: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": str(req["id"]),
        "status": "superseded",
        "lane": req.get("lane"),
        "position": None,
        "origins": list(req.get("origins") or []),
        "superseded_by": None,
        "superseded_reason": "Undone by maintainer",
    }


def _raw_committed_events_with_tx(control: Path) -> list[dict[str, Any]]:
    path = events_path(control)
    if not path.exists():
        return []
    raw_events: list[dict[str, Any]] = []
    for raw in path.read_text(encoding="utf-8", errors="replace").splitlines():
        if not raw.strip():
            continue
        try:
            item = json.loads(raw)
        except json.JSONDecodeError:
            continue
        if _validate_event(item) is not None:
            continue
        raw_events.append(item)
    tx_seen: dict[str, int] = {}
    tx_commits: dict[str, int] = {}
    for ev in raw_events:
        if ev.get("op") == "commit" and isinstance(ev.get("tx"), str):
            tx_commits[ev["tx"]] = ev["count"]
        elif isinstance(ev.get("tx"), str):
            tx_seen[ev["tx"]] = tx_seen.get(ev["tx"], 0) + 1
    valid_txs = {tx for tx, expected in tx_commits.items() if tx_seen.get(tx, 0) == expected}
    out: list[dict[str, Any]] = []
    for ev in raw_events:
        if ev.get("op") == "commit":
            continue
        tx = ev.get("tx")
        if tx is not None and tx not in valid_txs:
            continue
        out.append(ev)
    return out


def _undo_metadata_for_tx(
    prior_events: list[dict[str, Any]],
    tx_events: list[dict[str, Any]],
    *,
    control: Path | None = None,
) -> dict[str, Any]:
    clean_prior = [{k: v for k, v in ev.items() if k != "tx"} for ev in prior_events]
    clean_tx = [{k: v for k, v in ev.items() if k != "tx"} for ev in tx_events]
    pre_state = replay(clean_prior, control=control)
    post_state = replay([*clean_prior, *clean_tx], control=control)
    pre_reqs = pre_state["requirements"]
    post_reqs = post_state["requirements"]
    post_revs = post_state["revisions"]
    modified_ids: list[str] = []
    created_ids: list[str] = []
    for ev in tx_events:
        op = ev.get("op")
        if op == "add":
            rid = str(ev["id"])
            if rid not in created_ids:
                created_ids.append(rid)
        elif op == "supersede":
            for rid in ev.get("replaces") or []:
                s = str(rid)
                if s in pre_reqs and s not in modified_ids:
                    modified_ids.append(s)
        elif op in ("link_origin", "move", "queue_state", "done", "reopen", "unverify"):
            s = str(ev.get("id") or "")
            if s in pre_reqs and s not in modified_ids:
                modified_ids.append(s)
    restore_snapshots: list[dict[str, Any]] = []
    expected_revisions: dict[str, int] = {}
    for rid in modified_ids:
        if rid in post_reqs:
            restore_snapshots.append(_snapshot_from_req(pre_reqs[rid]))
            expected_revisions[rid] = int(post_revs[rid])
    for rid in created_ids:
        if rid in post_reqs and rid not in modified_ids:
            restore_snapshots.append(_superseded_snapshot_for_created(post_reqs[rid]))
            expected_revisions[rid] = int(post_revs[rid])
    return {
        "restore_snapshots": restore_snapshots,
        "expected_revisions": expected_revisions,
        "created_req_ids": created_ids,
    }


def intake_undo_metadata(control: Path, directive_id: str) -> dict[str, Any] | None:
    """Recover exact pre-snapshots and post-commit revisions for a committed directive intake transaction."""
    events = _raw_committed_events_with_tx(control)
    intake_idx = next(
        (i for i, ev in enumerate(events) if ev.get("op") == "intake" and ev.get("directive_id") == directive_id),
        None,
    )
    if intake_idx is None:
        return None
    intake_ev = events[intake_idx]
    tx = intake_ev.get("tx")
    if isinstance(tx, str):
        prior_events = [ev for ev in events[:intake_idx] if ev.get("tx") != tx]
        tx_events = [ev for ev in events if ev.get("tx") == tx]
    else:
        prior_events = events[:intake_idx]
        tx_events = [intake_ev]
    meta = _undo_metadata_for_tx(prior_events, tx_events, control=control)
    meta["intake_links"] = copy.deepcopy(intake_ev.get("entries") or [])
    return meta


def intake_directive(
    control: Path,
    directive_id: str,
    intake_data: Any,
    *,
    declared_points: list[str] | None = None,
    now: datetime | None = None,
) -> tuple[list[dict[str, Any]], list[str]]:
    did = directive_id.strip()
    if not did:
        raise ValueError("directive_id must not be empty")

    # Always acquire ledger before events. Retractions hold the exclusive ledger
    # lock, so the checked directive stays active through the register fsync.
    try:
        ledger = (control / "ledger.jsonl").open("rb")
    except FileNotFoundError as exc:
        raise ValueError("missing source ledger") from exc
    with ledger:
        fcntl.flock(ledger, fcntl.LOCK_SH)
        _, full_text = _load_ledger_directive(control, did)
        entries, point_map, recorded_points, legacy_units, legacy_strict_count, point_texts = _prepare_intake_plan(
            full_text, intake_data, declared_points=declared_points,
        )
        ts = iso(now or now_utc())

        def _op(state: dict[str, Any]) -> list[dict[str, Any]]:
            return _build_intake_events(
                state,
                did,
                entries,
                point_map,
                recorded_points,
                legacy_units,
                legacy_strict_count,
                point_texts,
                ts=ts,
            )

        return _locked_mutate(control, _op)


# ---------------------------------------------------------------------------
# Proof verification helpers (merged PR, named test, guard, UI/AI reachability)


def _strip_runner_prefix(ref: str) -> str:
    for prefix in ("pytest:", "vitest:", "node:", "e2e:"):
        if ref.startswith(prefix):
            return ref[len(prefix):].strip()
    return ref.strip()


def _resolve_repo_file(repo: Path, rel: str) -> Path | None:
    candidate = Path(rel)
    if candidate.is_absolute() or rel.startswith(("/", "\\")) or ".." in candidate.parts:
        return None
    full = (repo / candidate).resolve()
    try:
        full.relative_to(repo.resolve())
    except ValueError:
        return None
    return full if full.is_file() else None


def _read_repo_text(repo: Path, rel: str, *, ref: str | None = None) -> str | None:
    """Read a repo-relative file from the working tree or a specific git ref."""
    if ref is None:
        file_path = _resolve_repo_file(repo, rel)
        return file_path.read_text(encoding="utf-8", errors="replace") if file_path is not None else None
    candidate = Path(rel)
    if candidate.is_absolute() or rel.startswith(("/", "\\")) or ".." in candidate.parts:
        return None
    posix = PurePosixPath(rel.replace("\\", "/")).as_posix()
    proc = subprocess.run(
        ["git", "show", f"{ref}:{posix}"],
        cwd=repo, capture_output=True, text=True, check=False,
    )
    return proc.stdout if proc.returncode == 0 else None


def _symbol_exists_in_text(text: str, suffix: str, symbol: str, *, strict: bool = False) -> bool:
    parts = [p.strip() for p in symbol.split("::") if p.strip()]
    if not parts:
        return False
    if suffix == ".py":
        try:
            tree = ast.parse(text)
        except SyntaxError as exc:
            if strict:
                raise FileNotFoundError("unreadable Python guard source") from exc
            return False
        body: list[ast.stmt] = tree.body
        for idx, name in enumerate(parts):
            found: ast.AST | None = None
            for node in body:
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and node.name == name:
                    found = node
                    break
            if found is None:
                return False
            if idx < len(parts) - 1:
                if not isinstance(found, ast.ClassDef):
                    return False
                body = found.body
        return True
    target = parts[-1]
    return bool(
        re.search(rf"\b(?:async\s+)?function\s+{re.escape(target)}\b", text)
        or re.search(rf"\b(?:test|it)\s*\(\s*['\"`]{re.escape(target)}['\"`]", text)
        or re.search(rf"\bconst\s+{re.escape(target)}\s*=", text)
    )


def _symbol_exists_in_file(file_path: Path, symbol: str) -> bool:
    return _symbol_exists_in_text(
        file_path.read_text(encoding="utf-8", errors="replace"), file_path.suffix, symbol,
    )


def _split_file_and_symbol(raw_ref: str) -> tuple[str, str | None]:
    cleaned = _strip_runner_prefix(raw_ref)
    if "::" in cleaned:
        file_part, sym_part = cleaned.split("::", 1)
        return file_part.strip(), sym_part.strip() or None
    if "#" in cleaned:
        file_part, sym_part = cleaned.split("#", 1)
        return file_part.strip(), sym_part.strip() or None
    return cleaned, None


def _verify_named_test_ref(repo: Path, test_ref: str, *, ref: str | None = None) -> str:
    cleaned = (test_ref or "").strip()
    if not cleaned:
        raise ValueError("non-UI done requires a verifiable named --test reference")
    rel_path, symbol = _split_file_and_symbol(cleaned)
    if not symbol:
        raise ValueError(
            f"test reference {test_ref!r} must name a specific test (<path>::<test_name>)"
        )
    if not _TEST_FILE_RE.search(rel_path):
        raise ValueError(f"test reference {test_ref!r} does not point to a test file")
    text = _read_repo_text(repo, rel_path, ref=ref)
    if text is None:
        loc = f"ref {ref}" if ref else f"repo {repo}"
        raise ValueError(f"test file {rel_path!r} does not exist in {loc}")
    if not _symbol_exists_in_text(text, Path(rel_path).suffix, symbol):
        raise ValueError(f"named test {symbol!r} not found in {rel_path}")
    return rel_path


def _read_capability_rows(repo: Path, *, ref: str | None = None) -> tuple[set[str], set[str]]:
    text = _read_repo_text(repo, "docs/MODULES.md", ref=ref)
    if text is None:
        return set(), set()
    mod_paths: set[str] = set()
    ai_caps: set[str] = set()
    for line in text.splitlines():
        m = _MODULE_CAP_ROW.match(line)
        if not m:
            continue
        mod_paths.add(m.group(1).strip())
        caps_col = m.group(2)
        for cap in re.findall(r"`([a-zA-Z0-9_.-]+)`", caps_col):
            ai_caps.add(cap)
    return mod_paths, ai_caps


def _guard_snapshot(repo: Path, guards: list[str]) -> tuple[dict[str, bytes], tuple[set[str], set[str]]]:
    """Read selected regular blobs by object ID from one pinned tree."""
    def git(*args: str, data: bytes = b"") -> bytes:
        return subprocess.run(
            ["git", "--no-replace-objects", "-c", "protocol.allow=never", *args],
            cwd=repo, input=data, capture_output=True, check=True,
        ).stdout

    head = git("rev-parse", "--verify", "HEAD^{commit}").decode("ascii").strip()
    wanted = {"frontend/package.json", "backend/app/main.py"}
    need_capabilities = False
    for guard in guards:
        path, _ = _split_file_and_symbol(guard.strip())
        if _GUARD_FILE_RE.search(path):
            posix = PurePosixPath(path.replace("\\", "/"))
            if posix.is_absolute() or ".." in posix.parts:
                raise FileNotFoundError("invalid guard path")
            wanted.add(posix.as_posix())
        elif guard.strip():
            need_capabilities = True

    objects = {}
    for entry in git("ls-tree", "-r", "-z", "--full-tree", head).split(b"\0"):
        if not entry:
            continue
        metadata, raw_path = entry.split(b"\t", 1)
        path = os.fsdecode(raw_path)
        if path not in wanted and not (need_capabilities and _capability_source(path)):
            continue
        mode, kind, oid = metadata.split()
        if kind != b"blob" or not mode.startswith(b"100"):
            raise FileNotFoundError(f"unreadable repository file: {path}")
        objects[path] = oid

    batch = io.BytesIO(git("cat-file", "--batch", data=b"".join(oid + b"\n" for oid in objects.values())))
    sources = {}
    for path, oid in objects.items():
        header = batch.readline().split()
        if len(header) != 3 or header[:2] != [oid, b"blob"]:
            raise FileNotFoundError(f"unreadable repository file: {path}")
        size = int(header[2])
        content = batch.read(size)
        if len(content) != size or batch.read(1) != b"\n":
            raise FileNotFoundError(f"incomplete repository file: {path}")
        sources[path] = content
    capabilities = _committed_capabilities(sources) if need_capabilities else (set(), set())
    return sources, capabilities


def _capability_source(path: str) -> bool:
    return path.endswith("/module.toml") or (path.startswith("backend/app/") and path.endswith(".py"))


def _committed_capabilities(sources: dict[str, bytes]) -> tuple[set[str], set[str]]:
    generator = _load_script("gen_modules")
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        for path, content in sources.items():
            if _capability_source(path):
                if ".." in PurePosixPath(path).parts:
                    raise FileNotFoundError("invalid capability source path")
                target = root / path
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(content)
        return generator.guard_capabilities(root)


class _MissingGuard(ValueError):
    """The referenced guard is absent from the inspected tree."""


def _verify_guard_ref(repo: Path, guard: str, *, ref: str | None = None, snapshot: dict[str, bytes] | None = None,
                      capabilities: tuple[set[str], set[str]] | None = None) -> str | None:
    """Validate --guard as an existing test/check ref or capability row. Returns repo file path if file-backed."""
    cleaned = (guard or "").strip()
    if not cleaned:
        raise ValueError("done requires a valid non-empty --guard reference")

    mod_paths, ai_caps = capabilities if capabilities is not None else _read_capability_rows(repo, ref=ref)
    cap_name = cleaned.removeprefix("cap:").removeprefix("capability:").strip()
    if cleaned in mod_paths or cap_name in mod_paths or cap_name in ai_caps:
        return None

    rel_path, symbol = _split_file_and_symbol(cleaned)
    if not _GUARD_FILE_RE.search(rel_path):
        if snapshot is not None:
            if not cap_name or not (mod_paths or ai_caps):
                raise FileNotFoundError("guard capability evidence unavailable")
            raise _MissingGuard(f"guard capability {cap_name!r} not found")
        raise ValueError(
            f"guard {guard!r} is neither a recognized test/check script path nor a capability row"
        )
    if snapshot is None:
        text = _read_repo_text(repo, rel_path, ref=ref)
    else:
        content = snapshot.get(PurePosixPath(rel_path.replace("\\", "/")).as_posix())
        text = content.decode("utf-8") if content is not None else None
    if text is None:
        loc = f"ref {ref}" if ref else f"repo {repo}"
        raise _MissingGuard(f"guard file {rel_path!r} does not exist in {loc}")
    if symbol and not _symbol_exists_in_text(text, Path(rel_path).suffix, symbol, strict=snapshot is not None):
        raise _MissingGuard(f"guard symbol {symbol!r} not found in {rel_path}")
    return rel_path


_FAIL_LOG_RE = re.compile(
    r"(?<!0\s)\b(?:WALK FAIL|FAIL(?:ED)?|AssertionError|Traceback)\b|\bEXIT\s+[1-9]\d*\b"
)
_PASS_LOG_RE = re.compile(r"\b(?:WALK PASS|PASS(?:ED)?|EXIT\s+0)\b|\b[1-9]\d*\s+passed\b")


def _evaluate_json_evidence(data: Any) -> tuple[bool, str]:
    if not isinstance(data, dict) or not data:
        return False, "JSON evidence must be a non-empty object"
    if any(data.get(k) is False for k in ("ok", "pass", "passed", "success")):
        return False, "JSON evidence reports failure"
    if data.get("fatal") or data.get("error"):
        return False, "JSON evidence contains error/fatal"
    for err_key in ("errors", "console_errors", "page_errors", "http_5xx"):
        val = data.get(err_key)
        if isinstance(val, list) and len(val) > 0:
            return False, f"JSON evidence has non-empty {err_key}"
        if isinstance(val, int) and not isinstance(val, bool) and val > 0:
            return False, f"JSON evidence has non-zero {err_key}"
    failed = data.get("failed")
    if (isinstance(failed, int) and not isinstance(failed, bool) and failed > 0) or (
        isinstance(failed, list) and len(failed) > 0
    ):
        return False, "JSON evidence reports failed items"
    status = str(data.get("status") or data.get("verdict") or data.get("result") or "").strip().lower()
    if status in ("fail", "failed", "error", "unverified"):
        return False, f"JSON evidence status is {status!r}"

    for seq_key in ("checks", "steps"):
        seq = data.get(seq_key)
        if isinstance(seq, list):
            if not seq:
                return False, f"JSON evidence has empty {seq_key} list"
            for item in seq:
                if not isinstance(item, dict):
                    return False, f"JSON {seq_key} entry must be an object"
                st = str(item.get("status") or "").strip().lower()
                if item.get("pass") is False or item.get("ok") is False or st in ("fail", "failed", "error"):
                    return False, f"JSON evidence has failing entry in {seq_key}"

    if any(data.get(k) is True for k in ("ok", "pass", "passed", "success")) or status in (
        "pass",
        "passed",
        "ok",
        "success",
    ):
        return True, ""
    for seq_key in ("checks", "steps"):
        seq = data.get(seq_key)
        if isinstance(seq, list) and all(
            item.get("pass") is True
            or item.get("ok") is True
            or str(item.get("status") or "").strip().lower() in ("pass", "passed", "ok")
            for item in seq
        ):
            return True, ""
    passed_count = data.get("passed")
    if isinstance(passed_count, int) and not isinstance(passed_count, bool) and passed_count > 0:
        return True, ""
    return False, "JSON evidence lacks an explicit pass/ok execution result"


def _evaluate_text_evidence(text: str) -> tuple[bool, str]:
    if not text.strip():
        return False, "evidence report is empty"
    if _FAIL_LOG_RE.search(text):
        return False, "evidence report contains failure markers"
    if _PASS_LOG_RE.search(text):
        return True, ""
    return False, "evidence report lacks an explicit pass/exit-0 execution result"


def _verify_execution_evidence(repo: Path, raw_ref: str, *, label: str) -> str | None:
    """Verify actual successful execution evidence (file or external/local directory, never mere script presence)."""
    p = Path(raw_ref)
    target = p if p.is_absolute() else (repo / p)
    if target.is_file():
        suffix = target.suffix.lower()
        if suffix in (".mjs", ".js", ".ts", ".tsx", ".py"):
            raise ValueError(
                f"{label} {raw_ref!r} points to a script/test file, not actual execution evidence; "
                "provide a passing execution evidence directory or report file"
            )
        if suffix == ".json":
            try:
                data = json.loads(target.read_text(encoding="utf-8", errors="replace"))
            except json.JSONDecodeError as exc:
                raise ValueError(f"{label} {raw_ref!r} is invalid JSON: {exc}") from exc
            ok, reason = _evaluate_json_evidence(data)
            if not ok:
                raise ValueError(f"{label} {raw_ref!r} failed execution verification: {reason}")
            return raw_ref if not p.is_absolute() else None
        if suffix in (".md", ".log", ".txt"):
            ok, reason = _evaluate_text_evidence(target.read_text(encoding="utf-8", errors="replace"))
            if not ok:
                raise ValueError(f"{label} {raw_ref!r} failed execution verification: {reason}")
            return raw_ref if not p.is_absolute() else None
        raise ValueError(f"{label} {raw_ref!r} has unsupported evidence file type {suffix!r}")

    if target.is_dir():
        files = sorted(c for c in target.rglob("*") if c.is_file())
        json_files = [c for c in files if c.suffix.lower() == ".json"]
        if json_files:
            passing_json = False
            for jf in json_files:
                try:
                    data = json.loads(jf.read_text(encoding="utf-8", errors="replace"))
                except json.JSONDecodeError as exc:
                    raise ValueError(f"{label} {jf} is invalid JSON: {exc}") from exc
                ok, reason = _evaluate_json_evidence(data)
                if not ok:
                    raise ValueError(f"{label} {jf} failed execution verification: {reason}")
                passing_json = True
            if passing_json:
                return raw_ref if not p.is_absolute() else None
        text_files = [c for c in files if c.suffix.lower() in (".md", ".log", ".txt")]
        for tf in text_files:
            ok, _ = _evaluate_text_evidence(tf.read_text(encoding="utf-8", errors="replace"))
            if ok:
                return raw_ref if not p.is_absolute() else None
        raise ValueError(f"{label} {raw_ref!r} has no passing execution report")

    raise ValueError(f"{label} {raw_ref!r} could not be verified as execution evidence")


def _verify_ui_evidence(repo: Path, ui_evidence: str | None) -> str | None:
    cleaned = (ui_evidence or "").strip()
    if not cleaned:
        raise ValueError("UI task requires verifiable --ui-evidence (actual successful UI execution evidence)")
    rel_path, _ = _split_file_and_symbol(cleaned)
    if Path(rel_path).suffix.lower() in (".mjs", ".js", ".ts", ".tsx", ".py"):
        raise ValueError(
            f"UI reachability evidence {ui_evidence!r} points to a script file, not actual successful execution evidence"
        )
    return _verify_execution_evidence(repo, cleaned, label="UI reachability evidence")


def _verify_ai_evidence(repo: Path, ai_evidence: str | None, *, ref: str | None = None) -> str | None:
    cleaned = (ai_evidence or "").strip()
    if not cleaned:
        raise ValueError("UI task requires verifiable --ai-evidence (AI reachability test, capability, or execution evidence)")
    _, ai_caps = _read_capability_rows(repo, ref=ref)
    cap_name = cleaned.removeprefix("cap:").removeprefix("capability:").removeprefix("tool:").strip()
    if cap_name in ai_caps or (cap_name.startswith("jarvis_") and cap_name.removeprefix("jarvis_") in ai_caps):
        return None
    rel_path, symbol = _split_file_and_symbol(cleaned)
    if symbol and _TEST_FILE_RE.search(rel_path):
        text = _read_repo_text(repo, rel_path, ref=ref)
        if text is not None and _symbol_exists_in_text(text, Path(rel_path).suffix, symbol):
            return rel_path
    return _verify_execution_evidence(repo, cleaned, label="AI reachability evidence")


def _read_status_rows(repo: Path | None, *, ref: str | None = None) -> dict[str, dict[str, Any]]:
    if not repo:
        return {}
    text = _read_repo_text(repo, "docs/specs/STATUS.md", ref=ref)
    if text is None:
        return {}
    rows: dict[str, dict[str, Any]] = {}
    for line in text.splitlines():
        match = _STATUS_ROW.match(line)
        if match and match.group(1) != "Spec":
            spec = match.group(1).strip()
            rows[spec] = {
                "status": match.group(2).strip(),
                "prs": re.findall(r"#(\d+)", match.group(3)),
            }
    return rows


def _has_exact_ref(text: str, ref: str) -> bool:
    # The plain search first: almost no text holds the reference, and the pattern is costly to build.
    return bool(ref and ref in text and re.search(rf"(?<![A-Za-z0-9_-]){re.escape(ref)}(?![A-Za-z0-9_-])", text))


def _has_unambiguous_spec_ref(pr_text: str, head_ref: str, spec: str) -> bool:
    esc = re.escape(spec)
    return bool(
        re.search(rf"(?:^|/)(?:spec|impl|fix|docs|feat|refactor|chore)/{esc}(?:-|/|$)", head_ref, re.IGNORECASE)
        or re.search(rf"(?:^|[-_/])spec[-_/]{esc}(?:-|_|/|$)", head_ref, re.IGNORECASE)
        or re.search(rf"\bspec(?:\s*[:#]\s*|\s+){esc}\b", pr_text, re.IGNORECASE)
        or re.search(rf"\b(?:feat|fix|docs|impl|chore|refactor|spec)\(\s*{esc}\s*\)", pr_text, re.IGNORECASE)
        or re.search(rf"\bdocs/specs/{esc}-[A-Za-z0-9_-]+", pr_text)
    )


def _verify_pr_covers_requirement(
    repo: Path,
    pr: int,
    pr_data: dict[str, Any],
    req: dict[str, Any],
    *,
    ref: str | None = None,
) -> None:
    title = str(pr_data.get("title") or "")
    body = str(pr_data.get("body") or "")
    head_ref = str(pr_data.get("headRefName") or "")
    pr_text = f"{title}\n{body}\n{head_ref}"

    head_oid = pr_data.get("headRefOid")
    if (repo / ".git").exists() and isinstance(head_oid, str) and head_oid.strip():
        proc = subprocess.run(
            ["git", "show", "--no-patch", "--format=%s%n%b", head_oid.strip()],
            cwd=repo, capture_output=True, text=True, check=False,
        )
        if proc.returncode == 0 and proc.stdout:
            pr_text += "\n" + "\n".join(proc.stdout.splitlines())

    specs = list(req.get("specs") or [])
    status_rows = _read_status_rows(repo, ref=ref)
    has_req = _has_exact_ref(pr_text, req["id"])
    has_origin = any(_has_exact_ref(pr_text, origin) for origin in (req.get("origins") or []))
    has_spec = any(
        str(pr) in status_rows.get(spec, {}).get("prs", [])
        or _has_unambiguous_spec_ref(pr_text, head_ref, spec)
        for spec in specs
    )
    if not (has_req or has_origin or has_spec):
        raise ValueError(
            f"PR #{pr} is MERGED but does not reference requirement {req['id']}, "
            "its origin id, or an unambiguous linked spec reference"
        )


def _validate_done_proof(
    repo_root: Path,
    req_snapshot: dict[str, Any],
    *,
    pr: int | None,
    test_ref: str | None,
    guard: str,
    ui_evidence: str | None = None,
    ai_evidence: str | None = None,
    ui: bool = False,
    gh: Callable[[list[str]], Any] | None = None,
    ref: str | None = None,
) -> dict[str, Any]:
    """Validate Spec 493 proof gates for marking a task done (optionally pinned to a git ref)."""
    if req_snapshot["kind"] == "rule":
        raise ValueError(f"requirement {req_snapshot['id']!r} is a rule; rules never become done")
    if req_snapshot["status"] == "superseded":
        raise ValueError(f"requirement {req_snapshot['id']!r} is superseded")
    if req_snapshot["status"] == "done":
        raise ValueError(f"requirement {req_snapshot['id']!r} is already done")

    is_ui = (
        ui
        or req_snapshot.get("surface") == "ui"
        or req_snapshot.get("lane") in UI_LANES
        or bool((ui_evidence or "").strip())
        or bool((ai_evidence or "").strip())
    )

    if pr is None or pr <= 0:
        raise ValueError("done requires a merged --pr N")

    guard_clean = (guard or "").strip()
    _verify_guard_ref(repo_root, guard_clean, ref=ref)

    proof: dict[str, Any] = {
        "guard": guard_clean,
        "surface": "ui" if is_ui else "non-ui",
    }

    if is_ui:
        _verify_ui_evidence(repo_root, ui_evidence)
        _verify_ai_evidence(repo_root, ai_evidence, ref=ref)
        proof["ui_evidence"] = (ui_evidence or "").strip()
        proof["ai_evidence"] = (ai_evidence or "").strip()
        if test_ref and test_ref.strip():
            _verify_named_test_ref(repo_root, test_ref, ref=ref)
            proof["test"] = test_ref.strip()
    else:
        _verify_named_test_ref(repo_root, test_ref or "", ref=ref)
        proof["test"] = (test_ref or "").strip()

    gh_fn = gh or devctx.real_gh
    try:
        pr_data = gh_fn(["pr", "view", str(pr), "--json", "number,state,mergedAt,headRefOid,title,body,headRefName,files"])
    except Exception as exc:
        raise ValueError(f"PR #{pr} lookup failed: {exc}") from exc
    if not isinstance(pr_data, dict) or pr_data.get("state") != "MERGED":
        state_str = pr_data.get("state") if isinstance(pr_data, dict) else "unknown"
        raise ValueError(f"PR #{pr} is not MERGED (state={state_str!r})")

    _verify_pr_covers_requirement(repo_root, pr, pr_data, req_snapshot, ref=ref)
    proof["pr"] = pr
    proof["pr_state"] = "MERGED"
    return proof


def mark_done(
    control: Path,
    req_id: str,
    *,
    pr: int | None = None,
    test_ref: str | None = None,
    guard: str,
    ui_evidence: str | None = None,
    ai_evidence: str | None = None,
    ui: bool = False,
    repo: Path | None = None,
    gh: Callable[[list[str]], Any] | None = None,
    now: datetime | None = None,
) -> tuple[dict[str, Any], list[str]]:
    repo_root = (repo or Path(__file__).resolve().parents[1]).resolve()
    state_snapshot, _ = load_state(control)
    req_snapshot = state_snapshot["requirements"].get(req_id)
    if not req_snapshot:
        raise ValueError(f"unknown requirement {req_id!r}")
    proof = _validate_done_proof(
        repo_root,
        req_snapshot,
        pr=pr,
        test_ref=test_ref,
        guard=guard,
        ui_evidence=ui_evidence,
        ai_evidence=ai_evidence,
        ui=ui,
        gh=gh,
    )

    ts = iso(now or now_utc())

    def _op(state: dict[str, Any]) -> list[dict[str, Any]]:
        req = state["requirements"].get(req_id)
        if not req:
            raise ValueError(f"unknown requirement {req_id!r}")
        if req["kind"] == "rule":
            raise ValueError(f"requirement {req_id!r} is a rule; rules never become done")
        if req["status"] == "superseded":
            raise ValueError(f"requirement {req_id!r} is superseded")
        if req["status"] == "done":
            raise ValueError(f"requirement {req_id!r} is already done")
        if req != req_snapshot:
            raise ValueError(f"requirement {req_id!r} changed during proof validation")
        return [_validated_done(control, {"schema": SCHEMA, "op": "done", "id": req_id, "proof": proof, "ts": ts})]

    events, warnings = _locked_mutate(control, _op, repo=repo)
    return events[0], warnings


def reopen_requirement(
    control: Path,
    req_id: str,
    *,
    reason: str,
    now: datetime | None = None,
) -> tuple[dict[str, Any], list[str]]:
    clean_reason = _reject_secret((reason or "").strip(), "reopen reason")
    if not clean_reason:
        raise ValueError("reopen requires a non-empty --reason")
    ts = iso(now or now_utc())

    def _op(state: dict[str, Any]) -> list[dict[str, Any]]:
        req = state["requirements"].get(req_id)
        if not req:
            raise ValueError(f"unknown requirement {req_id!r}")
        if req["kind"] == "rule":
            raise ValueError(f"requirement {req_id!r} is a rule")
        if req["status"] not in ("done", "unverified"):
            raise ValueError(f"requirement {req_id!r} has status {req['status']!r}, cannot reopen")
        return [{"schema": SCHEMA, "op": "reopen", "id": req_id, "reason": clean_reason, "ts": ts}]

    events, warnings = _locked_mutate(control, _op)
    return events[0], warnings


def supersede_requirements(
    control: Path,
    new_id: str,
    *,
    replaces: list[str],
    reason: str,
    now: datetime | None = None,
) -> tuple[dict[str, Any], list[str]]:
    clean_reason = _reject_secret((reason or "").strip(), "supersede reason")
    if not clean_reason:
        raise ValueError("supersede requires a non-empty --reason")
    clean_replaces = list(dict.fromkeys(r.strip() for r in replaces if r.strip()))
    if not clean_replaces:
        raise ValueError("supersede requires at least one --replaces id")
    if new_id in clean_replaces:
        raise ValueError("a requirement cannot supersede itself")
    ts = iso(now or now_utc())

    def _op(state: dict[str, Any]) -> list[dict[str, Any]]:
        reqs = state["requirements"]
        new_req = reqs.get(new_id)
        if not new_req or new_req["status"] == "superseded":
            raise ValueError(f"new requirement {new_id!r} does not exist or is superseded")
        for old_id in clean_replaces:
            old_req = reqs.get(old_id)
            if not old_req or old_req["status"] == "superseded":
                raise ValueError(f"target {old_id!r} does not exist or is already superseded")
        return [{
            "schema": SCHEMA,
            "op": "supersede",
            "new_id": new_id,
            "replaces": clean_replaces,
            "reason": clean_reason,
            "ts": ts,
        }]

    events, warnings = _locked_mutate(control, _op)
    return events[0], warnings


# What the Italian digest would drop: codes, issue numbers, paths, file names, markup.
_REASON_CODE_RE = re.compile(r"[`#<>/\\]|\b(?:req-|R-\d|contra-|L20\d\d|[mj]-20\d\d)|\b(?=[a-f]*\d)[0-9a-f]{7,}\b"
                             r"|\b[\w-]+\.(?:py|mjs|js|tsx?|json|md|toml|ya?ml|sh|ps1|cmd|log)\b", re.IGNORECASE)


def _validate_move_reason(reason: str | None) -> str:
    clean_reason = " ".join(_reject_secret((reason or "").strip(), "move reason").split())
    if clean_reason and (len(clean_reason) > 180 or _REASON_CODE_RE.search(clean_reason)):
        raise ValueError("the maintainer reads the move reason: at most 180 characters, no ids, #numbers, paths, "
                         "slashes or file names")
    return clean_reason


def move_requirement(
    control: Path,
    req_id: str,
    *,
    lane: str,
    after: str | None = None,
    first: bool = False,
    reason: str | None = None,
    origin: str | None = None,
    now: datetime | None = None,
) -> tuple[dict[str, Any], list[str]]:
    target_lane = _reject_secret((lane or "").strip(), "move lane")
    if not target_lane:
        raise ValueError("move requires a non-empty --lane")
    if origin:
        _reject_secret(origin.strip(), "move origin")
    if after and after == req_id:
        raise ValueError("--after cannot refer to the requirement itself")
    if after and first:
        raise ValueError("choose either --after or --first")
    clean_reason = _validate_move_reason(reason)
    ts = iso(now or now_utc())

    def _op(state: dict[str, Any]) -> list[dict[str, Any]]:
        reqs = state["requirements"]
        req = reqs.get(req_id)
        if not req:
            raise ValueError(f"unknown requirement {req_id!r}")
        if req["kind"] != "task":
            raise ValueError(f"requirement {req_id!r} is a rule; only tasks sit in lanes")
        if req["status"] == "superseded":
            raise ValueError(f"requirement {req_id!r} is superseded")
        if after:
            after_req = reqs.get(after)
            if not after_req or after_req["kind"] != "task" or after_req["status"] == "superseded":
                raise ValueError(f"--after target {after!r} is not a live task")
            if after_req.get("lane") != target_lane:
                raise ValueError(f"--after target {after!r} is in lane {after_req.get('lane')!r}, not {target_lane!r}")
        ev: dict[str, Any] = {"schema": SCHEMA, "op": "move", "id": req_id, "lane": target_lane, "ts": ts}
        if after:
            ev["after"] = after
        if first:
            ev["first"] = True
        if clean_reason:
            ev["reason"] = clean_reason
        if origin and origin.strip():
            ev["origin"] = origin.strip()
        return [ev]

    events, warnings = _locked_mutate(control, _op)
    return events[0], warnings


def set_queue_state(
    control: Path,
    req_id: str,
    *,
    queue_state: str,
    reason: str = "",
    now: datetime | None = None,
) -> tuple[dict[str, Any], list[str]]:
    """Pause or resume a live task in the supervisor queue without changing completion status."""
    if queue_state not in QUEUE_STATES:
        raise ValueError(f"queue_state must be one of {QUEUE_STATES}")
    clean_reason = " ".join(_reject_secret((reason or "").strip(), "queue_state reason").split())
    if queue_state == "paused" and not clean_reason:
        raise ValueError("pause requires a non-empty --reason")
    ts = iso(now or now_utc())

    def _op(state: dict[str, Any]) -> list[dict[str, Any]]:
        req = state["requirements"].get(req_id)
        if not req:
            raise ValueError(f"unknown requirement {req_id!r}")
        if req["kind"] != "task":
            raise ValueError(f"requirement {req_id!r} is a rule; only tasks sit in the queue")
        if req["status"] in ("done", "superseded"):
            raise ValueError(f"requirement {req_id!r} has status {req['status']!r}, cannot change queue state")
        ev: dict[str, Any] = {
            "schema": SCHEMA,
            "op": "queue_state",
            "id": req_id,
            "queue_state": queue_state,
            "ts": ts,
        }
        if clean_reason:
            ev["reason"] = clean_reason
        return [ev]

    events, warnings = _locked_mutate(control, _op)
    return events[0], warnings


def restore_requirements(
    control_dir: Path,
    snapshots: list[dict[str, Any]],
    *,
    expected_revisions: dict[str, int],
    reason: str,
    actor: str,
    now: datetime | None = None,
) -> tuple[list[dict[str, Any]], list[str]]:
    """Restore prior requirement state only when every target revision still matches `expected_revisions`."""
    clean_reason = _reject_secret((reason or "").strip(), "restore reason")
    if not clean_reason:
        raise ValueError("restore_requirements requires a non-empty reason")
    clean_actor = _reject_secret((actor or "").strip(), "restore actor")
    if not clean_actor:
        raise ValueError("restore_requirements requires a non-empty actor")
    if not isinstance(snapshots, list) or not snapshots:
        raise ValueError("restore_requirements requires at least one snapshot")
    if not isinstance(expected_revisions, dict):
        raise TypeError("expected_revisions must be a dict mapping requirement id to revision")

    seen_ids: set[str] = set()
    normalized: list[tuple[str, dict[str, Any]]] = []
    for raw_snap in snapshots:
        if not isinstance(raw_snap, dict) or not _is_nonempty_str(raw_snap.get("id")):
            raise ValueError("each snapshot must be a dict with a non-empty 'id'")
        req_id = raw_snap["id"]
        if req_id in seen_ids:
            raise ValueError(f"duplicate snapshot for requirement {req_id!r}")
        seen_ids.add(req_id)
        snap_out: dict[str, Any] = {
            "status": raw_snap.get("status"),
            "lane": raw_snap.get("lane"),
            "position": raw_snap.get("position"),
            "origins": list(raw_snap.get("origins") or []),
            "superseded_by": raw_snap.get("superseded_by"),
        }
        for origin in snap_out["origins"]:
            _reject_secret(str(origin), "origin")
        for opt_key in ("superseded_reason", "queue_state", "queue_state_reason", "proof", "done_at", "reopen_reason"):
            if opt_key in raw_snap:
                snap_out[opt_key] = copy.deepcopy(raw_snap[opt_key])
        normalized.append((req_id, snap_out))

    normalized.sort(key=lambda pair: (
        str(pair[1].get("lane") or ""),
        pair[1].get("position") is None,
        pair[1].get("position") if isinstance(pair[1].get("position"), int) else 0,
    ))
    ts = iso(now or now_utc())

    def _op(state: dict[str, Any]) -> list[dict[str, Any]]:
        reqs = state["requirements"]
        revs = state["revisions"]
        events: list[dict[str, Any]] = []
        for req_id, snap_out in normalized:
            req = reqs.get(req_id)
            if not req:
                raise ValueError(f"unknown requirement {req_id!r}")
            if req_id not in expected_revisions:
                raise ValueError(f"missing expected revision for {req_id!r}")
            expected_rev = expected_revisions[req_id]
            if isinstance(expected_rev, bool) or not isinstance(expected_rev, int) or expected_rev < 1:
                raise ValueError(f"invalid expected revision for {req_id!r}: {expected_rev!r}")
            current_rev = revs.get(req_id, 0)
            if current_rev != expected_rev:
                raise ValueError(
                    f"concurrent modification conflict for {req_id!r}: "
                    f"expected revision {expected_rev}, current revision {current_rev}"
                )
            if req["kind"] == "rule" and snap_out["status"] not in ("open", "superseded"):
                raise ValueError(f"rule {req_id!r} cannot be restored to status {snap_out['status']!r}")
            if snap_out["status"] == "done" and json.dumps(
                [snap_out.get("proof"), snap_out.get("done_at")], sort_keys=True
            ) not in state["verified_done"].get(req_id, []):
                raise ValueError(f"restore to done requires the task's prior verified proof for {req_id!r}")
            ev: dict[str, Any] = {
                "schema": SCHEMA,
                "op": "restore_snapshot",
                "id": req_id,
                "snapshot": snap_out,
                "expected_revision": expected_rev,
                "reason": clean_reason,
                "actor": clean_actor,
                "ts": ts,
            }
            if err := _validate_event(ev):
                raise ValueError(f"invalid restore_snapshot event for {req_id!r}: {err}")
            events.append(ev)
        return events

    return _locked_mutate(control_dir, _op)


def partial_done(
    control: Path,
    req_id: str,
    *,
    completed_text: str,
    remaining_text: str,
    pr: int | None = None,
    test_ref: str | None = None,
    guard: str = "",
    ui_evidence: str | None = None,
    ai_evidence: str | None = None,
    ui: bool = False,
    repo: Path | None = None,
    gh: Callable[[list[str]], Any] | None = None,
    now: datetime | None = None,
    maintainer_reason: str | None = None,
) -> tuple[dict[str, Any], list[str]]:
    """Split a partially completed task: move only the verified completed part to done and keep the remainder open."""
    clean_done = _validate_text(completed_text)
    clean_rem = _validate_text(remaining_text)
    if clean_done.casefold() == clean_rem.casefold():
        raise ValueError("completed_text and remaining_text must differ")
    repo_root = (repo or Path(__file__).resolve().parents[1]).resolve()
    state_snapshot, _ = load_state(control)
    req_snapshot = state_snapshot["requirements"].get(req_id)
    if not req_snapshot:
        raise ValueError(f"unknown requirement {req_id!r}")
    if req_snapshot["kind"] != "task":
        raise ValueError(f"requirement {req_id!r} is a rule; rules never become partially done")
    if req_snapshot["status"] not in ("open", "unverified"):
        raise ValueError(f"requirement {req_id!r} has status {req_snapshot['status']!r}, cannot partial-done")
    proof = _validate_done_proof(
        repo_root,
        req_snapshot,
        pr=pr,
        test_ref=test_ref,
        guard=guard,
        ui_evidence=ui_evidence,
        ai_evidence=ai_evidence,
        ui=ui,
        gh=gh,
    )
    ts = iso(now or now_utc())

    def _op(state: dict[str, Any]) -> list[dict[str, Any]]:
        reqs = state["requirements"]
        req = reqs.get(req_id)
        if not req:
            raise ValueError(f"unknown requirement {req_id!r}")
        if req["kind"] != "task" or req["status"] not in ("open", "unverified"):
            raise ValueError(f"requirement {req_id!r} is not an open or unverified task")
        if req != req_snapshot:
            raise ValueError(f"requirement {req_id!r} changed during proof validation")
        reserved: set[str] = set()
        done_id = _new_req_id(reqs, reserved)
        reserved.add(done_id)
        rem_id = _new_req_id(reqs, reserved)
        lane = req.get("lane") or DEFAULT_LANE
        origins = list(req.get("origins") or [])
        specs = list(req.get("specs") or [])
        surface = req.get("surface") or ("ui" if lane in UI_LANES else "non-ui")
        add_done: dict[str, Any] = {
            "schema": SCHEMA,
            "op": "add",
            "id": done_id,
            "kind": "task",
            "text": clean_done,
            "origins": origins,
            "lane": lane,
            "surface": surface,
            "specs": specs,
            "done_criterion": req.get("done_criterion") or "",
            "status": "open",
            "ts": ts,
        }
        ev_done: dict[str, Any] = {
            "schema": SCHEMA,
            "op": "done",
            "id": done_id,
            "proof": proof,
            "ts": ts,
        }
        add_rem: dict[str, Any] = {
            "schema": SCHEMA,
            "op": "add",
            "id": rem_id,
            "kind": "task",
            "text": clean_rem,
            "origins": origins,
            "lane": lane,
            "after": req_id,
            "surface": surface,
            "specs": specs,
            "done_criterion": req.get("done_criterion") or "",
            "status": "open",
            "ts": ts,
        }
        ev_sup: dict[str, Any] = {
            "schema": SCHEMA,
            "op": "supersede",
            "new_id": rem_id,
            "replaces": [req_id],
            "reason": f"Completata in parte ({done_id}); resta aperto solo il residuo",
            "ts": ts,
        }
        evs: list[dict[str, Any]] = [add_done, _validated_done(control, ev_done), add_rem, ev_sup]
        if req.get("queue_state") == "paused":
            evs.append({
                "schema": SCHEMA,
                "op": "queue_state",
                "id": rem_id,
                "queue_state": "paused",
                "reason": req.get("queue_state_reason") or "Ereditata pausa da voce originale",
                "ts": ts,
            })
        return evs

    written, warnings = _locked_mutate(control, _op, repo=repo)
    done_id = written[0]["id"]
    rem_id = written[2]["id"]
    return {
        "replaced_id": req_id,
        "done_id": done_id,
        "remaining_id": rem_id,
        "proof": proof,
        "ts": ts,
    }, warnings


def apply_queue_batch(
    control: Path,
    ops: list[dict[str, Any]],
    *,
    actor: str | None = None,
    repo: Path | None = None,
    gh: Callable[[list[str]], Any] | None = None,
    now: datetime | None = None,
) -> tuple[list[dict[str, Any]], list[str], dict[str, Any]]:
    """Apply a batch of queue operations as a single locked transaction with exact post-commit revisions."""
    if not ops:
        raise ValueError("apply_queue_batch requires at least one operation")
    clean_actor = _reject_secret(actor.strip(), "batch actor") if isinstance(actor, str) and actor.strip() else None
    repo_root = (repo or Path(__file__).resolve().parents[1]).resolve()
    ts = iso(now or now_utc())

    # Validate external done/partial_done proofs before taking the file lock.
    snap_state, _ = load_state(control)
    proof_by_idx: dict[int, dict[str, Any]] = {}
    for idx, spec in enumerate(ops):
        op_name = spec.get("op")
        if op_name == "queue_close" and spec.get("mode") in ("done", "partial_done"):
            req_id = str(spec.get("req_id") or "")
            req_snap = snap_state["requirements"].get(req_id)
            if not req_snap:
                raise ValueError(f"Voce {req_id} non trovata.")
            if spec.get("mode") == "partial_done":
                clean_done = _validate_text(str(spec.get("completed_text") or ""))
                clean_rem = _validate_text(str(spec.get("remaining_text") or ""))
                if clean_done.casefold() == clean_rem.casefold():
                    raise ValueError("completed_text and remaining_text must differ")
            proof_by_idx[idx] = _validate_done_proof(
                repo_root,
                req_snap,
                pr=spec.get("pr"),
                test_ref=spec.get("test_ref"),
                guard=str(spec.get("guard") or ""),
                gh=gh,
            )

    def _build_batch(state: dict[str, Any]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        working = copy.deepcopy(state)
        all_events: list[dict[str, Any]] = []
        op_results: list[dict[str, Any]] = []
        reserved: set[str] = set()

        def _apply_step(new_evs: list[dict[str, Any]]) -> None:
            nonlocal working
            if clean_actor:
                for ev in new_evs:
                    ev["actor"] = clean_actor
            all_events.extend(new_evs)
            # Re-derive working state in memory so subsequent ops see earlier ops in the same batch.
            prior_reqs = []
            for req in working["requirements"].values():
                add_stub: dict[str, Any] = {
                    "schema": SCHEMA,
                    "op": "add",
                    "id": req["id"],
                    "kind": req["kind"],
                    "text": req["text"],
                    "origins": list(req.get("origins") or []),
                    "specs": list(req.get("specs") or []),
                    "status": "open" if req["kind"] == "rule" else ("unverified" if req["status"] == "unverified" else "open"),
                    "ts": req.get("created_at") or ts,
                }
                if req["kind"] == "task":
                    add_stub["lane"] = req.get("lane") or DEFAULT_LANE
                    add_stub["surface"] = req.get("surface") or "non-ui"
                    add_stub["done_criterion"] = req.get("done_criterion") or ""
                prior_reqs.append(add_stub)
            base_state = working
            step_state = replay([*prior_reqs, *new_evs])
            # Preserve exact prior metadata for untouched requirements and revisions.
            for rid, ev in ((str(e.get("id") or e.get("new_id") or ""), e) for e in new_evs):
                if ev.get("op") == "add":
                    base_state["requirements"][rid] = step_state["requirements"][rid]
                    base_state["revisions"][rid] = step_state["revisions"][rid]
                elif ev.get("op") == "supersede":
                    for old_id in ev.get("replaces") or []:
                        old_req = base_state["requirements"].get(old_id)
                        if old_req:
                            old_req["status"] = "superseded"
                            old_req["superseded_by"] = ev["new_id"]
                            old_req["superseded_reason"] = ev.get("reason", "")
                            old_req["position"] = None
                            lane_list = base_state["lanes"].get(old_req.get("lane") or "")
                            if lane_list and old_id in lane_list:
                                lane_list.remove(old_id)
                            base_state["revisions"][old_id] = base_state["revisions"].get(old_id, 0) + 1
                            old_req["revision"] = base_state["revisions"][old_id]
                elif ev.get("op") == "done" and rid in base_state["requirements"]:
                    req = base_state["requirements"][rid]
                    req["status"] = "done"
                    req["proof"] = copy.deepcopy(ev.get("proof") or {})
                    req["done_at"] = ev.get("ts")
                    base_state["revisions"][rid] = base_state["revisions"].get(rid, 0) + 1
                    req["revision"] = base_state["revisions"][rid]
                elif ev.get("op") == "queue_state" and rid in base_state["requirements"]:
                    req = base_state["requirements"][rid]
                    req["queue_state"] = ev["queue_state"]
                    req["queue_state_reason"] = str(ev.get("reason") or "").strip()
                    base_state["revisions"][rid] = base_state["revisions"].get(rid, 0) + 1
                    req["revision"] = base_state["revisions"][rid]
                elif ev.get("op") == "move" and rid in base_state["requirements"]:
                    req = base_state["requirements"][rid]
                    old_lane = req.get("lane")
                    if old_lane and old_lane in base_state["lanes"] and rid in base_state["lanes"][old_lane]:
                        base_state["lanes"][old_lane].remove(rid)
                    target_lane = ev["lane"]
                    req["lane"] = target_lane
                    lane_list = base_state["lanes"].setdefault(target_lane, [])
                    after = ev.get("after")
                    if ev.get("first"):
                        lane_list.insert(0, rid)
                    elif isinstance(after, str) and after in lane_list:
                        lane_list.insert(lane_list.index(after) + 1, rid)
                    else:
                        lane_list.append(rid)
                    base_state["revisions"][rid] = base_state["revisions"].get(rid, 0) + 1
                    req["revision"] = base_state["revisions"][rid]
            for ev in new_evs:
                if ev.get("op") == "add" and ev.get("kind") == "task":
                    rid = ev["id"]
                    lane_list = base_state["lanes"].setdefault(ev["lane"], [])
                    after = ev.get("after")
                    if isinstance(after, str) and after in lane_list:
                        lane_list.insert(lane_list.index(after) + 1, rid)
                    elif rid not in lane_list:
                        lane_list.append(rid)
            for lane_ids in base_state["lanes"].values():
                for pos_idx, lane_rid in enumerate(lane_ids, start=1):
                    if lane_rid in base_state["requirements"]:
                        base_state["requirements"][lane_rid]["position"] = pos_idx

        for idx, spec in enumerate(ops):
            op_name = spec.get("op")
            reqs = working["requirements"]
            if op_name == "queue_move":
                req_id = str(spec["req_id"])
                req = reqs.get(req_id)
                if not req or req["kind"] != "task" or req["status"] == "superseded":
                    raise ValueError(f"Voce {req_id} non trovata o non attiva.")
                target_lane = _reject_secret(str(spec.get("lane") or "").strip(), "move lane")
                if not target_lane:
                    raise ValueError("move requires a non-empty --lane")
                after = spec.get("after")
                first = bool(spec.get("first"))
                if after and after == req_id:
                    raise ValueError("--after cannot refer to the requirement itself")
                if after and first:
                    raise ValueError("choose either --after or --first")
                if after:
                    after_req = reqs.get(after)
                    if not after_req or after_req["kind"] != "task" or after_req["status"] == "superseded":
                        raise ValueError(f"--after target {after!r} is not a live task")
                    if after_req.get("lane") != target_lane:
                        raise ValueError(f"--after target {after!r} is in lane {after_req.get('lane')!r}, not {target_lane!r}")
                clean_reason = _validate_move_reason(str(spec.get("reason") or ""))
                ev: dict[str, Any] = {"schema": SCHEMA, "op": "move", "id": req_id, "lane": target_lane, "ts": ts}
                if after:
                    ev["after"] = after
                if first:
                    ev["first"] = True
                if clean_reason:
                    ev["reason"] = clean_reason
                op_results.append({
                    "op": "queue_move",
                    "req_id": req_id,
                    "old_lane": str(req.get("lane") or DEFAULT_LANE),
                    "old_position": req.get("position"),
                    "lane": target_lane,
                    "after": after,
                    "first": first,
                })
                _apply_step([ev])
            elif op_name == "queue_set_state":
                req_id = str(spec["req_id"])
                req = reqs.get(req_id)
                if not req or req["kind"] != "task" or req["status"] in ("done", "superseded"):
                    raise ValueError(f"Voce {req_id} non trovata o già chiusa.")
                qstate = str(spec.get("queue_state") or "")
                if qstate not in QUEUE_STATES:
                    raise ValueError(f"queue_state must be one of {QUEUE_STATES}")
                clean_reason = " ".join(_reject_secret(str(spec.get("reason") or "").strip(), "queue_state reason").split())
                if qstate == "paused" and not clean_reason:
                    raise ValueError("pause requires a non-empty --reason")
                ev = {"schema": SCHEMA, "op": "queue_state", "id": req_id, "queue_state": qstate, "ts": ts}
                if clean_reason:
                    ev["reason"] = clean_reason
                op_results.append({
                    "op": "queue_set_state",
                    "req_id": req_id,
                    "old_queue_state": str(req.get("queue_state") or "active"),
                    "queue_state": qstate,
                })
                _apply_step([ev])
            elif op_name == "queue_add":
                kind = str(spec.get("kind") or "task")
                lane = str(spec.get("lane") or DEFAULT_LANE)
                first = bool(spec.get("first"))
                after = spec.get("after") if kind == "task" and not first else None
                add_ev = _build_add_event(
                    working,
                    kind=kind,
                    text=str(spec.get("text") or ""),
                    origins=list(spec.get("origins") or ["chat-maintainer"]),
                    lane=lane if kind == "task" else None,
                    after=after,
                    done_criterion=str(spec.get("done_criterion") or ""),
                    specs=spec.get("specs") or None,
                    surface=spec.get("surface") or ("ui" if kind == "task" and lane in ("F", "ui", "frontend") else ("non-ui" if kind == "task" else None)),
                    ts=ts,
                    reserved_ids=reserved,
                )
                created_id = str(add_ev["id"])
                reserved.add(created_id)
                step_evs: list[dict[str, Any]] = [add_ev]
                if kind == "task" and first:
                    step_evs.append({
                        "schema": SCHEMA,
                        "op": "move",
                        "id": created_id,
                        "lane": lane,
                        "first": True,
                        "reason": "Inserita in cima alla coda da conferma chat",
                        "ts": ts,
                    })
                op_results.append({
                    "op": "queue_add",
                    "created_id": created_id,
                    "lane": lane,
                    "text": str(spec.get("text") or ""),
                })
                _apply_step(step_evs)
            elif op_name == "queue_close":
                req_id = str(spec["req_id"])
                mode = str(spec.get("mode") or "")
                req = reqs.get(req_id)
                if not req:
                    raise ValueError(f"Voce {req_id} non trovata.")
                if req["kind"] != "task" or req["status"] in ("done", "superseded"):
                    raise ValueError(f"Voce {req_id} non è attiva o è già chiusa.")
                if mode == "partial_done":
                    proof = proof_by_idx[idx]
                    clean_done = _validate_text(str(spec.get("completed_text") or ""))
                    clean_rem = _validate_text(str(spec.get("remaining_text") or ""))
                    done_id = _new_req_id(reqs, reserved)
                    reserved.add(done_id)
                    rem_id = _new_req_id(reqs, reserved)
                    reserved.add(rem_id)
                    lane = req.get("lane") or DEFAULT_LANE
                    origins = list(req.get("origins") or [])
                    specs = list(req.get("specs") or [])
                    surface = req.get("surface") or ("ui" if lane in UI_LANES else "non-ui")
                    step_evs = [
                        {
                            "schema": SCHEMA, "op": "add", "id": done_id, "kind": "task",
                            "text": clean_done, "origins": origins, "lane": lane, "surface": surface,
                            "specs": specs, "done_criterion": req.get("done_criterion") or "",
                            "status": "open", "ts": ts,
                        },
                        {"schema": SCHEMA, "op": "done", "id": done_id, "proof": proof, "ts": ts},
                        {
                            "schema": SCHEMA, "op": "add", "id": rem_id, "kind": "task",
                            "text": clean_rem, "origins": origins, "lane": lane, "after": req_id,
                            "surface": surface, "specs": specs, "done_criterion": req.get("done_criterion") or "",
                            "status": "open", "ts": ts,
                        },
                        {
                            "schema": SCHEMA, "op": "supersede", "new_id": rem_id,
                            "replaces": [req_id],
                            "reason": f"Completata in parte ({done_id}); resta aperto solo il residuo",
                            "ts": ts,
                        },
                    ]
                    if req.get("queue_state") == "paused":
                        step_evs.append({
                            "schema": SCHEMA, "op": "queue_state", "id": rem_id,
                            "queue_state": "paused",
                            "reason": req.get("queue_state_reason") or "Ereditata pausa da voce originale",
                            "ts": ts,
                        })
                    op_results.append({
                        "op": "queue_close", "mode": "partial_done", "req_id": req_id,
                        "done_id": done_id, "remaining_id": rem_id,
                    })
                    _apply_step(step_evs)
                elif mode == "done":
                    proof = proof_by_idx[idx]
                    op_results.append({"op": "queue_close", "mode": "done", "req_id": req_id})
                    _apply_step([{"schema": SCHEMA, "op": "done", "id": req_id, "proof": proof, "ts": ts}])
                elif mode == "supersede":
                    reason = _reject_secret(str(spec.get("reason") or "").strip(), "supersede reason")
                    if not reason:
                        raise ValueError("supersede requires a non-empty --reason")
                    add_ev = _build_add_event(
                        working,
                        kind="rule",
                        text=f"Sostituzione esplicita: {reason}",
                        origins=["chat-maintainer"],
                        ts=ts,
                        reserved_ids=reserved,
                    )
                    replacement_id = str(add_ev["id"])
                    reserved.add(replacement_id)
                    sup_ev = {
                        "schema": SCHEMA, "op": "supersede", "new_id": replacement_id,
                        "replaces": [req_id], "reason": reason, "ts": ts,
                    }
                    op_results.append({
                        "op": "queue_close", "mode": "supersede", "req_id": req_id,
                        "replacement_id": replacement_id,
                    })
                    _apply_step([add_ev, sup_ev])
                else:
                    raise ValueError(f"unsupported queue_close mode {mode!r}")
            else:
                raise ValueError(f"unsupported batch queue op {op_name!r}")
        return all_events, op_results

    captured: dict[str, Any] = {}

    def _op(state: dict[str, Any]) -> list[dict[str, Any]]:
        all_events, op_results = _build_batch(state)
        captured["op_results"] = op_results
        return all_events

    # Compute exact pre/post revisions inside the same exclusive file lock as the write.
    path = events_path(control)
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a+b") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        try:
            handle.seek(0)
            raw_bytes = handle.read()
            prior_events, warnings = _parse_events_lines(raw_bytes.decode("utf-8", errors="replace"))
            state = replay(prior_events, control=control)
            new_events = _op(state)
            if new_events:
                for ev in new_events:
                    if ev.get("op") == "done":
                        _validated_done(control, ev)
                if len(new_events) > 1:
                    tx_id = f"tx-{secrets.token_hex(6)}"
                    tx_events = [dict(ev, tx=tx_id) for ev in new_events]
                    commit_ev = {
                        "schema": SCHEMA,
                        "op": "commit",
                        "tx": tx_id,
                        "count": len(tx_events),
                        "ts": tx_events[-1].get("ts") or ts,
                    }
                    to_write = [*tx_events, commit_ev]
                    returned = tx_events
                else:
                    to_write = new_events
                    returned = new_events
                prefix = b""
                if raw_bytes and not raw_bytes.endswith(b"\n"):
                    prefix = b"\n"
                    warnings.append("commitments: repaired missing trailing newline before appending")
                payload = "".join(
                    json.dumps(ev, ensure_ascii=False, sort_keys=True) + "\n"
                    for ev in to_write
                ).encode("utf-8")
                handle.seek(0, os.SEEK_END)
                handle.write(prefix + payload)
                handle.flush()
                os.fsync(handle.fileno())
                meta = _undo_metadata_for_tx(prior_events, new_events, control=control)
                meta["op_results"] = captured.get("op_results") or []
                if clean_actor:
                    meta["actor"] = clean_actor
            else:
                returned = []
                meta = {"restore_snapshots": [], "expected_revisions": {}, "created_req_ids": [], "op_results": []}
        finally:
            fcntl.flock(handle, fcntl.LOCK_UN)
    if returned:
        write_rules_copies(control)
    return returned, warnings, meta


def find_queue_batch_metadata(control: Path, actor: str) -> dict[str, Any] | None:
    """Recover exact undo metadata for a committed queue batch tagged with `actor`."""
    events = _raw_committed_events_with_tx(control)
    match_indices = [i for i, ev in enumerate(events) if ev.get("actor") == actor and ev.get("op") != "restore_snapshot"]
    if not match_indices:
        return None
    first_idx = match_indices[0]
    tx = events[first_idx].get("tx")
    if isinstance(tx, str):
        prior_events = [ev for ev in events[:first_idx] if ev.get("tx") != tx]
        tx_events = [ev for ev in events if ev.get("tx") == tx]
    else:
        prior_events = events[:first_idx]
        tx_events = [events[first_idx]]
    return _undo_metadata_for_tx(prior_events, tx_events, control=control)


def list_queue(
    control: Path,
    *,
    lane: str | None = None,
    include_paused: bool = False,
    limit: int | None = None,
    repo: Path | None = None,
) -> tuple[list[dict[str, Any]], list[str]]:
    """Return ordered open/unverified tasks in lane order, excluding paused items by default."""
    state, warnings = load_state(control)
    spec_statuses = read_spec_statuses(repo) if repo else {}
    lanes = [lane] if lane else sorted(state["lanes"])
    items: list[dict[str, Any]] = []
    for lane_name in lanes:
        for rid in state["lanes"].get(lane_name, []):
            req = state["requirements"][rid]
            if req["status"] not in ("open", "unverified"):
                continue
            if not include_paused and req.get("queue_state") == "paused":
                continue
            items.append(enrich_with_specs(req, spec_statuses) if spec_statuses else dict(req))
            if limit and len(items) >= limit and lane:
                break
    if limit:
        items = items[:limit]
    return items, warnings


def export_live_markdown(
    control: Path,
    out_path: Path,
    *,
    repo: Path | None = None,
) -> dict[str, int]:
    """Write a clean Italian Markdown projection directly from live events.jsonl state."""
    state, _ = load_state(control)
    reqs = state["requirements"]
    active_by_lane: dict[str, list[dict[str, Any]]] = {}
    paused_items: list[dict[str, Any]] = []
    done_count = sup_count = unverified_count = rule_count = 0
    for req in reqs.values():
        if req["kind"] == "rule":
            if req["status"] != "superseded":
                rule_count += 1
            continue
        if req["status"] == "done":
            done_count += 1
        elif req["status"] == "superseded":
            sup_count += 1
        elif req["status"] == "unverified":
            unverified_count += 1
    for lane_name in sorted(state["lanes"]):
        for rid in state["lanes"][lane_name]:
            req = reqs[rid]
            if req["status"] not in ("open", "unverified"):
                continue
            if req.get("queue_state") == "paused":
                paused_items.append(req)
            else:
                active_by_lane.setdefault(lane_name, []).append(req)
    active_total = sum(len(v) for v in active_by_lane.values())
    lines = [
        "# JarvisOS — Coda Viva del Supervisor (da `events.jsonl`)",
        "",
        f"*Generato automaticamente il {iso(now_utc())} dal registro canonico.*",
        "",
        f"- **Coda attiva (`open`):** {active_total} | **In pausa (`paused`):** {len(paused_items)} | **Da verificare (`unverified`):** {unverified_count}",
        f"- **Completati (`done`):** {done_count} | **Superati/Archiviati (`superseded`):** {sup_count} | **Regole attive (`rule`):** {rule_count}",
        "",
    ]
    for lane_name, items in active_by_lane.items():
        lines.append(f"## Lane `{lane_name}` ({len(items)})")
        lines.append("")
        for idx, req in enumerate(items, start=1):
            specs = f" · Spec: `{', '.join(req['specs'])}`" if req.get("specs") else ""
            lines.append(f"{idx}. **`{req['id']}`**{specs} — {req['text']}")
        lines.append("")
    if paused_items:
        lines.append(f"## In Pausa / HOLD ({len(paused_items)})")
        lines.append("")
        for req in paused_items:
            why = f" *(motivo: {req['queue_state_reason']})*" if req.get("queue_state_reason") else ""
            lines.append(f"- **`{req['id']}`** (`{req.get('lane')}`) — {req['text']}{why}")
        lines.append("")
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text("\n".join(lines), encoding="utf-8")
    return {
        "active": active_total,
        "paused": len(paused_items),
        "unverified": unverified_count,
        "done": done_count,
        "superseded": sup_count,
        "rules": rule_count,
    }


def read_spec_statuses(repo: Path | None) -> dict[str, str]:
    return {spec: info["status"] for spec, info in _read_status_rows(repo).items()}


def enrich_with_specs(req: dict[str, Any], spec_statuses: dict[str, str]) -> dict[str, Any]:
    out = dict(req)
    if out.get("specs") and spec_statuses:
        out["spec_statuses"] = {s: spec_statuses[s] for s in out["specs"] if s in spec_statuses}
    return out


def format_req_line(req: dict[str, Any]) -> str:
    origins = ",".join(req.get("origins") or [])
    text = " / ".join(req["text"].splitlines())
    if req["kind"] == "task":
        pos = req.get("position")
        pos_str = f"#{pos}" if pos is not None else "-"
        return f"[{req.get('lane') or '-'} {pos_str}] {req['id']} ({req['status']}, origins={origins}) {text}"
    return f"[rule] {req['id']} ({req['status']}, origins={origins}) {text}"


def _split_csv_flags(values: list[str] | None) -> list[str]:
    out: list[str] = []
    for val in values or []:
        out.extend(part.strip() for part in val.split(",") if part.strip())
    return out


def review_intake(control: Path, directive_id: str, data: Any, *, now: datetime | None = None) -> tuple[list[dict[str, Any]], list[str]]:
    if not isinstance(data, dict):
        raise TypeError("review must be an object")
    directive_id = _reject_secret(directive_id.strip(), "directive_id")
    _reject_secret(json.dumps(data, ensure_ascii=False), "review")
    if not all(isinstance(data.get(key), str) for key in ("reviewer_model", "reviewer_family")):
        raise ValueError("reviewer_model and reviewer_family must be strings")
    model = _reject_secret(data["reviewer_model"].strip(), "reviewer_model")
    family = _reject_secret(data["reviewer_family"].strip(), "reviewer_family")
    verdict = data.get("verdict")
    disagreements = data.get("disagreements", [])
    if not model or not family or verdict not in ("agree", "disagree") or not isinstance(disagreements, list):
        raise ValueError("review needs reviewer_model, reviewer_family, verdict and disagreements")
    if (verdict == "agree" and disagreements) or (verdict == "disagree" and not disagreements):
        raise ValueError("verdict and disagreements do not match")
    ts = iso(now or now_utc())

    def _op(state: dict[str, Any]) -> list[dict[str, Any]]:
        intake = state["intakes"].get(directive_id)
        if not intake:
            raise ValueError(f"unknown directive {directive_id!r}")
        entries = {e["point"]: e["link"] for e in intake.get("entries", [])}
        reserved: set[str] = set()
        additions: list[dict[str, Any]] = []
        clean_disagreements = []
        for item in disagreements:
            if not isinstance(item, dict) or not item.get("point"):
                raise ValueError("disagreement needs a point")
            point = _reject_secret(str(item["point"]).strip(), "point")
            original = entries.get(point) or (item.get("original_link") if point in intake["points"] else None)
            if original not in ("covered", "replaces", "new"):
                raise ValueError(f"unknown intake point {point!r}")
            if item.get("original_link") != original:
                raise ValueError(f"incorrect original link for {point!r}")
            if not isinstance(item.get("reason"), str) or not isinstance(item.get("text"), str):
                raise ValueError("disagreement reason and text must be strings")
            reason = _reject_secret(item["reason"].strip(), "reason")
            text = _reject_secret(item["text"].strip(), "text")
            if not reason:
                raise ValueError("disagreement needs a reason")
            clean_item = {"point": point, "original_link": original, "reason": reason}
            if original in ("covered", "replaces"):
                add = _build_add_event(state, kind=item.get("kind", "task"), text=text,
                                       origins=[directive_id], lane=item.get("lane"),
                                       done_criterion=item.get("done_criterion", ""), ts=ts,
                                       reserved_ids=reserved)
                reserved.add(add["id"])
                additions.append(add)
                clean_item["new_id"] = add["id"]
            clean_disagreements.append(clean_item)
        review = {"schema": SCHEMA, "op": "intake_review", "directive_id": directive_id,
                  "reviewer_model": model, "reviewer_family": family, "verdict": verdict,
                  "disagreements": clean_disagreements, "ts": ts}
        return [*additions, review]

    return _locked_mutate(control, _op)


def verify_guards(control: Path, repo: Path, *, apply: bool = False, now: datetime | None = None) -> list[dict[str, str]]:
    ts = iso(now or now_utc())

    def inspect(state: dict[str, Any]) -> list[dict[str, str]]:
        tasks = []
        for req in state["requirements"].values():
            if req["kind"] != "task" or req["status"] != "done":
                continue
            proof = req.get("proof") or {}
            if proof and "guard" not in proof:
                continue
            tasks.append((req, str(proof.get("guard") or "")))

        missing = []
        if not tasks:
            return missing
        try:
            snapshot, capabilities = _guard_snapshot(repo, [guard for _, guard in tasks])
            package = json.loads(snapshot.get("frontend/package.json", b"").decode("utf-8"))
            if not isinstance(package, dict) or package.get("name") != "jarvisos-frontend":
                raise FileNotFoundError("invalid frontend")
            if "from fastapi import FastAPI" not in snapshot.get("backend/app/main.py", b"").decode("utf-8"):
                raise FileNotFoundError("invalid backend")
            for req, guard in tasks:
                try:
                    if guard.strip():
                        _verify_guard_ref(repo, guard, snapshot=snapshot, capabilities=capabilities)
                        continue
                except _MissingGuard:
                    pass
                missing.append({"id": req["id"], "text": req["text"], "guard": guard})
        except (subprocess.CalledProcessError, ValueError, SyntaxError, RecursionError, OSError) as exc:
            raise FileNotFoundError(f"guard repository unavailable: {repo}") from exc
        return missing

    if not apply:
        return inspect(load_state(control)[0])
    if not events_path(control).is_file():
        return []
    found: list[dict[str, str]] = []

    def _op(state: dict[str, Any]) -> list[dict[str, Any]]:
        found.extend(inspect(state))
        return [{"schema": SCHEMA, "op": "reopen", "id": item["id"],
                 "reason": f"guard missing: {item['guard']}", "reopened_by": "nightly_guard_check", "ts": ts}
                for item in found]

    _locked_mutate(control, _op, repo=repo)
    return found


_ACTIVE_SPEC_STATUSES = frozenset({"ready", "in_progress", "in_review", "blocked"})


def stale_tasks(control: Path, repo: Path, *, days: int = 28, now: datetime | None = None) -> list[dict[str, str]]:
    if days < 0:
        raise ValueError("days must be non-negative")
    state, _ = load_state(control)
    active_specs = read_spec_statuses(repo)
    cutoff = (now or now_utc()).astimezone(UTC) - timedelta(days=days)

    def touched_at(req: dict[str, Any]) -> datetime | None:
        try:
            touched = datetime.fromisoformat(req["touched_at"])
        except (TypeError, ValueError):
            return None
        return touched.replace(tzinfo=UTC) if touched.tzinfo is None else touched.astimezone(UTC)

    def active_task(req: dict[str, Any]) -> bool:
        touched = touched_at(req)
        return (touched is not None and touched >= cutoff) or any(
            active_specs.get(s) in _ACTIVE_SPEC_STATUSES for s in req["specs"])

    active_lanes = {r["lane"] for r in state["requirements"].values()
                    if r["kind"] == "task" and r["status"] in ("open", "unverified")
                    and r.get("lane") not in (None, DEFAULT_LANE)
                    and active_task(r)}
    out = []
    for req in state["requirements"].values():
        if req["kind"] != "task" or req["status"] not in ("open", "unverified"):
            continue
        touched = touched_at(req)
        if touched is None:
            continue
        if touched >= cutoff:
            continue
        active = req.get("lane") in active_lanes or any(active_specs.get(s) in _ACTIVE_SPEC_STATUSES for s in req["specs"])
        proposal = f"Da fare: {req['text'].splitlines()[0]}" if active else "Da scartare: ferma da oltre 4 settimane senza specifica attiva"
        out.append({"id": req["id"], "text": req["text"], "proposal": proposal})
    return out


def trace_check(control: Path, repo: Path, *, since: str | None = None) -> list[dict[str, str]]:
    state, _ = load_state(control)
    ids = set(state["requirements"])
    specs = {s for req in state["requirements"].values() for s in req.get("specs", [])}
    def cited(text: str) -> bool:
        return any(_has_exact_ref(text, rid) for rid in ids) or any(
            re.search(rf"(?i)(?<![#\w])(?:spec\s*)?{re.escape(s)}\b", text) for s in specs)
    if since:
        datetime.fromisoformat(since)
    args = ["git", "log", "--merges", "--first-parent", "--format=%H%x1f%s%x1f%b%x1e"]
    if since:
        args.append(f"--since={since}")
    remote = subprocess.run(["git", "rev-parse", "--verify", "origin/master"], cwd=repo,
                            capture_output=True, text=True, check=False)
    args.append("origin/master" if remote.returncode == 0 else "HEAD")
    proc = subprocess.run(args, cwd=repo, capture_output=True, text=True, check=False)
    out: list[dict[str, str]] = []
    if proc.returncode == 0:
        for record in proc.stdout.split("\x1e"):
            parts = record.strip("\r\n ").split("\x1f", 2)
            if len(parts) != 3:
                continue
            sha, subject, body = parts
            if "Merge pull request #" in subject and not cited(subject + "\n" + body):
                out.append({"kind": "pr", "ref": sha, "summary": subject})
    ledger = control / "ledger.jsonl"
    if ledger.exists():
        for raw in ledger.read_text(encoding="utf-8", errors="replace").splitlines():
            try:
                note = json.loads(raw)
            except json.JSONDecodeError:
                continue
            if not isinstance(note, dict) or (since and str(note.get("ts", "")) < since):
                continue
            if note.get("kind") not in ("cycle", "note") or "cycle" not in json.dumps(note, ensure_ascii=False).lower():
                continue
            if not cited(json.dumps(note, ensure_ascii=False)):
                out.append({"kind": "cycle", "ref": str(note.get("id", "")), "summary": str(note.get("summary", ""))})
    return out


_IT_STRIP_RE = re.compile(
    r"(?i)\b(?:req-[0-9a-f]+|L20[\w-]*|R-[A-Za-z0-9-]+|tx-[0-9a-f]+|mig-[0-9a-f]+|contra-[0-9a-f]+)\b"
    r"|#\d{1,6}\b"
    r"|https?://\S+"
    r"|[A-Za-z]:\\[^\s\"'`]+"
    r"|(?:~|/(?:home|mnt|root|etc|tmp|var|opt|usr|run|proc))\S*"
    r"|(?:[A-Za-z0-9_.-]+/)+[A-Za-z0-9_.-]+"
    r"|\b[\w-]+\.(?:py|mjs|js|tsx?|json|jsonl|md|toml|ya?ml|sh|ps1|cmd|log)\b"
    r"|\b(?!(?:accadde|decadde)\b)[0-9a-f]{7,}\b"
    r"|`"
)


def _plain_it_text(value: Any, *, fallback: str = "generale", limit: int = 180) -> str:
    """Scrub raw IDs, paths, URLs, backticks, and secrets for plain-Italian summaries."""
    text = re.sub(r"[\x00-\x1f\x7f]", " ", str(value or ""))
    text = _IT_STRIP_RE.sub(" ", text)
    text = re.sub(r"\s+", " ", text).strip(" ,;:-")
    if not text or devctx.find_secret(text):
        return fallback
    if len(text) > limit:
        text = text[: limit - 1].rstrip(" ,;:-") + "…"
    return text or fallback


def _it_count_parts(counts: dict[str, int]) -> str:
    da_ver = counts.get("da_verificare", 0)
    chiuse = counts.get("chiuse_con_prova", 0)
    regole = counts.get("regole_attive", 0)
    aperte = counts.get("aperte", 0)
    parts = [
        f"{da_ver} da verificare",
        "1 chiusa con prova" if chiuse == 1 else f"{chiuse} chiuse con prova",
        "1 regola attiva" if regole == 1 else f"{regole} regole attive",
    ]
    if aperte:
        parts.append("1 aperta" if aperte == 1 else f"{aperte} aperte")
    return ", ".join(parts)


def migration_summary_it(state: dict[str, Any]) -> dict[str, Any]:
    """Compute plain-Italian grouped aggregate counts and unresolved contradictions."""
    reqs = state.get("requirements") or {}
    groups: dict[str, dict[str, int]] = {}
    totals = {"da_verificare": 0, "aperte": 0, "chiuse_con_prova": 0, "regole_attive": 0}
    has_migrated = False

    for req in reqs.values():
        if req.get("status") == "superseded":
            continue
        is_migrated = (
            req.get("migration_batch") is not None
            or req.get("group") is not None
            or req.get("status") == "unverified"
        )
        if not is_migrated:
            continue
        has_migrated = True
        group_name = _plain_it_text(req.get("group") or "generale", fallback="generale", limit=60)
        bucket = groups.setdefault(
            group_name, {"da_verificare": 0, "aperte": 0, "chiuse_con_prova": 0, "regole_attive": 0},
        )
        if req.get("kind") == "rule":
            bucket["regole_attive"] += 1
            totals["regole_attive"] += 1
        elif req.get("status") == "unverified":
            bucket["da_verificare"] += 1
            totals["da_verificare"] += 1
        elif req.get("status") == "done":
            bucket["chiuse_con_prova"] += 1
            totals["chiuse_con_prova"] += 1
        else:
            bucket["aperte"] += 1
            totals["aperte"] += 1

    ordered_groups = dict(
        sorted(
            groups.items(),
            key=lambda kv: (-sum(kv[1].values()), kv[0].lower()),
        )
    )
    contradictions_it: list[str] = []
    for item in state.get("contradictions") or []:
        if item.get("resolved"):
            continue
        msg = _plain_it_text(
            item.get("summary_it"), fallback="Contraddizione rilevata nella verifica storica", limit=180,
        )
        if msg not in contradictions_it:
            contradictions_it.append(msg)

    summary_lines_it: list[str] = []
    if has_migrated:
        summary_lines_it.append(f"Richieste storiche: {_it_count_parts(totals)}")
        for gname, counts in ordered_groups.items():
            summary_lines_it.append(f"Gruppo {gname}: {_it_count_parts(counts)}")
    if contradictions_it:
        header = (
            "1 contraddizione nella verifica storica"
            if len(contradictions_it) == 1
            else f"{len(contradictions_it)} contraddizioni nella verifica storica"
        )
        summary_lines_it.append(header)
        summary_lines_it.extend(contradictions_it)

    return {
        "has_migration": has_migrated,
        "totals": totals,
        "groups": ordered_groups,
        "contradictions_it": contradictions_it,
        "summary_lines_it": summary_lines_it,
    }


def format_migration_summary_lines_it(
    summary: dict[str, Any],
) -> list[str]:
    """Plain-Italian grouped counts and every contradiction, for the maintainer digest."""
    lines: list[str] = []
    if summary.get("has_migration"):
        lines.append(f"Richieste storiche: {_it_count_parts(summary['totals'])}")
        group_items = list((summary.get("groups") or {}).items())
        for gname, counts in group_items:
            lines.append(f"Gruppo {gname}: {_it_count_parts(counts)}")
    contradictions = list(summary.get("contradictions_it") or [])
    if contradictions:
        lines.append(
            "1 contraddizione nella verifica storica"
            if len(contradictions) == 1
            else f"{len(contradictions)} contraddizioni nella verifica storica"
        )
        lines.extend(contradictions)
    return lines


def _parse_iso_utc(raw: str) -> datetime:
    text = str(raw or "").strip()
    if not text:
        raise ValueError("timestamp must not be empty")
    dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
    return dt.replace(tzinfo=UTC) if dt.tzinfo is None else dt.astimezone(UTC)


def _read_ledger_directives(
    control: Path, repo: Path | None = None,
) -> tuple[list[dict[str, Any]], dict[str, dict[str, Any]], dict[str, set[str]]]:
    ledger_path = control / "ledger.jsonl"
    if not ledger_path.is_file():
        raise ValueError(f"cannot migrate: missing source ledger {ledger_path}")
    entries: list[dict[str, Any]] = []
    for line in ledger_path.read_text(encoding="utf-8", errors="replace").splitlines():
        try:
            item = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(item, dict) and item.get("schema") == devctx.SCHEMA:
            entries.append(item)
    directives_ordered: list[dict[str, Any]] = []
    directives_by_id: dict[str, dict[str, Any]] = {}
    for item in entries:
        if item.get("kind") == "directive" and _is_nonempty_str(item.get("id")):
            did = item["id"]
            directives_by_id[did] = item
            directives_ordered.append(item)
    replacements: dict[str, set[str]] = {did: set() for did in devctx.retracted_directive_ids(entries)}
    candidates = [item for item in directives_ordered if item.get("supersedes") and item["id"] not in replacements]
    if candidates:
        sessions = devctx.default_env(repo).relay_sessions
        relay_texts = [
            (str(path), path.read_text(encoding="utf-8", errors="replace"))
            for path in sessions.glob("*/turns/*/prompt.md")
        ] if sessions else []
        for candidate in candidates:
            targets = devctx.superseded_directive_ids(
                [candidate], relay_texts,
                data_root=os.environ.get("JARVISOS_DATA_ROOT") or None, control=control,
            )
            for target in targets:
                replacements.setdefault(target, set()).add(candidate["id"])
    return directives_ordered, directives_by_id, replacements


def _load_mapping_bundle(mapping_source: Path) -> tuple[list[dict[str, Any]], str, str | None]:
    if not mapping_source.exists():
        raise ValueError(f"mapping source {mapping_source} does not exist")

    records: list[dict[str, Any]] = []
    wrapper_batch_id: str | None = None

    def _consume_json_payload(data: Any, label: str) -> None:
        nonlocal wrapper_batch_id
        if isinstance(data, list):
            for idx, rec in enumerate(data):
                if not isinstance(rec, dict):
                    raise TypeError(f"{label} record {idx} must be a JSON object")
                records.append(rec)
        elif isinstance(data, dict):
            if "directive_id" in data and any(k in data for k in ("points", "entries", "resolution", "status", "superseded")):
                records.append(data)
            else:
                if _is_nonempty_str(data.get("batch_id")):
                    wrapper_batch_id = str(data["batch_id"]).strip()
                items = data.get("directives") if "directives" in data else (
                    data.get("records") if "records" in data else data.get("items")
                )
                if not isinstance(items, list):
                    raise TypeError(f"{label} object must contain a 'directives' list or a 'directive_id' mapping")
                for idx, rec in enumerate(items):
                    if not isinstance(rec, dict):
                        raise TypeError(f"{label} record {idx} must be a JSON object")
                    records.append(rec)
        else:
            raise TypeError(f"{label} must be a JSON object or list")

    def _consume_jsonl_bytes(raw_bytes: bytes, label: str) -> None:
        for lineno, line in enumerate(raw_bytes.decode("utf-8", errors="replace").splitlines(), start=1):
            if not line.strip():
                continue
            item = json.loads(line)
            if not isinstance(item, dict):
                raise TypeError(f"{label} line {lineno} must be a JSON object")
            records.append(item)

    if mapping_source.is_file():
        raw_bytes = mapping_source.read_bytes()
        mapping_digest = hashlib.sha256(raw_bytes).hexdigest()
        if mapping_source.suffix.lower() == ".jsonl":
            _consume_jsonl_bytes(raw_bytes, str(mapping_source))
        else:
            _consume_json_payload(json.loads(raw_bytes.decode("utf-8")), str(mapping_source))
    elif mapping_source.is_dir():
        jsonl_file = mapping_source / "requirements.jsonl"
        if jsonl_file.is_file():
            raw_bytes = jsonl_file.read_bytes()
            mapping_digest = hashlib.sha256(raw_bytes).hexdigest()
            _consume_jsonl_bytes(raw_bytes, str(jsonl_file))
        else:
            json_files = sorted(p for p in mapping_source.glob("*.json") if p.is_file())
            if not json_files:
                raise ValueError(f"mapping directory {mapping_source} contains no requirements.jsonl or .json files")
            hasher = hashlib.sha256()
            for jf in json_files:
                raw_bytes = jf.read_bytes()
                hasher.update(jf.name.encode("utf-8") + b"\0" + hashlib.sha256(raw_bytes).digest())
                _consume_json_payload(json.loads(raw_bytes.decode("utf-8")), str(jf))
            mapping_digest = hasher.hexdigest()
    else:
        raise ValueError(f"mapping source {mapping_source} is neither a file nor a directory")

    seen_ids: set[str] = set()
    for idx, rec in enumerate(records):
        did = rec.get("directive_id")
        if not _is_nonempty_str(did):
            raise ValueError(f"mapping record {idx} is missing 'directive_id'")
        clean_did = str(did).strip()
        if clean_did in seen_ids:
            raise ValueError(f"duplicate mapping record for directive {clean_did!r}")
        seen_ids.add(clean_did)
    return records, mapping_digest, wrapper_batch_id


def _extract_req_spec(entry: dict[str, Any], *, default_group: Any, default_evidence_hint: Any,
                      default_claimed_done: Any) -> dict[str, Any]:
    nested = entry.get("requirement")
    if nested is not None and not isinstance(nested, dict):
        raise TypeError("point 'requirement' must be an object")
    src = dict(nested) if isinstance(nested, dict) else {}
    for key in ("kind", "text", "lane", "after", "done_criterion", "specs", "surface", "origins",
                "group", "evidence_hint", "claimed_done", "alias", "local_id", "ref"):
        if key not in src and key in entry:
            src[key] = entry[key]
    if "group" not in src and default_group is not None:
        src["group"] = default_group
    if "evidence_hint" not in src and default_evidence_hint is not None:
        src["evidence_hint"] = default_evidence_hint
    if "claimed_done" not in src and default_claimed_done is not None:
        src["claimed_done"] = default_claimed_done
    return src


def _normalize_migration_record(record: dict[str, Any]) -> dict[str, Any]:
    did = _reject_secret(str(record["directive_id"]).strip(), "directive_id")
    is_superseded_res = (
        record.get("resolution") == "superseded"
        or record.get("status") == "superseded"
        or record.get("superseded") is True
    )
    if is_superseded_res:
        sup_by = record.get("superseded_by")
        if sup_by is not None and not _is_nonempty_str(sup_by):
            raise ValueError(f"directive {did!r}: invalid 'superseded_by'")
        return {
            "directive_id": did,
            "superseded_resolution": True,
            "superseded_by": str(sup_by).strip() if sup_by else None,
        }

    group = record.get("group")
    if group is not None:
        if not isinstance(group, str) or not group.strip():
            raise ValueError(f"directive {did!r}: 'group' must be a non-empty string")
        group = _reject_secret(group.strip(), f"directive {did!r} group")
    evidence_hint = record.get("evidence_hint")
    if evidence_hint is not None:
        if not isinstance(evidence_hint, (str, dict, list)):
            raise ValueError(f"directive {did!r}: 'evidence_hint' must be a string, list, or object")
        _reject_secret(json.dumps(evidence_hint, ensure_ascii=False), f"directive {did!r} evidence_hint")
    claimed_done = record.get("claimed_done")
    if claimed_done is not None:
        if not isinstance(claimed_done, (bool, str, dict)):
            raise ValueError(f"directive {did!r}: 'claimed_done' must be a bool, string, or object")
        _reject_secret(json.dumps(claimed_done, ensure_ascii=False), f"directive {did!r} claimed_done")

    raw_points = record.get("declared_points")
    if raw_points is not None:
        if not isinstance(raw_points, list):
            raise TypeError(f"directive {did!r}: 'declared_points' must be a list")
        declared_points = [str(p).strip() for p in raw_points]
    else:
        declared_points = None

    raw_entries = record.get("points") if "points" in record else record.get("entries")
    if not isinstance(raw_entries, list) or not raw_entries:
        raise ValueError(f"directive {did!r}: mapping must contain non-empty 'points' list")

    entries: list[dict[str, Any]] = []
    seen_pts: set[str] = set()
    for idx, raw_entry in enumerate(raw_entries):
        if not isinstance(raw_entry, dict):
            raise TypeError(f"directive {did!r} point {idx} must be an object")
        pt = _reject_secret(str(raw_entry.get("point", "")).strip(), f"directive {did!r} point")
        if not pt:
            raise ValueError(f"directive {did!r} entry {idx} is missing 'point'")
        if pt in seen_pts:
            raise ValueError(f"directive {did!r}: duplicate point {pt!r}")
        seen_pts.add(pt)
        link = raw_entry.get("link")
        if link not in ("new", "covered", "replaces"):
            raise ValueError(f"directive {did!r} point {pt!r}: invalid link {link!r}")
        alias = raw_entry.get("alias") or raw_entry.get("local_id") or raw_entry.get("ref")
        norm_entry: dict[str, Any] = {"point": pt, "link": link}
        if alias is not None:
            norm_entry["alias"] = _reject_secret(str(alias).strip(), "alias")
        if link == "new":
            spec_obj = _extract_req_spec(
                raw_entry,
                default_group=group,
                default_evidence_hint=evidence_hint,
                default_claimed_done=claimed_done,
            )
            if "alias" not in norm_entry and any(k in spec_obj for k in ("alias", "local_id", "ref")):
                norm_entry["alias"] = _reject_secret(
                    str(spec_obj.get("alias") or spec_obj.get("local_id") or spec_obj.get("ref")).strip(), "alias",
                )
            norm_entry["requirement"] = spec_obj
        elif link == "covered":
            cov = raw_entry.get("covered_by") if "covered_by" in raw_entry else raw_entry.get("req_id")
            if not _is_nonempty_str(cov):
                raise ValueError(f"directive {did!r} point {pt!r}: link='covered' requires 'req_id' or 'covered_by'")
            norm_entry["covered_by"] = _reject_secret(str(cov).strip(), "covered_by")
        elif link == "replaces":
            rep = raw_entry.get("replaces") if "replaces" in raw_entry else raw_entry.get("replaces_ids")
            if not isinstance(rep, list) or not rep or not all(_is_nonempty_str(r) for r in rep):
                raise ValueError(f"directive {did!r} point {pt!r}: link='replaces' requires non-empty 'replaces'/'replaces_ids'")
            reason = _reject_secret(str(raw_entry.get("reason", "")).strip(), f"directive {did!r} point {pt!r} reason")
            if not reason:
                raise ValueError(f"directive {did!r} point {pt!r}: link='replaces' requires non-empty 'reason'")
            spec_obj = _extract_req_spec(
                raw_entry,
                default_group=group,
                default_evidence_hint=evidence_hint,
                default_claimed_done=claimed_done,
            )
            if "alias" not in norm_entry and any(k in spec_obj for k in ("alias", "local_id", "ref")):
                norm_entry["alias"] = _reject_secret(
                    str(spec_obj.get("alias") or spec_obj.get("local_id") or spec_obj.get("ref")).strip(), "alias",
                )
            norm_entry["replaces"] = [str(r).strip() for r in rep]
            norm_entry["reason"] = reason
            norm_entry["requirement"] = spec_obj
        entries.append(norm_entry)

    canonical_payload = {
        "directive_id": did,
        "declared_points": declared_points,
        "group": group,
        "evidence_hint": evidence_hint,
        "claimed_done": claimed_done,
        "entries": entries,
    }
    mapping_sha256 = hashlib.sha256(
        json.dumps(canonical_payload, sort_keys=True, ensure_ascii=False).encode("utf-8")
    ).hexdigest()
    return {
        **canonical_payload,
        "superseded_resolution": False,
        "mapping_sha256": mapping_sha256,
    }


def _existing_intake_matches(
    existing_intake: dict[str, Any],
    reqs: dict[str, dict[str, Any]],
    norm_rec: dict[str, Any],
    recorded_points: list[str],
    point_map: dict[str, str],
) -> bool:
    if existing_intake.get("mapping_sha256"):
        return existing_intake["mapping_sha256"] == norm_rec["mapping_sha256"]
    if existing_intake.get("points") != recorded_points:
        return False
    expected_pairs = [(point_map[e["point"]], e["link"]) for e in norm_rec["entries"]]
    actual_pairs = [(e.get("point"), e.get("link")) for e in (existing_intake.get("entries") or [])]
    if actual_pairs != expected_pairs:
        return False
    did = norm_rec["directive_id"]
    did_reqs = [r for r in reqs.values() if did in (r.get("origins") or [])]
    for entry in norm_rec["entries"]:
        if entry["link"] in ("new", "replaces"):
            spec_obj = entry["requirement"]
            kind = spec_obj.get("kind", "task")
            text = str(spec_obj.get("text", "")).strip()
            if not any(r.get("kind") == kind and r.get("text") == text for r in did_reqs):
                return False
    return True


def _apply_event_to_sim(sim_state: dict[str, Any], ev: dict[str, Any]) -> None:
    """Apply a single validated event to an in-memory simulated state."""
    op = ev.get("op")
    reqs = sim_state["requirements"]
    lanes = sim_state["lanes"]
    if op == "add":
        req_id = ev["id"]
        kind = ev["kind"]
        lane_key = (ev.get("lane") or DEFAULT_LANE) if kind == "task" else None
        req: dict[str, Any] = {
            "id": req_id,
            "kind": kind,
            "text": ev["text"],
            "origins": list(ev.get("origins") or []),
            "lane": lane_key,
            "position": None,
            "surface": ev.get("surface"),
            "done_criterion": ev.get("done_criterion", "") if kind == "task" else None,
            "specs": list(ev.get("specs") or []),
            "status": "open" if kind == "rule" else ev.get("status", "open"),
            "created_at": ev.get("ts", ""),
            "touched_at": ev.get("ts", ""),
            "proof": None,
            "done_at": None,
            "superseded_by": None,
            "superseded_reason": None,
            "reopen_reason": None,
        }
        for prov_key in ("group", "migration_batch", "mapping_digest", "evidence_hint", "claimed_done"):
            if ev.get(prov_key) is not None:
                req[prov_key] = copy.deepcopy(ev[prov_key])
        reqs[req_id] = req
        if kind == "task" and lane_key is not None:
            lane_list = lanes.setdefault(lane_key, [])
            after = ev.get("after")
            if isinstance(after, str) and after in lane_list:
                lane_list.insert(lane_list.index(after) + 1, req_id)
            else:
                lane_list.append(req_id)
    elif op == "link_origin":
        req = reqs.get(ev.get("id", ""))
        origin = ev.get("origin")
        if req and origin and origin not in req["origins"]:
            req["origins"].append(origin)
    elif op == "supersede":
        new_id = ev.get("new_id")
        reason = ev.get("reason", "")
        for old_id in ev.get("replaces") or []:
            old = reqs.get(old_id)
            if old:
                old["status"] = "superseded"
                old["superseded_by"] = new_id
                old["superseded_reason"] = reason
                if old["kind"] == "task":
                    lane_list = lanes.get(old.get("lane") or "")
                    if lane_list and old_id in lane_list:
                        lane_list.remove(old_id)


def _plan_migration(
    control: Path,
    state: dict[str, Any],
    mapping_source: Path,
    *,
    batch_id: str | None,
    cutoff_ts: str | None,
    ts: str,
    repo: Path | None = None,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    directives_ordered, directives_by_id, replacements = _read_ledger_directives(control, repo)
    cutoff_dt = _parse_iso_utc(cutoff_ts) if cutoff_ts else None

    active_directives: list[dict[str, Any]] = []
    for item in directives_ordered:
        did = item["id"]
        if did in replacements:
            continue
        if cutoff_dt is not None:
            item_dt = _parse_iso_utc(str(item.get("ts") or ""))
            if item_dt > cutoff_dt:
                continue
        active_directives.append(item)

    raw_records, mapping_digest, wrapper_batch_id = _load_mapping_bundle(mapping_source)
    eff_batch = _reject_secret((batch_id or wrapper_batch_id or f"mig-{mapping_digest[:12]}").strip(), "batch_id")
    if not eff_batch:
        raise ValueError("batch_id must not be empty")

    norm_by_id: dict[str, dict[str, Any]] = {}
    for rec in raw_records:
        norm = _normalize_migration_record(rec)
        did = norm["directive_id"]
        if did not in directives_by_id:
            raise ValueError(f"mapping cites unknown directive {did!r}")
        if did in replacements:
            if not norm["superseded_resolution"]:
                raise ValueError(f"mapping cites superseded directive {did!r} without explicit resolution")
            if norm["superseded_by"] and norm["superseded_by"] not in directives_by_id:
                raise ValueError(f"superseded directive {did!r} cites unknown superseded_by {norm['superseded_by']!r}")
            if norm["superseded_by"] and norm["superseded_by"] not in replacements[did]:
                raise ValueError(f"directive {did!r} has no verified replacement {norm['superseded_by']!r}")
            continue
        if norm["superseded_resolution"]:
            raise ValueError(f"active directive {did!r} cannot be marked as superseded resolution")
        if cutoff_dt is not None:
            item_dt = _parse_iso_utc(str(directives_by_id[did].get("ts") or ""))
            if item_dt > cutoff_dt:
                raise ValueError(f"mapping directive {did!r} is newer than --cutoff-ts {cutoff_ts}")
        norm_by_id[did] = norm

    missing_active = [d["id"] for d in active_directives if d["id"] not in norm_by_id]
    if missing_active:
        raise ValueError(
            f"mapping covers {len(norm_by_id)}/{len(active_directives)} active directives; "
            f"missing: {', '.join(missing_active)}"
        )

    sim_state: dict[str, Any] = {
        "requirements": copy.deepcopy(state.get("requirements") or {}),
        "lanes": copy.deepcopy(state.get("lanes") or {}),
        "intakes": copy.deepcopy(state.get("intakes") or {}),
        "reviews": copy.deepcopy(state.get("reviews") or []),
        "contradictions": copy.deepcopy(state.get("contradictions") or []),
    }
    symbolic_refs: dict[str, str] = {}
    for existing_did, intake_rec in sim_state["intakes"].items():
        for ie in intake_rec.get("entries") or []:
            pt = ie.get("point")
            rid = ie.get("req_id")
            if isinstance(rid, str) and rid in sim_state["requirements"]:
                if isinstance(pt, str):
                    symbolic_refs[f"{existing_did}#{pt}"] = rid
                    symbolic_refs[f"{existing_did}:{pt}"] = rid
                if isinstance(ie.get("alias"), str) and ie["alias"]:
                    symbolic_refs[ie["alias"]] = rid

    def _resolve_ref(raw_ref: str) -> str:
        return symbolic_refs.get(raw_ref, raw_ref)

    def _is_live(rid: str) -> bool:
        req = sim_state["requirements"].get(rid)
        return req is not None and req.get("status") != "superseded"

    pending_events: list[dict[str, Any]] = []
    reserved: set[str] = set()
    directives_imported = 0
    directives_skipped = 0
    tasks_created = 0
    rules_created = 0

    for item in active_directives:
        did = item["id"]
        norm = norm_by_id[did]
        _, full_text = _load_ledger_directive(control, did)
        extracted_pairs = extract_numbered_points_with_text(full_text)
        extracted_points = [label for label, _ in extracted_pairs]
        point_texts = dict(extracted_pairs)
        entry_points = [e["point"] for e in norm["entries"]]

        if extracted_points:
            if norm["declared_points"] is not None:
                declared_clean = [p for p in norm["declared_points"] if p]
                if _canonical_point_map(extracted_points, declared_clean) is None:
                    raise ValueError(
                        f"directive {did!r}: declared points {declared_clean} do not match "
                        f"independent directive points {extracted_points}"
                    )
            point_map = _canonical_point_map(extracted_points, entry_points)
            if point_map is None:
                missing = [p for p in extracted_points if p not in set(entry_points)]
                extra = [p for p in entry_points if p not in set(extracted_points)]
                raise ValueError(
                    f"directive {did!r}: points do not match numbered points "
                    f"(expected={extracted_points}, missing={missing}, extra={extra})"
                )
            recorded_points = list(extracted_points)
            legacy_units: list[str] = []
            legacy_strict_count = False
        else:
            if norm["declared_points"] is not None:
                declared_set = {p for p in norm["declared_points"] if p}
                if not declared_set or set(entry_points) != declared_set:
                    raise ValueError(f"directive {did!r}: declared points mismatch")
            point_map = {p: p for p in entry_points}
            recorded_points = list(entry_points)
            legacy_units, legacy_strict_count = extract_legacy_units(full_text)

        if did in sim_state["intakes"]:
            existing_intake = sim_state["intakes"][did]
            if not _existing_intake_matches(existing_intake, sim_state["requirements"], norm, recorded_points, point_map):
                raise ValueError(
                    f"directive {did!r} already has a conflicting intake record (contradiction)"
                )
            directives_skipped += 1
            for entry in norm["entries"]:
                pt = point_map[entry["point"]]
                if entry["link"] in ("new", "replaces"):
                    spec_obj = entry["requirement"]
                    kind = spec_obj.get("kind", "task")
                    text = str(spec_obj.get("text", "")).strip()
                    matched = next(
                        (r["id"] for r in sim_state["requirements"].values()
                         if did in (r.get("origins") or []) and r.get("kind") == kind and r.get("text") == text),
                        None,
                    )
                    if matched:
                        symbolic_refs.setdefault(f"{did}#{pt}", matched)
                        symbolic_refs.setdefault(f"{did}:{pt}", matched)
                        if entry.get("alias"):
                            symbolic_refs.setdefault(entry["alias"], matched)
            continue

        dir_entries_for_anchor: list[dict[str, Any]] = []
        recorded_intake_entries: list[dict[str, Any]] = []

        for entry in norm["entries"]:
            pt = point_map[entry["point"]]
            link = entry["link"]
            if link == "new":
                spec_obj = entry["requirement"]
                kind = spec_obj.get("kind", "task")
                origins = [did, *(spec_obj.get("origins") or [])]
                after_ref = _resolve_ref(str(spec_obj["after"])) if spec_obj.get("after") else None
                add_ev = _build_add_event(
                    sim_state,
                    kind=kind,
                    text=spec_obj.get("text", ""),
                    origins=origins,
                    lane=spec_obj.get("lane"),
                    after=after_ref,
                    done_criterion=spec_obj.get("done_criterion", ""),
                    specs=spec_obj.get("specs"),
                    surface=spec_obj.get("surface"),
                    status="unverified" if kind == "task" else "open",
                    group=spec_obj.get("group"),
                    migration_batch=eff_batch,
                    mapping_digest=mapping_digest,
                    evidence_hint=spec_obj.get("evidence_hint"),
                    claimed_done=spec_obj.get("claimed_done"),
                    ts=ts,
                    reserved_ids=reserved,
                )
                reserved.add(add_ev["id"])
                pending_events.append(add_ev)
                _apply_event_to_sim(sim_state, add_ev)
                symbolic_refs[f"{did}#{pt}"] = add_ev["id"]
                symbolic_refs[f"{did}:{pt}"] = add_ev["id"]
                if entry.get("alias"):
                    if entry["alias"] in symbolic_refs:
                        raise ValueError(f"duplicate symbolic alias {entry['alias']!r}")
                    symbolic_refs[entry["alias"]] = add_ev["id"]
                if kind == "task":
                    tasks_created += 1
                else:
                    rules_created += 1
                rec_entry: dict[str, Any] = {"point": pt, "link": "new", "req_id": add_ev["id"]}
                if entry.get("alias"):
                    rec_entry["alias"] = entry["alias"]
                recorded_intake_entries.append(rec_entry)
                dir_entries_for_anchor.append({"point": pt, "link": "new", "requirement": spec_obj})

            elif link == "covered":
                cov_id = _resolve_ref(entry["covered_by"])
                if not cov_id or not _is_live(cov_id):
                    raise ValueError(
                        f"directive {did!r} point {pt!r}: covered target {entry['covered_by']!r} is not a live requirement"
                    )
                link_ev = {
                    "schema": SCHEMA,
                    "op": "link_origin",
                    "id": cov_id,
                    "origin": did,
                    "point": pt,
                    "ts": ts,
                }
                pending_events.append(link_ev)
                _apply_event_to_sim(sim_state, link_ev)
                recorded_intake_entries.append({"point": pt, "link": "covered", "covered_by": cov_id})
                dir_entries_for_anchor.append({"point": pt, "link": "covered", "covered_by": cov_id})

            elif link == "replaces":
                resolved_replaces = [_resolve_ref(r) for r in entry["replaces"]]
                bad = [rid for rid in resolved_replaces if not _is_live(rid)]
                if bad:
                    raise ValueError(
                        f"directive {did!r} point {pt!r}: replaces cites non-existent/non-live requirement(s): {bad}"
                    )
                spec_obj = entry["requirement"]
                kind = spec_obj.get("kind", "task")
                origins = [did, *(spec_obj.get("origins") or [])]
                after_ref = _resolve_ref(str(spec_obj["after"])) if spec_obj.get("after") else None
                add_ev = _build_add_event(
                    sim_state,
                    kind=kind,
                    text=spec_obj.get("text", ""),
                    origins=origins,
                    lane=spec_obj.get("lane"),
                    after=after_ref,
                    done_criterion=spec_obj.get("done_criterion", ""),
                    specs=spec_obj.get("specs"),
                    surface=spec_obj.get("surface"),
                    status="unverified" if kind == "task" else "open",
                    group=spec_obj.get("group"),
                    migration_batch=eff_batch,
                    mapping_digest=mapping_digest,
                    evidence_hint=spec_obj.get("evidence_hint"),
                    claimed_done=spec_obj.get("claimed_done"),
                    ts=ts,
                    reserved_ids=reserved,
                )
                reserved.add(add_ev["id"])
                sup_ev = {
                    "schema": SCHEMA,
                    "op": "supersede",
                    "new_id": add_ev["id"],
                    "replaces": resolved_replaces,
                    "reason": entry["reason"],
                    "ts": ts,
                }
                pending_events.extend([add_ev, sup_ev])
                _apply_event_to_sim(sim_state, add_ev)
                _apply_event_to_sim(sim_state, sup_ev)
                symbolic_refs[f"{did}#{pt}"] = add_ev["id"]
                symbolic_refs[f"{did}:{pt}"] = add_ev["id"]
                if entry.get("alias"):
                    if entry["alias"] in symbolic_refs:
                        raise ValueError(f"duplicate symbolic alias {entry['alias']!r}")
                    symbolic_refs[entry["alias"]] = add_ev["id"]
                if kind == "task":
                    tasks_created += 1
                else:
                    rules_created += 1
                rec_entry = {
                    "point": pt,
                    "link": "replaces",
                    "req_id": add_ev["id"],
                    "replaces": resolved_replaces,
                }
                if entry.get("alias"):
                    rec_entry["alias"] = entry["alias"]
                recorded_intake_entries.append(rec_entry)
                dir_entries_for_anchor.append({
                    "point": pt,
                    "link": "replaces",
                    "replaces": resolved_replaces,
                    "requirement": spec_obj,
                })

        if not extracted_points:
            _verify_legacy_coverage(legacy_units, legacy_strict_count, dir_entries_for_anchor, sim_state["requirements"])
        else:
            for anchor_entry in dir_entries_for_anchor:
                pt = anchor_entry["point"]
                anchor = _entry_anchor_text(anchor_entry, sim_state["requirements"])
                if not _has_anchor_overlap(point_texts[pt], anchor):
                    raise ValueError(
                        f"directive {did!r} point {pt!r} link is not anchored in the directive point's content "
                        "(lexical anchor check; semantic judgement remains with coordinator)"
                    )

        intake_ev: dict[str, Any] = {
            "schema": SCHEMA,
            "op": "intake",
            "directive_id": did,
            "points": recorded_points,
            "entries": recorded_intake_entries,
            "migration_batch": eff_batch,
            "mapping_digest": mapping_digest,
            "mapping_sha256": norm["mapping_sha256"],
            "ts": ts,
        }
        if norm.get("group") is not None:
            intake_ev["group"] = norm["group"]
        if norm.get("evidence_hint") is not None:
            intake_ev["evidence_hint"] = copy.deepcopy(norm["evidence_hint"])
        if norm.get("claimed_done") is not None:
            intake_ev["claimed_done"] = copy.deepcopy(norm["claimed_done"])
        pending_events.append(intake_ev)
        sim_state["intakes"][did] = {
            "directive_id": did,
            "points": recorded_points,
            "entries": recorded_intake_entries,
            "migration_batch": eff_batch,
            "mapping_digest": mapping_digest,
            "mapping_sha256": norm["mapping_sha256"],
            "ts": ts,
        }
        directives_imported += 1

    summary = migration_summary_it(sim_state)
    precheck_contradictions = list(summary["contradictions_it"])
    claimed_unproven_count = sum(
        1 for req in sim_state["requirements"].values()
        if req.get("kind") == "task" and req.get("status") == "unverified" and bool(req.get("claimed_done"))
    )
    if claimed_unproven_count:
        msg = (
            "Una richiesta importata è dichiarata completata ma resta da verificare con prova"
            if claimed_unproven_count == 1
            else f"{claimed_unproven_count} richieste importate sono dichiarate completate ma restano da verificare con prova"
        )
        if msg not in precheck_contradictions:
            precheck_contradictions.append(msg)

    report = {
        "batch_id": eff_batch,
        "mapping_digest": mapping_digest,
        "directives_total": len(active_directives),
        "directives_imported": directives_imported,
        "directives_skipped": directives_skipped,
        "tasks_created": tasks_created,
        "rules_created": rules_created,
        "totals": summary["totals"],
        "groups": summary["groups"],
        "contradictions_it": precheck_contradictions,
        "summary_lines_it": summary["summary_lines_it"],
    }
    return pending_events, report


def migrate_history(
    control: Path,
    mapping_source: Path,
    *,
    dry_run: bool = False,
    batch_id: str | None = None,
    cutoff_ts: str | None = None,
    now: datetime | None = None,
    repo: Path | None = None,
) -> tuple[dict[str, Any], list[str]]:
    """Import active historical directives into the register with 100% coverage and atomic tx safety."""
    ts = iso(now or now_utc())
    if dry_run or not events_path(control).is_file():
        if events_path(control).is_file():
            state, warnings = load_state(control)
        else:
            state, warnings = (
                {"requirements": {}, "lanes": {}, "intakes": {}, "reviews": [], "contradictions": []},
                [],
            )
        _, report = _plan_migration(
            control, state, mapping_source, batch_id=batch_id, cutoff_ts=cutoff_ts, ts=ts, repo=repo,
        )
        if dry_run:
            report["dry_run"] = True
            report["events_written"] = 0
            return report, warnings

    planned_report: dict[str, Any] = {}

    def _op(state: dict[str, Any]) -> list[dict[str, Any]]:
        pending_events, report = _plan_migration(
            control, state, mapping_source, batch_id=batch_id, cutoff_ts=cutoff_ts, ts=ts, repo=repo,
        )
        planned_report.update(report)
        return pending_events

    written, warnings = _locked_mutate(control, _op, repo=repo)
    planned_report["dry_run"] = False
    planned_report["events_written"] = len(written)
    return planned_report, warnings


def _load_proofs_bundle(proofs: Path | list[dict[str, Any]] | dict[str, Any] | None) -> list[dict[str, Any]]:
    if proofs is None:
        return []
    if isinstance(proofs, list):
        return [dict(item) for item in proofs]
    if isinstance(proofs, dict):
        if isinstance(proofs.get("proofs"), list):
            return [dict(item) for item in proofs["proofs"]]
        return [{"req_id": k, **v} for k, v in proofs.items() if isinstance(v, dict)]
    if not proofs.is_file():
        raise ValueError(f"proofs file {proofs} does not exist")
    raw = proofs.read_text(encoding="utf-8")
    if proofs.suffix.lower() == ".jsonl":
        out = []
        for lineno, line in enumerate(raw.splitlines(), start=1):
            if not line.strip():
                continue
            item = json.loads(line)
            if not isinstance(item, dict):
                raise TypeError(f"proofs line {lineno} must be a JSON object")
            out.append(item)
        return out
    data = json.loads(raw)
    return _load_proofs_bundle(data)


def _looks_like_repo_path(raw: str) -> str | None:
    candidate = _strip_runner_prefix(raw).split("::", 1)[0].split("#", 1)[0].strip()
    if "/" in candidate and re.search(r"\.(?:py|mjs|js|ts|tsx|md|json|toml|sh)$", candidate):
        return candidate
    return None


def _contradiction_event(
    *,
    req_id: str | None,
    directive_id: str | None,
    group: str | None,
    kind: str,
    summary_it: str,
    ts: str,
) -> dict[str, Any]:
    ev: dict[str, Any] = {
        "schema": SCHEMA,
        "op": "contradiction",
        "id": f"contra-{secrets.token_hex(4)}",
        "kind": kind,
        "summary_it": _plain_it_text(summary_it, fallback="Contraddizione rilevata nella verifica storica"),
        "ts": ts,
    }
    if req_id:
        ev["req_id"] = req_id
    if directive_id:
        ev["directive_id"] = directive_id
    if group:
        ev["group"] = _plain_it_text(group, fallback="generale", limit=60)
    return ev


def _pre_v2_imported_task(control: Path, repo: Path, req: dict[str, Any]) -> bool:
    """Require unambiguous migrated provenance older than the v2 root."""
    if not req.get("migration_batch") or not req.get("mapping_digest"):
        return False
    ancestor = subprocess.run(
        ["git", "merge-base", "--is-ancestor", V2_ROOT, "origin/master"],
        cwd=repo, capture_output=True, check=False,
    )
    root = subprocess.run(
        ["git", "show", "-s", "--format=%cI", V2_ROOT],
        cwd=repo, capture_output=True, text=True, check=False,
    )
    if ancestor.returncode != 0 or root.returncode != 0:
        return False
    try:
        cutoff = _parse_iso_utc(root.stdout.strip())
        _, directives, _ = _read_ledger_directives(control)
        origins = req.get("origins") or []
        return bool(origins) and all(
            origin in directives and _parse_iso_utc(str(directives[origin].get("ts") or "")) < cutoff
            for origin in origins
        )
    except (ValueError, TypeError, OSError):
        return False


def _historical_wiring(repo: Path, paths: list[str], head: str, route: str, ai_tool: str) -> bool:
    """Find a FastAPI handler and Hermes tool mapping linked to dispatch at the head."""
    found_route = found_tool = False
    for path in paths:
        code = _read_repo_text(repo, path, ref=head)
        if code is None or Path(path).suffix != ".py":
            return False
        try:
            tree = ast.parse(code)
        except SyntaxError:
            return False
        prefixes = {
            target.id: keyword.value.value
            for assignment in ast.walk(tree) if isinstance(assignment, ast.Assign)
            for target in assignment.targets if isinstance(target, ast.Name)
            and isinstance(assignment.value, ast.Call)
            and isinstance(assignment.value.func, ast.Name)
            and assignment.value.func.id == "APIRouter"
            for keyword in assignment.value.keywords if keyword.arg == "prefix"
            and isinstance(keyword.value, ast.Constant) and isinstance(keyword.value.value, str)
        }
        for definition in ast.walk(tree):
            if not isinstance(definition, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            for node in definition.decorator_list:
                if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Attribute):
                    continue
                if (node.func.attr in {"get", "post", "put", "patch", "delete", "api_route"}
                    and isinstance(node.func.value, ast.Name)
                    and node.args and isinstance(node.args[0], ast.Constant)
                    and isinstance(node.args[0].value, str)
                    and (prefixes.get(node.func.value.id, "") + node.args[0].value) == route
                    and any(isinstance(call, ast.Call) for statement in definition.body for call in ast.walk(statement))):
                    found_route = True
        capabilities = [value.value for node in ast.walk(tree)
                        if isinstance(node, ast.Assign)
                        and any(isinstance(target, ast.Name) and target.id == "_TOOL_CAPABILITIES"
                                for target in node.targets)
                        and isinstance(node.value, ast.Dict)
                        for key, value in zip(node.value.keys, node.value.values)
                        if isinstance(key, ast.Constant) and key.value == ai_tool
                        and isinstance(value, ast.Constant) and isinstance(value.value, str)]
        for definition in tree.body:
            if not isinstance(definition, (ast.FunctionDef, ast.AsyncFunctionDef)) or definition.name != "dispatch_tool":
                continue
            for branch in ast.walk(definition):
                if not isinstance(branch, ast.If) or not isinstance(branch.test, ast.Compare):
                    continue
                test = branch.test
                if not (isinstance(test.left, ast.Attribute) and test.left.attr == "capability_id"
                        and isinstance(test.left.value, ast.Name) and test.left.value.id == "call"
                        and len(test.ops) == len(test.comparators) == 1 and isinstance(test.ops[0], ast.Eq)
                        and isinstance(test.comparators[0], ast.Constant)
                        and test.comparators[0].value in capabilities):
                    continue
                imported = {alias.name for statement in branch.body
                            if isinstance(statement, ast.ImportFrom) for alias in statement.names}
                found_tool |= any(isinstance(call, ast.Call) and isinstance(call.func, ast.Name)
                                  and call.func.id in imported and call.func.id.startswith("dispatch_")
                                  for statement in branch.body for call in ast.walk(statement))
    return found_route and found_tool


def _load_relay_jobs() -> Any:
    if "relay_jobs" in sys.modules:
        return sys.modules["relay_jobs"]
    path = Path(__file__).resolve().parent / "relay_jobs.py"
    spec = importlib.util.spec_from_file_location("relay_jobs", path)
    if spec is None or spec.loader is None:
        raise ValueError("registered job reader is unavailable")
    module = importlib.util.module_from_spec(spec)
    sys.modules["relay_jobs"] = module
    spec.loader.exec_module(module)
    return module


def _verify_registered_pytest(job: dict[str, Any], log: str, tests: list[str]) -> None:
    argv = job.get("argv")
    executable = Path(str(argv[0])).name if isinstance(argv, list) and argv else ""
    if (not isinstance(argv, list) or not argv
            or not re.fullmatch(r"python(?:3(?:\.\d+)?)?|pytest", executable)):
        raise ValueError("registered job has no exact pytest command")
    expected = (["-m", "pytest", "-vv"] if executable != "pytest" else ["-vv"])
    if argv[1:] != expected + tests:
        raise ValueError("registered job command differs from selected tests")
    if re.search(r"\b(?:SKIPPED|XFAIL|XPASS|FAILED|ERROR|deselected)\b", log, re.IGNORECASE):
        raise ValueError("pytest log contains skipped, failed or unrelated outcomes")
    outcomes = re.findall(
        r"(?m)^(\S+::\S+)[ \t]+(PASSED|FAILED|SKIPPED|ERROR|XFAIL|XPASS)"
        r"(?:[ \t]+\[[ \t]*\d+%\])?[ \t]*$", log,
    )
    if outcomes != [(selected, "PASSED") for selected in tests]:
        raise ValueError("pytest log lacks exactly the selected passing test outcomes")
    if not re.search(
        rf"(?m)^=+[ \t]+{len(tests)} passed(?:, \d+ warnings?)? in [^\n]+[ \t]+=+$", log,
    ):
        raise ValueError("pytest summary does not match selected tests")


def _runtime_test_calls(repo: Path, ref: str, selected: str, marker: str, call_name: str) -> bool:
    path, symbol = _split_file_and_symbol(selected)
    source = _read_repo_text(repo, path, ref=ref)
    if not source or not symbol or "::" in symbol:
        return False
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return False
    for node in tree.body:
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) or node.name != symbol:
            continue
        return any(
            isinstance(call, ast.Call)
            and ((isinstance(call.func, ast.Name) and call.func.id == call_name)
                 or (isinstance(call.func, ast.Attribute) and call.func.attr == call_name))
            and any(isinstance(arg, ast.Constant) and arg.value == marker for arg in call.args)
            for call in ast.walk(node)
        )
    return False


def _validate_pre_v2_history_proof(
    repo: Path, req: dict[str, Any], rec: dict[str, Any], head: str,
) -> dict[str, Any]:
    guard = str(rec.get("guard") or "").strip()
    _verify_guard_ref(repo, guard, ref=head)
    review = rec.get("coverage_review")
    if (not isinstance(review, dict) or review.get("req_id") != req["id"]
            or not _is_nonempty_str(review.get("rationale"))
            or not _is_nonempty_str(review.get("reviewer"))):
        raise ValueError("pre-v2 proof requires reviewed coverage rationale for this requirement")
    # Read a completed runner record. A supplied JSON report is never execution evidence.
    relay_jobs = _load_relay_jobs()
    job_id = rec.get("job_id")
    if not isinstance(job_id, str) or not relay_jobs.ID_RE.fullmatch(job_id):
        raise ValueError("pre-v2 proof requires a registered job id")
    job = relay_jobs.load(job_id)
    if (job is None or job.get("status") != "succeeded" or job.get("exit_code") != 0
            or isinstance(job.get("exit_code"), bool)
            or job.get("cwd") != str(repo.resolve())
            or job.get("git") != {"head": head, "dirty": False}
            or not _has_exact_ref(str(job.get("authority") or ""), req["id"])):
        raise ValueError("registered job did not succeed on a clean exact master head for this requirement")
    log_path = relay_jobs.jobs_dir() / f"{job_id}.log"
    if job.get("log") != str(log_path):
        raise ValueError("registered job log path is invalid")
    try:
        log = log_path.read_text(encoding="utf-8")
    except OSError as exc:
        raise ValueError("registered job log is unavailable") from exc
    if not re.search(r"\[relay-jobs\] succeeded \(exit 0\)\s*$", log):
        raise ValueError("registered runner completion is absent from log")
    proof: dict[str, Any] = {
        "guard": guard, "exact_head": head, "restart_commit": V2_ROOT,
        "note": "consegnato prima della v2", "job_id": job_id,
        "coverage_review": review,
    }
    test_ref = rec.get("test") or rec.get("test_ref")
    if isinstance(test_ref, str) and test_ref.strip() and not any(rec.get(k) for k in ("implementation", "route", "ai_tool")):
        _verify_named_test_ref(repo, test_ref, ref=head)
        _verify_registered_pytest(job, log, [test_ref.strip()])
        proof.update({"test": test_ref.strip(), "basis": "passing_test"})
    else:
        implementation = rec.get("implementation")
        route = rec.get("route")
        ai_tool = rec.get("ai_tool")
        if not all(isinstance(v, str) and v.strip() for v in (route, ai_tool)):
            raise ValueError("reachability proof requires implementation, route and ai_tool")
        paths = [implementation] if isinstance(implementation, str) else implementation
        if not isinstance(paths, list) or not paths or not all(isinstance(p, str) and p.strip() for p in paths):
            raise ValueError("reachability proof requires implementation file paths")
        if not _historical_wiring(repo, paths, head, route, ai_tool):
            raise ValueError("implementation does not establish route and AI tool wiring")
        route_test, tool_test = rec.get("route_test"), rec.get("ai_tool_test")
        if not isinstance(route_test, str) or not isinstance(tool_test, str) or route_test == tool_test:
            raise ValueError("reachability requires distinct runtime route and AI tool tests")
        for selected, marker, call in ((route_test, route, "get"), (tool_test, ai_tool, "dispatch_tool")):
            _verify_named_test_ref(repo, selected, ref=head)
            if not _runtime_test_calls(repo, head, selected, marker, call):
                raise ValueError("runtime test is not tied to the selected implementation")
        _verify_registered_pytest(job, log, [route_test, tool_test])
        proof.update({"implementation": implementation, "route": route, "ai_tool": ai_tool,
                      "route_test": route_test, "ai_tool_test": tool_test,
                      "basis": "reachable_implementation"})
    return proof


def verify_history(
    control: Path,
    repo: Path | None = None,
    *,
    proofs: Path | list[dict[str, Any]] | dict[str, Any] | None = None,
    apply: bool = False,
    gh: Callable[[list[str]], Any] | None = None,
    now: datetime | None = None,
) -> tuple[dict[str, Any], list[str]]:
    """Inspect unverified historical tasks against origin/master and promote only on passing mark_done proofs."""
    repo_root = (repo or Path(__file__).resolve().parents[1]).resolve()
    ref_proc = subprocess.run(
        ["git", "rev-parse", "--verify", "origin/master"],
        cwd=repo_root, capture_output=True, text=True, check=False,
    )
    if ref_proc.returncode != 0:
        raise ValueError(f"origin/master ref is required in repository {repo_root}")
    exact_head = ref_proc.stdout.strip()

    if events_path(control).is_file():
        state, warnings = load_state(control)
    else:
        state, warnings = (
            {"requirements": {}, "lanes": {}, "intakes": {}, "reviews": [], "contradictions": []},
            [],
        )

    proof_records = _load_proofs_bundle(proofs)
    alias_to_id: dict[str, str] = {}
    for did, intake_rec in (state.get("intakes") or {}).items():
        for ie in intake_rec.get("entries") or []:
            rid = ie.get("req_id")
            pt = ie.get("point")
            if isinstance(rid, str):
                if isinstance(pt, str):
                    alias_to_id[f"{did}#{pt}"] = rid
                    alias_to_id[f"{did}:{pt}"] = rid
                if isinstance(ie.get("alias"), str) and ie["alias"]:
                    alias_to_id[ie["alias"]] = rid

    proof_by_req: dict[str, dict[str, Any]] = {}
    extra_contradictions: list[dict[str, Any]] = []
    ts = iso(now or now_utc())

    for rec in proof_records:
        raw_target = str(rec.get("req_id") or rec.get("id") or "").strip()
        if not raw_target and rec.get("directive_id") and rec.get("point"):
            raw_target = f"{rec['directive_id']}#{rec['point']}"
        target_id = alias_to_id.get(raw_target, raw_target)
        req_obj = state["requirements"].get(target_id)
        if not target_id or not req_obj:
            extra_contradictions.append(_contradiction_event(
                req_id=None, directive_id=None, group=rec.get("group"),
                kind="proof_unknown_target",
                summary_it="Una prova fornita per la verifica storica indica una richiesta inesistente",
                ts=ts,
            ))
            continue
        if req_obj.get("kind") == "rule":
            extra_contradictions.append(_contradiction_event(
                req_id=target_id, directive_id=(req_obj.get("origins") or [None])[0],
                group=req_obj.get("group"),
                kind="proof_on_rule",
                summary_it="Una prova di chiusura riguarda una regola attiva che non può essere chiusa",
                ts=ts,
            ))
            continue
        proof_by_req[target_id] = rec

    status_rows = _read_status_rows(repo_root, ref="origin/master")
    pending_done: list[dict[str, Any]] = []
    pending_contradictions: list[dict[str, Any]] = list(extra_contradictions)
    verified_ids: set[str] = set()

    for req_id, req in state["requirements"].items():
        if req.get("kind") != "task" or req.get("status") != "unverified":
            continue
        origin_did = (req.get("origins") or [None])[0]
        group = req.get("group")

        if req_id in proof_by_req:
            prec = proof_by_req[req_id]
            try:
                raw_pr = prec.get("pr")
                if raw_pr is not None and (isinstance(raw_pr, bool) or not isinstance(raw_pr, int)):
                    raise ValueError("pr must be a positive integer")
                if raw_pr is None and _pre_v2_imported_task(control, repo_root, req):
                    proof_obj = _validate_pre_v2_history_proof(
                        repo_root, req, prec, exact_head,
                    )
                else:
                    proof_obj = _validate_done_proof(
                        repo_root,
                        req,
                        pr=raw_pr,
                        test_ref=prec.get("test") if "test" in prec else prec.get("test_ref"),
                        guard=str(prec.get("guard") or ""),
                        ui_evidence=prec.get("ui_evidence"),
                        ai_evidence=prec.get("ai_evidence"),
                        ui=bool(prec.get("ui")),
                        gh=gh,
                        ref="origin/master",
                    )
                pending_done.append({"schema": SCHEMA, "op": "done", "id": req_id, "proof": proof_obj, "ts": ts})
                verified_ids.add(req_id)
                continue
            except ValueError:
                pending_contradictions.append(_contradiction_event(
                    req_id=req_id,
                    directive_id=origin_did,
                    group=group,
                    kind="proof_failed",
                    summary_it="Una prova fornita per una richiesta storica non supera i controlli sul ramo principale",
                    ts=ts,
                ))
                continue

        claimed_done = req.get("claimed_done")
        evidence_hint = req.get("evidence_hint")

        if claimed_done:
            pending_contradictions.append(_contradiction_event(
                req_id=req_id,
                directive_id=origin_did,
                group=group,
                kind="claimed_done_unproven",
                summary_it="Una richiesta storica dichiarata completata non ha ancora prove valide sul ramo principale",
                ts=ts,
            ))

        if isinstance(evidence_hint, dict):
            hint_mismatch = False
            if hint_test := (evidence_hint.get("test") or evidence_hint.get("test_ref")):
                try:
                    _verify_named_test_ref(repo_root, str(hint_test), ref="origin/master")
                except ValueError:
                    hint_mismatch = True
            if hint_guard := evidence_hint.get("guard"):
                try:
                    _verify_guard_ref(repo_root, str(hint_guard), ref="origin/master")
                except ValueError:
                    hint_mismatch = True
            if hint_path := evidence_hint.get("path"):
                if _read_repo_text(repo_root, str(hint_path), ref="origin/master") is None:
                    hint_mismatch = True
            if hint_spec := evidence_hint.get("spec"):
                row_status = status_rows.get(str(hint_spec), {}).get("status")
                if row_status != "merged" and (claimed_done or evidence_hint.get("status") == "done"):
                    hint_mismatch = True
            if hint_pr := evidence_hint.get("pr"):
                if gh is not None:
                    try:
                        pr_data = gh(["pr", "view", str(int(hint_pr)), "--json", "number,state,title,body,headRefName,headRefOid"])
                        if not isinstance(pr_data, dict) or pr_data.get("state") != "MERGED":
                            hint_mismatch = True
                        else:
                            _verify_pr_covers_requirement(repo_root, int(hint_pr), pr_data, req, ref="origin/master")
                    except (ValueError, RuntimeError, TypeError, OSError):
                        hint_mismatch = True
            if hint_mismatch:
                pending_contradictions.append(_contradiction_event(
                    req_id=req_id,
                    directive_id=origin_did,
                    group=group,
                    kind="evidence_hint_mismatch",
                    summary_it="Un indizio di prova di una richiesta storica non corrisponde al codice sul ramo principale",
                    ts=ts,
                ))
        elif isinstance(evidence_hint, str):
            if rel := _looks_like_repo_path(evidence_hint):
                if _read_repo_text(repo_root, rel, ref="origin/master") is None:
                    pending_contradictions.append(_contradiction_event(
                        req_id=req_id,
                        directive_id=origin_did,
                        group=group,
                        kind="evidence_hint_missing_path",
                        summary_it="Un file indicato come prova di una richiesta storica non esiste sul ramo principale",
                        ts=ts,
                    ))

        if claimed_done and req.get("specs"):
            if any(status_rows.get(sp, {}).get("status") != "merged" for sp in req["specs"]):
                pending_contradictions.append(_contradiction_event(
                    req_id=req_id,
                    directive_id=origin_did,
                    group=group,
                    kind="claimed_done_spec_open",
                    summary_it="Una richiesta dichiarata completata fa riferimento a una specifica non ancora chiusa",
                    ts=ts,
                ))

    current_head = subprocess.run(
        ["git", "rev-parse", "--verify", "origin/master"],
        cwd=repo_root, capture_output=True, text=True, check=False,
    )
    if current_head.returncode != 0 or current_head.stdout.strip() != exact_head:
        raise ValueError("origin/master changed during historical verification")
    events_written = 0
    if apply and events_path(control).is_file() and (pending_done or pending_contradictions):
        def _op(live_state: dict[str, Any]) -> list[dict[str, Any]]:
            to_append: list[dict[str, Any]] = []
            for done_ev in pending_done:
                live_req = live_state["requirements"].get(done_ev["id"])
                if live_req and live_req.get("kind") == "task" and live_req.get("status") == "unverified":
                    if live_req != state["requirements"].get(done_ev["id"]):
                        raise ValueError("requirement changed during historical proof validation")
                    to_append.append(_validated_done(control, done_ev))
            active_sigs = {
                (c.get("req_id"), str(c.get("kind", "")), str(c.get("summary_it", "")))
                for c in (live_state.get("contradictions") or [])
                if not c.get("resolved")
            }
            for contra in pending_contradictions:
                sig = (contra.get("req_id"), str(contra.get("kind", "")), str(contra.get("summary_it", "")))
                if sig not in active_sigs:
                    active_sigs.add(sig)
                    to_append.append(contra)
            return to_append

        written, lock_warnings = _locked_mutate(control, _op, repo=repo)
        warnings.extend(lock_warnings)
        events_written = len(written)
        post_state, post_warnings = load_state(control)
        warnings.extend(post_warnings)
    else:
        post_state = copy.deepcopy(state)
        for rid in verified_ids:
            if rid in post_state["requirements"]:
                post_state["requirements"][rid]["status"] = "done"
        existing_sigs = {
            (c.get("req_id"), str(c.get("kind", "")), str(c.get("summary_it", "")))
            for c in (post_state.get("contradictions") or [])
            if not c.get("resolved")
        }
        for contra in pending_contradictions:
            sig = (contra.get("req_id"), str(contra.get("kind", "")), str(contra.get("summary_it", "")))
            if sig not in existing_sigs:
                existing_sigs.add(sig)
                post_state.setdefault("contradictions", []).append({**contra, "resolved": False})
        for item in post_state.get("contradictions") or []:
            rid = item.get("req_id")
            if rid and post_state["requirements"].get(rid, {}).get("status") in ("done", "superseded"):
                item["resolved"] = True

    summary = migration_summary_it(post_state)
    still_unverified = sum(
        1 for r in post_state["requirements"].values()
        if r.get("kind") == "task" and r.get("status") == "unverified"
    )
    report = {
        "apply": apply,
        "verified_count": len(verified_ids),
        "still_unverified_count": still_unverified,
        "contradiction_count": len(summary["contradictions_it"]),
        "events_written": events_written,
        "totals": summary["totals"],
        "groups": summary["groups"],
        "contradictions_it": summary["contradictions_it"],
        "summary_lines_it": summary["summary_lines_it"],
    }
    return report, warnings


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--control", type=Path, help="override control directory (default: JARVIS_CONTROL_DIR)")
    parser.add_argument("--repo", type=Path, help="repository root for reading docs/specs/STATUS.md")
    sub = parser.add_subparsers(dest="action", required=True)

    p_add = sub.add_parser("add", help="add a task or rule requirement")
    p_add.add_argument("text")
    p_add.add_argument("--kind", choices=KINDS, default="task")
    p_add.add_argument("--origin", action="append", required=True, dest="origins")
    p_add.add_argument("--lane")
    p_add.add_argument("--after")
    p_add.add_argument("--done-criterion", default="")
    p_add.add_argument("--spec", action="append", default=[], dest="specs")
    p_add.add_argument("--surface", choices=SURFACES)
    p_add.add_argument("--json", action="store_true")

    p_int = sub.add_parser("intake", help="record a directive intake from a JSON file")
    p_int.add_argument("directive_id")
    p_int.add_argument("intake_file", type=Path)
    p_int.add_argument("--points", action="append", default=[], help="declared directive points (comma-separated or repeatable)")
    p_int.add_argument("--json", action="store_true")
    p_review = sub.add_parser("review-intake", help="record a non-blocking second review")
    p_review.add_argument("directive_id")
    p_review.add_argument("review_file", type=Path)
    p_review.add_argument("--json", action="store_true")
    p_verify = sub.add_parser("verify-guards", help="check guards of done tasks")
    p_verify.add_argument("--repo", type=Path, dest="command_repo")
    p_verify.add_argument("--apply", action="store_true")
    p_verify.add_argument("--json", action="store_true")
    p_trace = sub.add_parser("trace-check", help="find merged work without a register citation")
    p_trace.add_argument("--repo", type=Path, dest="command_repo")
    p_trace.add_argument("--since")
    p_trace.add_argument("--json", action="store_true")
    p_stale = sub.add_parser("stale", help="propose action for untouched tasks")
    p_stale.add_argument("--days", type=int, default=28)
    p_stale.add_argument("--json", action="store_true")

    p_next = sub.add_parser("next", help="show next open or unverified tasks in lane order")
    p_next.add_argument("--lane")
    p_next.add_argument("--limit", type=int, default=None)
    p_next.add_argument("--include-paused", action="store_true")
    p_next.add_argument("--json", action="store_true")

    p_queue = sub.add_parser("queue", help="show ordered supervisor queue (active tasks, optional paused)")
    p_queue.add_argument("--lane")
    p_queue.add_argument("--limit", type=int, default=None)
    p_queue.add_argument("--include-paused", action="store_true")
    p_queue.add_argument("--json", action="store_true")

    p_pause = sub.add_parser("pause", help="pause a task in the queue without changing its open status")
    p_pause.add_argument("req_id")
    p_pause.add_argument("--reason", required=True)
    p_pause.add_argument("--json", action="store_true")

    p_resume = sub.add_parser("resume", help="resume a paused task in the queue")
    p_resume.add_argument("req_id")
    p_resume.add_argument("--reason", default="")
    p_resume.add_argument("--json", action="store_true")

    p_pdone = sub.add_parser("partial-done", help="close only the completed part of a task and keep the remainder open")
    p_pdone.add_argument("req_id")
    p_pdone.add_argument("--completed", required=True)
    p_pdone.add_argument("--remaining", required=True)
    p_pdone.add_argument("--pr", type=int)
    p_pdone.add_argument("--test", dest="test_ref")
    p_pdone.add_argument("--guard", required=True)
    p_pdone.add_argument("--ui", action="store_true")
    p_pdone.add_argument("--ui-evidence", dest="ui_evidence")
    p_pdone.add_argument("--ai-evidence", dest="ai_evidence")
    p_pdone.add_argument("--json", action="store_true")

    p_exp = sub.add_parser("export-md", help="export a clean Italian Markdown view of the live queue")
    p_exp.add_argument("--out", type=Path, required=True)
    p_exp.add_argument("--json", action="store_true")

    p_done = sub.add_parser("done", help="mark a task done with proof")
    p_done.add_argument("req_id")
    p_done.add_argument("--pr", type=int)
    p_done.add_argument("--test", dest="test_ref")
    p_done.add_argument("--guard", required=True)
    p_done.add_argument("--ui", action="store_true")
    p_done.add_argument("--ui-evidence", dest="ui_evidence")
    p_done.add_argument("--ai-evidence", dest="ai_evidence")
    p_done.add_argument("--json", action="store_true")

    p_reopen = sub.add_parser("reopen", help="reopen a done task")
    p_reopen.add_argument("req_id")
    p_reopen.add_argument("--reason", required=True)
    p_reopen.add_argument("--json", action="store_true")

    p_sup = sub.add_parser("supersede", help="supersede existing requirement(s) with a new one")
    p_sup.add_argument("new_id")
    p_sup.add_argument("--replaces", action="append", required=True)
    p_sup.add_argument("--reason", required=True)
    p_sup.add_argument("--json", action="store_true")

    p_move = sub.add_parser("move", help="move a task to a lane or after another task")
    p_move.add_argument("req_id")
    p_move.add_argument("--lane", required=True)
    place = p_move.add_mutually_exclusive_group()
    place.add_argument("--after")
    place.add_argument("--first", action="store_true", help="put it at the head of the lane")
    p_move.add_argument("--reason", required=True,
                        help="why, in one plain Italian sentence without codes: the maintainer reads it in the digest")
    p_move.add_argument("--origin")
    p_move.add_argument("--json", action="store_true")

    p_show = sub.add_parser("show", help="show one requirement")
    p_show.add_argument("req_id")
    p_show.add_argument("--json", action="store_true")

    p_list = sub.add_parser("list", help="list requirements")
    p_list.add_argument("--status", choices=STATUSES)
    p_list.add_argument("--lane")
    p_list.add_argument("--kind", choices=KINDS)
    p_list.add_argument("--json", action="store_true")

    p_rules = sub.add_parser("rules", help="list live rules")
    p_rules.add_argument("--json", action="store_true")

    p_mig = sub.add_parser("migrate-history", help="import historical ledger directives into the register")
    p_mig.add_argument("mapping_source", type=Path)
    p_mig.add_argument("--dry-run", action="store_true")
    p_mig.add_argument("--batch-id")
    p_mig.add_argument("--cutoff-ts")
    p_mig.add_argument("--json", action="store_true")

    p_vh = sub.add_parser("verify-history", help="verify unverified historical tasks against origin/master")
    p_vh.add_argument("--repo", type=Path, dest="command_repo")
    p_vh.add_argument("--proofs", type=Path)
    p_vh.add_argument("--apply", action="store_true")
    p_vh.add_argument("--json", action="store_true")

    args = parser.parse_args(argv)
    control = args.control or default_control_dir()
    repo = getattr(args, "command_repo", None) or args.repo or Path(__file__).resolve().parents[1]
    warnings: list[str] = []

    try:
        if args.action == "add":
            ev, warnings = add_requirement(
                control,
                kind=args.kind,
                text=args.text,
                origins=args.origins,
                lane=args.lane,
                after=args.after,
                done_criterion=args.done_criterion,
                specs=args.specs,
                surface=args.surface,
            )
            print(json.dumps(ev, indent=1, ensure_ascii=False) if args.json else ev["id"])

        elif args.action == "intake":
            raw = json.loads(args.intake_file.read_text(encoding="utf-8"))
            pts = _split_csv_flags(args.points) or None
            evs, warnings = intake_directive(control, args.directive_id, raw, declared_points=pts)
            print(json.dumps(evs, indent=1, ensure_ascii=False) if args.json else f"recorded {len(evs)} events")

        elif args.action == "review-intake":
            evs, warnings = review_intake(control, args.directive_id, json.loads(args.review_file.read_text(encoding="utf-8")))
            print(json.dumps(evs, indent=1, ensure_ascii=False) if args.json else f"recorded {len(evs)} events")

        elif args.action == "verify-guards":
            items = verify_guards(control, repo, apply=args.apply)
            print(json.dumps(items, ensure_ascii=False) if args.json else "\n".join(item["id"] for item in items))

        elif args.action == "trace-check":
            items = trace_check(control, repo, since=args.since)
            print(json.dumps(items, ensure_ascii=False) if args.json else "\n".join(item["summary"] for item in items))

        elif args.action == "stale":
            items = stale_tasks(control, repo, days=args.days)
            print(json.dumps(items, ensure_ascii=False) if args.json else "\n".join(item["proposal"] for item in items))

        elif args.action in ("next", "queue"):
            items, warnings = list_queue(
                control,
                lane=args.lane,
                include_paused=bool(getattr(args, "include_paused", False)),
                limit=args.limit,
                repo=repo,
            )
            if args.json:
                print(json.dumps(items, indent=1, ensure_ascii=False))
            else:
                for req in items:
                    print(format_req_line(req))

        elif args.action == "pause":
            ev, warnings = set_queue_state(control, args.req_id, queue_state="paused", reason=args.reason)
            print(json.dumps(ev, indent=1, ensure_ascii=False) if args.json else ev["id"])

        elif args.action == "resume":
            ev, warnings = set_queue_state(control, args.req_id, queue_state="active", reason=args.reason)
            print(json.dumps(ev, indent=1, ensure_ascii=False) if args.json else ev["id"])

        elif args.action == "partial-done":
            res, warnings = partial_done(
                control,
                args.req_id,
                completed_text=args.completed,
                remaining_text=args.remaining,
                pr=args.pr,
                test_ref=args.test_ref,
                guard=args.guard,
                ui_evidence=args.ui_evidence,
                ai_evidence=args.ai_evidence,
                ui=args.ui,
                repo=repo,
            )
            print(json.dumps(res, indent=1, ensure_ascii=False) if args.json else f"{res['done_id']} / {res['remaining_id']}")

        elif args.action == "export-md":
            counts = export_live_markdown(control, args.out, repo=repo)
            print(json.dumps(counts, indent=1, ensure_ascii=False) if args.json else f"exported {args.out}")

        elif args.action == "done":
            ev, warnings = mark_done(
                control,
                args.req_id,
                pr=args.pr,
                test_ref=args.test_ref,
                guard=args.guard,
                ui_evidence=args.ui_evidence,
                ai_evidence=args.ai_evidence,
                ui=args.ui,
                repo=repo,
            )
            print(json.dumps(ev, indent=1, ensure_ascii=False) if args.json else ev["id"])

        elif args.action == "reopen":
            ev, warnings = reopen_requirement(control, args.req_id, reason=args.reason)
            print(json.dumps(ev, indent=1, ensure_ascii=False) if args.json else ev["id"])

        elif args.action == "supersede":
            ev, warnings = supersede_requirements(
                control, args.new_id, replaces=_split_csv_flags(args.replaces), reason=args.reason,
            )
            print(json.dumps(ev, indent=1, ensure_ascii=False) if args.json else ev["new_id"])

        elif args.action == "move":
            ev, warnings = move_requirement(
                control, args.req_id, lane=args.lane, after=args.after, first=args.first, reason=args.reason, origin=args.origin,
            )
            print(json.dumps(ev, indent=1, ensure_ascii=False) if args.json else ev["id"])

        elif args.action == "show":
            state, warnings = load_state(control)
            req = state["requirements"].get(args.req_id)
            if not req:
                raise ValueError(f"unknown requirement {args.req_id!r}")
            enriched = enrich_with_specs(req, read_spec_statuses(repo))
            print(json.dumps(enriched, indent=1, ensure_ascii=False) if args.json else format_req_line(enriched))

        elif args.action == "list":
            state, warnings = load_state(control)
            spec_statuses = read_spec_statuses(repo)
            items = []
            for req in state["requirements"].values():
                if args.status and req["status"] != args.status:
                    continue
                if args.lane and req.get("lane") != args.lane:
                    continue
                if args.kind and req["kind"] != args.kind:
                    continue
                items.append(enrich_with_specs(req, spec_statuses))
            if args.json:
                print(json.dumps(items, indent=1, ensure_ascii=False))
            else:
                for req in items:
                    print(format_req_line(req))

        elif args.action == "rules":
            state, warnings = load_state(control)
            spec_statuses = read_spec_statuses(repo)
            items = [
                enrich_with_specs(req, spec_statuses)
                for req in state["requirements"].values()
                if req["kind"] == "rule" and req["status"] != "superseded"
            ]
            if args.json:
                print(json.dumps(items, indent=1, ensure_ascii=False))
            else:
                for req in items:
                    print(format_req_line(req))

        elif args.action == "migrate-history":
            report, warnings = migrate_history(
                control,
                args.mapping_source,
                repo=args.repo,
                dry_run=args.dry_run,
                batch_id=args.batch_id,
                cutoff_ts=args.cutoff_ts,
            )
            if args.json:
                print(json.dumps(report, indent=1, ensure_ascii=False))
            else:
                for line in report["summary_lines_it"]:
                    print(line)

        elif args.action == "verify-history":
            report, warnings = verify_history(
                control,
                repo,
                proofs=args.proofs,
                apply=args.apply,
            )
            if args.json:
                print(json.dumps(report, indent=1, ensure_ascii=False))
            else:
                for line in report["summary_lines_it"]:
                    print(line)

    except (ValueError, TypeError, json.JSONDecodeError, OSError) as exc:
        print(f"commitments: {exc}", file=sys.stderr)
        return 2
    finally:
        for w in warnings:
            print(w, file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

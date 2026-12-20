#!/usr/bin/env python3
"""Append-only commitment register for maintainer requirements (spec 493).

Stores events in `<control>/commitments/events.jsonl` under an exclusive `fcntl.flock`
and derives current state by pure replay. Standard library only.
"""
from __future__ import annotations

import argparse
import ast
import fcntl
import hashlib
import importlib.util
import json
import math
import os
import re
import secrets
import subprocess
import sys
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

SCHEMA = "commitments.v1"
KINDS = ("task", "rule")
SURFACES = ("non-ui", "ui")
STATUSES = ("open", "unverified", "done", "superseded")
MAX_TEXT_CHARS = 400
MAX_TEXT_LINES = 3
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


def _load_devctx() -> Any:
    if "devctx" in sys.modules:
        return sys.modules["devctx"]
    path = Path(__file__).resolve().parent / "devctx.py"
    spec = importlib.util.spec_from_file_location("devctx", path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"cannot load devctx from {path}")
    mod = importlib.util.module_from_spec(spec)
    sys.modules["devctx"] = mod
    spec.loader.exec_module(mod)
    return mod


devctx = _load_devctx()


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


def replay(events: list[dict[str, Any]]) -> dict[str, Any]:
    """Pure state derivation from an ordered list of commitment events."""
    requirements: dict[str, dict[str, Any]] = {}
    lanes: dict[str, list[str]] = {}
    intakes: dict[str, dict[str, Any]] = {}
    reviews: list[dict[str, Any]] = []

    for ev in _filter_committed_tx(events):
        if _validate_event(ev) is not None:
            continue
        op = ev.get("op")
        if op == "add":
            req_id = ev["id"]
            kind = ev["kind"]
            lane = ev.get("lane") if kind == "task" else None
            lane_key = (lane or DEFAULT_LANE) if kind == "task" else None
            surface = (
                ev.get("surface")
                if kind == "task" and ev.get("surface") in SURFACES
                else ("ui" if kind == "task" and (lane_key in UI_LANES) else ("non-ui" if kind == "task" else None))
            )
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
                "status": "open",
                "created_at": ev.get("ts", ""),
                "touched_at": ev.get("ts", ""),
                "proof": None,
                "done_at": None,
                "superseded_by": None,
                "superseded_reason": None,
                "reopen_reason": None,
            }
            requirements[req_id] = req
            if kind == "task" and lane_key is not None:
                lane_list = lanes.setdefault(lane_key, [])
                after = ev.get("after")
                if isinstance(after, str) and after in lane_list:
                    lane_list.insert(lane_list.index(after) + 1, req_id)
                else:
                    lane_list.append(req_id)

        elif op == "done":
            req = requirements.get(ev.get("id", ""))
            if req and req["kind"] == "task" and req["status"] in ("open", "unverified"):
                req["status"] = "done"
                req["proof"] = dict(ev.get("proof") or {})
                req["done_at"] = ev.get("ts")
                req["touched_at"] = ev.get("ts", req["touched_at"])

        elif op == "reopen":
            req = requirements.get(ev.get("id", ""))
            if req and req["kind"] == "task" and req["status"] in ("done", "unverified"):
                req["status"] = "open"
                req["reopen_reason"] = ev.get("reason", "")
                req["touched_at"] = ev.get("ts", req["touched_at"])

        elif op == "unverify":
            req = requirements.get(ev.get("id", ""))
            if req and req["kind"] == "task" and req["status"] == "done":
                req["status"] = "unverified"
                req["touched_at"] = ev.get("ts", req["touched_at"])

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
                if isinstance(after, str) and after in lane_list:
                    lane_list.insert(lane_list.index(after) + 1, req_id)
                else:
                    lane_list.append(req_id)

        elif op == "link_origin":
            req = requirements.get(ev.get("id", ""))
            origin = ev.get("origin")
            if req and origin and origin not in req["origins"]:
                req["origins"].append(origin)

        elif op == "intake":
            did = ev.get("directive_id", "")
            if did and did not in intakes:
                intakes[did] = {
                    "directive_id": did,
                    "points": list(ev.get("points") or []),
                    "entries": list(ev.get("entries") or []),
                    "ts": ev.get("ts", ""),
                }
        elif op == "intake_review":
            reviews.append(ev)

    for lane_ids in lanes.values():
        for idx, req_id in enumerate(lane_ids, start=1):
            requirements[req_id]["position"] = idx

    return {"requirements": requirements, "lanes": lanes, "intakes": intakes, "reviews": reviews}


def load_state(control: Path) -> tuple[dict[str, Any], list[str]]:
    events, warnings = read_events(control)
    return replay(events), warnings


def _locked_mutate(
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
            state = replay(events)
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
    if len(cleaned) > MAX_TEXT_CHARS:
        raise ValueError(f"requirement text exceeds {MAX_TEXT_CHARS} characters ({len(cleaned)})")
    if len(cleaned.splitlines()) > MAX_TEXT_LINES:
        raise ValueError(f"requirement text exceeds {MAX_TEXT_LINES} lines")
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
    ts: str,
    reserved_ids: set[str] | None = None,
) -> dict[str, Any]:
    if kind not in KINDS:
        raise ValueError(f"kind must be one of {KINDS}, got {kind!r}")
    if surface is not None and surface not in SURFACES:
        raise ValueError(f"surface must be one of {SURFACES}, got {surface!r}")
    cleaned_text = _validate_text(text)
    clean_origins = _validate_origins(origins)
    clean_specs = _validate_specs(specs)
    req_id = _new_req_id(state["requirements"], reserved_ids)
    ev: dict[str, Any] = {
        "schema": SCHEMA,
        "op": "add",
        "id": req_id,
        "kind": kind,
        "text": cleaned_text,
        "origins": clean_origins,
        "specs": clean_specs,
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
    for line in ledger_path.read_text(encoding="utf-8", errors="replace").splitlines():
        try:
            item = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(item, dict) and item.get("schema") == devctx.SCHEMA and item.get("id") == directive_id:
            entry = item
    if entry is None or entry.get("kind") != "directive":
        raise ValueError(f"directive {directive_id!r} not found in source ledger")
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
            uncovered.append(unit[:80])
    if uncovered:
        raise ValueError(
            "intake does not conservatively cover legacy directive unit(s): "
            + "; ".join(repr(u) for u in uncovered[:3])
        )
    if require_per_unit_entry:
        for idx, anchor in enumerate(entry_anchors):
            if not any(_has_anchor_overlap(unit, anchor) for unit in units):
                raise ValueError(
                    f"legacy intake entry {idx} is not anchored in any directive unit "
                    "(lexical anchor check; semantic judgement remains with coordinator)"
                )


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

    _, full_text = _load_ledger_directive(control, did)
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

    ts = iso(now or now_utc())

    def _op(state: dict[str, Any]) -> list[dict[str, Any]]:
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

        if not extracted_points:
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


def _symbol_exists_in_file(file_path: Path, symbol: str) -> bool:
    parts = [p.strip() for p in symbol.split("::") if p.strip()]
    if not parts:
        return False
    text = file_path.read_text(encoding="utf-8", errors="replace")
    if file_path.suffix == ".py":
        try:
            tree = ast.parse(text)
        except SyntaxError:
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


def _split_file_and_symbol(raw_ref: str) -> tuple[str, str | None]:
    cleaned = _strip_runner_prefix(raw_ref)
    if "::" in cleaned:
        file_part, sym_part = cleaned.split("::", 1)
        return file_part.strip(), sym_part.strip() or None
    if "#" in cleaned:
        file_part, sym_part = cleaned.split("#", 1)
        return file_part.strip(), sym_part.strip() or None
    return cleaned, None


def _verify_named_test_ref(repo: Path, test_ref: str) -> str:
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
    file_path = _resolve_repo_file(repo, rel_path)
    if file_path is None:
        raise ValueError(f"test file {rel_path!r} does not exist in repo {repo}")
    if not _symbol_exists_in_file(file_path, symbol):
        raise ValueError(f"named test {symbol!r} not found in {rel_path}")
    return rel_path


def _read_capability_rows(repo: Path) -> tuple[set[str], set[str]]:
    modules_md = repo / "docs" / "MODULES.md"
    if not modules_md.is_file():
        return set(), set()
    mod_paths: set[str] = set()
    ai_caps: set[str] = set()
    for line in modules_md.read_text(encoding="utf-8", errors="replace").splitlines():
        m = _MODULE_CAP_ROW.match(line)
        if not m:
            continue
        mod_paths.add(m.group(1).strip())
        caps_col = m.group(2)
        for cap in re.findall(r"`([a-zA-Z0-9_.-]+)`", caps_col):
            ai_caps.add(cap)
    return mod_paths, ai_caps


def _verify_guard_ref(repo: Path, guard: str) -> str | None:
    """Validate --guard as an existing test/check ref or capability row. Returns repo file path if file-backed."""
    cleaned = (guard or "").strip()
    if not cleaned:
        raise ValueError("done requires a valid non-empty --guard reference")

    mod_paths, ai_caps = _read_capability_rows(repo)
    cap_name = cleaned.removeprefix("cap:").removeprefix("capability:").strip()
    if cleaned in mod_paths or cap_name in mod_paths or cap_name in ai_caps:
        return None

    rel_path, symbol = _split_file_and_symbol(cleaned)
    if not _GUARD_FILE_RE.search(rel_path):
        raise ValueError(
            f"guard {guard!r} is neither a recognized test/check script path nor a capability row"
        )
    file_path = _resolve_repo_file(repo, rel_path)
    if file_path is None:
        raise ValueError(f"guard file {rel_path!r} does not exist in repo {repo}")
    if symbol and not _symbol_exists_in_file(file_path, symbol):
        raise ValueError(f"guard symbol {symbol!r} not found in {rel_path}")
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


def _verify_ai_evidence(repo: Path, ai_evidence: str | None) -> str | None:
    cleaned = (ai_evidence or "").strip()
    if not cleaned:
        raise ValueError("UI task requires verifiable --ai-evidence (AI reachability test, capability, or execution evidence)")
    _, ai_caps = _read_capability_rows(repo)
    cap_name = cleaned.removeprefix("cap:").removeprefix("capability:").removeprefix("tool:").strip()
    if cap_name in ai_caps or (cap_name.startswith("jarvis_") and cap_name.removeprefix("jarvis_") in ai_caps):
        return None
    rel_path, symbol = _split_file_and_symbol(cleaned)
    if symbol and _TEST_FILE_RE.search(rel_path):
        file_path = _resolve_repo_file(repo, rel_path)
        if file_path is not None and _symbol_exists_in_file(file_path, symbol):
            return rel_path
    return _verify_execution_evidence(repo, cleaned, label="AI reachability evidence")


def _read_status_rows(repo: Path | None) -> dict[str, dict[str, Any]]:
    if not repo:
        return {}
    status_file = repo / "docs" / "specs" / "STATUS.md"
    if not status_file.exists():
        return {}
    rows: dict[str, dict[str, Any]] = {}
    for line in status_file.read_text(encoding="utf-8", errors="replace").splitlines():
        match = _STATUS_ROW.match(line)
        if match and match.group(1) != "Spec":
            spec = match.group(1).strip()
            rows[spec] = {
                "status": match.group(2).strip(),
                "prs": re.findall(r"#(\d+)", match.group(3)),
            }
    return rows


def _has_exact_ref(text: str, ref: str) -> bool:
    return bool(ref and re.search(rf"(?<![A-Za-z0-9_-]){re.escape(ref)}(?![A-Za-z0-9_-])", text))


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
            pr_text += "\n" + "\n".join(proc.stdout.splitlines()[:10])

    specs = list(req.get("specs") or [])
    status_rows = _read_status_rows(repo)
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
    if req_snapshot["kind"] == "rule":
        raise ValueError(f"requirement {req_id!r} is a rule; rules never become done")
    if req_snapshot["status"] == "superseded":
        raise ValueError(f"requirement {req_id!r} is superseded")
    if req_snapshot["status"] == "done":
        raise ValueError(f"requirement {req_id!r} is already done")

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
    _verify_guard_ref(repo_root, guard_clean)

    proof: dict[str, Any] = {
        "guard": guard_clean,
        "surface": "ui" if is_ui else "non-ui",
    }

    if is_ui:
        _verify_ui_evidence(repo_root, ui_evidence)
        _verify_ai_evidence(repo_root, ai_evidence)
        proof["ui_evidence"] = (ui_evidence or "").strip()
        proof["ai_evidence"] = (ai_evidence or "").strip()
        if test_ref and test_ref.strip():
            _verify_named_test_ref(repo_root, test_ref)
            proof["test"] = test_ref.strip()
    else:
        _verify_named_test_ref(repo_root, test_ref or "")
        proof["test"] = (test_ref or "").strip()

    gh_fn = gh or devctx.real_gh
    try:
        pr_data = gh_fn(["pr", "view", str(pr), "--json", "number,state,mergedAt,headRefOid,title,body,headRefName,files"])
    except Exception as exc:
        raise ValueError(f"PR #{pr} lookup failed: {exc}") from exc
    if not isinstance(pr_data, dict) or pr_data.get("state") != "MERGED":
        state_str = pr_data.get("state") if isinstance(pr_data, dict) else "unknown"
        raise ValueError(f"PR #{pr} is not MERGED (state={state_str!r})")

    _verify_pr_covers_requirement(repo_root, pr, pr_data, req_snapshot)
    proof["pr"] = pr
    proof["pr_state"] = "MERGED"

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
        return [{"schema": SCHEMA, "op": "done", "id": req_id, "proof": proof, "ts": ts}]

    events, warnings = _locked_mutate(control, _op)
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


def move_requirement(
    control: Path,
    req_id: str,
    *,
    lane: str,
    after: str | None = None,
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
        if origin and origin.strip():
            ev["origin"] = origin.strip()
        return [ev]

    events, warnings = _locked_mutate(control, _op)
    return events[0], warnings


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
        missing = []
        for req in state["requirements"].values():
            if req["kind"] != "task" or req["status"] != "done":
                continue
            guard = str((req.get("proof") or {}).get("guard") or "")
            try:
                _verify_guard_ref(repo, guard)
            except ValueError:
                missing.append({"id": req["id"], "text": req["text"], "guard": guard})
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

    _locked_mutate(control, _op)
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
    p_next.add_argument("--limit", type=int, default=10)
    p_next.add_argument("--json", action="store_true")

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
    p_move.add_argument("--after")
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

        elif args.action == "next":
            state, warnings = load_state(control)
            spec_statuses = read_spec_statuses(repo)
            lanes = [args.lane] if args.lane else sorted(state["lanes"])
            items: list[dict[str, Any]] = []
            for lane_name in lanes:
                for rid in state["lanes"].get(lane_name, []):
                    req = state["requirements"][rid]
                    if req["status"] in ("open", "unverified"):
                        items.append(enrich_with_specs(req, spec_statuses))
                        if args.limit and len(items) >= args.limit and args.lane:
                            break
            if args.limit:
                items = items[: args.limit]
            if args.json:
                print(json.dumps(items, indent=1, ensure_ascii=False))
            else:
                for req in items:
                    print(format_req_line(req))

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
                control, args.req_id, lane=args.lane, after=args.after, origin=args.origin,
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

    except (ValueError, TypeError, json.JSONDecodeError, OSError) as exc:
        print(f"commitments: {exc}", file=sys.stderr)
        return 2
    finally:
        for w in warnings:
            print(w, file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

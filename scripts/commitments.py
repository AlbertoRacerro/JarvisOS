#!/usr/bin/env python3
"""Append-only commitment register for maintainer requirements (spec 493).

Stores events in `<control>/commitments/events.jsonl` under an exclusive `fcntl.flock`
and derives current state by pure replay. Standard library only.
"""
from __future__ import annotations

import argparse
import fcntl
import importlib.util
import json
import os
import re
import secrets
import sys
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

SCHEMA = "commitments.v1"
KINDS = ("task", "rule")
STATUSES = ("open", "unverified", "done", "superseded")
MAX_TEXT_CHARS = 400
MAX_TEXT_LINES = 3
DEFAULT_LANE = "default"
_STATUS_ROW = re.compile(r"^\| (\w+) \| (\w+) \| ([^|]*) \| ([^|]*) \| ([^|]*) \|")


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


def _parse_events_lines(text: str) -> tuple[list[dict[str, Any]], list[str]]:
    events: list[dict[str, Any]] = []
    warnings: list[str] = []
    for lineno, raw in enumerate(text.splitlines(), start=1):
        if not raw.strip():
            continue
        try:
            item = json.loads(raw)
        except json.JSONDecodeError as exc:
            warnings.append(f"commitments: skipping malformed event line {lineno}: {exc}")
            continue
        if not isinstance(item, dict) or not isinstance(item.get("op"), str):
            warnings.append(f"commitments: skipping invalid event line {lineno}: missing 'op'")
            continue
        events.append(item)
    return events, warnings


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

    for ev in events:
        op = ev.get("op")
        if op == "add":
            req_id = ev["id"]
            kind = ev["kind"]
            lane = ev.get("lane") if kind == "task" else None
            req: dict[str, Any] = {
                "id": req_id,
                "kind": kind,
                "text": ev["text"],
                "origins": list(ev.get("origins") or []),
                "lane": lane,
                "position": None,
                "done_criterion": ev.get("done_criterion", "") if kind == "task" else None,
                "specs": list(ev.get("specs") or []),
                "status": "open",
                "created_at": ev.get("ts", ""),
                "proof": None,
                "done_at": None,
                "superseded_by": None,
                "superseded_reason": None,
                "reopen_reason": None,
            }
            requirements[req_id] = req
            if kind == "task":
                lane_key = lane or DEFAULT_LANE
                req["lane"] = lane_key
                lane_list = lanes.setdefault(lane_key, [])
                after = ev.get("after")
                if after and after in lane_list:
                    lane_list.insert(lane_list.index(after) + 1, req_id)
                else:
                    lane_list.append(req_id)

        elif op == "done":
            req = requirements.get(ev.get("id", ""))
            if req and req["kind"] == "task" and req["status"] in ("open", "unverified"):
                req["status"] = "done"
                req["proof"] = dict(ev.get("proof") or {})
                req["done_at"] = ev.get("ts")

        elif op == "reopen":
            req = requirements.get(ev.get("id", ""))
            if req and req["kind"] == "task" and req["status"] in ("done", "unverified"):
                req["status"] = "open"
                req["reopen_reason"] = ev.get("reason", "")

        elif op == "unverify":
            req = requirements.get(ev.get("id", ""))
            if req and req["kind"] == "task" and req["status"] == "done":
                req["status"] = "unverified"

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
                lane_list = lanes.setdefault(target_lane, [])
                after = ev.get("after")
                if after and after in lane_list:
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
            if did:
                intakes[did] = {
                    "directive_id": did,
                    "points": list(ev.get("points") or []),
                    "ts": ev.get("ts", ""),
                }

    for lane_ids in lanes.values():
        for idx, req_id in enumerate(lane_ids, start=1):
            requirements[req_id]["position"] = idx

    return {"requirements": requirements, "lanes": lanes, "intakes": intakes}


def load_state(control: Path) -> tuple[dict[str, Any], list[str]]:
    events, warnings = read_events(control)
    return replay(events), warnings


def _locked_mutate(
    control: Path,
    fn: Callable[[dict[str, Any]], list[dict[str, Any]]],
) -> tuple[list[dict[str, Any]], list[str]]:
    path = events_path(control)
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a+", encoding="utf-8") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        try:
            handle.seek(0)
            events, warnings = _parse_events_lines(handle.read())
            state = replay(events)
            new_events = fn(state)
            if new_events:
                payload = "".join(
                    json.dumps(ev, ensure_ascii=False, sort_keys=True) + "\n"
                    for ev in new_events
                )
                handle.seek(0, os.SEEK_END)
                handle.write(payload)
                handle.flush()
                os.fsync(handle.fileno())
            return new_events, warnings
        finally:
            fcntl.flock(handle, fcntl.LOCK_UN)


def _validate_text(text: str) -> str:
    cleaned = text.strip()
    if not cleaned:
        raise ValueError("requirement text must not be empty")
    if len(cleaned) > MAX_TEXT_CHARS:
        raise ValueError(f"requirement text exceeds {MAX_TEXT_CHARS} characters ({len(cleaned)})")
    if len(cleaned.splitlines()) > MAX_TEXT_LINES:
        raise ValueError(f"requirement text exceeds {MAX_TEXT_LINES} lines")
    if hit := devctx.find_secret(cleaned):
        raise ValueError(f"requirement text matches a secret pattern ({hit}); refusing to store")
    return cleaned


def _validate_origins(origins: list[str]) -> list[str]:
    clean = list(dict.fromkeys(o.strip() for o in origins if isinstance(o, str) and o.strip()))
    if not clean:
        raise ValueError("at least one origin directive/decision id is required")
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
    ts: str,
    reserved_ids: set[str] | None = None,
) -> dict[str, Any]:
    if kind not in KINDS:
        raise ValueError(f"kind must be one of {KINDS}, got {kind!r}")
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
        target_lane = (lane or DEFAULT_LANE).strip() or DEFAULT_LANE
        if after:
            target = state["requirements"].get(after)
            if not target or target["kind"] != "task" or target["status"] == "superseded":
                raise ValueError(f"--after target {after!r} is not a live task")
            if target.get("lane") != target_lane:
                raise ValueError(f"--after target {after!r} is in lane {target.get('lane')!r}, not {target_lane!r}")
        ev["lane"] = target_lane
        if after:
            ev["after"] = after
        ev["done_criterion"] = (done_criterion or "").strip()
    elif lane:
        raise ValueError("rules do not sit in lanes (--lane is only for tasks)")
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
    now: datetime | None = None,
) -> tuple[dict[str, Any], list[str]]:
    ts = iso(now or now_utc())

    def _op(state: dict[str, Any]) -> list[dict[str, Any]]:
        return [_build_add_event(
            state, kind=kind, text=text, origins=origins, lane=lane,
            after=after, done_criterion=done_criterion, specs=specs, ts=ts,
        )]

    events, warnings = _locked_mutate(control, _op)
    return events[0], warnings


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
            declared_points = [str(p).strip() for p in raw_points]
    elif isinstance(intake_data, list):
        entries = intake_data
    else:
        raise ValueError("intake JSON must be a list of entries or an object with 'entries'")

    if not isinstance(entries, list):
        raise ValueError("intake entries must be a list")
    if declared_points is None:
        raise ValueError("intake requires declared points (--points or 'declared_points' in JSON)")

    declared_set = {p.strip() for p in declared_points if str(p).strip()}
    if not declared_set:
        raise ValueError("declared points set must not be empty")

    entry_points: list[str] = []
    for idx, entry in enumerate(entries):
        if not isinstance(entry, dict):
            raise ValueError(f"intake entry {idx} must be an object")
        pt = str(entry.get("point", "")).strip()
        if not pt:
            raise ValueError(f"intake entry {idx} is missing 'point'")
        if pt in entry_points:
            raise ValueError(f"duplicate point {pt!r} in intake")
        entry_points.append(pt)

    if set(entry_points) != declared_set:
        missing = sorted(declared_set - set(entry_points))
        extra = sorted(set(entry_points) - declared_set)
        raise ValueError(f"intake points mismatch (missing={missing}, extra={extra})")

    ts = iso(now or now_utc())

    def _op(state: dict[str, Any]) -> list[dict[str, Any]]:
        reqs = state["requirements"]
        pending_events: list[dict[str, Any]] = []
        reserved: set[str] = set()

        def _is_live(rid: str) -> bool:
            return rid in reqs and reqs[rid]["status"] != "superseded"

        for entry in entries:
            link = entry.get("link")
            pt = str(entry["point"]).strip()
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
                reason = str(entry.get("reason", "")).strip()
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

        pending_events.append({
            "schema": SCHEMA,
            "op": "intake",
            "directive_id": did,
            "points": sorted(declared_set),
            "ts": ts,
        })
        return pending_events

    return _locked_mutate(control, _op)


def mark_done(
    control: Path,
    req_id: str,
    *,
    pr: int | None = None,
    test_ref: str | None = None,
    guard: str,
    gh: Callable[[list[str]], Any] | None = None,
    now: datetime | None = None,
) -> tuple[dict[str, Any], list[str]]:
    guard_clean = (guard or "").strip()
    if not guard_clean:
        raise ValueError("done requires a non-empty --guard reference")
    if pr is None and not (test_ref and test_ref.strip()):
        raise ValueError("done requires either --pr N (merged) or --test <test-id>")

    proof: dict[str, Any] = {"guard": guard_clean}
    if pr is not None:
        gh_fn = gh or devctx.real_gh
        try:
            pr_data = gh_fn(["pr", "view", str(pr), "--json", "number,state,mergedAt,headRefOid"])
        except Exception as exc:
            raise ValueError(f"PR #{pr} lookup failed: {exc}") from exc
        if not isinstance(pr_data, dict) or pr_data.get("state") != "MERGED":
            state_str = pr_data.get("state") if isinstance(pr_data, dict) else "unknown"
            raise ValueError(f"PR #{pr} is not MERGED (state={state_str!r})")
        proof["pr"] = pr
        proof["pr_state"] = "MERGED"
    if test_ref and test_ref.strip():
        proof["test"] = test_ref.strip()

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
    clean_reason = (reason or "").strip()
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
    clean_reason = (reason or "").strip()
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
    target_lane = (lane or "").strip()
    if not target_lane:
        raise ValueError("move requires a non-empty --lane")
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
    if not repo:
        return {}
    status_file = repo / "docs" / "specs" / "STATUS.md"
    if not status_file.exists():
        return {}
    statuses: dict[str, str] = {}
    for line in status_file.read_text(encoding="utf-8", errors="replace").splitlines():
        match = _STATUS_ROW.match(line)
        if match and match.group(1) != "Spec":
            statuses[match.group(1).strip()] = match.group(2).strip()
    return statuses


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
    p_add.add_argument("--json", action="store_true")

    p_int = sub.add_parser("intake", help="record a directive intake from a JSON file")
    p_int.add_argument("directive_id")
    p_int.add_argument("intake_file", type=Path)
    p_int.add_argument("--points", action="append", default=[], help="declared directive points (comma-separated or repeatable)")
    p_int.add_argument("--json", action="store_true")

    p_next = sub.add_parser("next", help="show next open tasks in lane order")
    p_next.add_argument("--lane")
    p_next.add_argument("--limit", type=int, default=10)
    p_next.add_argument("--json", action="store_true")

    p_done = sub.add_parser("done", help="mark a task done with proof")
    p_done.add_argument("req_id")
    p_done.add_argument("--pr", type=int)
    p_done.add_argument("--test", dest="test_ref")
    p_done.add_argument("--guard", required=True)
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
    repo = args.repo or Path(__file__).resolve().parents[1]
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
            )
            print(json.dumps(ev, indent=1, ensure_ascii=False) if args.json else ev["id"])

        elif args.action == "intake":
            raw = json.loads(args.intake_file.read_text(encoding="utf-8"))
            pts = _split_csv_flags(args.points) or None
            evs, warnings = intake_directive(control, args.directive_id, raw, declared_points=pts)
            print(json.dumps(evs, indent=1, ensure_ascii=False) if args.json else f"recorded {len(evs)} events")

        elif args.action == "next":
            state, warnings = load_state(control)
            spec_statuses = read_spec_statuses(repo)
            lanes = [args.lane] if args.lane else sorted(state["lanes"])
            items: list[dict[str, Any]] = []
            for lane_name in lanes:
                for rid in state["lanes"].get(lane_name, []):
                    req = state["requirements"][rid]
                    if req["status"] == "open":
                        items.append(enrich_with_specs(req, spec_statuses))
                        if args.limit and len(items) >= args.limit and args.lane:
                            break
                if args.limit and not args.lane:
                    pass
            if args.limit:
                items = items[: args.limit]
            if args.json:
                print(json.dumps(items, indent=1, ensure_ascii=False))
            else:
                for req in items:
                    print(format_req_line(req))

        elif args.action == "done":
            ev, warnings = mark_done(
                control, args.req_id, pr=args.pr, test_ref=args.test_ref, guard=args.guard,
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

    except (ValueError, json.JSONDecodeError, OSError) as exc:
        print(f"commitments: {exc}", file=sys.stderr)
        return 2
    finally:
        for w in warnings:
            print(w, file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

"""Strictly read-only JarvisOS development, supervisor, quota, and runtime health tool."""
from __future__ import annotations

import json
import re
import subprocess
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from app.modules.ai.agent_contracts import StructuredToolCall
from app.modules.coding import activity, control_room, provider_quota, relay_monitor

_SPEC_ID_RE = re.compile(r"^[0-9]{1,4}[a-z]?$", re.ASCII)

_ALLOWED_OPS = frozenset({
    "specs",
    "spec_text",
    "recent_work",
    "plan",
    "supervisor",
    "activity",
    "directives",
    "quotas",
    "runtime_health",
})

_OP_ALLOWED_KEYS = {
    "specs": {"op", "spec_id", "status", "limit"},
    "spec_text": {"op", "spec_id"},
    "recent_work": {"op", "limit"},
    "plan": {"op"},
    "supervisor": {"op", "days"},
    "activity": {"op", "key"},
    "directives": {"op", "limit", "offset"},
    "quotas": {"op"},
    "runtime_health": {"op"},
}

_OP_LIMIT_BOUNDS = {
    "specs": (1, 500),
    "recent_work": (1, 500),
    "directives": (1, 500),
}


def _repo_root() -> Path:
    return relay_monitor.relay_repo()


def _control_root() -> Path:
    return relay_monitor.control_root()


def _scrub_value(val: Any, home_str: str) -> Any:
    if isinstance(val, str):
        if home_str and home_str in val:
            val = val.replace(home_str, "~")
        val = re.sub(r"/home/[a-zA-Z0-9._-]+", "~", val)
        val = re.sub(
            r"(sk-[A-Za-z0-9_-]{20,}|gh[pousr]_[A-Za-z0-9]{20,}|AIza[0-9A-Za-z_-]{20,}|Bearer\s+[A-Za-z0-9_.-]+)",
            "[REDACTED_SECRET]",
            val,
        )
        return val
    if isinstance(val, list):
        return [_scrub_value(item, home_str) for item in val]
    if isinstance(val, dict):
        scrubbed: dict[str, Any] = {}
        for k, v in val.items():
            k_lower = str(k).lower()
            if any(secret_key in k_lower for secret_key in ("token", "api_key", "secret", "password", "credential")):
                continue
            scrubbed[str(k)] = _scrub_value(v, home_str)
        return scrubbed
    return val


def _handle_specs(args: dict[str, Any], repo_root: Path) -> dict[str, Any]:
    limit = args.get("limit", 20)
    spec_id_filter = args.get("spec_id")
    status_filter = args.get("status")

    status_path = repo_root / "docs" / "specs" / "STATUS.md"
    registry: dict[str, control_room.RegistryRow] = {}
    if status_path.is_file():
        try:
            registry, _ = control_room.parse_registry(
                status_path.read_text(encoding="utf-8", errors="replace"),
            )
        except Exception:
            registry = {}

    rows = list(registry.values())
    if spec_id_filter is not None:
        rows = [r for r in rows if r.spec_id == spec_id_filter]
    if status_filter is not None:
        rows = [r for r in rows if r.status == status_filter]

    total = len(rows)
    sliced = rows[:limit]
    specs_list = [
        {
            "spec_id": r.spec_id,
            "status": r.status,
            "name": r.name,
            "depends_on": list(r.depends_on),
            "pr_numbers": list(r.implementation_prs),
            "description": r.description,
        }
        for r in sliced
    ]
    return {
        "op": "specs",
        "total": total,
        "count": len(specs_list),
        "specs": specs_list,
    }


def _handle_spec_text(spec_id: str, repo_root: Path, default_error: str) -> tuple[dict[str, Any] | None, str]:
    specs_dir = (repo_root / "docs" / "specs").resolve()
    if not specs_dir.is_dir():
        return {
            "op": "spec_text",
            "spec_id": spec_id,
            "filename": None,
            "truncated": False,
            "content": "",
        }, default_error

    candidates = sorted(specs_dir.glob(f"{spec_id}-*.md"))
    if not candidates:
        return {
            "op": "spec_text",
            "spec_id": spec_id,
            "filename": None,
            "truncated": False,
            "content": "",
        }, default_error

    target_file = candidates[0]
    resolved = target_file.resolve()
    if not (resolved.is_relative_to(specs_dir) and resolved.is_file()):
        return None, "invalid_arguments"

    raw_text = target_file.read_text(encoding="utf-8", errors="replace")
    truncated = False
    content = raw_text

    return {
        "op": "spec_text",
        "spec_id": spec_id,
        "filename": target_file.name,
        "truncated": truncated,
        "content": content,
    }, default_error


def _handle_recent_work(args: dict[str, Any], repo_root: Path) -> dict[str, Any]:
    limit = args.get("limit", 15)
    items: list[dict[str, Any]] = []

    for branch in ("main", "master"):
        try:
            proj = control_room.ControlRoomProjection(root=repo_root)
            res = proj.project(branch)
            recent = res.get("recent_work")
            if isinstance(recent, dict) and recent.get("status") == "available":
                raw_items = recent.get("items")
                if isinstance(raw_items, list):
                    items = [dict(it) for it in raw_items if isinstance(it, dict)]
                    break
        except Exception:
            pass

    if not items:
        try:
            registry: dict[str, control_room.RegistryRow] = {}
            status_path = repo_root / "docs" / "specs" / "STATUS.md"
            if status_path.is_file():
                registry, _ = control_room.parse_registry(
                    status_path.read_text(encoding="utf-8", errors="replace"),
                )
            proc = subprocess.run(
                [
                    "git", "log", "--first-parent", f"--max-count={3 * limit}",
                    "--format=%H%x00%cI%x00%s", "HEAD", "--",
                ],
                cwd=repo_root,
                capture_output=True,
                text=True,
                timeout=4,
                check=False,
            )
            if proc.returncode == 0 and proc.stdout:
                resolver = control_room.spec_resolver_for_ref(repo_root)
                parsed_items, _ = control_room.recent_work_items(proc.stdout, registry, resolver)
                items = [dict(it) for it in parsed_items if isinstance(it, dict)]
        except Exception:
            pass

    sliced = items[:limit]
    return {
        "op": "recent_work",
        "count": len(sliced),
        "items": sliced,
    }


def _handle_plan(repo_root: Path) -> dict[str, Any]:
    control_dir = _control_root()
    plan_path = control_dir / "plan.json"

    registry: dict[str, control_room.RegistryRow] = {}
    status_path = repo_root / "docs" / "specs" / "STATUS.md"
    if status_path.is_file():
        try:
            registry, _ = control_room.parse_registry(
                status_path.read_text(encoding="utf-8", errors="replace"),
            )
        except Exception:
            registry = {}

    plan_text: str | None = None
    if plan_path.is_symlink() and not plan_path.resolve().is_relative_to(control_dir.resolve()):
        plan_data: dict[str, Any] = {"status": "invalid"}
        warnings = ["plan_invalid"]
    elif plan_path.is_file():
        try:
            raw = plan_path.read_bytes()
            plan_text = raw.decode("utf-8", errors="replace")
            res, warnings = control_room.plan_projection(
                plan_text,
                registry,
                control_room.spec_resolver_for_ref(repo_root),
            )
            plan_data = dict(res)
        except Exception:
            plan_data = {"status": "invalid"}
            warnings = ["plan_invalid"]
    else:
        res, warnings = control_room.plan_projection(
            None,
            registry,
            control_room.spec_resolver_for_ref(repo_root),
        )
        plan_data = dict(res)

    return {
        "op": "plan",
        "plan": plan_data,
        "warnings": warnings,
        **plan_data,
    }


def _ledger_path(repo_root: Path) -> Path | None:
    candidates = [repo_root / ".agent-relay" / "devctx" / "ledger.jsonl", _control_root() / "ledger.jsonl",
                  _control_root().parent / "ledger.jsonl"]
    return next((p for p in candidates if p.is_file()), None)


_DAY_NOTES, _DAY_NOTE_CHARS, _DAY_MERGES = 7, 420, 40
_ENDED_ROWS = 12
_TURN_PAGES = 20
_REASONS = {"maintainer_stop": "paused by the user"}
_JOB_ID_RE = re.compile(r"\s?\b[jm]-\d{8}T\d{6}Z-[0-9a-f]{6}\b")


def _supervisor_days(days: int, repo_root: Path) -> list[dict[str, Any]]:
    """Day by day, the newest first: what was merged, what the supervisor wrote down for its next cycle, what it asked."""
    home_str = str(Path.home())
    zone = ZoneInfo("Europe/Rome")
    since = (datetime.now(zone) - timedelta(days=days - 1)).replace(hour=0, minute=0, second=0, microsecond=0)
    by_day: dict[str, dict[str, Any]] = {
        (since + timedelta(days=back)).strftime("%Y-%m-%d"): {"merged": [], "notes": [], "asked": []}
        for back in range(days - 1, -1, -1)}
    try:
        log = subprocess.run(["git", "log", "--first-parent", f"--since={since.isoformat()}", "--format=%cI%x00%s", "HEAD", "--"],
                             cwd=repo_root, capture_output=True, text=True, timeout=6, check=False).stdout
    except (OSError, subprocess.SubprocessError):
        log = ""
    for line in log.splitlines():
        at, _, subject = line.partition("\0")
        day = by_day.get(datetime.fromisoformat(at).astimezone(zone).strftime("%Y-%m-%d")) if subject else None
        if day is not None:
            day["merged"].append(str(_scrub_value(subject, home_str)))
    ledger = _ledger_path(repo_root)
    kinds = {"note": "notes", "blocker": "asked", "question": "asked"}
    for line in ledger.read_text(encoding="utf-8", errors="replace").splitlines() if ledger is not None else ():
        try:
            entry = json.loads(line)
            place = kinds.get(entry.get("kind"))
            moment = datetime.fromisoformat(str(entry["ts"]).replace("Z", "+00:00")).astimezone(zone)
        except (ValueError, KeyError, AttributeError, TypeError):
            continue
        day = by_day.get(moment.strftime("%Y-%m-%d"))
        text = str(entry.get("text") or "")
        if place is not None and day is not None and not text.startswith("relay-continuity:"):  # the machinery's own rows
            text = _JOB_ID_RE.sub("", str(_scrub_value(text, home_str)))
            day[place].append(f"{moment:%H:%M} {text}")
    told = []
    for date, day in by_day.items():
        notes = day["notes"]
        if len(notes) > _DAY_NOTES:  # spread over the day, the last one always
            notes = [notes[round(k * (len(notes) - 1) / (_DAY_NOTES - 1))] for k in range(_DAY_NOTES)]
        told.append({"day": date, "merged_count": len(day["merged"]), "merged": day["merged"][:_DAY_MERGES],
                     "notes_count": len(day["notes"]), "notes": notes, "asked": day["asked"][-3:]})
    return told


def _ago(value: Any) -> str | None:
    try:
        minutes = int((datetime.now(UTC) - datetime.fromisoformat(str(value).replace("Z", "+00:00"))).total_seconds() // 60)
    except (ValueError, TypeError):
        return None
    return f"{minutes // 60} h {minutes % 60} min" if minutes >= 60 else f"{max(0, minutes)} min"


def _supervisor_now(snap: dict[str, Any], repo_root: Path) -> dict[str, Any]:
    """What it is doing, in its own words: its terminal, which this gave before, took ten more readings to understand."""
    told: dict[str, Any] = {"state": snap.get("state"), "reason": _REASONS.get(str(snap.get("reason")), snap.get("reason"))}
    if snap.get("wait_kind"):
        told["waiting_for"] = {"what": snap["wait_kind"], "since_ago": _ago(snap.get("waiting_since")), "until": snap.get("wait_until")}
    workers = [row for row in snap.get("workers") or [] if isinstance(row, dict)]
    told["running_now"] = [{"what": row.get("label"), "spec": row.get("spec"),
                            "kind": "long calculation, goes on during a pause" if row.get("calculation") else "worker",
                            "running_for": _ago(row.get("started_at"))} for row in workers]
    if isinstance(turn := snap.get("turn"), dict):
        words = [str(turn[key]) for key in ("reason", "next_step") if turn.get(key)]
        told["last_report"] = {"ago": _ago(turn.get("at")), "text": " ".join(dict.fromkeys(words))}
    if snap.get("state") not in ("paused", "stopped"):
        try:
            said: list[str] = []
            cursor: str | None = None
            for _page in range(_TURN_PAGES):  # from the start of its turn to now
                page = relay_monitor.timeline(cursor, start="turn", limit=200)
                said += [str(item.get("text")) for item in page.get("items") or []
                         if isinstance(item, dict) and item.get("kind") == "message"]
                cursor = page.get("cursor")
                if not page.get("more"):
                    break
            told["said_last"] = [str(_scrub_value(text, str(Path.home()))) for text in said[-4:]]
        except Exception:  # a view of its terminal: without it the rest still tells
            told["said_last"] = []
    plan = _scrub_value(_handle_plan(repo_root)["plan"], str(Path.home()))
    told["plan"] = {"goal": plan.get("goal"), "updated_ago": _ago(plan.get("updated_at")),
                    "open_steps": [{"state": step.get("state"), "title": step.get("title"), "note": str(step.get("note") or "")}
                                   for step in plan.get("steps") or [] if isinstance(step, dict) and step.get("state") != "done"]}
    told.update({key: snap[key] for key in ("open_questions", "problems", "launch_error") if snap.get(key)})
    return told


def _told_row(row: activity.ActivityRow) -> dict[str, Any]:
    progress = row.progress
    told = {
        "what": row.title, "by": row.runner, "state": row.state_word, "step": row.step,
        "outcome": row.outcome if row.outcome != row.state_word else None,
        "progress": f"{progress.done:g} of {progress.total:g} {progress.unit}" if progress else None,
        "started": _ago(row.started_at), "ended": _ago(row.ended_at), "key": row.key,
    }
    return {name: f"{value} ago" if name in ("started", "ended") else value for name, value in told.items() if value is not None}


def _handle_activity(args: dict[str, Any]) -> dict[str, Any]:
    """Everything Jarvis runs, waits for or has just ended, as the user sees it in "Attività".

    Each source describes itself there once, for the screen: a new solver listed there is told here too, to any model."""
    if key := args.get("key"):
        found = activity.detail(str(key)).model_dump(exclude_none=True)
        if found["state"] == "ok" and not found["lines"]:
            found["lines"] = "its log is still empty"
        return {"op": "activity", "key": key, **found}
    seen = activity.read()
    ended: dict[tuple[str, str], dict[str, Any]] = {}
    rows = [*seen.rows, *seen.downloads]
    for row in rows:  # the newest first: the same thing again is counted, not repeated
        if row.state not in ("done", "failed"):
            continue
        if (same := ended.get((row.title, row.state_word))) is not None:
            same["times"] = same.get("times", 1) + 1
        else:
            ended[(row.title, row.state_word)] = _told_row(row)
    told = list(ended.values())
    return {
        "op": "activity",
        "running": [_told_row(row) for row in rows if row.state == "running"] or "nothing is running",
        "waiting": [{"what": wait.title, "who": wait.who, "needs": wait.needs, **({"until": wait.until} if wait.until else {}),
                     **({"note": wait.note} if wait.note else {})}
                    for wait in seen.waits] or "nothing is waiting",
        **({"other": other} if (other := [_told_row(row) for row in rows if row.state == "unknown"]) else {}),
        "just_ended": told[:_ENDED_ROWS] or "nothing ended lately",
        **({"older_not_shown": len(told) - _ENDED_ROWS} if len(told) > _ENDED_ROWS else {}),
        **({"not_readable_now": bad} if (bad := [group.title for group in seen.groups if group.state != "ok"]) else {}),
        "next": "op=activity with a key gives the last lines of a registered calculation (key job:…).",
    }


def _handle_supervisor(args: dict[str, Any], repo_root: Path) -> dict[str, Any]:
    home_str = str(Path.home())
    try:
        snap = relay_monitor.recent_snapshot()
    except Exception as exc:
        snap = {"state": "unknown", "reason": f"snapshot_error:{type(exc).__name__}"}
    scrubbed = _scrub_value(snap, home_str)
    if "days" in args:
        now = {key: scrubbed.get(key) for key in ("state", "reason", "open_questions", "problems") if scrubbed.get(key)}
        now["working_on"] = [str(row.get("label")) for row in scrubbed.get("workers") or [] if isinstance(row, dict)]
        return {"op": "supervisor", "now": now, "days": _supervisor_days(args["days"], repo_root),
                "note": "Titles of merged changes and the supervisor's own notes: enough for a summary by theme."}
    return {"op": "supervisor", **_supervisor_now(scrubbed, repo_root)}


def _handle_directives(args: dict[str, Any], repo_root: Path) -> dict[str, Any]:
    limit = args.get("limit")
    offset = args.get("offset", 0)
    home_str = str(Path.home())

    ledger_path = _ledger_path(repo_root)

    directives: list[dict[str, Any]] = []
    notes: list[dict[str, Any]] = []
    items: list[dict[str, Any]] = []

    if ledger_path is not None:
        try:
            lines = ledger_path.read_text(encoding="utf-8", errors="replace").splitlines()
        except Exception:
            lines = []

        entries: list[dict[str, Any]] = []
        superseded: set[str] = set()
        for line in lines:
            if not line.strip():
                continue
            try:
                entry = json.loads(line)
                if isinstance(entry, dict) and "id" in entry and "kind" in entry:
                    entries.append(entry)
                    for sup in entry.get("supersedes") or []:
                        if isinstance(sup, str):
                            superseded.add(sup)
            except Exception:
                continue

        entries.reverse()
        for entry in entries:
            kind = entry.get("kind")
            entry_id = str(entry.get("id"))
            ts = entry.get("ts")
            status = entry.get("status")
            raw_text = entry.get("text", "")
            scrubbed_text = _scrub_value(raw_text, home_str)

            if kind == "directive":
                if entry_id not in superseded:
                    directive_dict = entry.get("directive")
                    source = directive_dict.get("source") if isinstance(directive_dict, dict) else None
                    scrubbed_source = _scrub_value(source, home_str)
                    summary = {
                        "id": entry_id,
                        "kind": "directive",
                        "ts": ts,
                        "status": status or "accepted",
                        "text": scrubbed_text,
                        "source": scrubbed_source,
                    }
                    directives.append(summary)
                    items.append(summary)
            elif kind == "note":
                note_summary = {
                    "id": entry_id,
                    "kind": "note",
                    "ts": ts,
                    "status": status,
                    "text": scrubbed_text,
                }
                notes.append(note_summary)
                items.append(note_summary)

    total_items = len(items)
    paged_items = items[offset:] if limit is None else items[offset:offset + limit]
    paged_directives = directives[offset:] if limit is None else directives[offset:offset + limit]
    paged_notes = notes[offset:] if limit is None else notes[offset:offset + limit]
    next_offset = offset + len(paged_items)
    has_more = next_offset < total_items
    return {
        "op": "directives",
        "total": total_items,
        "offset": offset,
        "has_more": has_more,
        "next_offset": next_offset if has_more else None,
        "count": len(paged_items),
        "directives": paged_directives,
        "notes": paged_notes,
        "items": paged_items,
    }


def _handle_quotas() -> dict[str, Any]:
    home_str = str(Path.home())
    readings = provider_quota.read_all(refresh=False)
    normalized = provider_quota.normalize(readings, datetime.now(UTC))
    scrubbed_quotas = _scrub_value(normalized, home_str)

    control_dir = _control_root()
    candidates = [
        control_dir / "temp-pools.json",
        control_dir.parent / "temp-pools.json",
    ]
    pools_file = next((p for p in candidates if p.is_file()), None)
    free_pools: list[dict[str, Any]] = []
    if pools_file is not None:
        try:
            data = json.loads(pools_file.read_text(encoding="utf-8", errors="replace"))
            raw_pools = data.get("pools", []) if isinstance(data, dict) else []
            if isinstance(raw_pools, list):
                for pool in raw_pools:
                    if isinstance(pool, dict):
                        p_id = pool.get("id") or pool.get("name")
                        p_label = pool.get("label") or pool.get("name")
                        p_tier = pool.get("tier")
                        p_status = pool.get("status") or "admitted"
                        p_score = pool.get("index_score")
                        free_pools.append({
                            "id": str(p_id) if p_id is not None else "unknown",
                            "label": str(p_label) if p_label is not None else "unknown",
                            "tier": p_tier,
                            "status": str(p_status),
                            "index_score": p_score,
                        })
        except Exception:
            pass

    return {
        "op": "quotas",
        "quotas": scrubbed_quotas,
        "free_pools": free_pools,
    }


def _handle_runtime_health(call: StructuredToolCall, repo_root: Path) -> dict[str, Any]:
    local_ai: Any
    try:
        from app.modules.local_ai.runtime.status import get_local_ai_runtime_status

        status = get_local_ai_runtime_status()
        if not status or not status.get("ollama_reachable"):
            local_ai = "unavailable"
        else:
            local_ai = {
                "status": "running",
                "installed_models": status.get("installed_models", []),
                "loaded_models": status.get("loaded_models", []),
            }
    except Exception:
        local_ai = "unavailable"

    hermes: Any
    if call.session_ref is not None:
        hermes = {
            "status": "running",
            "generation": call.session_ref.generation,
            "upstream_revision": call.session_ref.upstream_revision,
            "profile_id": call.session_ref.profile_id,
        }
    else:
        hermes = "unavailable"

    repo_summary: Any
    try:
        proc = subprocess.run(
            ["git", "rev-parse", "HEAD"],
            cwd=repo_root,
            capture_output=True,
            text=True,
            timeout=4,
            check=False,
        )
        if proc.returncode == 0 and proc.stdout.strip():
            head_sha = proc.stdout.strip()
            branch_proc = subprocess.run(
                ["git", "rev-parse", "--abbrev-ref", "HEAD"],
                cwd=repo_root,
                capture_output=True,
                text=True,
                timeout=4,
                check=False,
            )
            branch = branch_proc.stdout.strip() if branch_proc.returncode == 0 else "unknown"
            repo_summary = {
                "status": "ok",
                "head_sha": head_sha,
                "branch": branch,
            }
        else:
            repo_summary = "unavailable"
    except Exception:
        repo_summary = "unavailable"

    return {
        "op": "runtime_health",
        "local_ai": local_ai,
        "hermes_supervisor": hermes,
        "repository": repo_summary,
    }


def dispatch_dev_read_tool(
    call: StructuredToolCall,
    workspace_id: str,
    default_error: str,
) -> tuple[dict[str, Any] | None, str]:
    """Execute a strictly read-only dev_read operation for Hermes."""
    if call.capability_id != "jarvis.dev_read":
        return None, "capability_denied"

    raw_args = dict(call.arguments)
    raw_args.pop("tool_name", None)
    raw_args.pop("grant_id", None)

    op = raw_args.get("op")
    if not isinstance(op, str) or op not in _ALLOWED_OPS:
        return None, "invalid_arguments"

    if op == "recent_work" and "days" in raw_args:
        op = "supervisor"  # work over some days is told there, day by day: asked here, the days were lost without a word

    # Nothing here can change anything: what a view does not take is left out, and too large a number becomes the largest.
    raw_args = {name: value for name, value in raw_args.items() if name in _OP_ALLOWED_KEYS[op]}

    if "offset" in raw_args:
        offset = raw_args["offset"]
        if isinstance(offset, bool) or not isinstance(offset, int) or offset < 0:
            return None, "invalid_arguments"

    if "limit" in raw_args:
        limit = raw_args["limit"]
        if isinstance(limit, bool) or not isinstance(limit, int):
            return None, "invalid_arguments"
        if op == "directives":
            if limit < 1:
                return None, "invalid_arguments"
        else:
            min_limit, max_limit = _OP_LIMIT_BOUNDS.get(op, (1, 30))
            raw_args["limit"] = min(max(limit, min_limit), max_limit)

    repo_root = _repo_root()

    if op == "specs":
        spec_id = raw_args.get("spec_id")
        if spec_id is not None and not isinstance(spec_id, str):
            return None, "invalid_arguments"
        status = raw_args.get("status")
        if status is not None and not isinstance(status, str):
            return None, "invalid_arguments"
        return _handle_specs(raw_args, repo_root), default_error

    if op == "spec_text":
        spec_id = raw_args.get("spec_id")
        if not isinstance(spec_id, str) or not _SPEC_ID_RE.fullmatch(spec_id):
            return None, "invalid_arguments"
        return _handle_spec_text(spec_id, repo_root, default_error)

    if op == "recent_work":
        return _handle_recent_work(raw_args, repo_root), default_error

    if op == "plan":
        return _handle_plan(repo_root), default_error

    if op == "activity":
        key = raw_args.get("key", "")
        if not isinstance(key, str) or len(key) > 160:
            return None, "invalid_arguments"
        return _scrub_value(_handle_activity(raw_args), str(Path.home())), default_error

    if op == "supervisor":
        days = raw_args.get("days", 1)
        if isinstance(days, bool) or not isinstance(days, int):
            return None, "invalid_arguments"
        if "days" in raw_args:
            raw_args["days"] = min(max(days, 1), 60)
        return _handle_supervisor(raw_args, repo_root), default_error

    if op == "directives":
        return _handle_directives(raw_args, repo_root), default_error

    if op == "quotas":
        return _handle_quotas(), default_error

    if op == "runtime_health":
        return _handle_runtime_health(call, repo_root), default_error

    return None, "invalid_arguments"

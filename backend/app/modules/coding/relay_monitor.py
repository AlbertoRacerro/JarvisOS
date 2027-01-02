"""Bounded Relay snapshot and timeline (spec 206), supervisor controls and answers (spec 240)."""

from __future__ import annotations

import importlib.util
import json
import os
import re
import subprocess
import sys
import threading
import time
from datetime import UTC, datetime
from pathlib import Path
from types import ModuleType
from typing import Any, Literal

from app.modules.coding.shared_reading import SharedReading
from app.modules.local_ai.runtime.host_start import check_receipt, write_service_control_request

REPO_ROOT = Path(__file__).resolve().parents[4]
SCRIPTS_DIR = REPO_ROOT / "scripts"
MAX_PAYLOAD_BYTES = 512_000
DELIVERED_SHOWN = 5
MISSION_OWNER_UNIT = "jarvisos-mission-owner.service"
START_REQUEST_FILE = "START_REQUEST"
START_PENDING_TTL_SECONDS = 120
START_OK_COOLDOWN_SECONDS = 15

_observe: ModuleType | None = None
_observe_lock = threading.Lock()


def observe() -> ModuleType:
    """The spec 205 adapter, loaded once under the module names its own tests use."""
    global _observe
    if _observe is not None:
        return _observe
    with _observe_lock:  # a page asks for several things at once: nobody may see the module half loaded
        if _observe is None:
            _observe = _load_observe()
    return _observe


def _load_observe() -> ModuleType:
    if "relay_continuity" not in sys.modules:
        spec = importlib.util.spec_from_file_location("relay_continuity", SCRIPTS_DIR / "relay_continuity.py")
        assert spec and spec.loader
        module = importlib.util.module_from_spec(spec)
        sys.modules["relay_continuity"] = module
        try:
            spec.loader.exec_module(module)
        except BaseException:
            del sys.modules["relay_continuity"]
            raise
    spec = importlib.util.spec_from_file_location("relay_observe", SCRIPTS_DIR / "relay_observe.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def control_root() -> Path:
    return Path(observe().rc.control_root())


def hostops_spool() -> Path | None:
    """Host-ops spool when configured or at the live control root, without touching live state in isolated tests."""
    env_spool = os.environ.get("JARVISOS_HOSTOPS_SPOOL")
    if env_spool is not None:
        path = Path(env_spool)
        return path if env_spool and path.is_dir() else None
    root = control_root()
    live_control = Path.home() / "jarvis-control" / "work" / "continuity"
    default_spool = observe().rc.host_ops.Paths(Path.home()).spool
    if root == live_control and default_spool.is_dir():
        return default_spool
    sibling = root.parent / "hostops"
    return sibling if sibling.is_dir() else None


def _pending_owner_start_in_spool(spool: Path) -> str | None:
    requests_dir = spool / "requests"
    if not requests_dir.is_dir():
        return None
    rc = observe().rc
    try:
        entries = sorted(requests_dir.iterdir())
    except OSError:
        return None
    for path in entries:
        if not rc.host_ops.REQUEST_NAME_RE.fullmatch(path.name):
            continue
        try:
            if path.stat().st_size > 65_536:
                continue
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not isinstance(data, dict):
            continue
        args = data.get("args")
        if (
            data.get("op") == "service.control"
            and isinstance(args, dict)
            and args.get("unit") == MISSION_OWNER_UNIT
            and args.get("action") == "start"
        ):
            return str(data.get("id") or path.stem)
    return None


def _read_start_marker(root: Path) -> dict[str, Any] | None:
    marker = root / START_REQUEST_FILE
    if not marker.is_file():
        return None
    try:
        data = json.loads(marker.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _owner_start_state(root: Path, spool: Path | None, now: datetime) -> tuple[bool, str | None]:
    if spool is not None and _pending_owner_start_in_spool(spool) is not None:
        return True, None
    marker = _read_start_marker(root)
    if marker is None:
        return False, None
    req_id = marker.get("id")
    req_at = observe().rc.parse_ts(marker.get("at"))
    if spool is not None and isinstance(req_id, str):
        receipt = check_receipt(spool, req_id)
        if receipt is not None:
            outcome, _ = receipt
            if outcome == "ok":
                if req_at is not None and 0 <= (now - req_at).total_seconds() < START_OK_COOLDOWN_SECONDS:
                    return True, None
                return False, None
            if outcome in ("refused", "failed", "timeout", "cancelled"):
                return False, outcome
            return False, "failed"
    if req_at is not None and 0 <= (now - req_at).total_seconds() < START_PENDING_TTL_SECONDS:
        return True, None
    return False, None


def _acquire_control_lock(root: Path, wait: float = 2.0) -> Any:
    lock = observe().rc.Lock(root / "control.lock")
    deadline = time.monotonic() + wait
    while not lock.acquire():
        if time.monotonic() >= deadline:
            return None
        time.sleep(0.05)
    return lock


def relay_repo() -> Path:
    """The main checkout, whose ``.agent-relay`` tree Relay writes, even when this backend runs in a worktree."""
    override = observe().os.environ.get("JARVIS_RELAY_REPO")
    if override:
        return Path(override)
    try:
        out = subprocess.run(
            ["git", "rev-parse", "--path-format=absolute", "--git-common-dir"],
            cwd=REPO_ROOT, capture_output=True, text=True, timeout=4, check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return REPO_ROOT
    common = out.stdout.strip()
    return Path(common).parent if out.returncode == 0 and common else REPO_ROOT


def _checked(payload: dict[str, Any], *, snapshot_paths: bool = False) -> dict[str, Any]:
    text = json.dumps(payload, ensure_ascii=False)
    if observe().devctx.find_secret(text):
        return {"state": "refused", "reason": "secret_detected"}
    if snapshot_paths:
        def scrub(value: Any) -> Any:
            if isinstance(value, str):
                return observe()._redact(value, len(value) + 1, paths=True, lines=True)
            if isinstance(value, list):
                return [scrub(item) for item in value]
            if isinstance(value, dict):
                return {key: scrub(item) for key, item in value.items()}
            return value

        payload = scrub(payload)
        text = json.dumps(payload, ensure_ascii=False)
    if len(text.encode()) > MAX_PAYLOAD_BYTES:
        return {"state": "refused", "reason": "payload_too_large"}
    return payload


def snapshot(now: datetime | None = None) -> dict[str, Any]:
    """The owner's semantic state, or a truthful ``unknown`` with a reason when it cannot be read."""
    ro = observe()
    root = control_root()
    if not root.is_dir():
        return {"state": "unknown", "reason": "owner_state_missing"}
    now = now or datetime.now(UTC)
    try:
        snap = ro.snapshot(root, relay_repo(), now)
        found = ro.incidents(snap, now)
        workers = ro.workers(root, now)
    except Exception as exc:  # noqa: BLE001 - any unreadable owner state is reported, never raised
        return {"state": "unknown", "reason": f"owner_state_unreadable:{type(exc).__name__}"}
    delivered = sorted(snap.get("delivered") or [], key=lambda d: d.get("at") or "")[-DELIVERED_SHOWN:]
    start_pending, start_problem = (False, None) if snap.get("owner") is not False else _owner_start_state(
        root, hostops_spool(), now
    )
    return _checked(
        {**snap, "workers": workers, "launch_error": snap.get("launch_error"), "delivered": delivered, "incidents": sorted(found),
         "start_pending": start_pending, "start_problem": start_problem},
        snapshot_paths=True,
    )


_SHARED = SharedReading()


def recent_snapshot(now: datetime | None = None) -> dict[str, Any]:
    """The same state for whoever only shows it: one reading serves every page that asks meanwhile."""
    return _SHARED.get(str(control_root()), lambda: snapshot(now) if now else snapshot()) or {
        "state": "unknown", "reason": "owner_state_slow"}


def timeline(cursor: str | None, *, start: str = "turn", limit: int = 200) -> dict[str, Any]:
    """The next bounded page of the live turn's timeline after an opaque cursor. Raises ValueError on a cursor
    that is not one this endpoint issued."""
    ro = observe()
    root = control_root()
    if not root.is_dir():
        return {"state": "unknown", "reason": "owner_state_missing", "items": [], "cursor": cursor, "more": False}
    try:
        page = ro.timeline_page(root, relay_repo(), cursor, start=start, limit=limit)
    except ro.CursorInvalid:
        raise
    except Exception as exc:  # noqa: BLE001
        return {"state": "unknown", "reason": f"owner_state_unreadable:{type(exc).__name__}", "items": [],
                "cursor": cursor, "more": False}
    return _checked({"state": "ok", **page})


def control_supervisor(action: Literal["pause", "resume", "graceful_restart", "stop"], note: str | None = None,
                       confirm: bool = False) -> dict[str, Any]:
    ro = observe()
    note = (note or "").strip()
    if len(note) > 240:
        return {"state": "refused", "reason": "note_too_long"}
    if ro.devctx.find_secret(note):
        return {"state": "refused", "reason": "secret_detected"}
    rc, root, now = ro.rc, control_root(), datetime.now(UTC)
    if not root.is_dir():
        return {"state": "refused", "reason": "owner_state_missing"}
    if action not in ("pause", "resume", "graceful_restart", "stop"):
        return {"state": "refused", "reason": "action_invalid"}
    if action == "stop" and not confirm:
        return {"state": "refused", "reason": "confirmation_required"}
    control_lock = _acquire_control_lock(root)
    if control_lock is None:
        return {"state": "refused", "reason": "control_busy"}
    try:
        if action == "stop":
            store = rc.Store(root)
            store.root.mkdir(parents=True, exist_ok=True)
            store.stop_path.write_text(rc.iso(now) or "")
            (root / START_REQUEST_FILE).unlink(missing_ok=True)
            rc.missions_journal(root, {"event": "owner_stop_requested", "at": rc.iso(now), "source": "jarvis_ui"})
        elif action == "graceful_restart":
            alive = ro.owner_alive(root / "serve.lock")
            if alive is None:
                return {"state": "refused", "reason": "owner_liveness_unknown", "snapshot": snapshot(now=now)}
            store = rc.Store(root)
            store.root.mkdir(parents=True, exist_ok=True)
            if alive is True:
                if store.stop_path.exists():
                    store.stop_path.unlink(missing_ok=True)
                    rc.missions_journal(root, {"event": "owner_stop_cleared", "at": rc.iso(now), "source": "jarvis_ui"})
                (root / START_REQUEST_FILE).unlink(missing_ok=True)
                if not store.restart_path.exists():
                    store.restart_path.write_text(rc.iso(now) or "")
                    rc.missions_journal(
                        root, {"event": "owner_restart_requested", "at": rc.iso(now), "source": "jarvis_ui"}
                    )
            else:
                spool = hostops_spool()
                if spool is None:
                    return {"state": "refused", "reason": "hostops_spool_unavailable", "snapshot": snapshot(now=now)}
                start_pending, _ = _owner_start_state(root, spool, now)
                if start_pending:
                    return {"state": "refused", "reason": "start_already_requested", "snapshot": snapshot(now=now)}
                stop_existed = store.stop_path.exists()
                stop_content = store.stop_path.read_text(encoding="utf-8") if stop_existed else None
                if stop_existed:
                    store.stop_path.unlink(missing_ok=True)
                store.restart_path.unlink(missing_ok=True)
                try:
                    req_id = write_service_control_request(
                        spool, MISSION_OWNER_UNIT, "start", requester="jarvis_ui", now=now
                    )
                except OSError:
                    if stop_existed and stop_content is not None:
                        store.stop_path.write_text(stop_content, encoding="utf-8")
                    return {"state": "refused", "reason": "hostops_spool_unavailable", "snapshot": snapshot(now=now)}
                if stop_existed:
                    rc.missions_journal(root, {"event": "owner_stop_cleared", "at": rc.iso(now), "source": "jarvis_ui"})
                rc.write_json_atomic(root / START_REQUEST_FILE, {"id": req_id, "at": rc.iso(now)})
                rc.missions_journal(
                    root,
                    {"event": "owner_start_requested", "at": rc.iso(now), "request_id": req_id, "source": "jarvis_ui"},
                )
                receipt = check_receipt(spool, req_id)
                if receipt is not None and receipt[0] != "ok":
                    reason = "hostops_request_refused" if receipt[0] == "refused" else "hostops_request_failed"
                    return {"state": "refused", "reason": reason, "snapshot": snapshot(now=now)}
        else:
            lock = rc.roadmap_lock(root, wait=5.0)
            if lock is None:
                return {"state": "refused", "reason": "roadmap_busy"}
            try:
                road = rc.load_roadmap(root)
                if road and road.get("corrupt"):
                    return {"state": "refused", "reason": "roadmap_corrupt"}
                at = rc.iso(now)
                if action == "pause":
                    if not road or not road.get("enabled"):
                        return {"state": "refused", "reason": "roadmap_not_enabled"}
                    clean_note = note or "Paused from Jarvis UI"
                    road.update(paused="maintainer_stop", paused_at=at, note=clean_note)
                    rc.write_json_atomic(rc.roadmap_path(root), road)
                    rc.missions_journal(root, {"event": "roadmap_paused", "at": at, "reason": "maintainer_stop", "note": clean_note})
                else:
                    stop_existed = (root / "STOP").exists()
                    (root / "STOP").unlink(missing_ok=True)
                    resumed_roadmap = False
                    if road and road.get("enabled") and road.get("paused") and not road.get("hostops_wait") and not road.get("job_wait"):
                        road.update(paused=None, paused_at=None, no_progress=0)
                        rc.write_json_atomic(rc.roadmap_path(root), road)
                        rc.missions_journal(root, {"event": "roadmap_started", "at": at, "authority": road.get("authority")})
                        resumed_roadmap = True
                    if stop_existed and not resumed_roadmap:
                        rc.missions_journal(root, {"event": "owner_stop_cleared", "at": at, "source": "jarvis_ui"})
            finally:
                lock.release()
    finally:
        control_lock.release()
        _SHARED.forget()  # what the pages show next must already tell this
    return {"state": "ok", "action": action, "snapshot": snapshot(now=now)}


def answer_question(question_id: str, option_index: int | None = None, custom_text: str | None = None) -> dict[str, Any]:
    if not re.fullmatch(r"L\d{14}-[0-9a-f]{4}", question_id):
        return {"state": "refused", "reason": "question_id_invalid"}
    ro, root, repo = observe(), control_root(), relay_repo()
    if not root.is_dir():
        return {"state": "refused", "reason": "owner_state_missing"}
    question = next((q for q in ro.parse_open_questions(ro._ledger(repo)) if q["id"] == question_id), None)
    if question is None:
        return {"state": "refused", "reason": "question_not_open"}
    custom = (custom_text or "").strip()
    if len(custom) > 400:
        return {"state": "refused", "reason": "answer_too_long"}
    prefix = f"Maintainer answer to question {question_id} (via Jarvis UI): "
    if option_index is not None:
        option = next((o for o in question["options"] if o["index"] == option_index), None)
        if option is None:
            return {"state": "refused", "reason": "option_invalid"}
        answer = f"{prefix}option {option_index} ({option['label']})." + (f" Note: {custom}" if custom else "")
    elif custom:
        answer = prefix + custom
    else:
        return {"state": "refused", "reason": "answer_empty"}
    if ro.devctx.find_secret(answer):
        return {"state": "refused", "reason": "secret_detected"}
    now = datetime.now(UTC)
    result = ro.record_answer(root, repo, question_id, answer[len(prefix):], source="Jarvis UI",
                              author="maintainer (jarvis-ui)", jarvis_ui_verified=True)
    _SHARED.forget()
    return {**result, "snapshot": snapshot(now=now)} if result["state"] == "ok" else result

"""Supervisor queue actions and unified local directive intake (spec 525 slice 2).

Trust & authority invariants:
- Fail-closed control directory: write paths refuse when ``JARVIS_CONTROL_DIR`` is
  unset or ``JARVISOS_LIVE_DIRECTIVES_ENABLED != "1"`` (never fall back to
  ``Path.home() / "jarvis-control/work"``).
- Synthetic/fake origins and non-local origins are refused.
- ``directive_record`` reads ``maintainer_verbatim`` exclusively from
  ``ai_thread_interactions`` and verifies ``origin_kind == "direct_human_composer"``,
  ``verbatim_sha256``, and ``verbatim_bytes`` before any ledger/register write.
- ``assistant_advisory`` is stored separately and marked non-authoritative.
- Cross-store idempotency & crash recovery use SQLite ``pending_directive`` ->
  ``devctx.record_directive`` -> ``commitments.intake_directive`` ->
  provenance-gated atomic wake doorbell -> ``applied``.
- ``queue_add`` / ``queue_close`` / cross-directive supersession stay ``proposed``
  (``tier="confirm"``) until explicit confirmation.
- Proof-less ``done`` and ``partial_done`` closures are refused.
- Undo uses ``commitments.restore_requirements`` optimistic revision checks and
  ``devctx.retract_directive`` without minting new IDs or side-effect archive rules.
"""

from __future__ import annotations

import copy
import hashlib
import importlib.util
import json
import os
import re
import sys
from pathlib import Path
from typing import Any

from app.core.database import open_sqlite_connection
from app.modules.agents.hermes.ip_boundary import is_synthetic_route
from app.modules.ai.composer_session import ORIGIN_DIRECT_HUMAN_COMPOSER
from app.modules.ai.sensitivity import deterministic_floor_trigger
from app.modules.workspace_actions.models import (
    ActionOrigin,
    ActionOutcome,
    ActionRequest,
    ChangeLine,
    DirectiveRecordAction,
    QueueAddAction,
    QueueCloseAction,
    QueueMoveAction,
    QueueSetStateAction,
)

_SCRIPTS_DIR = Path(__file__).resolve().parents[4] / "scripts"
_COMMITMENTS_SCRIPT = _SCRIPTS_DIR / "commitments.py"
_DEVCTX_SCRIPT = _SCRIPTS_DIR / "devctx.py"
_RELAY_COMMON_SCRIPT = _SCRIPTS_DIR / "relay_continuity_common.py"

_IMMEDIATE_QUEUE_OPS = frozenset({"queue_move", "queue_set_state"})
_CONFIRM_QUEUE_OPS = frozenset({"queue_add", "queue_close"})
_DIRECTIVE_OP = "directive_record"

VERBATIM_HEADER = "## maintainer_verbatim\n"
ADVISORY_SEPARATOR = "\n\n---\n## assistant_advisory\n"


class ControlDirError(ValueError):
    """Raised when the control directory or live-directives gate fails closed."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


def _load_script_module(name: str, path: Path) -> Any:
    scripts_str = str(_SCRIPTS_DIR)
    if scripts_str not in sys.path:
        sys.path.insert(0, scripts_str)
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


def _load_commitments() -> Any:
    return _load_script_module("commitments", _COMMITMENTS_SCRIPT)


def _load_devctx() -> Any:
    return _load_script_module("devctx", _DEVCTX_SCRIPT)


def _load_relay_common() -> Any:
    return _load_script_module("relay_continuity_common", _RELAY_COMMON_SCRIPT)


def _control_dir(*, for_write: bool = False) -> Path:
    raw = os.environ.get("JARVIS_CONTROL_DIR", "").strip()
    if not raw:
        raise ControlDirError(
            "control_dir_unconfigured",
            "JARVIS_CONTROL_DIR is not configured; refusing to fall back to the default control directory.",
        )
    if for_write and os.environ.get("JARVISOS_LIVE_DIRECTIVES_ENABLED") != "1":
        raise ControlDirError(
            "live_directives_disabled",
            "JARVISOS_LIVE_DIRECTIVES_ENABLED must be '1' for directive or queue writes.",
        )
    control = Path(raw).expanduser()
    if for_write and not control.is_absolute():
        raise ControlDirError("control_dir_unconfigured", "JARVIS_CONTROL_DIR must be an explicit absolute path.")
    return control


def _devctx_env(control: Path) -> Any:
    devctx = _load_devctx()
    repo_root = _SCRIPTS_DIR.parent
    return devctx.Env(repo=repo_root, control=control, relay_sessions=None)


def _canonical(value: object) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)


def _sha256_hex(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _secret_like(*texts: str | None) -> bool:
    combined = "\n".join(text for text in texts if text)
    if not combined:
        return False
    trigger = deterministic_floor_trigger(combined)
    if trigger and trigger[0] == "S4":
        return True
    try:
        devctx = _load_devctx()
        return bool(devctx.find_secret(combined))
    except Exception:
        return False


def queue_has_secret(request: ActionRequest) -> bool:
    return _secret_like(
        _canonical([action.model_dump(mode="json") for action in request.actions]),
        request.rationale,
        request.base_revision,
    )


def redact_queue_request(request: ActionRequest) -> ActionRequest:
    redacted = []
    for action in request.actions:
        updates: dict[str, Any] = {}
        for key, value in action:
            if isinstance(value, str) and key not in ("op", "kind", "queue_state", "mode"):
                updates[key] = "[redacted]"
            elif isinstance(value, list) and key in ("intake_entries", "declared_points", "supersedes", "answers"):
                updates[key] = []
        redacted.append(action.model_copy(update=updates))
    return request.model_copy(update={"base_revision": "[redacted]", "rationale": None, "actions": redacted})


def _tokens(text: str) -> set[str]:
    return {w for w in re.findall(r"[a-zA-ZÀ-ÿ0-9]{4,}", (text or "").lower())}


def _find_similar_open(state: dict[str, Any], text: str) -> list[dict[str, str]]:
    """Return all overlapping open/unverified items with full text (no top-3 or length cap)."""
    asked = _tokens(text)
    if len(asked) < 2:
        return []
    hits: list[tuple[float, dict[str, str]]] = []
    for req in state["requirements"].values():
        if req["kind"] != "task" or req["status"] not in ("open", "unverified"):
            continue
        other = _tokens(req["text"])
        if not other:
            continue
        overlap = len(asked & other) / max(1, min(len(asked), len(other)))
        if overlap >= 0.5:
            hits.append((
                overlap,
                {
                    "id": str(req["id"]),
                    "status": str(req["status"]),
                    "lane": str(req.get("lane") or ""),
                    "text": str(req["text"]),
                },
            ))
    hits.sort(key=lambda pair: (-pair[0], pair[1]["id"]))
    return [item for _, item in hits]


def _plain_move_reason(reason: str | None, fallback: str) -> str:
    cleaned = re.sub(
        r"[`#<>/\\]|\b(?:req-|R-\d|contra-|L20\d\d|[mj]-20\d\d)|\b(?=[a-f]*\d)[0-9a-f]{7,}\b",
        "",
        reason or "",
        flags=re.I,
    )
    cleaned = " ".join(cleaned.split()).strip(" ,;:-")
    return cleaned or fallback


def _export_live_md_if_configured(cm: Any, control: Path) -> None:
    out_env = os.environ.get("JARVISOS_LIVE_QUEUE_MD", "").strip()
    if out_env:
        try:
            cm.export_live_markdown(control, Path(out_env))
        except OSError:
            pass


def _snapshot_of(req: dict[str, Any]) -> dict[str, Any]:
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


def _superseded_snapshot_for_new(req: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": str(req["id"]),
        "status": "superseded",
        "lane": req.get("lane"),
        "position": None,
        "origins": list(req.get("origins") or []),
        "superseded_by": None,
        "superseded_reason": "Undone by maintainer",
    }


def _format_directive_content(maintainer_verbatim: str, assistant_advisory: str | None) -> str:
    if assistant_advisory is not None and assistant_advisory != "":
        return f"{VERBATIM_HEADER}{maintainer_verbatim}{ADVISORY_SEPARATOR}{assistant_advisory}"
    return f"{VERBATIM_HEADER}{maintainer_verbatim}"


def _directive_idempotency_key(
    workspace_id: str,
    thread_id: str,
    interaction_id: str,
    verbatim_sha256: str,
) -> str:
    payload = {
        "workspace_id": workspace_id,
        "thread_id": thread_id,
        "interaction_id": interaction_id,
        "verbatim_sha256": verbatim_sha256,
    }
    return "dir-v1:" + hashlib.sha256(_canonical(payload).encode("utf-8")).hexdigest()


def _load_verified_interaction(
    workspace_id: str,
    thread_id: str,
    interaction_id: str,
) -> tuple[str | None, str | None, int | None, str | None]:
    """Read and verify the immutable direct-human record from ``ai_thread_interactions``.

    Returns ``(user_text, verbatim_sha256, verbatim_bytes, error_reason)``.
    """
    with open_sqlite_connection(read_only=True) as connection:
        row = connection.execute(
            """
            SELECT i.user_text, i.origin_kind, i.verbatim_sha256, i.verbatim_bytes
            FROM ai_thread_interactions AS i
            JOIN ai_threads AS t ON t.id = i.thread_id
            WHERE i.id = ? AND i.thread_id = ? AND t.workspace_id = ?
            """,
            (interaction_id, thread_id, workspace_id),
        ).fetchone()
    if row is None:
        return None, None, None, f"interaction {interaction_id} not found in workspace {workspace_id}"
    origin_kind = row["origin_kind"]
    if origin_kind != ORIGIN_DIRECT_HUMAN_COMPOSER:
        return None, None, None, f"unverified origin_kind={origin_kind!r}; requires {ORIGIN_DIRECT_HUMAN_COMPOSER!r}"
    user_text = row["user_text"]
    stored_sha = row["verbatim_sha256"]
    stored_bytes = row["verbatim_bytes"]
    if not isinstance(user_text, str) or not user_text.strip():
        return None, None, None, "interaction user_text is empty"
    raw = user_text.encode("utf-8")
    actual_sha = _sha256_hex(raw)
    if not isinstance(stored_sha, str) or stored_sha != actual_sha:
        return None, None, None, "interaction verbatim_sha256 mismatch"
    if isinstance(stored_bytes, bool) or not isinstance(stored_bytes, int) or stored_bytes != len(raw):
        return None, None, None, "interaction verbatim_bytes mismatch"
    return user_text, actual_sha, len(raw), None


def _directive_requires_confirmation(action: DirectiveRecordAction) -> bool:
    if action.supersedes:
        return True
    if action.intake_entries:
        for entry in action.intake_entries:
            if isinstance(entry, dict) and entry.get("link") == "replaces":
                return True
    return False


def _read_live_sources(control: Path, env: Any, cm: Any, devctx: Any, verbatim: str) -> tuple[
    list[dict[str, str]],
    list[str],
    dict[str, str],
    dict[str, Any],
    list[str],
]:
    """Read fresh commitments, ledger, open questions, supervisor, and activity state."""
    sources_status: dict[str, str] = {}
    warnings: list[str] = []
    conflicts: list[dict[str, str]] = []
    open_questions: list[str] = []
    supervisor_snapshot: dict[str, Any] = {"state": "unknown"}

    try:
        state, cm_warnings = cm.load_state(control)
        sources_status["commitments"] = "partial" if cm_warnings else "available"
        warnings.extend(cm_warnings)
        conflicts = _find_similar_open(state, verbatim)
    except Exception as exc:  # noqa: BLE001 - surface unavailable source explicitly
        sources_status["commitments"] = f"unavailable:{type(exc).__name__}"
        warnings.append(f"commitments unavailable: {type(exc).__name__}")

    try:
        ledger = devctx.read_ledger(env)
        sources_status["ledger"] = "available"
        open_questions = list(devctx.open_question_ids(ledger))
    except Exception as exc:  # noqa: BLE001
        sources_status["ledger"] = f"unavailable:{type(exc).__name__}"
        warnings.append(f"ledger unavailable: {type(exc).__name__}")

    try:
        from app.modules.coding import relay_monitor

        snap = relay_monitor.recent_snapshot()
        if isinstance(snap, dict):
            supervisor_snapshot = snap
            sources_status["supervisor"] = "available"
        else:
            sources_status["supervisor"] = "unavailable:invalid_snapshot"
    except Exception as exc:  # noqa: BLE001
        sources_status["supervisor"] = f"unavailable:{type(exc).__name__}"
        warnings.append(f"supervisor snapshot unavailable: {type(exc).__name__}")

    try:
        from app.modules.coding import activity

        seen = activity.read()
        bad = [g.title for g in seen.groups if g.state != "ok"]
        sources_status["activity"] = "partial" if bad else "available"
        if bad:
            warnings.append(f"activity sources unavailable: {', '.join(bad)}")
    except Exception as exc:  # noqa: BLE001
        sources_status["activity"] = f"unavailable:{type(exc).__name__}"
        warnings.append(f"activity unavailable: {type(exc).__name__}")

    return conflicts, open_questions, sources_status, supervisor_snapshot, warnings


def _default_intake_entries(cm: Any, verbatim: str) -> tuple[list[dict[str, Any]], list[str] | None]:
    extracted = cm.extract_numbered_points_with_text(verbatim)
    if extracted:
        entries = [
            {
                "point": label,
                "link": "new",
                "requirement": {"kind": "task", "text": text or verbatim, "lane": "S"},
            }
            for label, text in extracted
        ]
        return entries, [label for label, _ in extracted]
    return [
        {
            "point": "1",
            "link": "new",
            "requirement": {"kind": "task", "text": verbatim, "lane": "S"},
        }
    ], None


def _validate_intake_authority(cm: Any, verbatim: str, entries: list[dict[str, Any]] | None) -> None:
    """A model may arrange coverage, but cannot supply new obligation wording."""
    if entries is None:
        return
    points = dict(cm.extract_numbered_points_with_text(verbatim))
    for entry in entries:
        if entry.get("link") not in ("new", "replaces"):
            continue
        requirement = entry.get("requirement")
        source = points.get(str(entry.get("point")), verbatim if not points else None)
        if not isinstance(requirement, dict) or source is None or requirement.get("text") != source:
            raise ValueError("intake requirement text must equal its human verbatim point")
        if set(requirement) - {"kind", "text", "lane"}:
            raise ValueError("intake requirement contains model supplied obligation metadata")


def _directive_request_semantics(action: DirectiveRecordAction) -> dict[str, Any]:
    return {
        "assistant_advisory": action.assistant_advisory,
        "supersedes": list(action.supersedes),
        "answers": list(action.answers),
        "intake_entries": action.intake_entries,
        "declared_points": action.declared_points,
    }


def _find_existing_directive_action(workspace_id: str, idempotency_key: str) -> Any | None:
    with open_sqlite_connection() as connection:
        return connection.execute(
            """
            SELECT * FROM workspace_actions
            WHERE workspace_id = ?
              AND surface = 'queue'
              AND json_extract(outcome_json, '$.receipt.idempotency_key') = ?
            ORDER BY created_at ASC LIMIT 1
            """,
            (workspace_id, idempotency_key),
        ).fetchone()


def _maybe_touch_wake_doorbell(
    *,
    control: Path,
    directive_id: str,
    directive_ts: str | None,
    provenance_verdict: str,
    supervisor_snapshot: dict[str, Any],
) -> str:
    """Wake only provenance-verified waiting pauses; never interrupt running, held, or maintainer_stop."""
    if not provenance_verdict.startswith("local-chat-verified ("):
        return "skipped_unverified"
    reason = str(supervisor_snapshot.get("reason") or "")
    phase = str(supervisor_snapshot.get("phase") or supervisor_snapshot.get("state") or "unknown").lower()
    if supervisor_snapshot.get("maintainer_stop") or reason == "maintainer_stop":
        return "suppressed_maintainer_stop"
    if phase in ("running", "held"):
        return f"deferred_{phase}"
    if phase in ("waiting", "paused", "idle"):
        try:
            rcc = _load_relay_common()
            rcc.touch_wake_doorbell(control, directive_id, ts=directive_ts)
            return "doorbell_touched"
        except Exception:  # noqa: BLE001 - wake failure must never fake success
            return "doorbell_write_failed"
    return "deferred_unknown_state"


def _is_exposed_to_running_turn(directive_id: str) -> bool:
    try:
        from app.modules.coding import relay_monitor

        snap = relay_monitor.recent_snapshot()
        if not isinstance(snap, dict):
            return False
        phase = str(snap.get("phase") or snap.get("state") or "").lower()
        if phase == "running":
            return True
        delivered = snap.get("delivered_directive_ids")
        return isinstance(delivered, list) and directive_id in delivered
    except Exception:  # noqa: BLE001
        return False


def _validate_proof_present(action: QueueCloseAction) -> str | None:
    if action.mode not in ("done", "partial_done"):
        return None
    if not (action.guard and action.guard.strip()):
        return "Per chiudere una voce come done o partial_done serve il campo 'guard' insieme a un PR merged ('pr')."
    if action.pr is None or action.pr <= 0:
        return "Chiusura senza prova rifiutata: serve un PR merged ('pr' > 0) verificato (maintainer_chat_confirmed non è più ammesso)."
    return None


def _execute_directive_record(
    *,
    workspace_id: str,
    outcome: ActionOutcome,
    request: ActionRequest,
    action: DirectiveRecordAction,
    origin: ActionOrigin,
    control: Path,
    meta: dict[str, Any],
) -> ActionOutcome:
    """Resume or execute the crash-recoverable directive intake pipeline across stores."""
    from app.modules.workspace_actions.service import _now, _save_outcome

    cm = _load_commitments()
    devctx = _load_devctx()
    env = _devctx_env(control)

    interaction_id = str(meta["interaction_id"])
    thread_id = str(meta["thread_id"])
    idempotency_key = str(meta["idempotency_key"])
    maintainer_verbatim, verbatim_sha256, verbatim_bytes, verify_err = _load_verified_interaction(
        workspace_id, thread_id, interaction_id
    )
    if verify_err is None and (
        origin.kind != "local" or origin != outcome.origin
        or origin.thread_id != thread_id or origin.interaction_id != interaction_id
        or verbatim_sha256 != meta.get("verbatim_sha256") or verbatim_bytes != meta.get("verbatim_bytes")
    ):
        verify_err = "Original directive interaction changed."
    if verify_err is not None or maintainer_verbatim is None or verbatim_sha256 is None or verbatim_bytes is None:
        outcome.state = "refused"
        outcome.reason_code = "unverified_provenance"
        outcome.reason = verify_err or "interaction provenance verification failed"
        outcome.undo_available = False
        _save_outcome(outcome, undo_snapshot=meta)
        return outcome

    full_content = _format_directive_content(maintainer_verbatim, action.assistant_advisory)
    full_bytes = full_content.encode("utf-8")
    full_sha256 = _sha256_hex(full_bytes)
    data_root = os.environ.get("JARVISOS_DATA_ROOT") or None
    preflight = devctx._verify_local_chat_provenance(
        {"interaction_id": interaction_id, "verbatim_sha256": verbatim_sha256,
         "verbatim_bytes": verbatim_bytes}, full_bytes, data_root,
    )
    if not preflight.startswith("local-chat-verified ("):
        outcome.state = "refused"
        outcome.reason_code = "unverified_provenance"
        outcome.reason = preflight
        outcome.undo_available = False
        _save_outcome(outcome, undo_snapshot=meta)
        return outcome
    try:
        _validate_intake_authority(cm, maintainer_verbatim, action.intake_entries)
    except ValueError as exc:
        outcome.state = "refused"
        outcome.reason_code = "intake_authority_rejected"
        outcome.reason = str(exc)
        outcome.undo_available = False
        _save_outcome(outcome, undo_snapshot=meta)
        return outcome

    conflicts, open_questions, sources_status, supervisor_snapshot, warnings = _read_live_sources(
        control, env, cm, devctx, maintainer_verbatim
    )

    # Step 1: Ensure directive is recorded in devctx ledger (idempotent by idempotency_key).
    ledger_entry: dict[str, Any] | None = None
    try:
        for existing in devctx.read_ledger(env):
            if existing.get("kind") != "directive":
                continue
            d_info = existing.get("directive")
            if isinstance(d_info, dict) and d_info.get("idempotency_key") == idempotency_key:
                if d_info.get("sha256") != full_sha256 or d_info.get("bytes") != len(full_bytes):
                    raise ValueError(f"idempotency_key {idempotency_key!r} conflicts with existing directive bytes/sha256")
                ledger_entry = existing
                break
        if ledger_entry is None:
            ledger_entry = devctx.record_directive(
                env,
                full_content,
                source="local-chat",
                supersedes=list(action.supersedes) or None,
                answers=list(action.answers) or None,
                author="maintainer (local-chat)",
                idempotency_key=idempotency_key,
                interaction_id=interaction_id,
                verbatim_sha256=verbatim_sha256,
                verbatim_bytes=verbatim_bytes,
            )
    except ValueError as exc:
        err_text = str(exc)
        code = "idempotency_conflict" if "idempotency_key" in err_text else "directive_record_failed"
        outcome.state = "refused"
        outcome.reason_code = code
        outcome.reason = err_text
        outcome.undo_available = False
        _save_outcome(outcome, undo_snapshot=meta)
        return outcome

    directive_id = str(ledger_entry["id"])
    directive_info = ledger_entry.get("directive") or {}
    meta["directive_id"] = directive_id
    meta["directive_path"] = str(directive_info.get("path") or "")
    meta["directive_sha256"] = str(directive_info.get("sha256") or full_sha256)
    meta["directive_bytes"] = int(directive_info.get("bytes") or len(full_bytes))
    meta["stage"] = "ledger_recorded"
    with open_sqlite_connection() as connection:
        connection.execute(
            "UPDATE workspace_actions SET state='pending_directive', undo_snapshot_json=?, updated_at=? "
            "WHERE id=? AND workspace_id=?",
            (_canonical(meta), _now(), outcome.action_id, workspace_id),
        )
        connection.commit()

    provenance_verdict = devctx.directive_provenance(ledger_entry, [], data_root=data_root)
    if not provenance_verdict.startswith("local-chat-verified ("):
        outcome.state = "refused"
        outcome.reason_code = "unverified_provenance"
        outcome.reason = provenance_verdict
        outcome.undo_available = True
        _save_outcome(outcome, undo_snapshot=meta)
        return outcome

    # Step 2: Ensure commitments.intake_directive ran (idempotent via state["intakes"]).
    state_before, _ = cm.load_state(control)
    reqs_before = state_before["requirements"]
    intake_links: list[dict[str, Any]] = []
    restore_snapshots: list[dict[str, Any]] = list(meta.get("restore_snapshots") or [])
    expected_revisions: dict[str, int] = dict(meta.get("expected_revisions") or {})
    intake_committed = directive_id in state_before["intakes"]

    if not intake_committed:
        if action.intake_entries is not None:
            entries = action.intake_entries
            declared_points = action.declared_points
        else:
            entries, declared_points = _default_intake_entries(cm, maintainer_verbatim)
        pre_targets: dict[str, dict[str, Any]] = dict(meta.get("pre_targets") or {})
        for entry in entries:
            if not isinstance(entry, dict):
                continue
            if entry.get("link") == "covered":
                cid = str(entry.get("covered_by") or "").strip()
                if cid in reqs_before:
                    pre_targets.setdefault(cid, _snapshot_of(reqs_before[cid]))
            elif entry.get("link") == "replaces":
                for rid in entry.get("replaces") or []:
                    rkey = str(rid).strip()
                    if rkey in reqs_before:
                        pre_targets.setdefault(rkey, _snapshot_of(reqs_before[rkey]))
        before_ids = set(meta.get("before_ids") or reqs_before.keys())
        meta["pre_targets"] = pre_targets
        meta["before_ids"] = sorted(before_ids)
        meta["stage"] = "intake_prepared"
        with open_sqlite_connection() as connection:
            connection.execute(
                "UPDATE workspace_actions SET undo_snapshot_json=?, updated_at=? WHERE id=? AND workspace_id=?",
                (_canonical(meta), _now(), outcome.action_id, workspace_id),
            )
            connection.commit()
        try:
            cm.intake_directive(
                control,
                directive_id,
                {"entries": entries, **({"declared_points": declared_points} if declared_points is not None else {})},
                declared_points=declared_points,
            )
            intake_committed = True
        except (ValueError, TypeError) as exc:
            outcome.state = "refused"
            outcome.reason_code = "intake_failed"
            outcome.reason = str(exc)
            outcome.undo_available = True
            meta["stage"] = "intake_failed"
            outcome.receipt = {
                "schema": "directive-receipt.v1",
                "authorizes_operations": False,
                "grants_permissions": [],
                "idempotency_key": idempotency_key,
                "directive_id": directive_id,
                "directive_path": meta["directive_path"],
                "directive_sha256": meta["directive_sha256"],
                "directive_bytes": meta["directive_bytes"],
                "interaction_id": interaction_id,
                "provenance_class": ORIGIN_DIRECT_HUMAN_COMPOSER,
                "provenance_status": "unverified (intake failed)",
                "maintainer_verbatim": maintainer_verbatim,
                "verbatim_sha256": verbatim_sha256,
                "verbatim_bytes": verbatim_bytes,
                "assistant_advisory": action.assistant_advisory,
                "advisory_is_authoritative": False,
                "intake_committed": False,
                "intake_links": [],
                "conflicts": conflicts,
                "open_questions": open_questions,
                "warnings": [*warnings, str(exc)],
                "sources_status": sources_status,
                "wake_outcome": "skipped_intake_failed",
                "supervisor_state": supervisor_snapshot.get("phase") or supervisor_snapshot.get("state") or "unknown",
                "undo_status": "available",
                "exposed_to_running_turn": False,
            }
            _save_outcome(outcome, undo_snapshot=meta)
            return outcome

        state_before, _ = cm.load_state(control)
    intake_links = copy.deepcopy(state_before["intakes"].get(directive_id, {}).get("entries") or [])
    if not meta.get("intake_committed"):
        reqs_after = state_before["requirements"]
        revs_after = state_before["revisions"]
        pre_targets = meta.get("pre_targets") or {}
        before_ids = set(meta.get("before_ids") or [])
        restore_snapshots = [snap for rid, snap in pre_targets.items() if rid in reqs_after]
        expected_revisions = {
            rid: int(revs_after[rid]) for rid in pre_targets if rid in reqs_after
        }
        created_ids = sorted(
            rid for rid, req in reqs_after.items()
            if rid not in before_ids and directive_id in (req.get("origins") or [])
        )
        for rid in created_ids:
            restore_snapshots.append(_superseded_snapshot_for_new(reqs_after[rid]))
            expected_revisions[rid] = int(revs_after[rid])
        meta["restore_snapshots"] = restore_snapshots
        meta["expected_revisions"] = expected_revisions
        meta["created_req_ids"] = created_ids

    meta["intake_committed"] = intake_committed
    meta["stage"] = "intake_committed"
    with open_sqlite_connection() as connection:
        connection.execute(
            "UPDATE workspace_actions SET undo_snapshot_json=?, updated_at=? WHERE id=? AND workspace_id=?",
            (_canonical(meta), _now(), outcome.action_id, workspace_id),
        )
        connection.commit()

    # Step 3: Wake only after the verified, durable intake.
    wake_outcome = _maybe_touch_wake_doorbell(
        control=control,
        directive_id=directive_id,
        directive_ts=ledger_entry.get("ts"),
        provenance_verdict=provenance_verdict,
        supervisor_snapshot=supervisor_snapshot,
    )
    meta["wake_touched"] = wake_outcome == "doorbell_touched"
    meta["stage"] = "applied"

    _export_live_md_if_configured(cm, control)

    receipt = {
        "schema": "directive-receipt.v1",
        "authorizes_operations": False,
        "grants_permissions": [],
        "idempotency_key": idempotency_key,
        "directive_id": directive_id,
        "directive_path": meta["directive_path"],
        "directive_sha256": meta["directive_sha256"],
        "directive_bytes": meta["directive_bytes"],
        "interaction_id": interaction_id,
        "provenance_class": ORIGIN_DIRECT_HUMAN_COMPOSER,
        "provenance_status": provenance_verdict,
        "maintainer_verbatim": maintainer_verbatim,
        "verbatim_sha256": verbatim_sha256,
        "verbatim_bytes": verbatim_bytes,
        "assistant_advisory": action.assistant_advisory,
        "advisory_is_authoritative": False,
        "intake_committed": intake_committed,
        "intake_links": intake_links,
        "conflicts": conflicts,
        "open_questions": open_questions,
        "warnings": warnings,
        "sources_status": sources_status,
        "wake_outcome": wake_outcome,
        "supervisor_state": supervisor_snapshot.get("phase") or supervisor_snapshot.get("state") or "unknown",
        "undo_status": "available",
        "exposed_to_running_turn": False,
    }
    outcome.state = "applied"
    outcome.undo_available = True
    outcome.receipt = receipt
    outcome.changes = [
        ChangeLine(
            label=f"Direttiva · {directive_id}",
            before=None,
            after=maintainer_verbatim,
        )
    ]
    outcome.summary = (
        f"Direttiva {directive_id} registrata (non autorizzante · wake: {wake_outcome})."
    )
    _save_outcome(outcome, undo_snapshot=meta)
    return outcome


def reconcile_pending_directives(workspace_id: str | None = None) -> list[str]:
    """Resume stranded directive writes and undos in the explicit control directory."""
    if is_synthetic_route():
        return []
    control = _control_dir(for_write=True)
    reconciled: list[str] = []
    with open_sqlite_connection() as connection:
        if workspace_id:
            rows = connection.execute(
                "SELECT * FROM workspace_actions WHERE workspace_id=? AND state='pending_directive' ORDER BY created_at ASC",
                (workspace_id,),
            ).fetchall()
        else:
            rows = connection.execute(
                "SELECT * FROM workspace_actions WHERE state='pending_directive' ORDER BY created_at ASC"
            ).fetchall()
    for row in rows:
        outcome = ActionOutcome.model_validate_json(row["outcome_json"])
        request = ActionRequest.model_validate_json(row["request_json"])
        origin = ActionOrigin.model_validate_json(row["origin_json"])
        raw_meta = row["undo_snapshot_json"]
        if not raw_meta or not request.actions or not isinstance(request.actions[0], DirectiveRecordAction):
            continue
        meta = json.loads(raw_meta)
        _execute_directive_record(
            workspace_id=str(row["workspace_id"]),
            outcome=outcome,
            request=request,
            action=request.actions[0],
            origin=origin,
            control=control,
            meta=meta,
        )
        reconciled.append(outcome.action_id)
    with open_sqlite_connection() as connection:
        if workspace_id:
            undo_rows = connection.execute(
                "SELECT * FROM workspace_actions WHERE workspace_id=? AND surface='queue' AND state='undoing'",
                (workspace_id,),
            ).fetchall()
        else:
            undo_rows = connection.execute(
                "SELECT * FROM workspace_actions WHERE surface='queue' AND state='undoing'"
            ).fetchall()
    for row in undo_rows:
        meta = json.loads(row["undo_snapshot_json"] or "{}")
        if meta.get("kind") != _DIRECTIVE_OP:
            continue
        _finish_directive_undo(str(row["workspace_id"]), ActionOutcome.model_validate_json(row["outcome_json"]), meta, control)
        reconciled.append(str(row["id"]))
    return reconciled


def _submit_directive_record(workspace_id: str, request: ActionRequest, origin: ActionOrigin) -> ActionOutcome:
    from app.modules.workspace_actions.service import _now, _outcome, _store

    action = request.actions[0]
    assert isinstance(action, DirectiveRecordAction)
    if is_synthetic_route():
        return _store(
            _outcome(
                workspace_id, request, origin, "refused", "none",
                "Direttiva rifiutata su route sintetica.",
                reason="Le direttive non possono essere registrate con provider_mode='fake' o route sintetica.",
                reason_code="synthetic_origin_refused",
            ),
            request, origin,
        )
    try:
        control = _control_dir(for_write=True)
    except ControlDirError as exc:
        return _store(
            _outcome(
                workspace_id, request, origin, "refused", "none",
                "Registrazione direttiva rifiutata.",
                reason=str(exc),
                reason_code=exc.code,
            ),
            request, origin,
        )
    interaction_id = str(origin.interaction_id or "")
    maintainer_verbatim, verbatim_sha256, verbatim_bytes, verify_err = _load_verified_interaction(
        workspace_id, origin.thread_id, interaction_id
    )
    if verify_err is not None or maintainer_verbatim is None or verbatim_sha256 is None or verbatim_bytes is None:
        return _store(
            _outcome(
                workspace_id, request, origin, "refused", "none",
                "Direttiva non verificata rifiutata.",
                reason=verify_err or "Provenienza umana diretta non verificata.",
                reason_code="unverified_provenance",
            ),
            request, origin,
        )

    # Check secrets across both verbatim and advisory before persisting anything.
    if _secret_like(
        maintainer_verbatim,
        action.assistant_advisory,
        request.rationale,
        action.rationale,
        _canonical(action.intake_entries) if action.intake_entries else "",
    ):
        redacted = redact_queue_request(request)
        return _store(
            _outcome(
                workspace_id, redacted, origin, "refused", "none",
                "Direttiva rifiutata per contenuto segreto.",
                reason="Rilevato un segreto/credenziale nel testo o nell'analisi: nulla è stato registrato.",
                reason_code="secret_detected",
            ),
            redacted, origin,
        )

    idempotency_key = _directive_idempotency_key(workspace_id, origin.thread_id, interaction_id, verbatim_sha256)
    semantics = _directive_request_semantics(action)
    existing = _find_existing_directive_action(workspace_id, idempotency_key)
    if existing is not None:
        existing_outcome = ActionOutcome.model_validate_json(existing["outcome_json"])
        existing_meta = json.loads(existing["undo_snapshot_json"]) if existing["undo_snapshot_json"] else {}
        if existing_meta.get("semantics") != semantics:
            return _store(
                _outcome(
                    workspace_id, request, origin, "refused", "none",
                    "Replay in conflitto rifiutato.",
                    reason=f"Esiste già una direttiva per questa interazione ({idempotency_key}) con parametri diversi.",
                    reason_code="idempotency_conflict",
                ),
                request, origin,
            )
        if existing["state"] == "pending_directive":
            existing_req = ActionRequest.model_validate_json(existing["request_json"])
            return _execute_directive_record(
                workspace_id=workspace_id,
                outcome=existing_outcome,
                request=existing_req,
                action=existing_req.actions[0],  # type: ignore[arg-type]
                origin=ActionOrigin.model_validate_json(existing["origin_json"]),
                control=control,
                meta=existing_meta,
            )
        return existing_outcome

    requires_confirm = _directive_requires_confirmation(action)
    meta: dict[str, Any] = {
        "kind": _DIRECTIVE_OP,
        "idempotency_key": idempotency_key,
        "workspace_id": workspace_id,
        "thread_id": origin.thread_id,
        "interaction_id": interaction_id,
        "verbatim_sha256": verbatim_sha256,
        "verbatim_bytes": verbatim_bytes,
        "semantics": semantics,
        "stage": "proposed" if requires_confirm else "pending_directive",
    }

    if requires_confirm:
        out = _outcome(
            workspace_id, request, origin, "proposed", "confirm",
            "Proposta di sostituzione direttiva: conferma con Applica per scrivere.",
            changes=[ChangeLine(label="Direttiva (sostituzione)", before=None, after=maintainer_verbatim)],
        )
        out.receipt = {
            "schema": "directive-receipt.v1",
            "authorizes_operations": False,
            "grants_permissions": [],
            "idempotency_key": idempotency_key,
            "interaction_id": interaction_id,
            "provenance_class": ORIGIN_DIRECT_HUMAN_COMPOSER,
            "maintainer_verbatim": maintainer_verbatim,
            "verbatim_sha256": verbatim_sha256,
            "verbatim_bytes": verbatim_bytes,
            "assistant_advisory": action.assistant_advisory,
            "advisory_is_authoritative": False,
            "wake_outcome": "awaiting_confirmation",
            "undo_status": "not_applied",
            "exposed_to_running_turn": False,
        }
        return _store(out, request, origin, undo_snapshot=meta)

    out = _outcome(
        workspace_id, request, origin, "proposed", "immediate",
        "Registrazione direttiva in corso...",
    )
    out.receipt = {
        "schema": "directive-receipt.v1",
        "authorizes_operations": False,
        "grants_permissions": [],
        "idempotency_key": idempotency_key,
        "interaction_id": interaction_id,
        "provenance_class": ORIGIN_DIRECT_HUMAN_COMPOSER,
        "verbatim_sha256": verbatim_sha256,
        "verbatim_bytes": verbatim_bytes,
    }
    _store(out, request, origin, undo_snapshot=meta)
    with open_sqlite_connection() as connection:
        connection.execute(
            "UPDATE workspace_actions SET state='pending_directive', updated_at=? WHERE id=? AND workspace_id=?",
            (_now(), out.action_id, workspace_id),
        )
        connection.commit()
    return _execute_directive_record(
        workspace_id=workspace_id,
        outcome=out,
        request=request,
        action=action,
        origin=origin,
        control=control,
        meta=meta,
    )


def submit_queue(workspace_id: str, request: ActionRequest, origin: ActionOrigin) -> ActionOutcome:
    from app.modules.workspace_actions.service import _outcome, _store, find_local_duplicate

    if queue_has_secret(request):
        redacted = redact_queue_request(request)
        return _store(
            _outcome(
                workspace_id, redacted, origin, "refused", "none",
                "Modifica alla coda rifiutata.",
                reason="Rilevato contenuto sensibile o segreto nella richiesta.",
                reason_code="secret_detected",
            ),
            redacted, origin,
        )

    if origin.kind != "local":
        return _store(
            _outcome(
                workspace_id, request, origin, "refused", "none",
                "Modifica alla coda consentita solo in locale.",
                reason="La coda del supervisor può essere modificata solo da chat locale.",
                reason_code="local_only",
            ),
            request, origin,
        )

    if is_synthetic_route():
        return _store(
            _outcome(
                workspace_id, request, origin, "refused", "none",
                "Modifica alla coda rifiutata su route sintetica.",
                reason="Le modifiche alla coda non sono ammesse con provider_mode='fake'.",
                reason_code="synthetic_origin_refused",
            ),
            request, origin,
        )

    ops = {action.op for action in request.actions}
    if _DIRECTIVE_OP in ops:
        if len(request.actions) != 1:
            return _store(
                _outcome(
                    workspace_id, request, origin, "refused", "none",
                    "Richiesta direttiva non valida.",
                    reason="directive_record deve essere inviata come unica azione della richiesta.",
                    reason_code="invalid_directive_batch",
                ),
                request, origin,
            )
        return _submit_directive_record(workspace_id, request, origin)

    if ops & _IMMEDIATE_QUEUE_OPS and ops & _CONFIRM_QUEUE_OPS:
        return _store(
            _outcome(
                workspace_id, request, origin, "refused", "none",
                "Richiesta mista non valida.",
                reason="Invia riordini/pause separatamente da aggiunte o chiusure di direttive.",
                reason_code="mixed_queue_tier",
            ),
            request, origin,
        )

    try:
        control = _control_dir(for_write=True)
    except ControlDirError as exc:
        return _store(
            _outcome(
                workspace_id, request, origin, "refused", "none",
                "Modifica alla coda rifiutata.",
                reason=str(exc),
                reason_code=exc.code,
            ),
            request, origin,
        )

    _, verified_sha, _, verify_err = _load_verified_interaction(
        workspace_id, origin.thread_id, origin.interaction_id or ""
    )
    if verify_err is not None:
        return _store(
            _outcome(
                workspace_id, request, origin, "refused", "none",
                "Modifica alla coda rifiutata.",
                reason=verify_err,
                reason_code="unverified_provenance",
            ),
            request, origin,
        )

    previous = find_local_duplicate(
        workspace_id, str(origin.interaction_id), request, thread_id=origin.thread_id, verified_sha=verified_sha
    )
    if previous is not None:
        return previous

    cm = _load_commitments()
    state, _ = cm.load_state(control)
    reqs = state["requirements"]

    # Immediate reversible tier: queue_move and queue_set_state with conflict-safe snapshot Undo.
    if ops <= _IMMEDIATE_QUEUE_OPS:
        prior_by_id: dict[str, dict[str, Any]] = {}
        changes: list[ChangeLine] = []
        try:
            for action in request.actions:
                if isinstance(action, QueueMoveAction):
                    req = reqs.get(action.req_id)
                    if not req or req["kind"] != "task" or req["status"] == "superseded":
                        raise ValueError(f"Voce {action.req_id} non trovata o non attiva.")
                    prior_by_id.setdefault(action.req_id, _snapshot_of(req))
                    old_lane = str(req.get("lane") or cm.DEFAULT_LANE)
                    cm.move_requirement(
                        control,
                        action.req_id,
                        lane=action.lane,
                        after=action.after,
                        first=action.first,
                        reason=_plain_move_reason(action.reason, "Riordino coda da chat"),
                    )
                    where = "in cima" if action.first else (f"dopo {action.after}" if action.after else "in coda")
                    changes.append(ChangeLine(
                        label=f"Coda · {action.req_id}",
                        before=f"lane {old_lane} (#{req.get('position') or '?'})",
                        after=f"lane {action.lane} ({where})",
                    ))
                    state, _ = cm.load_state(control)
                    reqs = state["requirements"]
                elif isinstance(action, QueueSetStateAction):
                    req = reqs.get(action.req_id)
                    if not req or req["kind"] != "task" or req["status"] in ("done", "superseded"):
                        raise ValueError(f"Voce {action.req_id} non trovata o già chiusa.")
                    prior_by_id.setdefault(action.req_id, _snapshot_of(req))
                    old_qstate = str(req.get("queue_state") or "active")
                    cm.set_queue_state(
                        control,
                        action.req_id,
                        queue_state=action.queue_state,
                        reason=action.reason or ("Messa in pausa da chat" if action.queue_state == "paused" else "Ripresa da chat"),
                    )
                    changes.append(ChangeLine(
                        label=f"Stato coda · {action.req_id}",
                        before=old_qstate,
                        after=action.queue_state,
                    ))
                    state, _ = cm.load_state(control)
                    reqs = state["requirements"]
        except ValueError as exc:
            return _store(
                _outcome(
                    workspace_id, request, origin, "refused", "none",
                    "Riordino coda non applicato.",
                    reason=str(exc),
                    reason_code="invalid_queue_action",
                ),
                request, origin,
            )

        revs_after = state["revisions"]
        restore_snapshots = list(prior_by_id.values())
        expected_revisions = {
            rid: int(revs_after.get(rid, reqs[rid].get("revision", 1)))
            for rid in prior_by_id
            if rid in reqs
        }
        _export_live_md_if_configured(cm, control)
        summary = f"Coda aggiornata ({len(changes)} {'modifica' if len(changes) == 1 else 'modifiche'})."
        out = _outcome(
            workspace_id, request, origin, "applied", "immediate",
            summary,
            changes=changes,
        )
        out.undo_available = bool(restore_snapshots)
        return _store(
            out,
            request, origin,
            undo_snapshot={
                "kind": "restore_snapshots",
                "restore_snapshots": restore_snapshots,
                "expected_revisions": expected_revisions,
            },
        )

    # Confirm tier: queue_add and queue_close -> ALWAYS stay proposed pending explicit confirmation.
    changes = []
    warnings_text: list[str] = []
    for action in request.actions:
        if isinstance(action, QueueAddAction):
            similar = _find_similar_open(state, action.text)
            if similar:
                sim_ids = ", ".join(s["id"] for s in similar)
                warnings_text.append(f"Possibili voci simili già aperte: {sim_ids}")
            where = "in cima" if action.first else (f"dopo {action.after}" if action.after else "in coda")
            changes.append(ChangeLine(
                label=f"Nuova {'regola' if action.kind == 'rule' else 'direttiva'} (lane {action.lane}, {where})",
                before=None,
                after=action.text,
            ))
        elif isinstance(action, QueueCloseAction):
            req = reqs.get(action.req_id)
            if not req or req["kind"] != "task" or req["status"] in ("done", "superseded"):
                return _store(
                    _outcome(
                        workspace_id, request, origin, "refused", "none",
                        "Proposta di chiusura non valida.",
                        reason=f"La voce {action.req_id} non esiste o è già chiusa.",
                        reason_code="invalid_queue_action",
                    ),
                    request, origin,
                )
            if action.mode == "partial_done" and (not action.completed_text or not action.remaining_text):
                return _store(
                    _outcome(
                        workspace_id, request, origin, "refused", "none",
                        "Chiusura parziale incompleta.",
                        reason="Per partial_done servono sia completed_text sia remaining_text.",
                        reason_code="invalid_queue_action",
                    ),
                    request, origin,
                )
            if proof_err := _validate_proof_present(action):
                return _store(
                    _outcome(
                        workspace_id, request, origin, "refused", "none",
                        "Chiusura senza prova rifiutata.",
                        reason=proof_err,
                        reason_code="proof_required",
                    ),
                    request, origin,
                )
            after_label = (
                f"Parziale: fatto '{action.completed_text}' · resta '{action.remaining_text}'"
                if action.mode == "partial_done" and action.completed_text and action.remaining_text
                else f"{action.mode}: {action.reason}"
            )
            changes.append(ChangeLine(
                label=f"Chiudi voce · {action.req_id}",
                before=req["text"],
                after=after_label,
            ))

    summary = (
        f"Proposta su registro direttive ({len(changes)} {'voce' if len(changes) == 1 else 'voci'}): "
        "conferma con Applica per scrivere in events.jsonl."
    )
    return _store(
        _outcome(
            workspace_id, request, origin, "proposed", "confirm",
            summary,
            changes=changes,
            reason="; ".join(warnings_text) if warnings_text else None,
        ),
        request, origin,
        undo_snapshot={"verbatim_sha256": verified_sha},
    )


def apply_queue(workspace_id: str, outcome: ActionOutcome, request: ActionRequest, row: Any) -> ActionOutcome:
    from app.modules.workspace_actions.service import ActionError, _save_outcome

    if is_synthetic_route():
        outcome.state = "refused"
        outcome.reason_code = "synthetic_origin_refused"
        outcome.reason = "Le modifiche alla coda non sono ammesse con provider_mode='fake'."
        _save_outcome(outcome)
        return outcome

    try:
        control = _control_dir(for_write=True)
    except ControlDirError as exc:
        outcome.state = "refused"
        outcome.reason_code = exc.code
        outcome.reason = str(exc)
        _save_outcome(outcome)
        return outcome

    if request.actions and isinstance(request.actions[0], DirectiveRecordAction):
        with open_sqlite_connection() as connection:
            claimed = connection.execute(
                "UPDATE workspace_actions SET state='pending_directive' WHERE id=? AND workspace_id=? AND state='proposed'",
                (outcome.action_id, workspace_id),
            ).rowcount == 1
            row = connection.execute(
                "SELECT origin_json, undo_snapshot_json FROM workspace_actions WHERE id=? AND workspace_id=?",
                (outcome.action_id, workspace_id),
            ).fetchone()
            connection.commit()
        if not claimed or row is None:
            raise ActionError("action_not_proposed", "Action is not proposed or is already being applied.", 409)
        meta = json.loads(row["undo_snapshot_json"]) if row["undo_snapshot_json"] else {}
        return _execute_directive_record(
            workspace_id=workspace_id,
            outcome=outcome,
            request=request,
            action=request.actions[0],
            origin=ActionOrigin.model_validate_json(row["origin_json"]),
            control=control,
            meta=meta,
        )

    with open_sqlite_connection() as connection:
        claimed = connection.execute(
            "UPDATE workspace_actions SET state='applying' WHERE id=? AND workspace_id=? AND state='proposed'",
            (outcome.action_id, workspace_id),
        ).rowcount == 1
        connection.commit()
    if not claimed:
        raise ActionError("action_not_proposed", "Action is not proposed or is already being applied.", 409)

    origin = ActionOrigin.model_validate_json(row["origin_json"])
    try:
        metadata = json.loads(row["undo_snapshot_json"] or "{}")
    except json.JSONDecodeError:
        metadata = {}
    verify_err = "Provenienza originale della proposta non verificata."
    if (
        origin.kind == "local" and origin.interaction_id
        and origin == outcome.origin
        and row["tier"] == outcome.tier == "confirm"
        and origin.thread_id == row["thread_id"]
        and origin.interaction_id == row["interaction_id"]
        and isinstance(metadata, dict) and metadata.get("verbatim_sha256")
    ):
        _, verified_sha, _, verify_err = _load_verified_interaction(
            workspace_id, origin.thread_id, origin.interaction_id
        )
        if verify_err is None and verified_sha != metadata["verbatim_sha256"]:
            verify_err = "Il messaggio originale è cambiato dopo la proposta."
    if verify_err is not None:
        outcome.state = "refused"
        outcome.reason_code = "unverified_provenance"
        outcome.reason = verify_err
        _save_outcome(outcome)
        return outcome

    cm = _load_commitments()
    prior_by_id: dict[str, dict[str, Any]] = {}
    created_ids: list[str] = []
    changes: list[ChangeLine] = []
    try:
        for action in request.actions:
            if isinstance(action, QueueAddAction):
                ev, _ = cm.add_requirement(
                    control,
                    kind=action.kind,
                    text=action.text,
                    origins=["chat-maintainer"],
                    lane=action.lane if action.kind == "task" else None,
                    after=action.after if action.kind == "task" and not action.first else None,
                    done_criterion=action.done_criterion or "",
                    specs=action.specs or None,
                    surface="ui" if action.lane in ("F", "ui", "frontend") else "non-ui",
                )
                created_id = str(ev["id"])
                if action.kind == "task" and action.first:
                    cm.move_requirement(
                        control,
                        created_id,
                        lane=action.lane,
                        first=True,
                        reason="Inserita in cima alla coda da conferma chat",
                    )
                created_ids.append(created_id)
                changes.append(ChangeLine(
                    label=f"Aggiunta · {created_id}",
                    before=None,
                    after=f"lane {action.lane}: {action.text}",
                ))
            elif isinstance(action, QueueCloseAction):
                if proof_err := _validate_proof_present(action):
                    raise ValueError(proof_err)
                state_cur, _ = cm.load_state(control)
                was = state_cur["requirements"].get(action.req_id)
                if not was:
                    raise ValueError(f"Voce {action.req_id} non trovata.")
                prior_by_id.setdefault(action.req_id, _snapshot_of(was))
                if action.mode == "partial_done":
                    res, _ = cm.partial_done(
                        control,
                        action.req_id,
                        completed_text=action.completed_text or "",
                        remaining_text=action.remaining_text or "",
                        pr=action.pr,
                        test_ref=action.test_ref,
                        guard=action.guard or "",
                    )
                    created_ids.append(str(res["done_id"]))
                    created_ids.append(str(res["remaining_id"]))
                    changes.append(ChangeLine(
                        label=f"Chiusura parziale · {action.req_id}",
                        before="open",
                        after=f"done={res['done_id']} · residuo={res['remaining_id']}",
                    ))
                elif action.mode == "done":
                    cm.mark_done(
                        control,
                        action.req_id,
                        pr=action.pr,
                        test_ref=action.test_ref,
                        guard=action.guard or "",
                    )
                    changes.append(ChangeLine(label=f"Chiusa · {action.req_id}", before="open", after="done"))
                elif action.mode == "supersede":
                    superseded_ev, _ = cm.add_requirement(
                        control,
                        kind="rule",
                        text=f"Sostituzione esplicita: {action.reason}",
                        origins=["chat-maintainer"],
                    )
                    replacement_id = str(superseded_ev["id"])
                    created_ids.append(replacement_id)
                    cm.supersede_requirements(control, replacement_id, replaces=[action.req_id], reason=action.reason)
                    changes.append(ChangeLine(label=f"Sostituita · {action.req_id}", before="open", after="superseded"))
    except ValueError as exc:
        outcome.state = "refused"
        outcome.reason_code = "proof_required" if "prova" in str(exc).lower() else "apply_failed"
        outcome.reason = str(exc)
        _save_outcome(outcome)
        return outcome

    state_after, _ = cm.load_state(control)
    reqs_after = state_after["requirements"]
    revs_after = state_after["revisions"]
    restore_snapshots: list[dict[str, Any]] = list(prior_by_id.values())
    expected_revisions: dict[str, int] = {
        rid: int(revs_after.get(rid, reqs_after[rid].get("revision", 1)))
        for rid in prior_by_id
        if rid in reqs_after
    }
    for cid in created_ids:
        if cid in reqs_after and cid not in prior_by_id:
            restore_snapshots.append(_superseded_snapshot_for_new(reqs_after[cid]))
            expected_revisions[cid] = int(revs_after.get(cid, reqs_after[cid].get("revision", 1)))

    _export_live_md_if_configured(cm, control)
    outcome.state = "applied"
    outcome.changes = changes
    outcome.summary = f"Registro direttive aggiornato ({len(changes)} {'voce' if len(changes) == 1 else 'voci'})."
    outcome.undo_available = bool(restore_snapshots)
    _save_outcome(
        outcome,
        undo_snapshot={
            "kind": "restore_snapshots",
            "restore_snapshots": restore_snapshots,
            "expected_revisions": expected_revisions,
        } if restore_snapshots else None,
    )
    return outcome


def _finish_directive_undo(
    workspace_id: str, outcome: ActionOutcome, snap: dict[str, Any], control: Path,
) -> ActionOutcome:
    """Replay undo stages from committed register and ledger evidence."""
    from app.modules.workspace_actions.service import ActionError, _save_outcome

    cm = _load_commitments()
    devctx = _load_devctx()
    actor = f"local-chat-undo:{outcome.action_id}"
    restore_snapshots = snap.get("restore_snapshots") or []
    expected_revisions = {str(k): int(v) for k, v in (snap.get("expected_revisions") or {}).items()}
    restored_committed = not restore_snapshots
    try:
        if restore_snapshots:
            events, _ = cm.read_events(control)
            restored = {str(ev.get("id")) for ev in events if ev.get("op") == "restore_snapshot" and ev.get("actor") == actor}
            targets = {str(item["id"]) for item in restore_snapshots}
            if restored and restored != targets:
                raise ValueError("undo restore events are incomplete")
            if not restored:
                cm.restore_requirements(
                    control, restore_snapshots, expected_revisions=expected_revisions,
                    reason="Annullamento direttiva da chat locale", actor=actor,
                )
            restored_committed = True
        directive_id = str(snap["directive_id"])
        env = _devctx_env(control)
        ledger = devctx.read_ledger(env)
        retraction = next(
            (entry for entry in ledger if entry.get("kind") == "directive_retraction"
             and directive_id in (entry.get("supersedes") or [])
             and (entry.get("author") == actor)), None,
        )
        if retraction is None:
            exposed = _is_exposed_to_running_turn(directive_id)
            retraction = devctx.retract_directive(
                env, directive_id, reason="Annullamento direttiva da chat locale",
                author=actor, exposed_to_running_turn=exposed,
            )
        else:
            exposed = bool((retraction.get("meta") or {}).get("exposed_to_running_turn"))
    except ValueError as exc:
        outcome.state = "undoing" if restored_committed else "applied"
        outcome.reason_code = "undo_conflict" if "conflict" in str(exc).lower() else "undo_failed"
        outcome.reason = str(exc)
        _save_outcome(outcome, undo_snapshot=snap)
        raise ActionError(outcome.reason_code, str(exc), 409) from exc

    _export_live_md_if_configured(cm, control)
    outcome.state = "undone"
    outcome.undo_available = False
    if isinstance(outcome.receipt, dict):
        outcome.receipt = {
            **outcome.receipt, "undo_status": "undone",
            "exposed_to_running_turn": exposed, "retraction_id": str(retraction["id"]),
        }
    outcome.summary = f"Annullata: {outcome.summary}"
    if exposed:
        outcome.summary += " (nota: un turno del supervisor era in esecuzione)."
    _save_outcome(outcome, undo_snapshot=snap)
    return outcome


def undo_queue(workspace_id: str, outcome: ActionOutcome, row: Any) -> ActionOutcome:
    from app.modules.workspace_actions.service import ActionError, _save_outcome

    if is_synthetic_route():
        raise ActionError("synthetic_origin_refused", "Annullamento della coda non disponibile in modalità simulata.", 409)
    raw_snap = row["undo_snapshot_json"]
    if not raw_snap:
        raise ActionError("undo_unavailable", "Nessuno snapshot di annullamento disponibile.", 409)
    snap = json.loads(raw_snap)

    try:
        control = _control_dir(for_write=True)
    except ControlDirError as exc:
        raise ActionError(exc.code, str(exc), 409) from exc

    with open_sqlite_connection() as connection:
        claimed = connection.execute(
            "UPDATE workspace_actions SET state='undoing' WHERE id=? AND workspace_id=? AND state='applied'",
            (outcome.action_id, workspace_id),
        ).rowcount == 1
        connection.commit()
    if not claimed:
        raise ActionError("undo_unavailable", "Questa azione è già in annullamento.", 409)

    if snap.get("kind") == _DIRECTIVE_OP and snap.get("directive_id"):
        return _finish_directive_undo(workspace_id, outcome, snap, control)

    cm = _load_commitments()
    restore_snapshots = snap.get("restore_snapshots") or []
    expected_revisions = snap.get("expected_revisions") or {}
    exposed = False
    retraction_id: str | None = None
    try:
        if restore_snapshots:
            cm.restore_requirements(
                control,
                restore_snapshots,
                expected_revisions={str(k): int(v) for k, v in expected_revisions.items()},
                reason="Annullamento modifica coda/direttiva da chat locale",
                actor="local-chat-undo",
            )
        if snap.get("kind") == _DIRECTIVE_OP and snap.get("directive_id"):
            directive_id = str(snap["directive_id"])
            exposed = _is_exposed_to_running_turn(directive_id)
            devctx = _load_devctx()
            env = _devctx_env(control)
            retraction = devctx.retract_directive(
                env,
                directive_id,
                reason="Annullamento direttiva da chat locale",
                author="local-chat-undo",
                exposed_to_running_turn=exposed,
            )
            retraction_id = str(retraction["id"])
    except Exception as exc:
        outcome.state = "applied"
        is_conflict = "conflict" in str(exc).lower()
        outcome.reason_code = "undo_conflict" if is_conflict else "undo_failed"
        outcome.reason = str(exc)
        if isinstance(outcome.receipt, dict) and is_conflict:
            outcome.receipt = {**outcome.receipt, "undo_status": "conflict"}
        _save_outcome(outcome)
        raise ActionError(outcome.reason_code, str(exc), 409) from exc

    _export_live_md_if_configured(cm, control)
    outcome.state = "undone"
    outcome.undo_available = False
    if isinstance(outcome.receipt, dict):
        updated_receipt = {
            **outcome.receipt,
            "undo_status": "undone",
            "exposed_to_running_turn": exposed,
        }
        if retraction_id is not None:
            updated_receipt["retraction_id"] = retraction_id
        outcome.receipt = updated_receipt
    outcome.summary = f"Annullata: {outcome.summary}"
    if exposed:
        outcome.summary += " (nota: un turno del supervisor era in esecuzione)."
    _save_outcome(outcome)
    return outcome

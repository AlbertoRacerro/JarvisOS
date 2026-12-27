"""Workspace actions for Git-versioned living Markdown memory (``surface="memory"``).

Updates to the 6 factual files apply immediately with an automatic Git commit
and full ``Undo``. Edits to ``STYLE_AND_COLLABORATION.md`` are allowed ONLY when
``user_requested_style_change=True`` (explicit user instruction).
"""
from __future__ import annotations

import json
from typing import Any

from app.core.database import open_sqlite_connection
from app.modules.ai.sensitivity import deterministic_floor_trigger
from app.modules.memory.living_memory import (
    STYLE_FILE,
    apply_memory_update,
    restore_memory_snapshot,
)
from app.modules.workspace_actions.models import (
    ActionOrigin,
    ActionOutcome,
    ActionRequest,
    ChangeLine,
    MemoryUpdateAction,
)


def _canonical(value: object) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)


def memory_has_secret(request: ActionRequest) -> bool:
    trigger = deterministic_floor_trigger(
        "\n".join(
            part
            for part in (
                _canonical([action.model_dump(mode="json") for action in request.actions]),
                request.rationale,
            )
            if part
        )
    )
    return bool(trigger and trigger[0] == "S4")


def redact_memory_request(request: ActionRequest) -> ActionRequest:
    redacted = []
    for action in request.actions:
        updates = {
            key: "[redacted]"
            for key, value in action
            if isinstance(value, str) and key not in ("op", "file", "mode")
        }
        redacted.append(action.model_copy(update=updates))
    return request.model_copy(update={"base_revision": "[redacted]", "rationale": None, "actions": redacted})


def submit_memory(workspace_id: str, request: ActionRequest, origin: ActionOrigin) -> ActionOutcome:
    from app.modules.workspace_actions.service import _outcome, _store

    if memory_has_secret(request):
        redacted = redact_memory_request(request)
        return _store(
            _outcome(
                workspace_id, redacted, origin, "refused", "none",
                "Aggiornamento memoria rifiutato.",
                reason="Rilevato contenuto sensibile o segreto (S4).",
                reason_code="secret_detected",
            ),
            redacted, origin,
        )

    if origin.kind != "local":
        return _store(
            _outcome(
                workspace_id, request, origin, "refused", "none",
                "Aggiornamento memoria consentito solo in locale.",
                reason="La memoria locale può essere modificata solo da chat locale.",
                reason_code="local_only",
            ),
            request, origin,
        )

    for action in request.actions:
        if isinstance(action, MemoryUpdateAction) and action.file == STYLE_FILE and not action.user_requested_style_change:
            return _store(
                _outcome(
                    workspace_id, request, origin, "refused", "none",
                    "Modifica allo stile rifiutata.",
                    reason="STYLE_AND_COLLABORATION.md può essere modificato solo su richiesta esplicita dell'utente.",
                    reason_code="style_requires_explicit_request",
                ),
                request, origin,
            )

    undo_steps: list[dict[str, Any]] = []
    changes: list[ChangeLine] = []
    last_sha: str | None = None
    try:
        for action in request.actions:
            if not isinstance(action, MemoryUpdateAction):
                raise ValueError("Unsupported action on memory surface")
            res = apply_memory_update(
                filename=action.file,
                mode=action.mode,
                content=action.content,
                old_text=action.old_text,
                section=action.section,
                reason=action.reason or request.rationale or "chat update",
                user_requested_style_change=action.user_requested_style_change,
            )
            if res["changed"]:
                undo_steps.append({"file": action.file, "before_text": res["before_text"]})
                last_sha = res["commit_sha"] or last_sha
                label = action.file
                before_snip = (action.old_text or "")[:120] or None
                after_snip = (action.content or "(rimosso)")[:180]
                changes.append(ChangeLine(label=label, before=before_snip, after=after_snip))
    except (ValueError, PermissionError, OSError) as exc:
        # Roll back any earlier step in the batch on partial failure.
        for step in reversed(undo_steps):
            try:
                restore_memory_snapshot(filename=step["file"], before_text=step["before_text"], reason="rollback failed batch")
            except Exception:
                pass
        return _store(
            _outcome(
                workspace_id, request, origin, "refused", "none",
                "Aggiornamento memoria non riuscito.",
                reason=str(exc),
                reason_code="memory_update_failed",
            ),
            request, origin,
        )

    if not undo_steps:
        out_noop = _outcome(
            workspace_id, request, origin, "applied", "immediate",
            "Memoria già aggiornata (nessuna modifica necessaria).",
            changes=[],
        )
        out_noop.undo_available = False
        return _store(out_noop, request, origin)

    files_changed = ", ".join(dict.fromkeys(step["file"] for step in undo_steps))
    summary = f"Memoria aggiornata: {files_changed}"
    outcome = _outcome(
        workspace_id, request, origin, "applied", "immediate",
        summary,
        changes=changes,
    )
    outcome.result_revision = last_sha or "git"
    outcome.undo_available = True
    return _store(outcome, request, origin, undo_snapshot={"memory_undo_steps": undo_steps})


def undo_memory(workspace_id: str, outcome: ActionOutcome, row: Any) -> ActionOutcome:
    from app.modules.workspace_actions.service import ActionError, _save_outcome

    raw_snap = row["undo_snapshot_json"]
    if not raw_snap:
        raise ActionError("undo_unavailable", "Nessuno snapshot precedente disponibile per l'annullamento.", 409)
    payload = json.loads(raw_snap)
    steps = payload.get("memory_undo_steps")
    if not isinstance(steps, list) or not steps:
        raise ActionError("undo_unavailable", "Nessuno snapshot precedente disponibile per l'annullamento.", 409)

    with open_sqlite_connection() as connection:
        claimed = connection.execute(
            "UPDATE workspace_actions SET state='undoing' WHERE id=? AND workspace_id=? AND state='applied'",
            (outcome.action_id, workspace_id),
        ).rowcount == 1
        connection.commit()
    if not claimed:
        raise ActionError("undo_unavailable", "Questa azione è già in annullamento.", 409)

    last_sha: str | None = None
    try:
        for step in reversed(steps):
            res = restore_memory_snapshot(
                filename=str(step["file"]),
                before_text=str(step["before_text"]),
                reason=f"undo action {outcome.action_id[:8]}",
            )
            last_sha = res.get("commit_sha") or last_sha
    except Exception as exc:
        _save_outcome(outcome)
        raise ActionError("undo_failed", str(exc)[:400], 409) from exc

    outcome.state = "undone"
    outcome.undo_available = False
    outcome.result_revision = last_sha or "git"
    outcome.summary = f"Annullata: {outcome.summary}"
    _save_outcome(outcome)
    return outcome

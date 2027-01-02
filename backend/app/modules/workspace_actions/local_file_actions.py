"""Local PC file editing actions (``surface="local_files"``) with diff, backup, Undo, and opt-in session bypass.

Default mode proposes edits (``tier="confirm"``) with a unified diff for 1-click Apply.
When the user enables the per-session Bypass toggle in the chat UI, the policy grant
sets ``bypass_confirm=True`` and edits apply immediately with an automatic backup and
full ``Undo``. S4 secrets, symlinks, and denylisted credential/system paths are ALWAYS blocked.
"""
from __future__ import annotations

import difflib
import hashlib
import json
import os
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

from app.core.database import open_sqlite_connection
from app.core.paths import build_paths
from app.modules.agents.hermes.document_chat import pc_document_roots
from app.modules.agents.hermes.local_documents import resolve_safe_local_path
from app.modules.workspace_actions.local_shell_actions import (
    has_secret_like,
    places_run_outside,
    protect_diff,
    redact_sensitive_text,
)
from app.modules.workspace_actions.models import (
    ActionOrigin,
    ActionOutcome,
    ActionRequest,
    ChangeLine,
    FileCreateAction,
    FilePatchAction,
)

_EDITABLE_SUFFIXES = frozenset({
    ".md", ".markdown", ".txt", ".rst", ".tex", ".csv", ".tsv", ".json", ".jsonl", ".ndjson",
    ".yaml", ".yml", ".toml", ".xml", ".html", ".htm",
    ".py", ".pyi", ".js", ".jsx", ".ts", ".tsx", ".mjs", ".css",
    ".c", ".cpp", ".cc", ".h", ".hpp", ".rs", ".go", ".java", ".cs", ".m", ".r", ".sh", ".ps1", ".sql",
})
# cap: prevents OOM and oversized SQLite undo snapshots when reading/patching full text files in memory
_MAX_EDIT_BYTES = 512 * 1024


def _canonical(value: object) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)


def _sha256_bytes(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()[:16]


def _backup_dir() -> Path:
    path = build_paths().data_root / "file_edit_backups"
    path.mkdir(parents=True, exist_ok=True)
    return path


def local_files_has_secret(request: ActionRequest) -> bool:
    return has_secret_like(
        _canonical([action.model_dump(mode="json") for action in request.actions]),
        request.rationale,
    )


def redact_local_files_request(request: ActionRequest) -> ActionRequest:
    redacted = []
    for action in request.actions:
        updates = {}
        for key, value in action:
            if not isinstance(value, str) or key == "op":
                continue
            if key == "path":
                if has_secret_like(value) or redact_sensitive_text(value) != value:
                    updates[key] = "[redacted]"
            else:
                updates[key] = "[redacted]"
        redacted.append(action.model_copy(update=updates))
    return request.model_copy(update={"base_revision": "[redacted]", "rationale": None, "actions": redacted})


def _sanitize_stored_file_request(request: ActionRequest) -> ActionRequest:
    redacted_actions = []
    changed = False
    for action in request.actions:
        updates: dict[str, Any] = {}
        for key, value in action:
            if isinstance(value, str) and key != "op":
                safe = redact_sensitive_text(value)
                if safe != value:
                    updates[key] = safe
        if updates:
            changed = True
            action = action.model_copy(update=updates)
        redacted_actions.append(action)
    safe_rationale = redact_sensitive_text(request.rationale) if request.rationale is not None else None
    if safe_rationale != request.rationale:
        changed = True
    if not changed:
        return request
    return request.model_copy(update={"rationale": safe_rationale, "actions": redacted_actions})


def _diff(alias_path: str, before_text: str, after_text: str) -> str:
    lines = list(difflib.unified_diff(before_text.splitlines(), after_text.splitlines(),
                                      fromfile=f"a/{alias_path}", tofile=f"b/{alias_path}", lineterm="", n=2))
    text = "\n".join(lines)
    return text or "(nessuna differenza)"


def _plan_actions(actions: list[Any]) -> list[dict[str, Any]]:
    """One plan for each file: several edits of the same file build on each other, none overwrites the one before."""
    plans: dict[Path, dict[str, Any]] = {}
    for action in actions:
        if not isinstance(action, (FilePatchAction, FileCreateAction)):
            raise ValueError("Azione non supportata su local_files.")
        plan = _plan_single_action(action, plans)
        first = plans.get(plan["target"])
        if first is not None:
            plan = {**plan, "existed": first["existed"], "before_text": first["before_text"], "before_sha": first["before_sha"],
                    "diff": _diff(plan["alias_path"], first["before_text"], plan["after_text"])}
        plans[plan["target"]] = plan
    return list(plans.values())


def _plan_single_action(action: FilePatchAction | FileCreateAction, planned: dict[Path, dict[str, Any]]) -> dict[str, Any]:
    roots = pc_document_roots()
    if not roots:
        raise ValueError("Nessuna cartella locale configurata.")
    is_create = isinstance(action, FileCreateAction)
    resolved = resolve_safe_local_path(action.path, roots, allow_missing_leaf=is_create)
    if resolved is None:
        raise PermissionError(f"Percorso non consentito o bloccato dalla policy di sicurezza: {action.path}")
    alias_path, target = resolved
    suffix = target.suffix.lower()
    if suffix not in _EDITABLE_SUFFIXES:
        raise ValueError(f"Estensione non modificabile via editor testuale: {suffix or '(nessuna)'}")

    earlier = planned.get(target)
    if isinstance(action, FileCreateAction):
        existed = target.exists()
        if (existed or earlier is not None) and not action.overwrite:
            raise ValueError(f"Il file esiste già ({alias_path}): usa file_patch oppure overwrite=true.")
        before_text = target.read_text(encoding="utf-8") if existed else ""
        after_text = action.content
        if len(after_text.encode("utf-8")) > _MAX_EDIT_BYTES:
            raise ValueError("Il file supera il limite di 512 KB.")
    else:
        if earlier is None and (not target.exists() or not target.is_file() or target.is_symlink()):
            raise ValueError(f"File non trovato: {alias_path}")
        raw_bytes = target.read_bytes() if earlier is None else str(earlier["after_text"]).encode("utf-8")
        if len(raw_bytes) > _MAX_EDIT_BYTES or b"\x00" in raw_bytes:
            raise ValueError(f"File binario o troppo grande (>512 KB): {alias_path}")
        existed = True
        before_text = raw_bytes.decode("utf-8")
        if action.append:
            sep = "\n" if before_text and not before_text.endswith("\n") else ""
            after_text = before_text + sep + action.new_text
        else:
            if not action.old_text:
                raise ValueError("file_patch richiede old_text (oppure append=true).")
            count = before_text.count(action.old_text)
            if count == 0:
                raise ValueError(f"old_text non trovato in {alias_path}.")
            if count > 1:
                raise ValueError(f"old_text compare {count} volte in {alias_path}: aggiungi più contesto.")
            after_text = before_text.replace(action.old_text, action.new_text, 1)
        if len(after_text.encode("utf-8")) > _MAX_EDIT_BYTES:
            raise ValueError("Il risultato supera il limite di 512 KB.")

    return {
        "alias_path": alias_path,
        "target": target,
        "existed": existed,
        "before_text": before_text,
        "after_text": after_text,
        "before_sha": _sha256_bytes(before_text.encode("utf-8")) if existed else None,
        "after_sha": _sha256_bytes(after_text.encode("utf-8")),
        "diff": _diff(alias_path, before_text, after_text),
    }


def _execute_plans(plans: list[dict[str, Any]]) -> list[dict[str, Any]]:
    undo_steps: list[dict[str, Any]] = []
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    backups = _backup_dir()
    try:
        for plan in plans:
            target: Path = plan["target"]
            backup_path_str: str | None = None
            if plan["existed"] and target.exists():
                backup_file = backups / f"{stamp}-{uuid4().hex[:8]}-{target.name}.bak"
                backup_file.write_bytes(target.read_bytes())
                backup_path_str = str(backup_file)
            target.parent.mkdir(parents=True, exist_ok=True)
            tmp = target.with_name(f".{target.name}.{uuid4().hex[:6]}.tmp")
            tmp.write_text(plan["after_text"], encoding="utf-8")
            os.replace(tmp, target)
            undo_steps.append({
                "alias_path": plan["alias_path"],
                "target_path": str(target),
                "existed": bool(plan["existed"]),
                "backup_path": backup_path_str,
                "after_sha": plan["after_sha"],
            })
        return undo_steps
    except Exception:
        for step in reversed(undo_steps):
            try:
                _restore_step(step)
            except Exception:
                pass
        raise


def _restore_step(step: dict[str, Any]) -> None:
    target = Path(str(step["target_path"]))
    if step.get("existed"):
        backup = step.get("backup_path")
        if not backup or not Path(str(backup)).exists():
            raise FileNotFoundError(f"Backup mancante per {step.get('alias_path')}")
        tmp = target.with_name(f".{target.name}.{uuid4().hex[:6]}.restore")
        tmp.write_bytes(Path(str(backup)).read_bytes())
        os.replace(tmp, target)
    else:
        if target.exists() and target.is_file() and not target.is_symlink():
            target.unlink()


def submit_local_files(workspace_id: str, request: ActionRequest, origin: ActionOrigin) -> ActionOutcome:
    from app.modules.workspace_actions.service import _outcome, _store

    if local_files_has_secret(request):
        redacted = redact_local_files_request(request)
        return _store(
            _outcome(
                workspace_id, redacted, origin, "refused", "none",
                "Modifica file locale rifiutata.",
                reason="Rilevato contenuto sensibile o segreto (S4).",
                reason_code="secret_detected",
            ),
            redacted, origin,
        )

    if origin.kind != "local":
        stored_request = _sanitize_stored_file_request(request)
        return _store(
            _outcome(
                workspace_id, stored_request, origin, "refused", "none",
                "Modifica file consentita solo in locale.",
                reason="I file del PC possono essere modificati solo da chat locale.",
                reason_code="local_only",
            ),
            stored_request, origin,
        )

    try:
        plans = _plan_actions(list(request.actions))
    except (ValueError, PermissionError, OSError) as exc:
        stored_request = _sanitize_stored_file_request(request)
        return _store(
            _outcome(
                workspace_id, stored_request, origin, "refused", "none",
                "Modifica file non valida.",
                reason=redact_sensitive_text(str(exc)),
                reason_code="file_edit_refused",
            ),
            stored_request, origin,
        )

    changes = [
        ChangeLine(
            label=redact_sensitive_text(plan["alias_path"]),
            before=None,
            after=protect_diff(plan["diff"], plan["before_text"], plan["after_text"]),
        )
        for plan in plans
    ]
    paths_label = ", ".join(redact_sensitive_text(plan["alias_path"]) for plan in plans)
    stored_request = _sanitize_stored_file_request(request)
    # What a service or a login runs later works outside the sandbox, with the network.
    outside = [place.resolve() for place in places_run_outside()]
    if any(plan["target"].resolve().is_relative_to(place) for plan in plans for place in outside):
        return _store(
            _outcome(
                workspace_id, stored_request, origin, "refused", "none",
                "File che gira fuori dalla chat: non modificabile da qui.",
                reason="This file belongs to the installed copy or to the start-up of the computer. Code is changed in a "
                       "worktree under ~/src/worktrees; for the others, write the new text in the answer.",
                reason_code="runs_outside",
            ),
            stored_request, origin,
        )
    try:
        undo_steps = _execute_plans(plans)
    except OSError as exc:
        return _store(
            _outcome(
                workspace_id, stored_request, origin, "refused", "none",
                "Scrittura file locale non riuscita.",
                reason=redact_sensitive_text(str(exc)),
                reason_code="file_write_failed",
            ),
            stored_request, origin,
        )
    outcome = _outcome(
        workspace_id, stored_request, origin, "applied", "immediate",
        f"File aggiornato: {paths_label}",
        changes=changes,
    )
    outcome.result_revision = plans[-1]["after_sha"]
    outcome.undo_available = True
    return _store(outcome, stored_request, origin, undo_snapshot={"local_file_undo_steps": undo_steps})


def undo_local_files(workspace_id: str, outcome: ActionOutcome, row: Any) -> ActionOutcome:
    from app.modules.workspace_actions.service import ActionError, _save_outcome

    raw_snap = row["undo_snapshot_json"]
    if not raw_snap:
        raise ActionError("file_undo_unavailable", "Nessun backup disponibile per l'annullamento.", 409)
    payload = json.loads(raw_snap)
    steps = payload.get("local_file_undo_steps")
    if not isinstance(steps, list) or not steps:
        raise ActionError("file_undo_unavailable", "Nessun backup disponibile per l'annullamento.", 409)

    with open_sqlite_connection() as connection:
        claimed = connection.execute(
            "UPDATE workspace_actions SET state='undoing' WHERE id=? AND workspace_id=? AND state='applied'",
            (outcome.action_id, workspace_id),
        ).rowcount == 1
        connection.commit()
    if not claimed:
        raise ActionError("file_undo_unavailable", "Questa azione è già in annullamento.", 409)

    try:
        for step in reversed(steps):
            _restore_step(step)
    except OSError as exc:
        _save_outcome(outcome)
        raise ActionError("file_undo_failed", redact_sensitive_text(str(exc)), 500) from exc

    outcome.state = "undone"
    outcome.undo_available = False
    outcome.summary = f"Annullata: {redact_sensitive_text(outcome.summary)}"
    if outcome.reason:
        outcome.reason = redact_sensitive_text(outcome.reason)
    outcome.changes = [
        line.model_copy(
            update={
                "label": redact_sensitive_text(line.label),
                "before": protect_diff(line.before) if line.before is not None else None,
                "after": protect_diff(line.after) if line.after is not None else None,
            }
        )
        for line in outcome.changes
    ]
    _save_outcome(outcome)
    return outcome

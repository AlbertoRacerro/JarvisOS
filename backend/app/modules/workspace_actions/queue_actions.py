"""Editable supervisor queue actions: immediate reorder/pause with Undo, 1-click confirm for add/close."""

from __future__ import annotations

import importlib.util
import json
import os
import re
from pathlib import Path
from typing import Any

from app.core.database import open_sqlite_connection
from app.modules.ai.sensitivity import deterministic_floor_trigger
from app.modules.workspace_actions.models import (
    ActionOrigin,
    ActionOutcome,
    ActionRequest,
    ChangeLine,
    QueueAddAction,
    QueueCloseAction,
    QueueMoveAction,
    QueueSetStateAction,
)

_SCRIPT = Path(__file__).resolve().parents[4] / "scripts" / "commitments.py"
_IMMEDIATE_OPS = frozenset({"queue_move", "queue_set_state"})
_CONFIRM_OPS = frozenset({"queue_add", "queue_close"})


def _load_commitments() -> Any:
    spec = importlib.util.spec_from_file_location("commitments", _SCRIPT)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _control_dir() -> Path:
    return Path(os.environ.get("JARVIS_CONTROL_DIR", Path.home() / "jarvis-control/work")).expanduser()


def _canonical(value: object) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)


def _secret_like(*texts: str | None) -> bool:
    trigger = deterministic_floor_trigger("\n".join(text for text in texts if text))
    return bool(trigger and trigger[0] == "S4")


def queue_has_secret(request: ActionRequest) -> bool:
    return _secret_like(
        _canonical([action.model_dump(mode="json") for action in request.actions]),
        request.rationale,
        request.base_revision,
    )


def redact_queue_request(request: ActionRequest) -> ActionRequest:
    redacted = []
    for action in request.actions:
        updates = {
            key: "[redacted]"
            for key, value in action
            if isinstance(value, str) and key not in ("op", "kind", "queue_state", "mode")
        }
        redacted.append(action.model_copy(update=updates))
    return request.model_copy(update={"base_revision": "[redacted]", "rationale": None, "actions": redacted})


def _tokens(text: str) -> set[str]:
    return {w for w in re.findall(r"[a-zA-ZÀ-ÿ0-9]{4,}", (text or "").lower())}


def _find_similar_open(state: dict[str, Any], text: str) -> list[dict[str, str]]:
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
            hits.append((overlap, {"id": req["id"], "lane": str(req.get("lane") or ""), "text": req["text"][:140]}))
    hits.sort(key=lambda pair: -pair[0])
    return [item for _, item in hits[:3]]


def _plain_move_reason(reason: str | None, fallback: str) -> str:
    cleaned = re.sub(r"[`#<>/\\]|\b(?:req-|R-\d|contra-|L20\d\d|[mj]-20\d\d)|\b(?=[a-f]*\d)[0-9a-f]{7,}\b", "", reason or "", flags=re.I)
    cleaned = " ".join(cleaned.split())[:170].strip(" ,;:-")
    return cleaned or fallback


def _export_live_md_if_configured(cm: Any, control: Path) -> None:
    out_env = os.environ.get("JARVISOS_LIVE_QUEUE_MD", "").strip()
    if out_env:
        try:
            cm.export_live_markdown(control, Path(out_env))
        except OSError:
            pass


def submit_queue(workspace_id: str, request: ActionRequest, origin: ActionOrigin) -> ActionOutcome:
    from app.modules.workspace_actions.service import _outcome, _store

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

    ops = {action.op for action in request.actions}
    if ops & _IMMEDIATE_OPS and ops & _CONFIRM_OPS:
        return _store(
            _outcome(
                workspace_id, request, origin, "refused", "none",
                "Richiesta mista non valida.",
                reason="Invia riordini/pause separatamente da aggiunte o chiusure di direttive.",
                reason_code="mixed_queue_tier",
            ),
            request, origin,
        )

    cm = _load_commitments()
    control = _control_dir()
    state, _ = cm.load_state(control)
    reqs = state["requirements"]

    # Immediate tier: queue_move and queue_set_state -> apply right away with full Undo snapshot
    if ops <= _IMMEDIATE_OPS:
        undo_steps: list[dict[str, Any]] = []
        changes: list[ChangeLine] = []
        try:
            for action in request.actions:
                if isinstance(action, QueueMoveAction):
                    req = reqs.get(action.req_id)
                    if not req or req["kind"] != "task" or req["status"] == "superseded":
                        raise ValueError(f"Voce {action.req_id} non trovata o non attiva.")
                    old_lane = str(req.get("lane") or cm.DEFAULT_LANE)
                    old_lane_list = list(state["lanes"].get(old_lane, []))
                    old_idx = old_lane_list.index(action.req_id) if action.req_id in old_lane_list else -1
                    prev_after = old_lane_list[old_idx - 1] if old_idx > 0 else None
                    prev_first = old_idx == 0
                    cm.move_requirement(
                        control,
                        action.req_id,
                        lane=action.lane,
                        after=action.after,
                        first=action.first,
                        reason=_plain_move_reason(action.reason, "Riordino coda da chat"),
                    )
                    undo_steps.append({
                        "op": "move",
                        "req_id": action.req_id,
                        "lane": old_lane,
                        "first": prev_first,
                        "after": prev_after,
                    })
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
                    old_qstate = str(req.get("queue_state") or "active")
                    old_reason = str(req.get("queue_state_reason") or "")
                    cm.set_queue_state(
                        control,
                        action.req_id,
                        queue_state=action.queue_state,
                        reason=action.reason or ("Messa in pausa da chat" if action.queue_state == "paused" else "Ripresa da chat"),
                    )
                    undo_steps.append({
                        "op": "queue_state",
                        "req_id": action.req_id,
                        "queue_state": old_qstate,
                        "reason": old_reason or "Ripristino stato precedente",
                    })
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
                    reason=str(exc)[:400],
                    reason_code="invalid_queue_action",
                ),
                request, origin,
            )

        _export_live_md_if_configured(cm, control)
        summary = f"Coda aggiornata ({len(changes)} {'modifica' if len(changes) == 1 else 'modifiche'})."
        out = _outcome(
            workspace_id, request, origin, "applied", "immediate",
            summary,
            changes=changes,
        )
        out.undo_available = True
        return _store(
            out,
            request, origin,
            undo_snapshot={"steps": list(reversed(undo_steps))},
        )

    # Confirm tier: queue_add and queue_close -> ALWAYS proposed for 1-click user confirmation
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
                after=action.text[:200],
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
            after_label = (
                f"Parziale: fatto '{action.completed_text[:90]}' · resta '{action.remaining_text[:90]}'"
                if action.mode == "partial_done" and action.completed_text and action.remaining_text
                else f"{action.mode}: {action.reason[:120]}"
            )
            changes.append(ChangeLine(
                label=f"Chiudi voce · {action.req_id}",
                before=req["text"][:140],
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
    )


def _archive_rule(cm: Any, control: Any) -> str:
    """The rule under which dropped items are kept: the register deletes nothing."""
    for item in cm.load_state(control)[0]["requirements"].values():
        if item["kind"] == "rule" and item["status"] != "superseded" and "Archivio" in item["text"]:
            return str(item["id"])
    added, _ = cm.add_requirement(control, kind="rule", text="Archivio voci superate o scartate su conferma del maintainer.",
                                  origins=["chat-maintainer"])
    return str(added["id"])


def apply_queue(workspace_id: str, outcome: ActionOutcome, request: ActionRequest) -> ActionOutcome:
    from app.modules.workspace_actions.service import ActionError, _save_outcome

    with open_sqlite_connection() as connection:
        claimed = connection.execute(
            "UPDATE workspace_actions SET state='applying' WHERE id=? AND workspace_id=? AND state='proposed'",
            (outcome.action_id, workspace_id),
        ).rowcount == 1
        connection.commit()
    if not claimed:
        raise ActionError("action_not_proposed", "Action is not proposed or is already being applied.", 409)

    cm = _load_commitments()
    control = _control_dir()
    undo_steps: list[dict[str, Any]] = []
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
                created_id = ev["id"]
                if action.kind == "task" and action.first:
                    cm.move_requirement(
                        control,
                        created_id,
                        lane=action.lane,
                        first=True,
                        reason="Inserita in cima alla coda da conferma chat",
                    )
                undo_steps.append({"op": "archive_added", "req_id": created_id})
                changes.append(ChangeLine(
                    label=f"Aggiunta · {created_id}",
                    before=None,
                    after=f"lane {action.lane}: {action.text[:180]}",
                ))
            elif isinstance(action, QueueCloseAction):
                if action.mode in {"partial_done", "supersede"}:
                    # The register never takes back an archived item: undoing writes it again, as it was.
                    was = cm.load_state(control)[0]["requirements"].get(action.req_id) or {}
                    undo_steps.append({"op": "add_again", "req_id": action.req_id, **{
                        name: was.get(name) for name in ("kind", "text", "lane", "done_criterion", "specs", "surface")}})
                if action.mode == "partial_done":
                    res, _ = cm.partial_done(
                        control,
                        action.req_id,
                        completed_text=action.completed_text or "",
                        remaining_text=action.remaining_text or "",
                        pr=action.pr,
                        test_ref=action.test_ref,
                        guard=action.guard or "backend/tests/test_commitments_ops.py",
                        maintainer_reason=action.reason if action.pr is None else None,
                    )
                    undo_steps.append({"op": "archive_added", "req_id": res["remaining_id"]})
                    changes.append(ChangeLine(
                        label=f"Chiusura parziale · {action.req_id}",
                        before="open",
                        after=f"done={res['done_id']} · residuo={res['remaining_id']}",
                    ))
                elif action.mode == "done":
                    if action.guard and (action.pr or action.test_ref):
                        cm.mark_done(
                            control, action.req_id,
                            pr=action.pr, test_ref=action.test_ref, guard=action.guard,
                        )
                    else:
                        ts = cm.iso(cm.now_utc())
                        req_id_val = action.req_id
                        reason_val = action.reason[:240]
                        cm._locked_mutate(
                            control,
                            lambda _st, rid=req_id_val, rsn=reason_val, stamp=ts: [{
                                "schema": cm.SCHEMA,
                                "op": "done",
                                "id": rid,
                                "proof": {"kind": "maintainer_chat_confirmed", "reason": rsn},
                                "ts": stamp,
                            }],
                        )
                    undo_steps.append({"op": "reopen", "req_id": action.req_id})
                    changes.append(ChangeLine(label=f"Chiusa · {action.req_id}", before="open", after="done"))
                elif action.mode == "supersede":
                    archive_id = _archive_rule(cm, control)
                    cm.supersede_requirements(control, archive_id, replaces=[action.req_id], reason=action.reason)
                    changes.append(ChangeLine(label=f"Archiviata · {action.req_id}", before="open", after="superseded"))
    except ValueError as exc:
        outcome.state = "refused"
        outcome.reason_code = "apply_failed"
        outcome.reason = str(exc)[:400]
        _save_outcome(outcome)
        return outcome

    _export_live_md_if_configured(cm, control)
    outcome.state = "applied"
    outcome.changes = changes
    outcome.summary = f"Registro direttive aggiornato ({len(changes)} {'voce' if len(changes) == 1 else 'voci'})."
    outcome.undo_available = bool(undo_steps)
    _save_outcome(outcome, undo_snapshot={"steps": list(reversed(undo_steps))} if undo_steps else None)
    return outcome


def undo_queue(workspace_id: str, outcome: ActionOutcome, row: Any) -> ActionOutcome:
    from app.modules.workspace_actions.service import ActionError, _save_outcome

    raw_snap = row["undo_snapshot_json"]
    if not raw_snap:
        raise ActionError("undo_unavailable", "Nessuno snapshot di annullamento disponibile.", 409)
    snap = json.loads(raw_snap)
    steps = snap.get("steps") or []
    with open_sqlite_connection() as connection:
        claimed = connection.execute(
            "UPDATE workspace_actions SET state='undoing' WHERE id=? AND workspace_id=? AND state='applied'",
            (outcome.action_id, workspace_id),
        ).rowcount == 1
        connection.commit()
    if not claimed:
        raise ActionError("undo_unavailable", "Questa azione è già in annullamento.", 409)

    cm = _load_commitments()
    control = _control_dir()
    try:
        for step in steps:
            op = step.get("op")
            if op == "move":
                cm.move_requirement(
                    control,
                    step["req_id"],
                    lane=step["lane"],
                    first=bool(step.get("first")),
                    after=step.get("after") if not step.get("first") else None,
                    reason="Annullamento riordino coda da chat",
                )
            elif op == "queue_state":
                cm.set_queue_state(
                    control,
                    step["req_id"],
                    queue_state=step["queue_state"],
                    reason=step.get("reason") or "Annullamento pausa coda da chat",
                )
            elif op == "add_again":
                cm.add_requirement(
                    control, kind=step["kind"], text=step["text"], origins=["chat-maintainer"],
                    lane=step.get("lane") if step["kind"] == "task" else None,
                    done_criterion=step.get("done_criterion") or "", specs=step.get("specs") or None,
                    surface=step.get("surface") or "non-ui",
                )
            elif op == "reopen":
                cm.reopen_requirement(control, step["req_id"], reason="Annullamento chiusura da chat")
            elif op == "archive_added":
                archive_id = _archive_rule(cm, control)
                if step["req_id"] != archive_id:
                    cm.supersede_requirements(
                        control, archive_id, replaces=[step["req_id"]],
                        reason="Annullamento aggiunta direttiva da chat",
                    )
    except Exception as exc:
        _save_outcome(outcome)
        raise ActionError("undo_failed", str(exc)[:400], 409) from exc

    _export_live_md_if_configured(cm, control)
    outcome.state = "undone"
    outcome.undo_available = False
    outcome.summary = f"Annullata: {outcome.summary}"
    _save_outcome(outcome)
    return outcome

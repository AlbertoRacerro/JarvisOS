"""Conversation-bound interpretation of user paper sketches.

Model output may propose the first reading. Only the server creates revisions,
accepts operator corrections and confirmation, and compiles draft handoffs.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from typing import Literal
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.core.database import open_sqlite_connection

_STRICT = ConfigDict(extra="forbid", allow_inf_nan=False)
_TTL = timedelta(days=30)


class PaperSketchError(ValueError):
    pass


class SketchDimension(BaseModel):
    model_config = _STRICT
    key: str = Field(pattern=r"^[A-Za-z][A-Za-z0-9_]{0,63}$")
    label: str = Field(min_length=1, max_length=80)
    value: float | None = None
    unit: str | None = Field(default=None, max_length=24)
    provenance: Literal["read_from_sketch", "assumed", "unreadable", "user_corrected"]
    basis: str | None = Field(default=None, max_length=200)
    required_for: list[Literal["cad", "process"]] = Field(default_factory=list, max_length=2)
    original: dict[str, object] | None = None

    @model_validator(mode="after")
    def valid_state(self) -> SketchDimension:
        if self.provenance == "unreadable":
            if self.value is not None or self.unit is not None:
                raise ValueError("An unreadable dimension has no value or unit")
        elif self.value is None or not self.unit:
            raise ValueError("A readable or corrected dimension needs a value and unit")
        if self.provenance == "assumed" and not self.basis:
            raise ValueError("An assumption needs its basis")
        if self.provenance == "user_corrected" and self.original is None:
            raise ValueError("A correction must preserve the original reading")
        if len(set(self.required_for)) != len(self.required_for):
            raise ValueError("Duplicate destination requirement")
        return self


class SketchPart(BaseModel):
    model_config = _STRICT
    part_id: str = Field(pattern=r"^[A-Za-z][A-Za-z0-9_]{0,63}$")
    kind: str = Field(min_length=1, max_length=32)
    label: str | None = Field(default=None, max_length=60)
    dimensions: dict[str, str] = Field(min_length=1, max_length=30)
    fixed: dict[str, str] = Field(default_factory=dict, max_length=3)


class SketchUnit(BaseModel):
    model_config = _STRICT
    type: str = Field(min_length=1, max_length=48)
    tag: str = Field(pattern=r"^[A-Za-z][A-Za-z0-9_]{0,63}$")


class SketchConnection(BaseModel):
    model_config = _STRICT
    source: str = Field(min_length=1, max_length=64)
    source_port: str = Field(min_length=1, max_length=32)
    target: str = Field(min_length=1, max_length=64)
    target_port: str = Field(min_length=1, max_length=32)


class SketchEndpoint(BaseModel):
    model_config = _STRICT
    kind: Literal["feed", "product"]
    unit: str = Field(min_length=1, max_length=64)
    port: str = Field(min_length=1, max_length=32)
    tag: str | None = Field(default=None, max_length=64)


class CadConnection(BaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True)
    source: str = Field(alias="from", min_length=1, max_length=128)
    target: str = Field(alias="to", min_length=1, max_length=128)


class PaperSketchInput(BaseModel):
    model_config = _STRICT
    name: str = Field(min_length=1, max_length=120)
    draft_note: str = Field(min_length=1, max_length=400)
    view: Literal["top", "front", "side"]
    dimensions: list[SketchDimension] = Field(default_factory=list, max_length=60)
    parts: list[SketchPart] = Field(default_factory=list, max_length=60)
    cad_connections: list[CadConnection] = Field(default_factory=list, max_length=120)
    units: list[SketchUnit] = Field(default_factory=list, max_length=30)
    connections: list[SketchConnection] = Field(default_factory=list, max_length=40)
    endpoints: list[SketchEndpoint] = Field(default_factory=list, max_length=20)

    @model_validator(mode="after")
    def unique_keys(self) -> PaperSketchInput:
        if len({d.key for d in self.dimensions}) != len(self.dimensions):
            raise ValueError("Dimension keys must be unique")
        if len({p.part_id for p in self.parts}) != len(self.parts):
            raise ValueError("Part IDs must be unique")
        if len({u.tag for u in self.units}) != len(self.units):
            raise ValueError("Unit tags must be unique")
        return self


class SketchCorrection(BaseModel):
    model_config = _STRICT
    revision: str
    key: str
    value: float
    unit: str = Field(min_length=1, max_length=24)


class SketchConfirmation(BaseModel):
    model_config = _STRICT
    revision: str
    destination: Literal["cad", "process"]
    base_revision: str | None = None
    draft_id: str | None = None


class SketchHandoff(SketchConfirmation):
    run: bool = False
    actions: list[dict] | None = None


class SketchDismiss(BaseModel):
    model_config = _STRICT
    revision: str


def _now() -> datetime:
    return datetime.now(UTC)


def _head(conn, workspace_id: str, thread_id: str):
    row = conn.execute(
        "SELECT * FROM paper_sketch_threads WHERE workspace_id=? AND thread_id=?",
        (workspace_id, thread_id),
    ).fetchone()
    if row is None or datetime.fromisoformat(row["expires_at"]) <= _now():
        raise PaperSketchError("Paper sketch context expired or was not found; attach the photo again")
    return row


def _payload(conn, revision: str) -> PaperSketchInput:
    row = conn.execute("SELECT payload_json FROM paper_sketch_revisions WHERE revision=?", (revision,)).fetchone()
    if row is None:
        raise PaperSketchError("Sketch revision was not found")
    return PaperSketchInput.model_validate_json(row["payload_json"])


def _missing(payload: PaperSketchInput, destination: str) -> list[str]:
    return [d.key for d in payload.dimensions if destination in d.required_for and d.provenance == "unreadable"]


def _view(conn, workspace_id: str, thread_id: str) -> dict:
    head = _head(conn, workspace_id, thread_id)
    row = conn.execute(
        "SELECT source_interaction_id, sketch_id FROM paper_sketch_revisions WHERE revision=?",
        (head["current_revision"],),
    ).fetchone()
    payload = _payload(conn, head["current_revision"])
    handoff_error: str | None = None
    if head["handoff_state"] == "failed" and head["handoff_result"]:
        try:
            parsed = json.loads(head["handoff_result"])
            if isinstance(parsed, dict) and isinstance(parsed.get("error"), str):
                handoff_error = parsed["error"]
        except ValueError:
            handoff_error = str(head["handoff_result"])
    return {
        **payload.model_dump(mode="json"),
        "workspace_id": workspace_id,
        "thread_id": thread_id,
        "revision": head["current_revision"],
        "source_interaction_id": row["source_interaction_id"],
        "sketch_id": row["sketch_id"],
        "preview_url": f"/workspaces/{workspace_id}/bluecad/sketches/{row['sketch_id']}/preview.svg",
        "confirmed_destination": (head["destination"] if head["confirmed_revision"] == head["current_revision"] else None),
        "missing_cad": _missing(payload, "cad"),
        "missing_process": _missing(payload, "process"),
        "handoff_state": head["handoff_state"],
        "handoff_error": handoff_error,
    }


def current(workspace_id: str, thread_id: str) -> dict | None:
    try:
        with open_sqlite_connection() as conn:
            return _view(conn, workspace_id, thread_id)
    except PaperSketchError:
        return None


def for_interaction(conn, workspace_id: str, thread_id: str, interaction_id: str) -> dict | None:
    try:
        view = _view(conn, workspace_id, thread_id)
        return view if view["source_interaction_id"] == interaction_id else None
    except PaperSketchError:
        return None


def has_active(workspace_id: str, thread_id: str) -> bool:
    shown = current(workspace_id, thread_id)
    return shown is not None and shown["handoff_state"] in {"idle", "reserved"}


def blocks_direct_action(workspace_id: str, thread_id: str, interaction_id: str | None = None) -> bool:
    if has_active(workspace_id, thread_id):
        return True
    if not interaction_has_local_image(workspace_id, thread_id, interaction_id):
        return False
    shown = current(workspace_id, thread_id)
    return not (
        shown is not None
        and shown["source_interaction_id"] == interaction_id
        and shown["handoff_state"] in {"done", "dismissed", "failed"}
    )


def interaction_has_local_image(workspace_id: str, thread_id: str, interaction_id: str | None) -> bool:
    if not interaction_id:
        return False
    with open_sqlite_connection() as conn:
        row = conn.execute(
            "SELECT e.image_count, e.images_unsupported FROM ai_thread_turn_extras e "
            "JOIN ai_thread_interactions i ON i.id=e.interaction_id "
            "JOIN ai_threads t ON t.id=i.thread_id "
            "WHERE i.id=? AND t.id=? AND t.workspace_id=?",
            (interaction_id, thread_id, workspace_id),
        ).fetchone()
    return bool(row and row["image_count"] > 0 and not row["images_unsupported"])


def _render_revision(workspace_id: str, thread_id: str, revision: str, payload: PaperSketchInput):
    from app.modules.bluecad.sketch_render import render_paper_diagram, render_sketch

    if not payload.parts or _missing(payload, "cad"):
        return render_paper_diagram(workspace_id, payload.model_dump(mode="json"), revision, thread_id)
    from app.modules.workspace_actions.bluecad_actions import paper_cad_spec

    canonical = paper_cad_spec(payload)
    rendered = render_sketch(workspace_id, canonical, mode="2d", view=payload.view,
                             sources={d.key: d.model_dump(mode="json") for d in payload.dimensions},
                             draft_note=payload.draft_note)
    metadata = json.loads(rendered.meta_path.read_text(encoding="utf-8"))
    metadata.update({"paper_revision": revision, "paper_thread_id": thread_id})
    rendered.meta_path.write_text(json.dumps(metadata, sort_keys=True), encoding="utf-8")
    return rendered


def create_from_image(workspace_id: str, thread_id: str, interaction_id: str, proposal: PaperSketchInput) -> dict:
    with open_sqlite_connection() as conn:
        row = conn.execute(
            "SELECT e.image_count, e.images_unsupported FROM ai_thread_turn_extras e "
            "JOIN ai_thread_interactions i ON i.id=e.interaction_id "
            "JOIN ai_threads t ON t.id=i.thread_id "
            "WHERE i.id=? AND t.id=? AND t.workspace_id=?",
            (interaction_id, thread_id, workspace_id),
        ).fetchone()
        if row is None or row["image_count"] < 1 or row["images_unsupported"]:
            raise PaperSketchError("A locally viewed image in this conversation is required")
    if any(d.provenance == "user_corrected" or d.original is not None for d in proposal.dimensions):
        raise PaperSketchError("Only the server can mark a user correction")
    if len(proposal.model_dump_json()) > 32_000:
        raise PaperSketchError("Paper sketch summary exceeds the size limit")
    revision = uuid4().hex
    rendered = _render_revision(workspace_id, thread_id, revision, proposal)
    now = _now()
    with open_sqlite_connection() as conn:
        conn.execute("BEGIN IMMEDIATE")
        head = conn.execute(
            "SELECT current_revision,handoff_state FROM paper_sketch_threads WHERE workspace_id=? AND thread_id=?",
            (workspace_id, thread_id),
        ).fetchone()
        if head:
            prior = conn.execute("SELECT source_interaction_id FROM paper_sketch_revisions WHERE revision=?",
                                 (head["current_revision"],)).fetchone()
            if prior and prior["source_interaction_id"] == interaction_id:
                raise PaperSketchError("This image turn already has an interpretation")
            if head["handoff_state"] == "reserved":
                raise PaperSketchError("A sketch handoff is in progress")
            conn.execute(
                "UPDATE paper_sketch_threads SET current_revision=?,confirmed_revision=NULL,destination=NULL,"
                "handoff_state='idle',handoff_result=NULL,base_revision=NULL,draft_id=NULL,expires_at=? "
                "WHERE workspace_id=? AND thread_id=?",
                (revision, (now + _TTL).isoformat(), workspace_id, thread_id),
            )
        else:
            conn.execute(
                "INSERT INTO paper_sketch_threads(workspace_id,thread_id,current_revision,expires_at) VALUES(?,?,?,?)",
                (workspace_id, thread_id, revision, (now + _TTL).isoformat()),
            )
        conn.execute(
            "INSERT INTO paper_sketch_revisions VALUES(?,?,?,?,?,?,?,?)",
            (revision, workspace_id, thread_id, interaction_id, None, rendered.sketch_id,
             proposal.model_dump_json(), now.isoformat()),
        )
        conn.commit()
        return _view(conn, workspace_id, thread_id)


def correct(workspace_id: str, thread_id: str, correction: SketchCorrection) -> dict:
    with open_sqlite_connection() as conn:
        head = _head(conn, workspace_id, thread_id)
        if head["current_revision"] != correction.revision or head["handoff_state"] != "idle":
            raise PaperSketchError("Sketch changed; review its current revision")
        payload = _payload(conn, correction.revision)
        count = conn.execute(
            "SELECT COUNT(*) FROM paper_sketch_revisions WHERE workspace_id=? AND thread_id=?",
            (workspace_id, thread_id),
        ).fetchone()[0]
        if count >= 32:
            raise PaperSketchError("Correction limit reached; start a new conversation with a fresh sketch")
        dimensions = list(payload.dimensions)
        index = next((i for i, d in enumerate(dimensions) if d.key == correction.key), None)
        if index is None:
            raise PaperSketchError("Unknown dimension")
        old = dimensions[index]
        original = old.original or {"provenance": old.provenance, "value": old.value,
                                   "unit": old.unit, "basis": old.basis}
        dimensions[index] = old.model_copy(update={
            "value": correction.value, "unit": correction.unit,
            "provenance": "user_corrected", "original": original,
        })
        revised = payload.model_copy(update={"dimensions": dimensions})
        if len(revised.model_dump_json()) > 32_000:
            raise PaperSketchError("Paper sketch summary exceeds the size limit")
        source = conn.execute(
            "SELECT source_interaction_id FROM paper_sketch_revisions WHERE revision=?", (correction.revision,)
        ).fetchone()[0]
    revision = uuid4().hex
    rendered = _render_revision(workspace_id, thread_id, revision, revised)
    with open_sqlite_connection() as conn:
        conn.execute("BEGIN IMMEDIATE")
        changed = conn.execute(
            "UPDATE paper_sketch_threads SET current_revision=?,confirmed_revision=NULL,destination=NULL,"
            "handoff_state='idle',handoff_result=NULL,expires_at=? "
            "WHERE workspace_id=? AND thread_id=? AND current_revision=? AND handoff_state='idle'",
            (revision, (_now() + _TTL).isoformat(), workspace_id, thread_id, correction.revision),
        ).rowcount
        if changed != 1:
            raise PaperSketchError("Sketch changed during correction; review its current revision")
        conn.execute(
            "INSERT INTO paper_sketch_revisions VALUES(?,?,?,?,?,?,?,?)",
            (revision, workspace_id, thread_id, source, correction.revision,
             rendered.sketch_id, revised.model_dump_json(), _now().isoformat()),
        )
        conn.commit()
        return _view(conn, workspace_id, thread_id)


def _validate_process_base(workspace_id: str, base_revision: str | None, draft_id: str | None) -> None:
    from app.modules.workspace_actions import service

    if base_revision is None:
        raise PaperSketchError("A named Process base revision is required")
    found = (service._first_flowsheet(workspace_id) if base_revision == "new"
             else service._find_draft(workspace_id, base_revision, draft_id))
    if found is None:
        raise PaperSketchError("Process base revision changed; refresh the Process brief")


def dismiss(workspace_id: str, thread_id: str, choice: SketchDismiss) -> dict:
    with open_sqlite_connection() as conn:
        conn.execute("BEGIN IMMEDIATE")
        head = _head(conn, workspace_id, thread_id)
        if head["current_revision"] != choice.revision:
            raise PaperSketchError("Sketch changed; review its current revision")
        if head["handoff_state"] == "reserved":
            raise PaperSketchError("A sketch handoff is in progress")
        if head["handoff_state"] not in {"idle", "failed"}:
            raise PaperSketchError("Sketch interpretation is already closed")
        conn.execute(
            "UPDATE paper_sketch_threads SET handoff_state='dismissed',confirmed_revision=NULL,"
            "destination=NULL,base_revision=NULL,draft_id=NULL "
            "WHERE workspace_id=? AND thread_id=? AND current_revision=?",
            (workspace_id, thread_id, choice.revision),
        )
        conn.commit()
        return _view(conn, workspace_id, thread_id)


def confirm(workspace_id: str, thread_id: str, choice: SketchConfirmation) -> dict:
    with open_sqlite_connection() as conn:
        conn.execute("BEGIN IMMEDIATE")
        head = _head(conn, workspace_id, thread_id)
        if head["current_revision"] != choice.revision or head["handoff_state"] != "idle" or head["confirmed_revision"]:
            raise PaperSketchError("Confirmation is stale or already used; review the current sketch")
        payload = _payload(conn, choice.revision)
        if _missing(payload, choice.destination):
            raise PaperSketchError("Correct every required unreadable dimension before confirming")
        if choice.destination == "cad" and not payload.parts:
            raise PaperSketchError("No typed CAD parts were read from the sketch")
        if choice.destination == "cad":
            from app.modules.workspace_actions.bluecad_actions import paper_cad_spec

            paper_cad_spec(payload)
        if choice.destination == "process":
            compile_process(payload)
            _validate_process_base(workspace_id, choice.base_revision, choice.draft_id)
        conn.execute(
            "UPDATE paper_sketch_threads SET confirmed_revision=?,destination=?,base_revision=?,draft_id=? "
            "WHERE workspace_id=? AND thread_id=?",
            (choice.revision, choice.destination, choice.base_revision, choice.draft_id, workspace_id, thread_id),
        )
        conn.commit()
        return _view(conn, workspace_id, thread_id)


def compile_process(payload: PaperSketchInput) -> list[dict]:
    from app.modules.process_stack import draft
    from app.modules.workspace_actions.service import _port_index

    if not payload.units:
        raise PaperSketchError("Process topology needs explicitly typed units")
    units = {u.tag: u for u in payload.units}
    if len(units) != len(payload.units):
        raise PaperSketchError("Duplicate unit tags")
    actions: list[dict] = []
    for unit in payload.units:
        if unit.type not in draft.UNIT_REGISTRY:
            raise PaperSketchError(f"Unsupported Process unit type: {unit.type}")
        actions.append({"op": "add_unit", "type": unit.type, "tag": unit.tag})
    occupied: set[tuple[str, str, str]] = set()
    seen: set[tuple[str, str, str, str]] = set()
    for connection in payload.connections:
        if connection.source not in units or connection.target not in units or connection.source == connection.target:
            raise PaperSketchError("Process connection has an unknown or identical endpoint")
        edge = (connection.source, connection.source_port, connection.target, connection.target_port)
        if edge in seen:
            raise PaperSketchError("Duplicate Process connection")
        seen.add(edge)
        for key in ((connection.source, "outlet", connection.source_port),
                    (connection.target, "inlet", connection.target_port)):
            if key in occupied:
                raise PaperSketchError("Ambiguous Process port: more than one connection")
            occupied.add(key)
        _port_index(units[connection.source].type, connection.source_port, "outlet")
        _port_index(units[connection.target].type, connection.target_port, "inlet")
        actions.append({"op": "connect", "from": connection.source, "from_port": connection.source_port,
                        "to": connection.target, "to_port": connection.target_port})
    tags = set(units)
    for endpoint in payload.endpoints:
        if endpoint.unit not in units:
            raise PaperSketchError("Process endpoint references an unknown unit")
        if endpoint.tag and endpoint.tag in tags:
            raise PaperSketchError("Duplicate Process tag")
        if endpoint.tag:
            tags.add(endpoint.tag)
        way = "inlet" if endpoint.kind == "feed" else "outlet"
        key = (endpoint.unit, way, endpoint.port)
        if key in occupied:
            raise PaperSketchError("Ambiguous Process port: endpoint is already connected")
        occupied.add(key)
        _port_index(units[endpoint.unit].type, endpoint.port, way)
        actions.append(({"op": "add_feed", "to": endpoint.unit, "to_port": endpoint.port}
                        if endpoint.kind == "feed" else
                        {"op": "add_product", "from": endpoint.unit, "from_port": endpoint.port}) |
                       ({"tag": endpoint.tag} if endpoint.tag else {}))
    if len(units) > 1:
        neighbors: dict[str, set[str]] = {tag: set() for tag in units}
        for connection in payload.connections:
            neighbors[connection.source].add(connection.target)
            neighbors[connection.target].add(connection.source)
        reached = {next(iter(units))}
        while True:
            grown = reached | set().union(*(neighbors[tag] for tag in reached))
            if grown == reached:
                break
            reached = grown
        if reached != set(units):
            raise PaperSketchError("Incomplete Process topology: disconnected units")
    if len(actions) > 40:
        raise PaperSketchError("Process topology exceeds the action limit")
    return actions


def handoff(workspace_id: str, thread_id: str, request: SketchHandoff, *, sketch_id: str | None = None) -> dict:
    from app.modules.workspace_actions import service
    from app.modules.workspace_actions.bluecad_actions import create_draft_from_confirmed_paper, paper_cad_spec
    from app.modules.workspace_actions.models import ActionOrigin, ActionRequest

    if request.run:
        raise PaperSketchError("Paper-sketch handoff is draft-only; run=true is forbidden")
    with open_sqlite_connection() as conn:
        conn.execute("BEGIN IMMEDIATE")
        head = _head(conn, workspace_id, thread_id)
        if head["handoff_state"] == "failed":
            raise PaperSketchError("Previous handoff failed after mutation started; inspect drafts or dismiss this sketch")
        if (head["current_revision"] != request.revision or head["confirmed_revision"] != request.revision
                or head["destination"] != request.destination or head["handoff_state"] != "idle"):
            raise PaperSketchError("Handoff is stale, unconfirmed, or already used")
        payload = _payload(conn, request.revision)
        if _missing(payload, request.destination):
            raise PaperSketchError("Required unreadable dimensions remain unresolved")
        if request.destination == "process":
            if request.base_revision != head["base_revision"] or request.draft_id != head["draft_id"]:
                raise PaperSketchError("Process base revision differs from confirmation")
            _validate_process_base(workspace_id, request.base_revision, request.draft_id)
            actions = compile_process(payload)
            if request.actions is not None and request.actions != actions:
                raise PaperSketchError("Process actions differ from the confirmed topology")
        else:
            actions = []
            if request.actions is not None or request.base_revision is not None or request.draft_id is not None:
                raise PaperSketchError("CAD handoff accepts only the confirmed sketch revision")
        revision_row = conn.execute(
            "SELECT sketch_id, source_interaction_id FROM paper_sketch_revisions WHERE revision=?",
            (request.revision,),
        ).fetchone()
        if sketch_id is not None and revision_row["sketch_id"] != sketch_id:
            raise PaperSketchError("Sketch ID differs from the confirmed revision")
        conn.execute(
            "UPDATE paper_sketch_threads SET handoff_state='reserved' WHERE workspace_id=? AND thread_id=?",
            (workspace_id, thread_id),
        )
        conn.commit()
    mutated = False
    try:
        if request.destination == "cad":
            paper_cad_spec(payload)
            mutated = True
            result = create_draft_from_confirmed_paper(workspace_id, revision_row["sketch_id"], payload)
            output = {"destination": "cad", "candidate_id": result.id}
        else:
            action_request = ActionRequest.model_validate({
                "surface": "process", "base_revision": request.base_revision, "draft_id": request.draft_id,
                "actions": actions,
            })
            origin = ActionOrigin(kind="local", thread_id=thread_id,
                                  interaction_id=revision_row["source_interaction_id"],
                                  model="paper-sketch-confirmed")
            mutated = True
            outcome = service.submit(workspace_id, action_request, origin)
            if outcome.state == "proposed":
                outcome = service.apply(workspace_id, outcome.action_id)
            if outcome.state != "applied":
                raise PaperSketchError(outcome.reason or "Process draft handoff was refused")
            output = {"destination": "process", "draft_id": outcome.draft_id,
                      "result_revision": outcome.result_revision}
        with open_sqlite_connection() as conn:
            conn.execute(
                "UPDATE paper_sketch_threads SET handoff_state='done',handoff_result=? "
                "WHERE workspace_id=? AND thread_id=? AND current_revision=? AND handoff_state='reserved'",
                (json.dumps(output), workspace_id, thread_id, request.revision),
            )
            conn.commit()
    except Exception as exc:
        next_state = "failed" if mutated else "idle"
        error_payload = json.dumps({"error": str(exc)}) if mutated else None
        with open_sqlite_connection() as conn:
            conn.execute(
                "UPDATE paper_sketch_threads SET handoff_state=?,handoff_result=? "
                "WHERE workspace_id=? AND thread_id=? AND current_revision=? AND handoff_state='reserved'",
                (next_state, error_payload, workspace_id, thread_id, request.revision),
            )
            conn.commit()
        if mutated and not isinstance(exc, PaperSketchError):
            raise PaperSketchError(
                f"Draft handoff failed after mutation started; inspect drafts before retrying: {exc}"
            ) from exc
        raise
    return output

"""Conversation-bound interpretation of user paper sketches.

Model output may propose the first reading. Only the server creates revisions,
accepts operator corrections and confirmation, and compiles draft handoffs.
"""

from __future__ import annotations

import json
import shutil
import sqlite3
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Literal
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.core.database import open_sqlite_connection
from app.core.paths import build_paths
from app.modules.ai.kept_answers import record_turn_inputs, turn_inputs
from app.modules.runner._execution_owner import _lock_file, _unlock_file

_STRICT = ConfigDict(extra="forbid", allow_inf_nan=False)
_TTL = timedelta(days=30)
# Non-numeric CAD choices. Every measurement is a typed dimension with its provenance.
_FIXED_CHOICES = {"shape": ("box", "cylinder", "sphere"), "joint_type": ("socket",)}
_CRASH_RECOVERY_ERROR = (
    "Draft handoff was interrupted while in progress; inspect drafts or dismiss this sketch"
)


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

    @field_validator("fixed")
    @classmethod
    def named_choices_only(cls, value: dict[str, str]) -> dict[str, str]:
        if any(choice not in _FIXED_CHOICES.get(name, ()) for name, choice in value.items()):
            raise ValueError("fixed takes only a shape or joint_type choice; every measurement is a typed dimension")
        return value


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


def _owner_lock(token: str) -> Path:
    """Held by the handoff that wrote the reservation; the OS frees it if that process dies."""
    return build_paths().data_root / "paper_sketch_locks" / f"{token}.lock"


def _release_owner(handle, path: Path) -> None:
    _unlock_file(handle)
    path.unlink(missing_ok=True)


def recover_interrupted(workspace_id: str | None = None, thread_id: str | None = None) -> None:
    """Fail reservations whose owning process is gone; another worker's live handoff is left alone."""
    try:
        with open_sqlite_connection() as conn:
            rows = conn.execute(
                "SELECT workspace_id, thread_id, handoff_result FROM paper_sketch_threads "
                "WHERE handoff_state='reserved' AND (? IS NULL OR workspace_id=?) "
                "AND (? IS NULL OR thread_id=?)",
                (workspace_id, workspace_id, thread_id, thread_id),
            ).fetchall()
    except sqlite3.OperationalError:  # a new installation has no sketches yet
        return
    for row in rows:
        path = _owner_lock(json.loads(row["handoff_result"])["reserve_token"])
        handle = _lock_file(path)
        if handle is None:
            continue
        try:
            with open_sqlite_connection() as conn:
                conn.execute(
                    "UPDATE paper_sketch_threads SET handoff_state='failed', handoff_result=? "
                    "WHERE workspace_id=? AND thread_id=? AND handoff_state='reserved' AND handoff_result IS ?",
                    (json.dumps({"error": _CRASH_RECOVERY_ERROR}), row["workspace_id"], row["thread_id"],
                     row["handoff_result"]),
                )
                conn.commit()
        finally:
            _release_owner(handle, path)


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
        "process_preview_url": (f"/workspaces/{workspace_id}/bluecad/sketches/{row['sketch_id']}/process.svg"
                                if payload.units else None),
        "confirmed_destination": (head["destination"] if head["confirmed_revision"] == head["current_revision"] else None),
        "missing_cad": _missing(payload, "cad"),
        "missing_process": _missing(payload, "process"),
        "handoff_state": head["handoff_state"],
        "handoff_error": handoff_error,
    }


def current(workspace_id: str, thread_id: str) -> dict | None:
    recover_interrupted(workspace_id, thread_id)
    try:
        with open_sqlite_connection() as conn:
            return _view(conn, workspace_id, thread_id)
    except PaperSketchError:
        return None


def for_interaction(conn, workspace_id: str, thread_id: str, interaction_id: str) -> dict | None:
    try:
        row = conn.execute(
            "SELECT handoff_state FROM paper_sketch_threads WHERE workspace_id=? AND thread_id=?",
            (workspace_id, thread_id),
        ).fetchone()
    except sqlite3.OperationalError:
        return None
    if row is not None and row["handoff_state"] == "reserved":
        recover_interrupted(workspace_id, thread_id)
        with open_sqlite_connection() as fresh:
            try:
                view = _view(fresh, workspace_id, thread_id)
                return view if view["source_interaction_id"] == interaction_id else None
            except PaperSketchError:
                return None
    try:
        view = _view(conn, workspace_id, thread_id)
        return view if view["source_interaction_id"] == interaction_id else None
    except PaperSketchError:
        return None


def has_active(workspace_id: str, thread_id: str) -> bool:
    """A sketch stays open until its draft exists or the user dismisses it; a failed handoff is still open."""
    shown = current(workspace_id, thread_id)
    return shown is not None and shown["handoff_state"] not in {"done", "dismissed"}


# What the model tells the user when a photo or an open sketch stops a direct draft.
PHOTO_DRAFT_REFUSAL = (
    "Nothing was changed. If the photo is a hand drawing, use op=interpret_paper_sketch and let the user confirm the "
    "sketch shown in the chat. If it is not, tell the user to send the same request again without the photo. "
    "If an earlier sketch is still open in this chat, ask the user to confirm or dismiss it first."
)


def blocks_direct_action(workspace_id: str, thread_id: str, interaction_id: str | None = None,
                         *, new_draft: bool = True) -> bool:
    """The one rule for CAD and Process changes and runs a model asks for."""
    if has_active(workspace_id, thread_id):
        return True
    # A caller-controlled page description cannot establish that an image is a screenshot.
    # A turn whose local model saw an image changes or runs nothing.
    return (interaction_has_local_image(workspace_id, thread_id, interaction_id)
            and (new_draft or has_attached_photo(workspace_id, thread_id, interaction_id)))


def has_attached_photo(workspace_id: str, thread_id: str, interaction_id: str | None) -> bool:
    """Treat an image as a photo unless its screenshot origin can be proven independently."""
    with open_sqlite_connection() as conn:
        return conn.execute(
            "SELECT 1 FROM ai_thread_turn_extras e "
            "JOIN ai_thread_interactions i ON i.id=e.interaction_id "
            "JOIN ai_threads t ON t.id=i.thread_id "
            "WHERE i.id=? AND t.id=? AND t.workspace_id=? AND e.image_count>0",
            (interaction_id, thread_id, workspace_id),
        ).fetchone() is not None


def turn_became_sketch(workspace_id: str, thread_id: str, interaction_id: str) -> bool:
    with open_sqlite_connection() as conn:
        return conn.execute(
            "SELECT 1 FROM paper_sketch_revisions WHERE workspace_id=? AND thread_id=? AND source_interaction_id=?",
            (workspace_id, thread_id, interaction_id),
        ).fetchone() is not None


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


def mark_image_delivered(interaction_id: str | None) -> None:
    """Record a successful image-bearing inference before its tool calls are admitted."""
    if not interaction_id:
        return
    with open_sqlite_connection() as conn:
        conn.execute(
            "UPDATE ai_thread_turn_extras SET images_unsupported=0 "
            "WHERE interaction_id=? AND image_count>0",
            (interaction_id,),
        )
        conn.commit()
        row = conn.execute(
            "SELECT e.image_count, t.workspace_id FROM ai_thread_turn_extras e "
            "JOIN ai_thread_interactions i ON i.id=e.interaction_id "
            "JOIN ai_threads t ON t.id=i.thread_id WHERE i.id=?",
            (interaction_id,),
        ).fetchone()
        sent = turn_inputs(conn, interaction_id)
    if row and sent and sent.images != row["image_count"]:
        record_turn_inputs(row["workspace_id"], interaction_id,
                           sent.model_copy(update={"images": row["image_count"]}))


def _render_revision(workspace_id: str, thread_id: str, revision: str, payload: PaperSketchInput):
    from app.modules.bluecad.models import BluecadError
    from app.modules.bluecad.sketch_render import paper_diagram_svg, render_paper_diagram, render_sketch

    def with_process_preview(rendered):
        if payload.units:
            svg = paper_diagram_svg(payload.model_dump(mode="json"), "process")
            (rendered.sketch_dir / "process.svg").write_text(svg, encoding="utf-8")
        return rendered

    if payload.parts and not _missing(payload, "cad"):
        from app.modules.workspace_actions.bluecad_actions import paper_cad_spec

        try:
            canonical = paper_cad_spec(payload)
            rendered = render_sketch(
                workspace_id, canonical, mode="2d", view=payload.view,
                sources={d.key: d.model_dump(mode="json") for d in payload.dimensions},
                draft_note=payload.draft_note, prune=False,
            )
            metadata = json.loads(rendered.meta_path.read_text(encoding="utf-8"))
            metadata.update({"paper_revision": revision, "paper_thread_id": thread_id})
            rendered.meta_path.write_text(json.dumps(metadata, sort_keys=True), encoding="utf-8")
            return with_process_preview(rendered)
        except (ValueError, BluecadError):
            pass
    try:
        return with_process_preview(render_paper_diagram(
            workspace_id, payload.model_dump(mode="json"), revision, thread_id, prune=False
        ))
    except (ValueError, BluecadError) as exc:
        raise PaperSketchError(str(exc)) from exc


def create_from_image(workspace_id: str, thread_id: str, interaction_id: str, proposal: PaperSketchInput) -> dict:
    from app.modules.bluecad.sketch_render import MAX_SKETCHES_PER_WORKSPACE, _prune_old_sketches

    recover_interrupted(workspace_id, thread_id)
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
        existing = conn.execute(
            "SELECT * FROM paper_sketch_threads WHERE workspace_id=? AND thread_id=?",
            (workspace_id, thread_id),
        ).fetchone()
        if existing:
            prior = conn.execute(
                "SELECT source_interaction_id FROM paper_sketch_revisions WHERE revision=?",
                (existing["current_revision"],),
            ).fetchone()
            if prior and prior["source_interaction_id"] == interaction_id:
                raise PaperSketchError("This image turn already has an interpretation")
            if existing["handoff_state"] == "reserved":
                raise PaperSketchError("A sketch handoff is in progress")
    if any(d.provenance == "user_corrected" or d.original is not None for d in proposal.dimensions):
        raise PaperSketchError("Only the server can mark a user correction")
    if len(proposal.model_dump_json()) > 32_000:
        raise PaperSketchError("Paper sketch summary exceeds the size limit")
    revision = uuid4().hex
    rendered = _render_revision(workspace_id, thread_id, revision, proposal)
    now = _now()
    try:
        with open_sqlite_connection() as conn:
            conn.execute("BEGIN IMMEDIATE")
            head = conn.execute(
                "SELECT * FROM paper_sketch_threads WHERE workspace_id=? AND thread_id=?",
                (workspace_id, thread_id),
            ).fetchone()
            if head:
                prior = conn.execute(
                    "SELECT source_interaction_id FROM paper_sketch_revisions WHERE revision=?",
                    (head["current_revision"],),
                ).fetchone()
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
            view = _view(conn, workspace_id, thread_id)
    except Exception:
        shutil.rmtree(rendered.sketch_dir, ignore_errors=True)
        raise
    _prune_old_sketches(rendered.sketch_dir.parent, keep=MAX_SKETCHES_PER_WORKSPACE, workspace_id=workspace_id)
    return view


def correct(workspace_id: str, thread_id: str, correction: SketchCorrection) -> dict:
    from app.modules.bluecad.sketch_render import MAX_SKETCHES_PER_WORKSPACE, _prune_old_sketches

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
    try:
        with open_sqlite_connection() as conn:
            conn.execute("BEGIN IMMEDIATE")
            changed = conn.execute(
                "UPDATE paper_sketch_threads SET current_revision=?,confirmed_revision=NULL,destination=NULL,"
                "handoff_state='idle',handoff_result=NULL,base_revision=NULL,draft_id=NULL,expires_at=? "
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
            view = _view(conn, workspace_id, thread_id)
    except Exception:
        shutil.rmtree(rendered.sketch_dir, ignore_errors=True)
        raise
    _prune_old_sketches(rendered.sketch_dir.parent, keep=MAX_SKETCHES_PER_WORKSPACE, workspace_id=workspace_id)
    return view


def _validate_process_base(workspace_id: str, base_revision: str | None, draft_id: str | None) -> None:
    from app.modules.workspace_actions import service

    if base_revision is None:
        raise PaperSketchError("A named Process base revision is required")
    if base_revision == "new":
        if draft_id is not None:
            raise PaperSketchError("A new Process flowsheet cannot specify a draft_id")
        found = service._first_flowsheet(workspace_id)
    else:
        found = service._find_draft(workspace_id, base_revision, draft_id)
    if found is None:
        raise PaperSketchError("Process base revision changed; refresh the Process brief")


def dismiss(workspace_id: str, thread_id: str, choice: SketchDismiss) -> dict:
    recover_interrupted(workspace_id, thread_id)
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
    from app.modules.bluecad.models import BluecadError

    with open_sqlite_connection() as conn:
        conn.execute("BEGIN IMMEDIATE")
        head = _head(conn, workspace_id, thread_id)
        if head["current_revision"] != choice.revision or head["handoff_state"] != "idle" or head["confirmed_revision"]:
            raise PaperSketchError("Confirmation is stale or already used; review the current sketch")
        payload = _payload(conn, choice.revision)
        if _missing(payload, choice.destination):
            raise PaperSketchError("Correct every required unreadable dimension before confirming")
        if choice.destination == "cad":
            if choice.base_revision is not None or choice.draft_id is not None:
                raise PaperSketchError("CAD confirmation accepts only the displayed sketch revision")
            if not payload.parts:
                raise PaperSketchError("No typed CAD parts were read from the sketch")
            from app.modules.workspace_actions.bluecad_actions import paper_cad_spec

            try:
                paper_cad_spec(payload)
            except (ValueError, BluecadError) as exc:
                raise PaperSketchError(str(exc)) from exc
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

    if any("process" in dimension.required_for for dimension in payload.dimensions):
        raise PaperSketchError("Process dimensions are unsupported by the topology-only handoff")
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
        try:
            _port_index(units[connection.source].type, connection.source_port, "outlet")
            _port_index(units[connection.target].type, connection.target_port, "inlet")
        except ValueError as exc:
            raise PaperSketchError(str(exc)) from exc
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
        try:
            _port_index(units[endpoint.unit].type, endpoint.port, way)
        except ValueError as exc:
            raise PaperSketchError(str(exc)) from exc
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


def confirmed_process_request(workspace_id: str, thread_id: str, interaction_id: str | None, reservation: str):
    """The only Process change this reserved handoff may apply, rebuilt from the confirmed stored revision."""
    from app.modules.workspace_actions.models import ActionRequest

    with open_sqlite_connection() as conn:
        row = conn.execute(
            "SELECT t.base_revision, t.draft_id, t.current_revision FROM paper_sketch_threads t "
            "JOIN paper_sketch_revisions r ON r.revision=t.current_revision "
            "WHERE t.workspace_id=? AND t.thread_id=? AND r.source_interaction_id=? AND t.destination='process' "
            "AND t.confirmed_revision=t.current_revision AND t.handoff_state='reserved' AND t.handoff_result IS ?",
            (workspace_id, thread_id, interaction_id, reservation),
        ).fetchone()
        if row is None:
            raise PaperSketchError("No confirmed Process handoff is reserved for this change")
        payload = _payload(conn, row["current_revision"])
    return ActionRequest.model_validate({
        "surface": "process", "base_revision": row["base_revision"], "draft_id": row["draft_id"],
        "actions": compile_process(payload),
    })


def _clear_confirmation(conn, workspace_id: str, thread_id: str, revision: str) -> None:
    conn.execute(
        "UPDATE paper_sketch_threads SET confirmed_revision=NULL,destination=NULL,base_revision=NULL,draft_id=NULL "
        "WHERE workspace_id=? AND thread_id=? AND current_revision=? AND handoff_state='idle'",
        (workspace_id, thread_id, revision),
    )


def handoff(workspace_id: str, thread_id: str, request: SketchHandoff) -> dict:
    if request.run:
        raise PaperSketchError("Paper-sketch handoff is draft-only; run=true is forbidden")
    recover_interrupted(workspace_id, thread_id)
    token = uuid4().hex
    lock_path = _owner_lock(token)
    owner = _lock_file(lock_path)
    try:
        return _handoff_owned(workspace_id, thread_id, request, json.dumps({"reserve_token": token}))
    finally:
        _release_owner(owner, lock_path)


def _handoff_owned(workspace_id: str, thread_id: str, request: SketchHandoff, reserve_payload: str) -> dict:
    from app.modules.bluecad.models import BluecadError
    from app.modules.workspace_actions import service
    from app.modules.workspace_actions.bluecad_actions import create_draft_from_confirmed_paper, paper_cad_spec
    from app.modules.workspace_actions.models import ActionOrigin, ActionRequest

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
                _clear_confirmation(conn, workspace_id, thread_id, request.revision)
                conn.commit()
                raise PaperSketchError("Process base revision differs from confirmation")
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
        conn.execute(
            "UPDATE paper_sketch_threads SET handoff_state='reserved', handoff_result=? "
            "WHERE workspace_id=? AND thread_id=?",
            (reserve_payload, workspace_id, thread_id),
        )
        conn.commit()
    mutated = False
    output: dict[str, Any] = {}
    try:
        if request.destination == "cad":
            try:
                paper_cad_spec(payload)
            except BluecadError as exc:
                raise PaperSketchError(str(exc)) from exc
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
            try:
                outcome = service.submit_confirmed_process(workspace_id, action_request, origin, reserve_payload)
            except service.ConfirmedProcessPrewriteError as exc:
                raise PaperSketchError(str(exc)) from exc
            except service.ConfirmedProcessMutationError as exc:
                mutated = True
                raise PaperSketchError(str(exc)) from exc
            mutated = True
            output = {"destination": "process", "draft_id": outcome["draft_id"],
                      "result_revision": outcome["revision"]}
        with open_sqlite_connection() as conn:
            updated = conn.execute(
                "UPDATE paper_sketch_threads SET handoff_state='done',handoff_result=? "
                "WHERE workspace_id=? AND thread_id=? AND current_revision=? AND handoff_state='reserved' "
                "AND handoff_result IS ?",
                (json.dumps(output), workspace_id, thread_id, request.revision, reserve_payload),
            )
            if updated.rowcount != 1:
                raise PaperSketchError("Draft was created but its handoff reservation changed; inspect drafts")
            conn.commit()
    except Exception as exc:
        next_state = "failed" if mutated else "idle"
        error_payload = json.dumps({"error": str(exc)}) if mutated else None
        with open_sqlite_connection() as conn:
            if not mutated and request.destination == "process":
                conn.execute(
                    "UPDATE paper_sketch_threads SET handoff_state='idle',handoff_result=NULL,"
                    "confirmed_revision=NULL,destination=NULL,base_revision=NULL,draft_id=NULL "
                    "WHERE workspace_id=? AND thread_id=? AND current_revision=? AND handoff_state='reserved' "
                    "AND handoff_result IS ?",
                    (workspace_id, thread_id, request.revision, reserve_payload),
                )
            else:
                conn.execute(
                    "UPDATE paper_sketch_threads SET handoff_state=?,handoff_result=? "
                    "WHERE workspace_id=? AND thread_id=? AND current_revision=? AND handoff_state='reserved' "
                    "AND handoff_result IS ?",
                    (next_state, error_payload, workspace_id, thread_id, request.revision, reserve_payload),
                )
            conn.commit()
        if mutated and not isinstance(exc, PaperSketchError):
            raise PaperSketchError(
                f"Draft handoff failed after mutation started; inspect drafts before retrying: {exc}"
            ) from exc
        raise
    return output

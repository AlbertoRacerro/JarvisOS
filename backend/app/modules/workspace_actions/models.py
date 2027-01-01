"""166: typed workspace-action contract shared by Hermes, Relay and the Sidecar.

Models only *propose* these requests. ``workspace_actions.service`` validates them
against the canonical owner (Process draft, BLUECAD candidate ledger) at an explicit
base revision, classifies the policy tier and applies or records them.
"""

from __future__ import annotations

from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.modules.bluecad.cfd_pipe.contract import (
    MAX_MESH_LEVEL,
    Fluid,
    Inlet,
    Regime,
    SolverControls,
    TurbulenceModel,
    WallTreatment,
)
from app.modules.development.models import RoadmapItemType, RoadmapPriority
from app.modules.modeling.models import DecisionLedgerState
from app.modules.process_stack.quantity_limits import QuantityLimitInput

_STRICT = ConfigDict(extra="forbid", allow_inf_nan=False)
Tag = Annotated[str, Field(min_length=1, max_length=64)]
Surface = Literal[
    "process",
    "bluecad",
    "studio",
    "versions",
    "environment",
    "development",
    "decisions",
    "queue",
    "memory",
    "local_files",
    "local_shell",
]


# ---------------------------------------------------------------- surface context
class ProcessSelection(BaseModel):
    model_config = _STRICT
    kind: Literal["unit", "stream"]
    id: str | None = Field(default=None, max_length=64)
    tag: str | None = Field(default=None, max_length=64)


class SurfaceRef(BaseModel):
    """What the frontend says is on screen. Never trusted: the brief re-derives it from owners."""

    model_config = _STRICT
    route_id: str = Field(min_length=1, max_length=64)
    draft_id: str | None = Field(default=None, max_length=64)
    process_selection: list[ProcessSelection] = Field(default_factory=list, max_length=8)
    candidate_id: str | None = Field(default=None, max_length=64)
    bluecad_part_ids: list[str] = Field(default_factory=list, max_length=8)
    studio_model_id: str | None = Field(default=None, max_length=64)
    component_id: str | None = Field(default=None, max_length=64)
    stage: str | None = Field(default=None, max_length=32, pattern=r"^[a-z0-9-]+$")


class SurfaceBrief(BaseModel):
    """Bounded, owner-derived context for one turn. ``text`` is what a model sees."""

    model_config = _STRICT
    surface: Literal["process", "bluecad", "studio", "versions", "none"]
    route_id: str
    workspace_id: str
    base_revision: str | None = None  # draft revision, or candidate id for BLUECAD
    draft_id: str | None = None
    candidate_id: str | None = None
    selected: list[dict[str, object]] = Field(default_factory=list)
    summary: str  # one line for the context chip
    text: str = Field(max_length=6000)  # model-facing brief incl. vocabulary and limits
    actions: list[str] = Field(default_factory=list)
    limits: list[str] = Field(default_factory=list)
    limit_checks: list[dict[str, object]] = Field(default_factory=list)
    digest: str  # sha256:<hex> of canonical brief


# ---------------------------------------------------------------- Process actions
class Quantity(BaseModel):
    model_config = _STRICT
    value: float
    unit: str = Field(max_length=24)


class SetValue(BaseModel):
    model_config = _STRICT
    op: Literal["set_value"]
    target: Tag
    property: str = Field(min_length=1, max_length=64)
    value: Quantity | str | dict[str, float] | None


class SetUnitModel(BaseModel):
    model_config = _STRICT
    op: Literal["set_unit_model"]
    unit: Tag
    card: str = Field(min_length=1, max_length=200)  # a model card id or its exact name


class SetUnitOptions(BaseModel):
    model_config = _STRICT
    op: Literal["set_unit_options"]
    unit: Tag
    options: dict[str, str | bool | None] = Field(min_length=1, max_length=16)


class SetUnitHydraulics(BaseModel):
    model_config = _STRICT
    op: Literal["set_unit_hydraulics"]
    unit: Tag
    reduced_model: str | None = Field(default=None, min_length=1, max_length=200)  # Studio version id; None = literature
    out_of_range: Literal["refuse", "warn"] = "refuse"


class SetCfdStudyTemplate(BaseModel):
    """Study inputs only: the fluid domain is derived from the linked component's tube geometry, never supplied."""

    model_config = _STRICT
    op: Literal["set_cfd_study_template"]
    unit: Tag
    regime: Regime
    fluid: Fluid = Fluid()
    inlet: Inlet
    outlet_pressure_pa: float = 0.0
    turbulence_model: TurbulenceModel | None = None
    wall_treatment: WallTreatment
    mesh_level: int = Field(default=1, ge=0, le=MAX_MESH_LEVEL)
    solver: SolverControls = SolverControls()


class SetReaction(BaseModel):
    model_config = _STRICT
    op: Literal["set_reaction"]
    unit: Tag
    reaction_id: Tag
    reaction: dict[str, Any]


class AddUnit(BaseModel):
    model_config = _STRICT
    op: Literal["add_unit"]
    type: str = Field(min_length=1, max_length=48)
    tag: Tag | None = None
    near: Tag | None = None
    mode: str | None = Field(default=None, max_length=48)
    values: dict[str, Quantity] = Field(default_factory=dict, max_length=32)


class AddFeed(BaseModel):
    """What enters the flowsheet: a stream with no unit before it."""

    model_config = _STRICT
    op: Literal["add_feed"]
    to: Tag
    to_port: str | None = Field(default=None, max_length=32)
    tag: Tag | None = None
    values: dict[Literal["temperature", "pressure", "mass_flow", "molar_flow", "vapor_fraction"], Quantity] = Field(
        default_factory=dict)
    composition: dict[str, float] | None = None


class AddProduct(BaseModel):
    """What leaves the flowsheet: a stream with no unit after it."""

    op: Literal["add_product"]
    source: Tag = Field(alias="from")
    source_port: str | None = Field(default=None, alias="from_port", max_length=32)
    tag: Tag | None = None
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False, populate_by_name=True)


class SetFluid(BaseModel):
    model_config = _STRICT
    op: Literal["set_fluid"]
    compounds: list[str] | None = Field(default=None, min_length=1, max_length=12)
    property_package: str | None = Field(default=None, max_length=64)


class InsertUnitAfter(BaseModel):
    model_config = _STRICT
    op: Literal["insert_unit_after"]
    type: str = Field(min_length=1, max_length=48)
    after: Tag
    tag: Tag | None = None
    mode: str | None = Field(default=None, max_length=48)
    values: dict[str, Quantity] = Field(default_factory=dict, max_length=32)


class Connect(BaseModel):
    op: Literal["connect"]
    source: Tag = Field(alias="from")
    source_port: str | None = Field(default=None, alias="from_port", max_length=32)
    to: Tag
    to_port: str | None = Field(default=None, max_length=32)
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False, populate_by_name=True)


class Disconnect(BaseModel):
    model_config = _STRICT
    op: Literal["disconnect"]
    stream: Tag


class Mirror(BaseModel):
    model_config = _STRICT
    op: Literal["mirror"]
    target: Tag
    axis: Literal["horizontal", "vertical"]


class MoveUnit(BaseModel):
    model_config = _STRICT
    op: Literal["move"]
    target: Tag
    dx: float = Field(ge=-2000, le=2000)
    dy: float = Field(ge=-2000, le=2000)


class Rename(BaseModel):
    model_config = _STRICT
    op: Literal["rename"]
    target: Tag
    new_tag: Tag


class DeleteObject(BaseModel):
    model_config = _STRICT
    op: Literal["delete"]
    target: Tag


class GroupUnitsAction(BaseModel):
    model_config = _STRICT
    op: Literal["group_units"]
    name: str = Field(min_length=1, max_length=60)
    members: list[Tag] = Field(min_length=1, max_length=12)
    entry_unit: Tag
    entry_port: int = Field(default=0, ge=0, le=7)
    entry_kind: Literal["material", "energy"] = "material"
    exit_unit: Tag
    exit_port: int = Field(default=0, ge=0, le=7)
    exit_kind: Literal["material", "energy"] = "material"
    collapsed: bool = False


class UngroupUnitsAction(BaseModel):
    model_config = _STRICT
    op: Literal["ungroup_units"]
    group: str = Field(min_length=1, max_length=60)


class DuplicateGroupAction(BaseModel):
    model_config = _STRICT
    op: Literal["duplicate_group"]
    target: str = Field(min_length=1, max_length=60)
    mode: Literal["series", "parallel"] = "series"
    copies: int = Field(default=1, ge=1, le=20)


class SetQuantityLimitsAction(BaseModel):
    model_config = _STRICT
    op: Literal["set_quantity_limits"]
    target: Tag
    limits: dict[str, QuantityLimitInput | None] = Field(min_length=1, max_length=32)


ProcessAction = Annotated[
    SetValue | SetUnitModel | SetUnitOptions | SetUnitHydraulics | SetCfdStudyTemplate | SetReaction | AddUnit | AddFeed | AddProduct | SetFluid | InsertUnitAfter | Connect | Disconnect | Mirror | MoveUnit | Rename | DeleteObject | GroupUnitsAction | UngroupUnitsAction | DuplicateGroupAction | SetQuantityLimitsAction,
    Field(discriminator="op"),
]


# ---------------------------------------------------------------- BLUECAD actions
class DuplicatePart(BaseModel):
    model_config = _STRICT
    op: Literal["duplicate_part"]
    part: str = Field(min_length=1, max_length=64)
    placement: Literal["beside", "above", "along"] = "beside"
    gap_mm: float | None = Field(default=None, ge=0, le=5000)


class SetPartParam(BaseModel):
    model_config = _STRICT
    op: Literal["set_part_param"]
    part: str = Field(min_length=1, max_length=64)
    param: str = Field(min_length=1, max_length=32)
    value: float
    unit: Literal["mm", "m", "cm", "deg", "unitless"] = "mm"


class MovePart(BaseModel):
    model_config = _STRICT
    op: Literal["move_part"]
    part: str = Field(min_length=1, max_length=64)
    dx: float = 0.0
    dy: float = 0.0
    dz: float = 0.0
    unit: Literal["mm", "m", "cm"] = "mm"


class DeletePart(BaseModel):
    model_config = _STRICT
    op: Literal["delete_part"]
    part: str = Field(min_length=1, max_length=64)


class StoredSourceRef(BaseModel):
    model_config = _STRICT
    candidate_id: str = Field(min_length=1, max_length=64)
    part_id: str = Field(min_length=1, max_length=64)


class CadPartSource(BaseModel):
    model_config = _STRICT
    stored: StoredSourceRef | None = None
    assumed: str | None = Field(default=None, min_length=1, max_length=200)

    @model_validator(mode="after")
    def _exactly_one(self) -> CadPartSource:
        if (self.stored is None) == (self.assumed is None):
            raise ValueError("Part source must specify exactly one of 'stored' or 'assumed'.")
        return self


class CadSketchPartInput(BaseModel):
    model_config = _STRICT
    part_id: str = Field(min_length=1, max_length=64)
    kind: str = Field(min_length=1, max_length=32)
    label: str | None = Field(default=None, min_length=1, max_length=60)
    params: dict[str, Any]
    frame: dict[str, Any] | None = None
    source: CadPartSource


class RenderSketchAction(BaseModel):
    model_config = _STRICT
    op: Literal["render_sketch"]
    name: str = Field(min_length=1, max_length=120)
    draft_note: str = Field(min_length=1, max_length=400)
    mode: Literal["2d", "3d"] = "2d"
    view: Literal["top", "front", "side"] | None = None
    parts: list[CadSketchPartInput] = Field(min_length=1, max_length=60)
    connections: list[dict[str, str]] = Field(default_factory=list, max_length=120)


class CreateDraftAction(BaseModel):
    model_config = _STRICT
    op: Literal["create_draft"]
    name: str = Field(min_length=1, max_length=120)
    draft_note: str = Field(min_length=1, max_length=400)
    mode: Literal["2d", "3d"] = "3d"
    parts: list[CadSketchPartInput] = Field(min_length=1, max_length=60)
    connections: list[dict[str, str]] = Field(default_factory=list, max_length=120)
    confirm_required: bool = False


class ReplacePartAction(BaseModel):
    model_config = _STRICT
    op: Literal["replace_part"]
    part: str = Field(min_length=1, max_length=64)
    kind: str = Field(min_length=1, max_length=32)
    params: dict[str, Any]


class FreecadParamEditItem(BaseModel):
    model_config = _STRICT
    alias: str = Field(min_length=1, max_length=128)
    expected_expression: str = Field(max_length=1024)
    expression: str = Field(min_length=1, max_length=256)


class SetFreecadSpreadsheetParamsAction(BaseModel):
    model_config = _STRICT
    op: Literal["freecad_set_params"]
    document: str = Field(min_length=1, max_length=128)
    sheet: str = Field(min_length=1, max_length=128)
    edits: list[FreecadParamEditItem] = Field(min_length=1, max_length=50)
    snapshot_digest: str | None = Field(default=None, max_length=80)


BluecadAction = Annotated[
    DuplicatePart
    | SetPartParam
    | MovePart
    | DeletePart
    | RenderSketchAction
    | CreateDraftAction
    | ReplacePartAction
    | SetFreecadSpreadsheetParamsAction,
    Field(discriminator="op"),
]


class StudioDraftAction(BaseModel):
    """Inert source and contract; only explicit Apply may write a Studio draft."""

    model_config = _STRICT
    op: Literal["studio_draft"]
    mode: Literal["create", "update"]
    category: Literal["calculation", "geometry", "process_unit"]
    name: str = Field(min_length=1, max_length=160)
    engineering_question: str = Field(min_length=1, max_length=2000)
    contract: dict[str, Any]
    source: str = Field(min_length=1, max_length=65536)
    assumptions: str = Field(default="", max_length=20000)


class KpiObjectiveInput(BaseModel):
    model_config = _STRICT
    kpi: str = Field(min_length=1, max_length=200)
    sense: str = Field(max_length=32)
    weight: float = Field(default=1.0)


class SetKpiPreferences(BaseModel):
    """Validated KPI preferences update for a Design project's versions surface."""

    model_config = _STRICT
    op: Literal["set_kpi_preferences"]
    objectives: list[KpiObjectiveInput] = Field(max_length=200)
    note: str | None = Field(default=None, max_length=4000)


class FetchEnvironmentProfile(BaseModel):
    """Fetch a real public weather or ocean time series into an immutable environment profile."""

    model_config = _STRICT
    op: Literal["environment.fetch_profile"]
    source: Literal["pvgis_hourly", "nasa_power_hourly", "noaa_oisst", "wavewatch3"]
    start_date: str = Field(min_length=10, max_length=10)
    end_date: str = Field(min_length=10, max_length=10)
    latitude: float | None = Field(default=None, ge=-90, le=90)
    longitude: float | None = Field(default=None, ge=-180, le=180)
    name: str | None = Field(default=None, max_length=200)


class AddRoadmapItemAction(BaseModel):
    """Create a Development roadmap item immediately as assistant."""

    model_config = _STRICT
    op: Literal["add_roadmap_item"]
    title: str = Field(min_length=1, max_length=200)
    item_type: RoadmapItemType
    priority: RoadmapPriority = "Normal"
    description: str | None = Field(default=None, max_length=2000)
    cannot_start_before: str | None = Field(default=None, max_length=32)
    must_finish_before: str | None = Field(default=None, max_length=32)
    done_when: str | None = Field(default=None, max_length=1000)
    user_words: str | None = Field(default=None, max_length=1000)
    said_on: str | None = Field(default=None, max_length=32)


class AddReminderAction(BaseModel):
    """Create a dated Development calendar reminder immediately as assistant."""

    model_config = _STRICT
    op: Literal["add_reminder"]
    title: str = Field(min_length=1, max_length=200)
    date: str = Field(min_length=1, max_length=32)
    time: str | None = Field(default=None, max_length=16)
    timezone: str = Field(default="UTC", min_length=1, max_length=64)
    description: str | None = Field(default=None, max_length=2000)
    roadmap_item_id: str | int | None = None


DevelopmentRecordAction = Annotated[AddRoadmapItemAction | AddReminderAction, Field(discriminator="op")]


class RecordDecisionAction(BaseModel):
    """Create an accepted Project Knowledge decision immediately as assistant."""

    model_config = _STRICT
    op: Literal["record_decision"]
    title: str = Field(min_length=1, max_length=200)
    decision_text: str = Field(min_length=1, max_length=4000)
    rationale: str | None = Field(default=None, max_length=4000)
    ledger_state: DecisionLedgerState = "working"
    ledger_reason: str | None = Field(default=None, max_length=1000)
    reopen_condition: str | None = Field(default=None, max_length=1000)
    superseded_by: str | int | None = None


class SetDecisionStateAction(BaseModel):
    """Transition an active decision's ledger state with CAS on updated_at."""

    model_config = _STRICT
    op: Literal["set_decision_state"]
    decision_id: str = Field(min_length=1, max_length=128)
    expected_updated_at: str = Field(min_length=1, max_length=64)
    ledger_state: DecisionLedgerState
    ledger_reason: str | None = Field(default=None, max_length=1000)
    reopen_condition: str | None = Field(default=None, max_length=1000)
    superseded_by: str | int | None = None


class RecordValueAction(BaseModel):
    """Write a value of the project, or change the one already recorded under that name."""

    model_config = _STRICT
    op: Literal["record_value"]
    name: str = Field(min_length=1, max_length=200)
    value: str = Field(min_length=1, max_length=64)
    unit: str = Field(min_length=1, max_length=40)
    known_as: Literal["candidate", "literature", "measured", "accepted"] | None = None
    source: str | None = Field(default=None, max_length=500)


class OpenQuestionAction(BaseModel):
    """Write down something the project still has to decide."""

    model_config = _STRICT
    op: Literal["open_question"]
    title: str = Field(min_length=1, max_length=300)
    what_changes: str | None = Field(default=None, max_length=1000)


class CloseQuestionAction(BaseModel):
    """Close an open question, with the decision that answers it when there is one."""

    model_config = _STRICT
    op: Literal["close_question"]
    question_id: str = Field(min_length=1, max_length=128)
    decision: str | int | None = None


class SetRequirementAction(BaseModel):
    """Set a requirement on a calculated result (a unit, a stream, a flow or structure number), or change the one already there.

    Written loosely on purpose: a call that is badly written is answered by the action itself, with how to write it."""

    model_config = _STRICT
    op: Literal["set_requirement"]
    number: str = Field(min_length=1, max_length=300)
    operator: str = Field(min_length=1, max_length=40)
    limit: float | str
    unit: str = Field(min_length=1, max_length=60)
    margin_percent: float | str = 0
    reason: str | None = Field(default=None, max_length=1000)


DecisionRecordAction = Annotated[
    RecordDecisionAction | SetDecisionStateAction | RecordValueAction | OpenQuestionAction | CloseQuestionAction
    | SetRequirementAction,
    Field(discriminator="op"),
]


class QueueMoveAction(BaseModel):
    model_config = _STRICT
    op: Literal["queue_move"]
    req_id: str = Field(min_length=1, max_length=64)
    lane: str = Field(min_length=1, max_length=32)
    first: bool = False
    after: str | None = Field(default=None, max_length=64)
    reason: str = Field(min_length=1)


class QueueSetStateAction(BaseModel):
    model_config = _STRICT
    op: Literal["queue_set_state"]
    req_id: str = Field(min_length=1, max_length=64)
    queue_state: Literal["active", "paused"]
    reason: str = ""


class QueueAddAction(BaseModel):
    model_config = _STRICT
    op: Literal["queue_add"]
    kind: Literal["task", "rule"] = "task"
    text: str = Field(min_length=1)
    lane: str = Field(default="S", min_length=1, max_length=32)
    first: bool = False
    after: str | None = Field(default=None, max_length=64)
    done_criterion: str = ""
    specs: list[str] = Field(default_factory=list)


class QueueCloseAction(BaseModel):
    model_config = _STRICT
    op: Literal["queue_close"]
    req_id: str = Field(min_length=1, max_length=64)
    mode: Literal["done", "partial_done", "supersede"]
    reason: str = Field(min_length=1)
    completed_text: str | None = None
    remaining_text: str | None = None
    pr: int | None = None
    test_ref: str | None = None
    guard: str | None = None


class DirectiveRecordAction(BaseModel):
    """Record a verified direct-human composer message as a non-authorizing directive.

    Human verbatim text is always read server-side from ``ai_thread_interactions``;
    the model can never supply or override ``source``, ``issuer``, ``consent``,
    ``author``, or ``maintainer_verbatim``.
    """

    model_config = _STRICT
    op: Literal["directive_record"]
    assistant_advisory: str | None = None
    supersedes: list[str] = Field(default_factory=list)
    answers: list[str] = Field(default_factory=list)
    intake_entries: list[dict[str, Any]] | None = None
    declared_points: list[str] | None = None
    rationale: str | None = None


QueueAction = Annotated[
    QueueMoveAction | QueueSetStateAction | QueueAddAction | QueueCloseAction | DirectiveRecordAction,
    Field(discriminator="op"),
]


class MemoryUpdateAction(BaseModel):
    model_config = _STRICT
    op: Literal["memory_update"]
    file: str = Field(min_length=1, max_length=80)
    mode: Literal["append_bullet", "replace", "overwrite_section", "set_content"] = "append_bullet"
    content: str = Field(default="", max_length=20000)
    old_text: str | None = Field(default=None, max_length=4000)
    section: str | None = Field(default=None, max_length=120)
    reason: str = Field(default="", max_length=4000)
    user_requested_style_change: bool = False


MemoryAction = Annotated[MemoryUpdateAction, Field(discriminator="op")]


class FilePatchAction(BaseModel):
    model_config = _STRICT
    op: Literal["file_patch"]
    path: str = Field(min_length=1, max_length=1024)
    old_text: str | None = Field(default=None, max_length=20000)
    new_text: str = Field(default="", max_length=40000)
    append: bool = False
    reason: str = Field(default="", max_length=4000)
    bypass_confirm: bool = False  # only in actions stored before 2026-12-29


class FileCreateAction(BaseModel):
    model_config = _STRICT
    op: Literal["file_create"]
    path: str = Field(min_length=1, max_length=1024)
    content: str = Field(default="", max_length=80000)
    overwrite: bool = False
    reason: str = Field(default="", max_length=4000)
    bypass_confirm: bool = False  # only in actions stored before 2026-12-29


LocalFileAction = Annotated[FilePatchAction | FileCreateAction, Field(discriminator="op")]


class ShellExecAction(BaseModel):
    model_config = _STRICT
    op: Literal["shell_exec"]
    command: str = Field(min_length=1, max_length=60000)
    cwd: str | None = Field(default=None, max_length=1024)
    timeout_s: int = Field(default=600, ge=1, le=3600)
    isolate_network: bool = True
    bypass_confirm: bool = False  # only in actions stored before 2026-12-29
    reason: str | None = Field(default=None, max_length=4000)


# ---------------------------------------------------------------- requests and outcomes
class ActionRequest(BaseModel):
    """One atomic request: all actions apply together at ``base_revision`` or none do."""

    model_config = _STRICT
    surface: Surface
    base_revision: str = Field(min_length=1, max_length=128)  # draft revision or candidate id
    draft_id: str | None = Field(default=None, max_length=64)  # disambiguates identical revision hashes
    actions: list[
        ProcessAction
        | BluecadAction
        | StudioDraftAction
        | SetKpiPreferences
        | FetchEnvironmentProfile
        | DevelopmentRecordAction
        | DecisionRecordAction
        | QueueAction
        | MemoryAction
        | LocalFileAction
        | ShellExecAction
    ] = Field(min_length=1)
    rationale: str | None = None

    @model_validator(mode="after")
    def actions_match_surface(self) -> ActionRequest:
        bluecad_ops = {
            "duplicate_part",
            "set_part_param",
            "move_part",
            "delete_part",
            "render_sketch",
            "create_draft",
            "replace_part",
            "freecad_set_params",
        }
        new_base_ops = {"render_sketch", "create_draft"}
        development_ops = {"add_roadmap_item", "add_reminder"}
        decisions_ops = {"record_decision", "set_decision_state", "record_value", "open_question", "close_question", "set_requirement"}
        queue_ops = {"queue_move", "queue_set_state", "queue_add", "queue_close", "directive_record"}
        memory_ops = {"memory_update"}
        local_file_ops = {"file_patch", "file_create"}
        local_shell_ops = {"shell_exec"}
        if self.surface == "studio":
            if len(self.actions) != 1 or not isinstance(self.actions[0], StudioDraftAction):
                raise ValueError("A Studio proposal contains exactly one studio_draft action.")
            action = self.actions[0]
            if (action.mode == "create") != (self.base_revision == "new" and self.draft_id is None):
                raise ValueError("Studio create needs base_revision=new; update needs a selected draft.")
            if action.mode == "update" and not self.draft_id:
                raise ValueError("Studio update needs draft_id.")
            return self
        if self.surface == "versions":
            if len(self.actions) != 1 or not isinstance(self.actions[0], SetKpiPreferences):
                raise ValueError("A Versions request contains exactly one set_kpi_preferences action.")
            return self
        if self.surface == "environment":
            if len(self.actions) != 1 or not isinstance(self.actions[0], FetchEnvironmentProfile):
                raise ValueError("An Environment request contains exactly one environment.fetch_profile action.")
            return self
        if self.surface == "development":
            if any(action.op not in development_ops for action in self.actions):
                raise ValueError("All actions must match the development surface.")
            return self
        if self.surface == "decisions":
            if any(action.op not in decisions_ops for action in self.actions):
                raise ValueError("All actions must match the decisions surface.")
            return self
        if self.surface == "queue":
            if any(action.op not in queue_ops for action in self.actions):
                raise ValueError("All actions must match the queue surface.")
            return self
        if self.surface == "memory":
            if any(action.op not in memory_ops for action in self.actions):
                raise ValueError("All actions must match the memory surface.")
            return self
        if self.surface == "local_files":
            if any(action.op not in local_file_ops for action in self.actions):
                raise ValueError("All actions must match the local_files surface.")
            return self
        if self.surface == "local_shell":
            if len(self.actions) != 1 or any(action.op not in local_shell_ops for action in self.actions):
                raise ValueError("A local_shell request contains exactly one shell_exec action.")
            return self
        if any(action.op == "set_cfd_study_template" for action in self.actions) and (
                self.surface != "process" or len(self.actions) != 1):
            raise ValueError("set_cfd_study_template must be the only action in a Process request.")
        expected_bluecad = self.surface == "bluecad"
        if any(
            (action.op in bluecad_ops) != expected_bluecad
            or action.op in (
                {"studio_draft", "set_kpi_preferences", "environment.fetch_profile"}
                | development_ops
                | decisions_ops
                | queue_ops
                | memory_ops
                | local_file_ops
                | local_shell_ops
            )
            for action in self.actions
        ):
            raise ValueError(f"All actions must match the {self.surface} surface.")
        if expected_bluecad:
            has_freecad_op = any(action.op == "freecad_set_params" for action in self.actions)
            if has_freecad_op:
                if len(self.actions) != 1 or self.base_revision == "new":
                    raise ValueError("freecad_set_params must be the sole action with a non-'new' base_revision.")
                return self
            has_new_op = any(action.op in new_base_ops for action in self.actions)
            if has_new_op:
                if len(self.actions) != 1 or self.base_revision != "new":
                    raise ValueError("render_sketch and create_draft must be the sole action with base_revision='new'.")
            elif self.base_revision == "new":
                raise ValueError("Only render_sketch and create_draft allow base_revision='new'.")
        return self


class ActionOrigin(BaseModel):
    model_config = _STRICT
    kind: Literal["local", "relay"]
    thread_id: str
    interaction_id: str | None = None
    relay_run_id: str | None = None
    model: str | None = None  # human model name for provenance display
    ai_job_id: str | None = None


class ChangeLine(BaseModel):
    model_config = _STRICT
    label: str  # e.g. "S1 pressure", "tube_2 (new tube_run)"
    before: str | None = None
    after: str | None = None


ActionState = Literal["applied", "proposed", "refused", "stale", "dismissed", "undone"]


class CadSketchPartSummary(BaseModel):
    model_config = _STRICT
    part_id: str
    kind: str
    label: str | None = None
    dimensions: str
    source: dict[str, Any]


class CadSketchOutcome(BaseModel):
    model_config = _STRICT
    sketch_id: str
    mode: Literal["2d", "3d"]
    view: Literal["top", "front", "side"] | None = None
    preview_url: str
    stl_url: str | None = None
    promote_url: str
    draft_note: str
    parts: list[CadSketchPartSummary]


class ActionOutcome(BaseModel):
    model_config = _STRICT
    action_id: str
    workspace_id: str
    surface: Surface
    state: ActionState
    tier: Literal["immediate", "confirm", "none"]
    summary: str  # operator sentence, no JSON
    changes: list[ChangeLine] = Field(default_factory=list)
    base_revision: str
    result_revision: str | None = None  # Process draft revision after apply
    draft_id: str | None = None
    candidate_id: str | None = None  # BLUECAD base candidate
    child_candidate_id: str | None = None  # BLUECAD candidate created by apply
    reason_code: str | None = None
    reason: str | None = None  # plain text for refused/stale
    origin: ActionOrigin
    request_digest: str
    request: dict[str, object]  # canonical request, shown only under Technical details
    undo_available: bool = False
    receipt: dict[str, Any] | None = None
    sketch: CadSketchOutcome | None = None
    created_at: str
    updated_at: str

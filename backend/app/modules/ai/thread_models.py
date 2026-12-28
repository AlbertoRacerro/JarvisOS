from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator, model_validator

from app.modules.agents.hermes.number_check import NumberCheckRead
from app.modules.ai.agent_contracts import MAX_USER_PROMPT_CHARS
from app.modules.ai.jarvis_context_models import JarvisContextRequest
from app.modules.ai.kept_answers import MAX_KEPT_PER_TURN, TurnInputsRead
from app.modules.ai.live_usage import TurnUsageRead
from app.modules.ai.models import ContextPackSelectionRequest
from app.modules.ai.thread_attachments import MAX_FILES, ThreadAttachment
from app.modules.ai.thread_ui_context import MAX_IMAGES, UiContext, validate_images
from app.modules.consult.render import ConsultBlockRead
from app.modules.workspace_actions.models import ActionOutcome, SurfaceRef

PersistenceState = Literal["reserved", "dispatching", "captured", "capture_failed"]


class AIThreadCreate(BaseModel):
    workspace_id: str = Field(min_length=1, max_length=128)
    title: str | None = Field(default=None, max_length=120)


class AIConversationRouteAvailability(BaseModel):
    configured: bool
    runtime_reachable: bool | None
    model_installed: bool | None
    model_loaded: bool | None
    qualified: Literal[True, False, "unknown"]
    reason_code: str | None = None
    active_model_id: str | None = None
    message: str


class HermesRoleOption(BaseModel):
    role_id: str
    display_name: str
    purpose: str
    route: str
    model_id: str
    available: bool
    unavailable_reason: str | None = None
    reason_code: str | None = None


class AIConversationRoute(BaseModel):
    route_class: str
    label: str
    model_id: str
    execution_class: Literal["local_compute", "synthetic", "agent"]
    availability: AIConversationRouteAvailability
    roles: list[HermesRoleOption] | None = None


class ActiveModelRead(BaseModel):
    """The local model that really answers now."""

    id: str
    label: str
    context_window: int | None = None
    reads_images: bool = False
    default_effort: str | None = None


class AIConversationOptions(BaseModel):
    active_model: ActiveModelRead | None = None
    routes: list[AIConversationRoute]
    availability: Literal["configured", "unavailable"]
    roles: list[HermesRoleOption] = Field(default_factory=list)


class AIThreadNote(BaseModel):
    text: str = Field(min_length=1, max_length=MAX_USER_PROMPT_CHARS)


class AIThreadSubmit(BaseModel):
    request_id: str = Field(min_length=1, max_length=128, pattern=r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$")
    prompt: str = Field(min_length=1, max_length=MAX_USER_PROMPT_CHARS)
    task_kind: str = Field(default="general", pattern=r"^[A-Za-z][A-Za-z0-9_-]{0,63}$")
    route_class: str | None = Field(default=None, pattern=r"^[a-z][a-z0-9_]*:[a-z][a-z0-9_]*$")
    role_id: str | None = Field(default=None, pattern=r"^[a-z][a-z0-9_-]{0,63}$")
    sheldon_mode: bool = False
    max_tokens: int | None = Field(default=None, gt=0)
    context_selection: ContextPackSelectionRequest | None = None
    expected_context_digest: str | None = Field(default=None, pattern=r"^sha256:[0-9a-f]{64}$")
    jarvis_context: JarvisContextRequest | None = None
    expected_jarvis_context_digest: str | None = Field(
        default=None, pattern=r"^sha256:[0-9a-f]{64}$"
    )
    surface_context: SurfaceRef | None = None
    # Bubu: DOM-first page description and optional screenshots (see thread_ui_context).
    ui_context: UiContext | None = None
    images: list[str] | None = Field(default=None, max_length=MAX_IMAGES)
    # Reasoning effort chosen in the chat; none = the model's own setting.
    effort: Literal["low", "medium", "high"] | None = None
    files: list[ThreadAttachment] = Field(default_factory=list, max_length=MAX_FILES)
    # Answers kept from earlier conversations that go with this message.
    kept: list[str] = Field(default_factory=list, max_length=MAX_KEPT_PER_TURN)
    # Opt-in per-session bypass for local file edits (always off by default; still keeps backup + Undo + secret blocks).
    bypass_file_confirm: bool = False

    @field_validator("role_id")
    @classmethod
    def validate_role_id(cls, value: str | None) -> str | None:
        if value is not None:
            from app.modules.agents.hermes.roles import ROLES
            if value not in ROLES:
                raise ValueError(f"unknown Hermes role: {value}")
        return value

    @model_validator(mode="after")
    def validate_sheldon_mode(self) -> "AIThreadSubmit":
        if self.sheldon_mode and (self.route_class != "hermes:agent" or self.role_id not in {None, "isaac"}):
            raise ValueError("Sheldon mode is available only for the Isaac Hermes role")
        return self

    @field_validator("images")
    @classmethod
    def validate_image_data_urls(cls, value: list[str] | None) -> list[str] | None:
        return validate_images(value)

    @model_validator(mode="after")
    def validate_context_binding(self) -> "AIThreadSubmit":
        if (self.context_selection is None) != (self.expected_context_digest is None):
            raise ValueError("context_selection and expected_context_digest must be supplied together")
        if (self.jarvis_context is None) != (self.expected_jarvis_context_digest is None):
            raise ValueError(
                "jarvis_context and expected_jarvis_context_digest must be supplied together"
            )
        return self


class AIThreadSummary(BaseModel):
    id: str
    workspace_id: str
    title: str | None = None
    created_at: str
    last_activity_at: str


class TurnPlanStep(BaseModel):
    id: str = Field(min_length=1, max_length=64)
    title: str = Field(min_length=1, max_length=160)
    status: Literal["pending", "in_progress", "done", "blocked"]
    note: str | None = Field(default=None, max_length=200)


class TurnPlanFinding(BaseModel):
    key: str = Field(min_length=1, max_length=128)
    value: str | int | float
    unit: str | None = Field(default=None, max_length=32)
    source_ref: str | None = Field(default=None, max_length=200)


class TurnPlanRead(BaseModel):
    steps: list[TurnPlanStep] = Field(default_factory=list, max_length=100)
    findings: list[TurnPlanFinding] = Field(default_factory=list, max_length=200)


class LiveStepRead(BaseModel):
    call_id: str = Field(min_length=1, max_length=128)
    tool_name: str = Field(min_length=1, max_length=80)
    label: str = Field(min_length=1, max_length=160)
    status: str = "running"
    detail: str | None = None  # what it was asked; known while this server runs, never stored


class NumberProvenanceEntry(BaseModel):
    raw: str = Field(min_length=1, max_length=48)
    value: float
    status: Literal["verified", "unverified"]
    source_ref: str | None = Field(default=None, max_length=120)
    tool_name: str | None = Field(default=None, max_length=80)
    route_hint: str | None = Field(default=None, max_length=120)


class NumberProvenanceRead(BaseModel):
    verified_count: int = 0
    unverified_count: int = 0
    entries: list[NumberProvenanceEntry] = Field(default_factory=list, max_length=40)


class AIThreadInteractionRead(BaseModel):
    id: str
    request_id: str
    interaction_index: int
    user_text: str
    assistant_text: str | None = None
    assistant_text_truncated: bool
    flow_id: str
    persistence_state: PersistenceState
    persistence_error: str | None = None
    flow_state: str
    terminal_reason: str | None = None
    attempt_count: int
    terminal_attempt_id: str | None = None
    route_class: str | None = None
    execution_class: str | None = None
    model_id: str | None = None
    role_id: str | None = None
    sheldon_mode: bool = False
    proposal_ids: list[str] = Field(default_factory=list)
    proposal_count: int = 0
    proposals_truncated: bool = False
    # Spec 159: per-turn usage from the existing ai_jobs rows of this flow.
    provider_id: str | None = None
    input_tokens: int | None = None
    output_tokens: int | None = None
    cost_estimate_usd: float | None = None
    usage_source: str | None = None
    latency_ms: int | None = None
    completed_at: str | None = None
    elapsed_ms: int | None = None
    # Tokens of the whole turn, every step included.
    turn_usage: TurnUsageRead | None = None
    # What the message carried besides its own text.
    inputs: TurnInputsRead | None = None
    # Concise status of a running turn, derived from recorded tool events.
    activity: str | None = None
    turn_plan: TurnPlanRead | None = None
    live_steps: list[LiveStepRead] = Field(default_factory=list)
    # The ways of working understood from the message, as the chat names them.
    ways: list[str] = Field(default_factory=list)
    # What the message is about, when the user asked to watch the work on its page.
    follow: list[str] | None = None
    # Changes made so far by the tools of this answer.
    changes: int = 0
    # Estimates recalculated with Python after the answer.
    number_check: NumberCheckRead | None = None
    verification_summary: dict[str, Any] | None = None
    number_provenance: NumberProvenanceRead | None = None
    surface_summary: str | None = None
    surface_digest: str | None = None
    # Bubu: screenshots attached to this turn; unsupported = the selected model never saw them.
    image_count: int = 0
    images_unsupported: bool = False
    actions: list[ActionOutcome] = Field(default_factory=list)
    technical_details: str | None = None
    consult_blocks: list[ConsultBlockRead] = Field(default_factory=list)
    created_at: str
    updated_at: str


class AIThreadDetail(AIThreadSummary):
    interactions: list[AIThreadInteractionRead] = Field(default_factory=list)
    has_older: bool = False


class AIThreadList(BaseModel):
    threads: list[AIThreadSummary] = Field(default_factory=list)


class AIThreadSubmitRead(BaseModel):
    interaction: AIThreadInteractionRead

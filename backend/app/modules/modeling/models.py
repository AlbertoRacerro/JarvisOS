import math
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

ParameterLifecycleState = Literal["active", "inactive", "superseded", "archived", "deleted"]
DecisionLedgerState = Literal["working", "discarded", "parked", "superseded"]
HorizonKind = Literal["prototype", "pilot", "plant", "long_term"]
DesignVariableState = Literal["open", "bounded", "decided"]
CouplingTargetKind = Literal["design_variable", "requirement", "kpi"]
CouplingEffect = Literal["increases", "decreases", "changes", "unknown"]
CouplingSource = Literal["user", "literature", "named_tool", "assistant_estimate"]
RequirementBasisKind = Literal[
    "project_objective",
    "requirement",
    "acceptance_criterion",
    "stable_constraint",
    "boundary_condition",
    "standard_regulation",
    "resource_capability_constraint",
]
RequirementGate = Literal["required", "advisory"]
CriterionOperator = Literal["<", "<=", ">", ">=", "=="]


class ModelSpecCreate(BaseModel):
    title: str = Field(min_length=1)
    engineering_question: str = Field(min_length=1)
    scope: str | None = None
    status: str = "draft"
    maturity_status: str = "draft"
    assumptions_summary: str | None = None
    inputs_summary: str | None = None
    outputs_summary: str | None = None
    raw_payload: str | None = None


class ModelSpecRead(ModelSpecCreate):
    id: str
    workspace_id: str
    schema_version: int
    created_at: str
    updated_at: str


class ModelSpecProjectUpdate(BaseModel):
    workspace_id: str
    expected_updated_at: str
    title: str | None = Field(default=None, min_length=1)
    engineering_question: str | None = Field(default=None, min_length=1)
    scope: str | None = None
    status: str | None = None
    maturity_status: str | None = None
    assumptions_summary: str | None = None
    inputs_summary: str | None = None
    outputs_summary: str | None = None
    raw_payload: str | None = None


class AssumptionCreate(BaseModel):
    statement: str = Field(min_length=1)
    scope: str | None = None
    confidence: Literal["low", "medium", "high"] | None = None
    status: Literal["proposed", "accepted", "rejected", "superseded"] = "proposed"
    source_ref: str | None = None
    notes: str | None = None


class AssumptionRead(AssumptionCreate):
    id: str
    workspace_id: str
    created_at: str
    updated_at: str


class AssumptionProjectUpdate(BaseModel):
    workspace_id: str
    expected_updated_at: str
    statement: str | None = Field(default=None, min_length=1)
    scope: str | None = None
    confidence: Literal["low", "medium", "high"] | None = None
    status: Literal["proposed", "accepted", "rejected", "superseded"] | None = None
    source_ref: str | None = None
    notes: str | None = None


class ParameterCreate(BaseModel):
    name: str = Field(min_length=1)
    symbol: str | None = None
    value: str | None = None
    unit: str = Field(min_length=1)
    value_status: Literal["candidate", "literature", "measured", "validated", "accepted"] = "candidate"
    value_min: float | None = None
    value_max: float | None = None
    source_ref: str | None = None
    confidence: float | None = None
    status: str = "draft"
    notes: str | None = None
    supersedes_parameter_id: str | None = None

    @model_validator(mode="after")
    def validate_uncertainty_bounds(self) -> "ParameterCreate":
        if self.value_min is not None and self.value_max is not None and self.value_min > self.value_max:
            raise ValueError("value_min must be less than or equal to value_max")
        if self.supersedes_parameter_id is not None and self.status != "proposed":
            raise ValueError("Parameter replacements must be created with proposed status.")
        return self


class ParameterRead(ParameterCreate):
    id: str
    workspace_id: str
    created_at: str
    updated_at: str
    lifecycle_state: ParameterLifecycleState = "active"


class ParameterUpdate(BaseModel):
    workspace_id: str
    expected_updated_at: str
    name: str | None = Field(default=None, min_length=1)
    symbol: str | None = None
    value: str | None = None
    unit: str | None = Field(default=None, min_length=1)
    value_status: Literal["candidate", "literature", "measured", "validated", "accepted"] | None = None
    value_min: float | None = None
    value_max: float | None = None
    source_ref: str | None = None
    confidence: float | None = None
    notes: str | None = None

    @model_validator(mode="after")
    def validate_uncertainty_bounds(self) -> "ParameterUpdate":
        if self.value_min is not None and self.value_max is not None and self.value_min > self.value_max:
            raise ValueError("value_min must be less than or equal to value_max")
        return self


class ParameterLifecycleCommand(BaseModel):
    workspace_id: str
    action: Literal["activate", "deactivate", "archive", "delete"]
    expected_lifecycle_state: ParameterLifecycleState
    expected_updated_at: str
    reason: str | None = Field(default=None, max_length=500)


class RequirementCreate(BaseModel):
    statement: str = Field(min_length=1)
    rationale: str | None = None
    status: Literal["draft", "active", "retired"] = "draft"
    notes: str | None = None
    basis_kind: RequirementBasisKind = "requirement"
    reconciliation_gate: RequirementGate = "advisory"
    criterion_output_name: str | None = None
    criterion_operator: CriterionOperator | None = None
    criterion_expected_value: str | None = None
    criterion_expected_unit: str | None = None
    criterion_rule_version: str | None = None
    horizon: HorizonKind | None = None
    scope_note: str | None = Field(default=None, max_length=500)

    @model_validator(mode="after")
    def validate_criterion_metadata(self) -> "RequirementCreate":
        fields = (
            self.criterion_output_name,
            self.criterion_operator,
            self.criterion_expected_value,
            self.criterion_expected_unit,
            self.criterion_rule_version,
        )
        if self.basis_kind != "acceptance_criterion" and any(value is not None for value in fields):
            raise ValueError("Typed criterion metadata is only valid for acceptance criteria.")
        if self.basis_kind == "acceptance_criterion" and any(value is not None for value in fields):
            if any(value is None for value in fields):
                raise ValueError("Typed acceptance criteria require output, operator, value, unit, and rule version together.")
        return self


class RequirementUpdate(BaseModel):
    statement: str | None = Field(default=None, min_length=1)
    rationale: str | None = None
    status: Literal["draft", "active", "retired"] | None = None
    notes: str | None = None
    basis_kind: RequirementBasisKind | None = None
    reconciliation_gate: RequirementGate | None = None
    criterion_output_name: str | None = None
    criterion_operator: CriterionOperator | None = None
    criterion_expected_value: str | None = None
    criterion_expected_unit: str | None = None
    criterion_rule_version: str | None = None
    horizon: HorizonKind | None = None
    scope_note: str | None = Field(default=None, max_length=500)


class RequirementProjectUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    workspace_id: str
    expected_updated_at: str
    statement: str | None = Field(default=None, min_length=1)
    rationale: str | None = None
    notes: str | None = None
    basis_kind: RequirementBasisKind | None = None
    reconciliation_gate: RequirementGate | None = None
    criterion_output_name: str | None = None
    criterion_operator: CriterionOperator | None = None
    criterion_expected_value: str | None = None
    criterion_expected_unit: str | None = None
    criterion_rule_version: str | None = None
    horizon: HorizonKind | None = None
    scope_note: str | None = Field(default=None, max_length=500)


class RequirementRead(RequirementCreate):
    id: str
    workspace_id: str
    schema_version: int
    created_at: str
    updated_at: str


class SimulationRunCreate(BaseModel):
    model_version_id: str | None = None
    run_label: str | None = None
    status: str = "planned"
    input_payload: str | None = None
    parameter_payload: str | None = None
    output_payload: str | None = None
    started_at: str | None = None
    completed_at: str | None = None
    notes: str | None = None
    project_knowledge_revision_id: str | None = None


class SimulationRunRead(SimulationRunCreate):
    id: str
    workspace_id: str
    created_at: str


class DecisionCreate(BaseModel):
    title: str = Field(min_length=1)
    decision_text: str = Field(min_length=1)
    rationale: str | None = None
    status: str = "draft"
    linked_run_id: str | None = None
    notes: str | None = None
    case_verdict_id: str | None = None
    origin: Literal["user", "assistant"] = "user"
    source_ai_job_id: str | None = None
    basis_lifecycle_state: Literal["active", "retired"] = "active"
    horizon: HorizonKind | None = None
    scope_note: str | None = Field(default=None, max_length=500)
    ledger_state: DecisionLedgerState | None = None
    ledger_reason: str | None = Field(default=None, max_length=1000)
    reopen_condition: str | None = Field(default=None, max_length=1000)
    superseded_by_decision_id: str | None = None

    @model_validator(mode="after")
    def validate_ledger_metadata(self) -> "DecisionCreate":
        if self.ledger_state == "discarded" and not (self.ledger_reason and self.ledger_reason.strip()):
            raise ValueError("ledger_reason is required when ledger_state is discarded.")
        if self.ledger_state == "parked" and not (self.reopen_condition and self.reopen_condition.strip()):
            raise ValueError("reopen_condition is required when ledger_state is parked.")
        if self.ledger_state == "superseded":
            if not (self.ledger_reason and self.ledger_reason.strip()):
                raise ValueError("ledger_reason is required when ledger_state is superseded.")
            if not (self.superseded_by_decision_id and self.superseded_by_decision_id.strip()):
                raise ValueError("superseded_by_decision_id is required when ledger_state is superseded.")
        return self


class DecisionRead(DecisionCreate):
    id: str
    workspace_id: str
    created_at: str
    updated_at: str


class DecisionProjectUpdate(BaseModel):
    workspace_id: str
    expected_updated_at: str
    title: str | None = Field(default=None, min_length=1)
    decision_text: str | None = Field(default=None, min_length=1)
    rationale: str | None = None
    linked_run_id: str | None = None
    notes: str | None = None
    basis_lifecycle_state: Literal["active", "retired"] | None = None
    horizon: HorizonKind | None = None
    scope_note: str | None = Field(default=None, max_length=500)
    ledger_state: DecisionLedgerState | None = None
    ledger_reason: str | None = Field(default=None, max_length=1000)
    reopen_condition: str | None = Field(default=None, max_length=1000)
    superseded_by_decision_id: str | None = None


def _check_finite_bound(value: float | None, field_name: str) -> float | None:
    if value is None:
        return None
    if isinstance(value, bool) or not math.isfinite(float(value)):
        raise ValueError(f"{field_name} must be a finite number (value_min).")
    return float(value)


class DesignVariableCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str
    unit: str | None = None
    state: DesignVariableState = "open"
    value_min: float | None = None
    value_max: float | None = None
    options: list[str] | None = None
    horizon: HorizonKind | None = None
    decision_id: str | None = None
    notes: str | None = Field(default=None, max_length=2000)

    @field_validator("name")
    @classmethod
    def validate_name(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned or len(cleaned) > 120:
            raise ValueError("name must be between 1 and 120 characters.")
        return cleaned

    @field_validator("unit")
    @classmethod
    def validate_unit(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = value.strip()
        if not cleaned:
            return None
        if len(cleaned) > 80:
            raise ValueError("unit must be at most 80 characters.")
        return cleaned

    @field_validator("value_min", mode="before")
    @classmethod
    def validate_value_min(cls, value: object) -> float | None:
        if value is None:
            return None
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise ValueError("value_min must be a finite number.")
        return _check_finite_bound(float(value), "value_min")

    @field_validator("value_max", mode="before")
    @classmethod
    def validate_value_max(cls, value: object) -> float | None:
        if value is None:
            return None
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise ValueError("value_max must be a finite number (value_min).")
        return _check_finite_bound(float(value), "value_max")

    @field_validator("options")
    @classmethod
    def validate_options(cls, value: list[str] | None) -> list[str] | None:
        if value is None:
            return None
        if len(value) == 0:
            return None
        if len(value) > 20:
            raise ValueError("options may contain at most 20 items.")
        cleaned: list[str] = []
        for item in value:
            stripped = item.strip()
            if not stripped or len(stripped) > 80:
                raise ValueError("options entries must be 1 to 80 characters.")
            cleaned.append(stripped)
        return cleaned

    @field_validator("decision_id")
    @classmethod
    def validate_decision_id(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = value.strip()
        return cleaned or None

    @model_validator(mode="after")
    def validate_variable_invariants(self) -> "DesignVariableCreate":
        if self.value_min is not None and self.value_max is not None and self.value_min > self.value_max:
            raise ValueError("value_min must be less than or equal to value_max.")
        has_bounds = self.value_min is not None or self.value_max is not None
        has_options = self.options is not None
        if has_bounds and has_options:
            raise ValueError("options cannot be set together with value_min/value_max bounds.")
        if self.state == "bounded" and not has_bounds and not has_options:
            raise ValueError("state 'bounded' requires value_min/value_max bounds or options.")
        if self.state == "decided" and not self.decision_id:
            raise ValueError("state 'decided' requires decision_id referencing a live decision in the workspace.")
        return self


class DesignVariableProjectUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    workspace_id: str
    expected_updated_at: str
    name: str | None = None
    unit: str | None = None
    state: DesignVariableState | None = None
    value_min: float | None = None
    value_max: float | None = None
    options: list[str] | None = None
    horizon: HorizonKind | None = None
    decision_id: str | None = None
    notes: str | None = Field(default=None, max_length=2000)

    @field_validator("value_min", mode="before")
    @classmethod
    def validate_value_min(cls, value: object) -> float | None:
        if value is None:
            return None
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise ValueError("value_min must be a finite number.")
        return _check_finite_bound(float(value), "value_min")

    @field_validator("value_max", mode="before")
    @classmethod
    def validate_value_max(cls, value: object) -> float | None:
        if value is None:
            return None
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise ValueError("value_max must be a finite number (value_min).")
        return _check_finite_bound(float(value), "value_max")


class DesignCouplingCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    from_id: str
    to_kind: CouplingTargetKind
    to_id: str
    effect: CouplingEffect
    explanation: str
    source: CouplingSource = "user"
    source_ref: str | None = Field(default=None, max_length=500)

    @field_validator("from_id")
    @classmethod
    def validate_from_id(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("from_id must be non-empty.")
        return cleaned

    @field_validator("to_id")
    @classmethod
    def validate_to_id(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("to_id must be non-empty.")
        return cleaned

    @field_validator("explanation")
    @classmethod
    def validate_explanation(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned or len(cleaned) > 500:
            raise ValueError("explanation must be between 1 and 500 characters.")
        return cleaned

    @field_validator("source_ref")
    @classmethod
    def validate_source_ref(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = value.strip()
        return cleaned or None

    @model_validator(mode="after")
    def validate_coupling_invariants(self) -> "DesignCouplingCreate":
        if self.to_kind == "kpi":
            normalized = self.to_id.strip().casefold()
            if not normalized or len(normalized) > 200:
                raise ValueError("to_id for kpi must be between 1 and 200 characters.")
            self.to_id = normalized
        elif self.to_kind == "design_variable" and self.from_id == self.to_id:
            raise ValueError("to_id cannot equal from_id (self-coupling is forbidden).")
        return self
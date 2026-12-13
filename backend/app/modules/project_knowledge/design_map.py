"""Deterministic project design map read model and qualitative BFS propagation (Spec 474)."""
from __future__ import annotations

import json
import sqlite3
from collections import deque
from collections.abc import Sequence
from typing import Literal

from pydantic import BaseModel, Field

from app.modules.modeling.models import (
    CouplingEffect,
    CouplingSource,
    CouplingTargetKind,
    DesignVariableState,
    HorizonKind,
)
from app.modules.project_knowledge.service import ProjectKnowledgeError
from app.modules.workspaces import kpi_preferences


class DesignVariableRead(BaseModel):
    id: str
    workspace_id: str
    name: str
    unit: str | None = None
    state: DesignVariableState
    value_min: float | None = None
    value_max: float | None = None
    options: list[str] | None = None
    horizon: HorizonKind | None = None
    decision_id: str | None = None
    notes: str | None = None
    lifecycle_state: Literal["live", "retired"]
    created_at: str
    updated_at: str


class DesignMapRequirementRead(BaseModel):
    id: str
    workspace_id: str
    statement: str
    rationale: str | None = None
    basis_kind: str
    status: str
    horizon: HorizonKind | None = None
    scope_note: str | None = None
    updated_at: str


class DesignMapDecisionRead(BaseModel):
    id: str
    workspace_id: str
    title: str
    decision_text: str
    rationale: str | None = None
    status: str
    basis_lifecycle_state: str
    horizon: HorizonKind | None = None
    scope_note: str | None = None
    created_at: str
    updated_at: str


class DesignCouplingRead(BaseModel):
    id: str
    workspace_id: str
    from_id: str
    to_kind: CouplingTargetKind
    to_id: str
    effect: CouplingEffect
    explanation: str
    source: CouplingSource
    source_ref: str | None = None
    lifecycle_state: Literal["live", "retired"]
    created_at: str
    updated_at: str


class DanglingCouplingRead(DesignCouplingRead):
    dangling_reasons: list[str] = Field(default_factory=list)


class DesignMapRead(BaseModel):
    workspace_id: str
    variables: list[DesignVariableRead]
    requirements: list[DesignMapRequirementRead]
    decisions: list[DesignMapDecisionRead]
    couplings: list[DesignCouplingRead]
    dangling_couplings: list[DanglingCouplingRead]
    known_kpis: list[str] = Field(default_factory=list)


class PropagationHop(BaseModel):
    coupling_id: str
    from_id: str
    from_name: str
    to_kind: CouplingTargetKind
    to_id: str
    to_label: str
    effect: CouplingEffect
    explanation: str
    source: CouplingSource
    source_ref: str | None = None


class PropagationNodeRead(BaseModel):
    kind: CouplingTargetKind
    id: str
    label: str
    depth: int
    path: list[PropagationHop]
    reaching_couplings: list[PropagationHop]
    variable: DesignVariableRead | None = None
    requirement: DesignMapRequirementRead | None = None
    kpi_not_in_preferences: bool = False


class DesignMapPropagationRead(BaseModel):
    workspace_id: str
    variable_id: str
    variable: DesignVariableRead
    reached: list[PropagationNodeRead]
    linked_decisions: list[DesignMapDecisionRead]
    dangling_couplings: list[DanglingCouplingRead] = Field(default_factory=list)


def _variable_from_row(row: sqlite3.Row) -> DesignVariableRead:
    options_raw = row["options_json"]
    options = json.loads(options_raw) if isinstance(options_raw, str) else None
    return DesignVariableRead(
        id=str(row["id"]),
        workspace_id=str(row["workspace_id"]),
        name=str(row["name"]),
        unit=row["unit"],
        state=row["state"],
        value_min=row["value_min"],
        value_max=row["value_max"],
        options=options,
        horizon=row["horizon"],
        decision_id=row["decision_id"],
        notes=row["notes"],
        lifecycle_state=row["lifecycle_state"],
        created_at=str(row["created_at"]),
        updated_at=str(row["updated_at"]),
    )


def _requirement_from_row(row: sqlite3.Row) -> DesignMapRequirementRead:
    return DesignMapRequirementRead(
        id=str(row["id"]),
        workspace_id=str(row["workspace_id"]),
        statement=str(row["statement"]),
        rationale=row["rationale"],
        basis_kind=str(row["basis_kind"]),
        status=str(row["status"]),
        horizon=row["horizon"],
        scope_note=row["scope_note"],
        updated_at=str(row["updated_at"]),
    )


def _decision_from_row(row: sqlite3.Row) -> DesignMapDecisionRead:
    return DesignMapDecisionRead(
        id=str(row["id"]),
        workspace_id=str(row["workspace_id"]),
        title=str(row["title"]),
        decision_text=str(row["decision_text"]),
        rationale=row["rationale"],
        status=str(row["status"]),
        basis_lifecycle_state=str(row["basis_lifecycle_state"]),
        horizon=row["horizon"],
        scope_note=row["scope_note"],
        created_at=str(row["created_at"]),
        updated_at=str(row["updated_at"]),
    )


def _coupling_from_row(row: sqlite3.Row) -> DesignCouplingRead:
    return DesignCouplingRead(
        id=str(row["id"]),
        workspace_id=str(row["workspace_id"]),
        from_id=str(row["from_id"]),
        to_kind=row["to_kind"],
        to_id=str(row["to_id"]),
        effect=row["effect"],
        explanation=str(row["explanation"]),
        source=row["source"],
        source_ref=row["source_ref"],
        lifecycle_state=row["lifecycle_state"],
        created_at=str(row["created_at"]),
        updated_at=str(row["updated_at"]),
    )


def _resolve_known_kpis(connection: sqlite3.Connection, workspace_id: str) -> list[str]:
    try:
        project_id = kpi_preferences.resolve_design_project_id(connection, workspace_id)
        current = kpi_preferences.current(project_id, connection=connection)
    except kpi_preferences.DesignProjectNotFoundError:
        return []
    if current is None:
        return []
    return sorted({obj.kpi.strip().casefold() for obj in current.objectives if obj.kpi.strip()})


def _partition_couplings(
    *,
    all_variables_by_id: dict[str, DesignVariableRead],
    all_requirements_by_id: dict[str, DesignMapRequirementRead],
    all_couplings: Sequence[DesignCouplingRead],
) -> tuple[list[DesignCouplingRead], list[DanglingCouplingRead]]:
    live: list[DesignCouplingRead] = []
    dangling: list[DanglingCouplingRead] = []
    for c in all_couplings:
        if c.lifecycle_state != "live":
            continue
        reasons: list[str] = []
        from_var = all_variables_by_id.get(c.from_id)
        if from_var is None:
            reasons.append("from_missing")
        elif from_var.lifecycle_state != "live":
            reasons.append("from_retired")

        if c.to_kind == "design_variable":
            to_var = all_variables_by_id.get(c.to_id)
            if to_var is None:
                reasons.append("to_missing")
            elif to_var.lifecycle_state != "live":
                reasons.append("to_retired")
        elif c.to_kind == "requirement":
            to_req = all_requirements_by_id.get(c.to_id)
            if to_req is None:
                reasons.append("to_missing")
            elif to_req.status == "retired":
                reasons.append("to_retired")

        if reasons:
            dangling.append(
                DanglingCouplingRead(
                    **c.model_dump(),
                    dangling_reasons=reasons,
                )
            )
        else:
            live.append(c)

    live.sort(key=lambda c: (c.from_id, c.to_kind, c.to_id, c.effect, c.id))
    dangling.sort(key=lambda c: (c.from_id, c.to_kind, c.to_id, c.effect, c.id))
    return live, dangling


def compute_propagation(
    source_variable_id: str,
    *,
    workspace_id: str,
    variables: Sequence[DesignVariableRead],
    couplings: Sequence[DesignCouplingRead],
    requirements: Sequence[DesignMapRequirementRead],
    decisions: Sequence[DesignMapDecisionRead],
    known_kpis: Sequence[str] = (),
) -> DesignMapPropagationRead:
    """Pure deterministic BFS propagation over the live design map."""
    all_vars_by_id = {v.id: v for v in variables}
    all_reqs_by_id = {r.id: r for r in requirements}
    live_vars_by_id = {v.id: v for v in variables if v.lifecycle_state == "live"}
    live_reqs_by_id = {r.id: r for r in requirements if r.status != "retired"}
    decisions_by_id = {d.id: d for d in decisions}
    known_kpi_set = {k.strip().casefold() for k in known_kpis if k.strip()}

    source_var = live_vars_by_id.get(source_variable_id)
    if source_var is None:
        raise ProjectKnowledgeError(
            "design_variable_not_found",
            "Live design variable was not found in workspace.",
        )

    live_couplings, dangling_couplings = _partition_couplings(
        all_variables_by_id=all_vars_by_id,
        all_requirements_by_id=all_reqs_by_id,
        all_couplings=couplings,
    )

    outgoing: dict[str, list[DesignCouplingRead]] = {}
    incoming_by_target: dict[tuple[str, str], list[DesignCouplingRead]] = {}
    for c in live_couplings:
        outgoing.setdefault(c.from_id, []).append(c)
        incoming_by_target.setdefault((c.to_kind, c.to_id), []).append(c)
    for edges in outgoing.values():
        edges.sort(key=lambda c: (c.to_kind, c.to_id, c.effect, c.id))

    def _node_label(kind: CouplingTargetKind, node_id: str) -> str:
        if kind == "design_variable":
            v = live_vars_by_id.get(node_id)
            return v.name if v is not None else node_id
        if kind == "requirement":
            r = live_reqs_by_id.get(node_id)
            return r.statement if r is not None else node_id
        return node_id

    def _make_hop(c: DesignCouplingRead) -> PropagationHop:
        return PropagationHop(
            coupling_id=c.id,
            from_id=c.from_id,
            from_name=_node_label("design_variable", c.from_id),
            to_kind=c.to_kind,
            to_id=c.to_id,
            to_label=_node_label(c.to_kind, c.to_id),
            effect=c.effect,
            explanation=c.explanation,
            source=c.source,
            source_ref=c.source_ref,
        )

    start_key: tuple[CouplingTargetKind, str] = ("design_variable", source_variable_id)
    depth_of: dict[tuple[CouplingTargetKind, str], int] = {start_key: 0}
    discovery_path: dict[tuple[CouplingTargetKind, str], list[PropagationHop]] = {start_key: []}
    queue: deque[str] = deque([source_variable_id])

    while queue:
        current_var_id = queue.popleft()
        current_depth = depth_of[("design_variable", current_var_id)]
        for coupling in outgoing.get(current_var_id, ()):
            target_key: tuple[CouplingTargetKind, str] = (coupling.to_kind, coupling.to_id)
            if target_key not in depth_of:
                depth_of[target_key] = current_depth + 1
                discovery_path[target_key] = [
                    *discovery_path[("design_variable", current_var_id)],
                    _make_hop(coupling),
                ]
                if coupling.to_kind == "design_variable":
                    queue.append(coupling.to_id)

    reached_keys = [key for key in depth_of if key != start_key]
    reached_keys.sort(key=lambda key: (depth_of[key], key[0], key[1]))

    reached: list[PropagationNodeRead] = []
    linked_decision_ids: set[str] = set()

    for kind, node_id in reached_keys:
        node_depth = depth_of[(kind, node_id)]
        path = discovery_path[(kind, node_id)]
        earlier_couplings = [
            c
            for c in incoming_by_target.get((kind, node_id), ())
            if ("design_variable", c.from_id) in depth_of
            and depth_of[("design_variable", c.from_id)] < node_depth
        ]
        earlier_couplings.sort(
            key=lambda c: (
                depth_of[("design_variable", c.from_id)],
                c.from_id,
                c.effect,
                c.id,
            )
        )
        reaching_hops = [_make_hop(c) for c in earlier_couplings]

        for hop in [*path, *reaching_hops]:
            from_var = live_vars_by_id.get(hop.from_id)
            if from_var is not None and from_var.state == "decided" and from_var.decision_id:
                linked_decision_ids.add(from_var.decision_id)
            if hop.to_kind == "design_variable":
                to_var = live_vars_by_id.get(hop.to_id)
                if to_var is not None and to_var.state == "decided" and to_var.decision_id:
                    linked_decision_ids.add(to_var.decision_id)

        var_obj = live_vars_by_id.get(node_id) if kind == "design_variable" else None
        req_obj = live_reqs_by_id.get(node_id) if kind == "requirement" else None
        kpi_missing = kind == "kpi" and (node_id.strip().casefold() not in known_kpi_set)

        reached.append(
            PropagationNodeRead(
                kind=kind,
                id=node_id,
                label=_node_label(kind, node_id),
                depth=node_depth,
                path=path,
                reaching_couplings=reaching_hops,
                variable=var_obj,
                requirement=req_obj,
                kpi_not_in_preferences=kpi_missing,
            )
        )

    linked_decisions = [
        decisions_by_id[did]
        for did in sorted(linked_decision_ids)
        if did in decisions_by_id and decisions_by_id[did].basis_lifecycle_state != "retired"
    ]

    return DesignMapPropagationRead(
        workspace_id=workspace_id,
        variable_id=source_variable_id,
        variable=source_var,
        reached=reached,
        linked_decisions=linked_decisions,
        dangling_couplings=dangling_couplings,
    )


def _load_workspace_map_records(
    connection: sqlite3.Connection,
    workspace_id: str,
) -> tuple[
    list[DesignVariableRead],
    list[DesignMapRequirementRead],
    list[DesignMapDecisionRead],
    list[DesignCouplingRead],
    list[str],
]:
    if connection.execute("SELECT id FROM workspaces WHERE id = ?", (workspace_id,)).fetchone() is None:
        raise ProjectKnowledgeError("workspace_not_found", "Workspace was not found.")

    var_rows = connection.execute(
        "SELECT * FROM design_variables WHERE workspace_id = ?",
        (workspace_id,),
    ).fetchall()
    req_rows = connection.execute(
        "SELECT * FROM requirements WHERE workspace_id = ?",
        (workspace_id,),
    ).fetchall()
    dec_rows = connection.execute(
        "SELECT * FROM decisions WHERE workspace_id = ?",
        (workspace_id,),
    ).fetchall()
    cpl_rows = connection.execute(
        "SELECT * FROM design_couplings WHERE workspace_id = ?",
        (workspace_id,),
    ).fetchall()

    variables = [_variable_from_row(row) for row in var_rows]
    requirements = [_requirement_from_row(row) for row in req_rows]
    decisions = [_decision_from_row(row) for row in dec_rows]
    couplings = [_coupling_from_row(row) for row in cpl_rows]
    known_kpis = _resolve_known_kpis(connection, workspace_id)
    return variables, requirements, decisions, couplings, known_kpis


def get_design_map(connection: sqlite3.Connection, workspace_id: str) -> DesignMapRead:
    variables, requirements, decisions, couplings, known_kpis = _load_workspace_map_records(
        connection, workspace_id
    )
    all_vars_by_id = {v.id: v for v in variables}
    all_reqs_by_id = {r.id: r for r in requirements}
    live_vars = sorted(
        (v for v in variables if v.lifecycle_state == "live"),
        key=lambda v: (v.name.strip().casefold(), v.id),
    )
    live_reqs = sorted(
        (r for r in requirements if r.status != "retired"),
        key=lambda r: (r.updated_at, r.id),
        reverse=True,
    )
    live_decs = sorted(
        (d for d in decisions if d.basis_lifecycle_state != "retired"),
        key=lambda d: (d.created_at, d.id),
        reverse=True,
    )
    live_couplings, dangling_couplings = _partition_couplings(
        all_variables_by_id=all_vars_by_id,
        all_requirements_by_id=all_reqs_by_id,
        all_couplings=couplings,
    )
    return DesignMapRead(
        workspace_id=workspace_id,
        variables=live_vars,
        requirements=live_reqs,
        decisions=live_decs,
        couplings=live_couplings,
        dangling_couplings=dangling_couplings,
        known_kpis=known_kpis,
    )


def get_variable_propagation(
    connection: sqlite3.Connection,
    workspace_id: str,
    variable_id: str,
) -> DesignMapPropagationRead:
    variables, requirements, decisions, couplings, known_kpis = _load_workspace_map_records(
        connection, workspace_id
    )
    return compute_propagation(
        variable_id,
        workspace_id=workspace_id,
        variables=variables,
        couplings=couplings,
        requirements=requirements,
        decisions=decisions,
        known_kpis=known_kpis,
    )

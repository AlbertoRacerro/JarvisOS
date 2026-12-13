"""Offline acceptance tests for Spec 474 — PROJECT-DESIGN-MAP-1."""
from __future__ import annotations

from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from app.core.bootstrap import initialize_storage
from app.core.database import initialize_database, open_sqlite_connection
from app.core.schema import CURRENT_SCHEMA_MIGRATION_ID
from app.main import create_app
from app.modules.agents.hermes.knowledge_read_tool import (
    _VIEW_GROUPS,
    dispatch_knowledge_read_tool,
    scope_knowledge_views,
)
from app.modules.ai.agent_contracts import (
    AgentSessionRef,
    CapabilityGrantRef,
    CapabilityScope,
    StructuredToolCall,
)
from app.modules.modeling.models import (
    DecisionCreate,
    ParameterCreate,
    RequirementCreate,
    SimulationRunCreate,
)
from app.modules.modeling.service import (
    create_decision,
    create_parameter,
    create_requirement,
    create_simulation_run,
    list_decisions,
    list_requirements,
)
from app.modules.project_knowledge.models import (
    ApprovalRequest,
    DraftCreate,
    ProjectKnowledgeOperation,
    ReconcileRequest,
    ScalarAdmissionRequest,
    ValidationRequest,
)
from app.modules.project_knowledge.service import (
    ProjectKnowledgeError,
    admit_scalar_result,
    approve_draft,
    create_draft,
    evaluate_requirement,
    get_revision,
    get_snapshot,
    preview_impact,
    reconcile,
    revalidation_status,
)
from app.modules.workspaces import kpi_preferences
from app.modules.workspaces.models import WorkspaceCreate
from app.modules.workspaces.service import create_workspace


def _apply_ops(
    workspace_id: str,
    operations: list[ProjectKnowledgeOperation],
    *,
    key_prefix: str,
    parent_kind: str = "reconciled",
    parent_revision_id: str | None = None,
    target_snapshot_id: str | None = None,
) -> tuple[str, str, dict[str, str]]:
    draft = create_draft(
        DraftCreate(
            workspace_id=workspace_id,
            parent_kind=parent_kind,  # type: ignore[arg-type]
            parent_revision_id=parent_revision_id,
            operations=operations,
        )
    )
    preview = preview_impact(workspace_id, draft.id)
    approval = approve_draft(
        ApprovalRequest(
            workspace_id=workspace_id,
            approval_request_key=f"{key_prefix}-approve",
            draft_id=draft.id,
            expected_draft_revision_token=draft.revision_token,
            expected_preview_digest=preview.digest,
        )
    )
    assert approval.working_revision_id is not None
    revision = get_revision(workspace_id, approval.working_revision_id)
    validation = revalidation_status(workspace_id, approval.working_revision_id)
    rec = reconcile(
        ReconcileRequest(
            workspace_id=workspace_id,
            idempotency_key=f"{key_prefix}-reconcile",
            working_revision_id=approval.working_revision_id,
            expected_target_snapshot_id=target_snapshot_id,
            expected_target_digest=revision.projected_state_digest,
            expected_selected_validation_set_digest=validation.selected_validation_set_digest,
        )
    )
    assert rec.resulting_snapshot_id is not None
    return approval.working_revision_id, rec.resulting_snapshot_id, rec.canonical_id_map


def _knowledge_call(workspace_id: str, arguments: dict[str, object]) -> dict[str, object]:
    now = datetime.now(UTC)
    session = AgentSessionRef(
        jarvis_thread_id="thread-474",
        hermes_session_id="session-474",
        profile_id="isaac",
        workspace_id=workspace_id,
        generation=1,
        upstream_revision="test",
    )
    grant = CapabilityGrantRef(
        grant_id="grant-474",
        capability_id="jarvis.knowledge_read",
        scope=CapabilityScope(workspace_id=workspace_id),
        issued_at=now,
        expires_at=now + timedelta(minutes=5),
        issuer="jarvis_policy",
    )
    call = StructuredToolCall(
        call_id=str(uuid4()),
        capability_id="jarvis.knowledge_read",
        grant_id=grant.grant_id,
        arguments=arguments,
        requested_at=now,
        deadline_at=now + timedelta(minutes=1),
        correlation_id="corr-474",
        session_ref=session,
    )
    result, err = dispatch_knowledge_read_tool(call, workspace_id, "failed", grant=grant)
    assert result is not None, f"knowledge_read refused: {err}"
    return result


def test_ac1_variable_draft_preview_approval_and_refusals() -> None:
    initialize_storage(seed_default=True)
    ws_other = create_workspace(WorkspaceCreate(name="Other WS", slug="other-ws"))
    other_dec = create_decision(
        ws_other.id,
        DecisionCreate(title="Other dec", decision_text="Choose X"),
    )

    draft = create_draft(
        DraftCreate(
            workspace_id="main",
            operations=[
                ProjectKnowledgeOperation(
                    owner_kind="design_variable",
                    operation_kind="create",
                    fields={
                        "name": "Tube Diameter",
                        "unit": "mm",
                        "state": "bounded",
                        "value_min": 10.0,
                        "value_max": 50.0,
                        "horizon": "pilot",
                    },
                )
            ],
        )
    )
    preview = preview_impact("main", draft.id)
    assert any(ref.startswith(f"draft:{draft.id}:op:") for ref in preview.affected_refs)

    # Not written yet at draft or working approval.
    approval = approve_draft(
        ApprovalRequest(
            workspace_id="main",
            approval_request_key="ac1-approve",
            draft_id=draft.id,
            expected_draft_revision_token=draft.revision_token,
            expected_preview_digest=preview.digest,
        )
    )
    assert approval.working_revision_id is not None
    with open_sqlite_connection() as conn:
        assert conn.execute("SELECT COUNT(*) FROM design_variables WHERE workspace_id = 'main'").fetchone()[0] == 0

    rev = get_revision("main", approval.working_revision_id)
    val = revalidation_status("main", approval.working_revision_id)
    rec = reconcile(
        ReconcileRequest(
            workspace_id="main",
            idempotency_key="ac1-reconcile",
            working_revision_id=approval.working_revision_id,
            expected_target_snapshot_id=None,
            expected_target_digest=rev.projected_state_digest,
            expected_selected_validation_set_digest=val.selected_validation_set_digest,
        )
    )
    assert len(rec.canonical_id_map) == 1

    # Refusal cases, each naming its field:
    # 1) Non-finite bounds
    with pytest.raises(ProjectKnowledgeError, match="value_min"):
        create_draft(
            DraftCreate(
                workspace_id="main",
                operations=[
                    ProjectKnowledgeOperation(
                        owner_kind="design_variable",
                        operation_kind="create",
                        fields={"name": "Bad Nan", "state": "bounded", "value_min": float("nan"), "value_max": 5.0},
                    )
                ],
            )
        )

    bad_cases: list[tuple[dict[str, object], str]] = [
        ({"name": "Min Gt Max", "state": "bounded", "value_min": 20.0, "value_max": 10.0}, "value_min"),
        (
            {"name": "Both", "state": "bounded", "value_min": 1.0, "value_max": 2.0, "options": ["a", "b"]},
            "options",
        ),
        ({"name": "Unbounded", "state": "bounded"}, "state"),
        ({"name": "Decided No Id", "state": "decided"}, "decision_id"),
        ({"name": "Decided Other WS", "state": "decided", "decision_id": other_dec.id}, "decision_id"),
        ({"name": "  tube   diameter ", "state": "open"}, "name"),  # Wait: test exact trim+casefold below too
    ]
    # Note: exact trim+casefold duplicate of "Tube Diameter"
    bad_cases[-1] = ({"name": "  tube diameter  ", "state": "open"}, "name")
    for fields, expected_field in bad_cases:
        d = create_draft(
            DraftCreate(
                workspace_id="main",
                parent_revision_id=approval.working_revision_id,
                operations=[
                    ProjectKnowledgeOperation(
                        owner_kind="design_variable",
                        operation_kind="create",
                        fields=fields,
                    )
                ],
            )
        )
        with pytest.raises(ProjectKnowledgeError, match=expected_field):
            preview_impact("main", d.id)


def test_ac2_variable_update_retire_stale_and_dangling_preview() -> None:
    initialize_storage(seed_default=True)
    req = create_requirement("main", RequirementCreate(statement="Keep pressure drop low", status="active"))
    rev1, snap1, id_map = _apply_ops(
        "main",
        [
            ProjectKnowledgeOperation(
                owner_kind="design_variable",
                operation_kind="create",
                provisional_ref=None,
                fields={"name": "Diameter", "state": "open"},
            )
        ],
        key_prefix="ac2-1",
    )
    var_id = next(iter(id_map.values()))
    with open_sqlite_connection() as conn:
        token1 = str(conn.execute("SELECT updated_at FROM design_variables WHERE id = ?", (var_id,)).fetchone()[0])

    # Add coupling from var_id to req
    rev2, snap2, cpl_map = _apply_ops(
        "main",
        [
            ProjectKnowledgeOperation(
                owner_kind="design_coupling",
                operation_kind="create",
                fields={
                    "from_id": var_id,
                    "to_kind": "requirement",
                    "to_id": req.id,
                    "effect": "decreases",
                    "explanation": "Larger diameter reduces pressure drop",
                    "source": "user",
                },
            )
        ],
        key_prefix="ac2-2",
        parent_revision_id=rev1,
        target_snapshot_id=snap1,
    )
    cpl_id = next(iter(cpl_map.values()))

    # Update variable (takes effect only after reconcile)
    upd_draft = create_draft(
        DraftCreate(
            workspace_id="main",
            parent_revision_id=rev2,
            operations=[
                ProjectKnowledgeOperation(
                    owner_kind="design_variable",
                    operation_kind="update",
                    owner_id=var_id,
                    expected_updated_at=token1,
                    fields={"state": "bounded", "value_min": 20.0, "value_max": 40.0, "horizon": "plant"},
                )
            ],
        )
    )
    upd_preview = preview_impact("main", upd_draft.id)
    assert upd_preview.complete is True
    with open_sqlite_connection() as conn:
        row = conn.execute("SELECT state, horizon FROM design_variables WHERE id = ?", (var_id,)).fetchone()
        assert row["state"] == "open"
        assert row["horizon"] is None

    upd_approval = approve_draft(
        ApprovalRequest(
            workspace_id="main",
            approval_request_key="ac2-upd-app",
            draft_id=upd_draft.id,
            expected_draft_revision_token=upd_draft.revision_token,
            expected_preview_digest=upd_preview.digest,
        )
    )
    assert upd_approval.working_revision_id is not None
    upd_rev = get_revision("main", upd_approval.working_revision_id)
    upd_val = revalidation_status("main", upd_approval.working_revision_id)
    reconcile(
        ReconcileRequest(
            workspace_id="main",
            idempotency_key="ac2-upd-rec",
            working_revision_id=upd_approval.working_revision_id,
            expected_target_snapshot_id=snap2,
            expected_target_digest=upd_rev.projected_state_digest,
            expected_selected_validation_set_digest=upd_val.selected_validation_set_digest,
        )
    )
    with open_sqlite_connection() as conn:
        row2 = conn.execute("SELECT state, horizon, updated_at FROM design_variables WHERE id = ?", (var_id,)).fetchone()
        assert row2["state"] == "bounded"
        assert row2["horizon"] == "plant"
        token2 = str(row2["updated_at"])

    # Stale token refused
    stale_draft = create_draft(
        DraftCreate(
            workspace_id="main",
            parent_revision_id=upd_approval.working_revision_id,
            operations=[
                ProjectKnowledgeOperation(
                    owner_kind="design_variable",
                    operation_kind="retire",
                    owner_id=var_id,
                    expected_updated_at="stale-token",
                    fields={},
                )
            ],
        )
    )
    with pytest.raises(ProjectKnowledgeError) as exc_info:
        preview_impact("main", stale_draft.id)
    assert exc_info.value.code == "owner_stale"

    # Retire preview lists dangling coupling without cascading
    retire_draft = create_draft(
        DraftCreate(
            workspace_id="main",
            parent_revision_id=upd_approval.working_revision_id,
            operations=[
                ProjectKnowledgeOperation(
                    owner_kind="design_variable",
                    operation_kind="retire",
                    owner_id=var_id,
                    expected_updated_at=token2,
                    fields={},
                )
            ],
        )
    )
    retire_preview = preview_impact("main", retire_draft.id)
    assert retire_preview.complete is True
    assert cpl_id in retire_preview.dangling_couplings
    assert f"design_coupling:{cpl_id}" in retire_preview.affected_refs

    ret_app = approve_draft(
        ApprovalRequest(
            workspace_id="main",
            approval_request_key="ac2-ret-app",
            draft_id=retire_draft.id,
            expected_draft_revision_token=retire_draft.revision_token,
            expected_preview_digest=retire_preview.digest,
        )
    )
    assert ret_app.working_revision_id is not None
    ret_rev = get_revision("main", ret_app.working_revision_id)
    ret_val = revalidation_status("main", ret_app.working_revision_id)
    reconcile(
        ReconcileRequest(
            workspace_id="main",
            idempotency_key="ac2-ret-rec",
            working_revision_id=ret_app.working_revision_id,
            expected_target_snapshot_id=get_revision("main", upd_approval.working_revision_id).reconciled_snapshot_id,
            expected_target_digest=ret_rev.projected_state_digest,
            expected_selected_validation_set_digest=ret_val.selected_validation_set_digest,
        )
    )
    with open_sqlite_connection() as conn:
        assert conn.execute("SELECT lifecycle_state FROM design_variables WHERE id = ?", (var_id,)).fetchone()[0] == "retired"
        # No cascade write on design_couplings
        assert conn.execute("SELECT lifecycle_state FROM design_couplings WHERE id = ?", (cpl_id,)).fetchone()[0] == "live"


def test_ac3_coupling_draft_ref_normalization_and_preview_refusals() -> None:
    initialize_storage(seed_default=True)
    ws_other = create_workspace(WorkspaceCreate(name="Other", slug="other"))
    other_var_id_map = _apply_ops(
        ws_other.id,
        [ProjectKnowledgeOperation(owner_kind="design_variable", operation_kind="create", fields={"name": "OtherV"})],
        key_prefix="ac3-other",
    )[2]
    other_var_id = next(iter(other_var_id_map.values()))
    other_req = create_requirement(ws_other.id, RequirementCreate(statement="Other req", status="active"))

    # Create variable and coupling via draft: ref in same draft, plus KPI normalization
    draft = create_draft(
        DraftCreate(
            workspace_id="main",
            operations=[
                ProjectKnowledgeOperation(
                    operation_id="op-var",
                    owner_kind="design_variable",
                    operation_kind="create",
                    fields={"name": "Power", "state": "open"},
                ),
            ],
        )
    )
    var_ref = f"draft:{draft.id}:op:op-var"
    from app.modules.project_knowledge.models import DraftUpdate
    from app.modules.project_knowledge.service import update_draft

    draft = update_draft(
        draft.id,
        DraftUpdate(
            workspace_id="main",
            expected_revision_token=draft.revision_token,
            operations=[
                *draft.operations,
                ProjectKnowledgeOperation(
                    operation_id="op-cpl",
                    owner_kind="design_coupling",
                    operation_kind="create",
                    fields={
                        "from_id": var_ref,
                        "to_kind": "kpi",
                        "to_id": "  Specific Energy  ",
                        "effect": "increases",
                        "explanation": "Higher power increases specific energy",
                        "source": "user",
                    },
                ),
            ],
        ),
    )
    preview = preview_impact("main", draft.id)
    assert preview.complete is True
    approval = approve_draft(
        ApprovalRequest(
            workspace_id="main",
            approval_request_key="ac3-app",
            draft_id=draft.id,
            expected_draft_revision_token=draft.revision_token,
            expected_preview_digest=preview.digest,
        )
    )
    assert approval.working_revision_id is not None
    rev = get_revision("main", approval.working_revision_id)
    val = revalidation_status("main", approval.working_revision_id)
    rec = reconcile(
        ReconcileRequest(
            workspace_id="main",
            idempotency_key="ac3-rec",
            working_revision_id=approval.working_revision_id,
            expected_target_snapshot_id=None,
            expected_target_digest=rev.projected_state_digest,
            expected_selected_validation_set_digest=val.selected_validation_set_digest,
        )
    )
    canonical_var_id = rec.canonical_id_map[var_ref]
    canonical_cpl_id = rec.canonical_id_map[f"draft:{draft.id}:op:op-cpl"]
    with open_sqlite_connection() as conn:
        cpl_row = conn.execute("SELECT * FROM design_couplings WHERE id = ?", (canonical_cpl_id,)).fetchone()
        assert cpl_row["from_id"] == canonical_var_id
        assert cpl_row["to_id"] == "specific energy"

    # Refusals at preview:
    req_live = create_requirement("main", RequirementCreate(statement="Live req", status="active"))
    req_ret = create_requirement("main", RequirementCreate(statement="Retired req", status="retired"))

    bad_couplings: list[tuple[dict[str, object], str]] = [
        (
            {
                "from_id": "unknown-var",
                "to_kind": "kpi",
                "to_id": "x",
                "effect": "changes",
                "explanation": "bad",
                "source": "user",
            },
            "from_id",
        ),
        (
            {
                "from_id": other_var_id,
                "to_kind": "kpi",
                "to_id": "x",
                "effect": "changes",
                "explanation": "cross ws",
                "source": "user",
            },
            "from_id",
        ),
        (
            {
                "from_id": canonical_var_id,
                "to_kind": "design_variable",
                "to_id": other_var_id,
                "effect": "changes",
                "explanation": "cross ws to",
                "source": "user",
            },
            "to_id",
        ),
        (
            {
                "from_id": canonical_var_id,
                "to_kind": "requirement",
                "to_id": other_req.id,
                "effect": "changes",
                "explanation": "cross ws req",
                "source": "user",
            },
            "to_id",
        ),
        (
            {
                "from_id": canonical_var_id,
                "to_kind": "requirement",
                "to_id": req_ret.id,
                "effect": "changes",
                "explanation": "retired req",
                "source": "user",
            },
            "to_id",
        ),
        (
            {
                "from_id": canonical_var_id,
                "to_kind": "design_variable",
                "to_id": canonical_var_id,
                "effect": "changes",
                "explanation": "self loop",
                "source": "user",
            },
            "to_id",
        ),
        (
            {
                "from_id": canonical_var_id,
                "to_kind": "kpi",
                "to_id": "SPECIFIC ENERGY",
                "effect": "increases",
                "explanation": "duplicate normalized kpi",
                "source": "user",
            },
            "effect",
        ),
    ]
    for fields, expected_field in bad_couplings:
        d = create_draft(
            DraftCreate(
                workspace_id="main",
                parent_revision_id=approval.working_revision_id,
                operations=[
                    ProjectKnowledgeOperation(
                        owner_kind="design_coupling",
                        operation_kind="create",
                        fields=fields,
                    )
                ],
            )
        )
        with pytest.raises(ProjectKnowledgeError, match=expected_field):
            preview_impact("main", d.id)

    # Also forward draft: ref in same draft fails at preview naming from_id
    fwd = create_draft(
        DraftCreate(
            workspace_id="main",
            parent_revision_id=approval.working_revision_id,
            operations=[
                ProjectKnowledgeOperation(
                    operation_id="cpl-first",
                    owner_kind="design_coupling",
                    operation_kind="create",
                    fields={
                        "from_id": "draft:placeholder:op:var-second",  # unresolved
                        "to_kind": "requirement",
                        "to_id": req_live.id,
                        "effect": "changes",
                        "explanation": "forward ref",
                        "source": "user",
                    },
                ),
                ProjectKnowledgeOperation(
                    operation_id="var-second",
                    owner_kind="design_variable",
                    operation_kind="create",
                    fields={"name": "Second Var", "state": "open"},
                ),
            ],
        )
    )
    with pytest.raises(ProjectKnowledgeError, match="from_id"):
        preview_impact("main", fwd.id)


def test_ac4_retire_decision_linked_by_decided_variable() -> None:
    initialize_storage(seed_default=True)
    dec = create_decision("main", DecisionCreate(title="Pick Steel", decision_text="Use 316L"))
    rev1, snap1, id_map = _apply_ops(
        "main",
        [
            ProjectKnowledgeOperation(
                owner_kind="design_variable",
                operation_kind="create",
                fields={"name": "Material", "state": "decided", "decision_id": dec.id},
            )
        ],
        key_prefix="ac4-1",
    )
    var_id = next(iter(id_map.values()))
    with open_sqlite_connection() as conn:
        var_tok = str(conn.execute("SELECT updated_at FROM design_variables WHERE id = ?", (var_id,)).fetchone()[0])

    # Retiring decision alone is refused naming decision_id
    d_bad = create_draft(
        DraftCreate(
            workspace_id="main",
            parent_revision_id=rev1,
            operations=[
                ProjectKnowledgeOperation(
                    owner_kind="decision",
                    operation_kind="retire",
                    owner_id=dec.id,
                    expected_updated_at=dec.updated_at,
                    fields={},
                )
            ],
        )
    )
    with pytest.raises(ProjectKnowledgeError, match="decision_id"):
        preview_impact("main", d_bad.id)

    # Allowed when same draft updates the variable away from decided
    _apply_ops(
        "main",
        [
            ProjectKnowledgeOperation(
                owner_kind="decision",
                operation_kind="retire",
                owner_id=dec.id,
                expected_updated_at=dec.updated_at,
                fields={},
            ),
            ProjectKnowledgeOperation(
                owner_kind="design_variable",
                operation_kind="update",
                owner_id=var_id,
                expected_updated_at=var_tok,
                fields={"state": "open", "decision_id": None},
            ),
        ],
        key_prefix="ac4-2",
        parent_revision_id=rev1,
        target_snapshot_id=snap1,
    )


def test_ac5_horizon_and_scope_note_roundtrip_and_refusals() -> None:
    initialize_storage(seed_default=True)
    legacy_req = create_requirement("main", RequirementCreate(statement="Legacy req", status="active"))
    legacy_dec = create_decision("main", DecisionCreate(title="Legacy dec", decision_text="Old text"))
    assert legacy_req.horizon is None and legacy_req.scope_note is None
    assert legacy_dec.horizon is None and legacy_dec.scope_note is None

    rev1, snap1, ids = _apply_ops(
        "main",
        [
            ProjectKnowledgeOperation(
                operation_id="r",
                owner_kind="requirement",
                operation_kind="create",
                fields={
                    "statement": "Scoped req",
                    "status": "active",
                    "horizon": "prototype",
                    "scope_note": "allowed in prototype, not in plant",
                },
            ),
            ProjectKnowledgeOperation(
                operation_id="d",
                owner_kind="decision",
                operation_kind="create",
                fields={
                    "title": "Scoped dec",
                    "decision_text": "Use temporary valve",
                    "horizon": "pilot",
                    "scope_note": "pilot loop only",
                },
            ),
        ],
        key_prefix="ac5-create",
    )
    reqs = {r.statement: r for r in list_requirements("main")}
    decs = {d.title: d for d in list_decisions("main")}
    assert reqs["Legacy req"].horizon is None and reqs["Legacy req"].scope_note is None
    assert reqs["Scoped req"].horizon == "prototype"
    assert reqs["Scoped req"].scope_note == "allowed in prototype, not in plant"
    assert decs["Scoped dec"].horizon == "pilot"
    assert decs["Scoped dec"].scope_note == "pilot loop only"

    # Update round-trip
    _apply_ops(
        "main",
        [
            ProjectKnowledgeOperation(
                owner_kind="requirement",
                operation_kind="update",
                owner_id=reqs["Scoped req"].id,
                expected_updated_at=reqs["Scoped req"].updated_at,
                fields={"horizon": "plant", "scope_note": "plant-wide"},
            ),
            ProjectKnowledgeOperation(
                owner_kind="decision",
                operation_kind="update",
                owner_id=decs["Scoped dec"].id,
                expected_updated_at=decs["Scoped dec"].updated_at,
                fields={"horizon": "long_term", "scope_note": "permanent"},
            ),
        ],
        key_prefix="ac5-update",
        parent_revision_id=rev1,
        target_snapshot_id=snap1,
    )
    reqs2 = {r.statement: r for r in list_requirements("main")}
    decs2 = {d.title: d for d in list_decisions("main")}
    assert reqs2["Scoped req"].horizon == "plant"
    assert reqs2["Scoped req"].scope_note == "plant-wide"
    assert decs2["Scoped dec"].horizon == "long_term"
    assert decs2["Scoped dec"].scope_note == "permanent"

    # Invalid horizon and 501-char scope_note refused
    bad_h = create_draft(
        DraftCreate(
            workspace_id="main",
            operations=[
                ProjectKnowledgeOperation(
                    owner_kind="requirement",
                    operation_kind="create",
                    fields={"statement": "Bad H", "status": "active", "horizon": "next_year"},
                )
            ],
        )
    )
    with pytest.raises(ProjectKnowledgeError, match="horizon"):
        preview_impact("main", bad_h.id)

    bad_s = create_draft(
        DraftCreate(
            workspace_id="main",
            operations=[
                ProjectKnowledgeOperation(
                    owner_kind="decision",
                    operation_kind="create",
                    fields={"title": "Bad S", "decision_text": "x", "scope_note": "a" * 501},
                )
            ],
        )
    )
    with pytest.raises(ProjectKnowledgeError, match="scope_note"):
        preview_impact("main", bad_s.id)


def test_ac6_working_and_reconciled_parent_plus_snapshot_manifest() -> None:
    initialize_storage(seed_default=True)
    # Working parent chain: create variable in R1 (working), update in R2 (working), reconcile
    d1 = create_draft(
        DraftCreate(
            workspace_id="main",
            operations=[
                ProjectKnowledgeOperation(
                    operation_id="v1",
                    owner_kind="design_variable",
                    operation_kind="create",
                    fields={"name": "Flowrate", "state": "open"},
                )
            ],
        )
    )
    p1 = preview_impact("main", d1.id)
    a1 = approve_draft(
        ApprovalRequest(
            workspace_id="main",
            approval_request_key="ac6-w1",
            draft_id=d1.id,
            expected_draft_revision_token=d1.revision_token,
            expected_preview_digest=p1.digest,
        )
    )
    assert a1.working_revision_id is not None
    prov_ref = f"draft:{d1.id}:op:v1"

    d2 = create_draft(
        DraftCreate(
            workspace_id="main",
            parent_kind="working",
            parent_revision_id=a1.working_revision_id,
            operations=[
                ProjectKnowledgeOperation(
                    owner_kind="design_variable",
                    operation_kind="update",
                    owner_id=prov_ref,
                    expected_updated_at="provisional",
                    fields={"state": "bounded", "value_min": 1.0, "value_max": 5.0},
                )
            ],
        )
    )
    p2 = preview_impact("main", d2.id)
    a2 = approve_draft(
        ApprovalRequest(
            workspace_id="main",
            approval_request_key="ac6-w2",
            draft_id=d2.id,
            expected_draft_revision_token=d2.revision_token,
            expected_preview_digest=p2.digest,
        )
    )
    assert a2.working_revision_id is not None
    rev2 = get_revision("main", a2.working_revision_id)
    val2 = revalidation_status("main", a2.working_revision_id)
    rec = reconcile(
        ReconcileRequest(
            workspace_id="main",
            idempotency_key="ac6-rec1",
            working_revision_id=a2.working_revision_id,
            expected_target_snapshot_id=None,
            expected_target_digest=rev2.projected_state_digest,
            expected_selected_validation_set_digest=val2.selected_validation_set_digest,
        )
    )
    assert rec.resulting_snapshot_id is not None
    snap = get_snapshot("main", rec.resulting_snapshot_id)
    assert any(item["kind"] == "design_variable" for item in snap.owner_manifest)

    # Now update & retire under reconciled parent revision
    var_id = rec.canonical_id_map[prov_ref]
    with open_sqlite_connection() as conn:
        tok = str(conn.execute("SELECT updated_at FROM design_variables WHERE id = ?", (var_id,)).fetchone()[0])

    d3 = create_draft(
        DraftCreate(
            workspace_id="main",
            parent_kind="reconciled",
            parent_revision_id=a2.working_revision_id,
            operations=[
                ProjectKnowledgeOperation(
                    owner_kind="design_variable",
                    operation_kind="retire",
                    owner_id=var_id,
                    expected_updated_at=tok,
                    fields={},
                )
            ],
        )
    )
    p3 = preview_impact("main", d3.id)
    assert p3.owner_tokens[f"design_variable:{var_id}"] == tok


def test_ac7_ac9_propagation_diamond_parallel_cycle_dangling_and_isolation() -> None:
    initialize_storage(seed_default=True)
    ws2 = create_workspace(WorkspaceCreate(name="WS2", slug="ws2"))
    kpi_preferences.save("main", [{"kpi": "known_kpi", "sense": "minimize", "weight": 1.0}], origin="user")

    dec_b = create_decision("main", DecisionCreate(title="Dec B", decision_text="Fix B=10", horizon="pilot"))
    req_r = create_requirement(
        "main",
        RequirementCreate(
            statement="Limit R",
            rationale="Safety margin",
            status="active",
            basis_kind="stable_constraint",
            horizon="plant",
            scope_note="plant continuous",
        ),
    )

    # Create variables in deterministic id order so B sorts before D
    now = "2026-01-01T00:00:00+00:00"
    with open_sqlite_connection() as conn:
        for vid, name, state, did in [
            ("v-a", "Var A", "open", None),
            ("v-b", "Var B", "decided", dec_b.id),
            ("v-c", "Var C", "open", None),
            ("v-d", "Var D", "open", None),
            ("v-z", "Var Z Retired", "open", None),
        ]:
            conn.execute(
                """
                INSERT INTO design_variables (
                    id, workspace_id, name, state, decision_id, lifecycle_state, created_at, updated_at
                ) VALUES (?, 'main', ?, ?, ?, ?, ?, ?)
                """,
                (vid, name, state, did, "retired" if vid == "v-z" else "live", now, now),
            )
        couplings = [
            ("c-ab-1", "v-a", "design_variable", "v-b", "increases", "A increases B"),
            ("c-ab-2", "v-a", "design_variable", "v-b", "changes", "A also changes B"),
            ("c-ad", "v-a", "design_variable", "v-d", "increases", "A increases D"),
            ("c-ak", "v-a", "kpi", "k_missing", "decreases", "A lowers KPI"),
            ("c-ba", "v-b", "design_variable", "v-a", "decreases", "B cycles back to A"),
            ("c-br", "v-b", "requirement", req_r.id, "increases", "B hits R"),
            ("c-dr", "v-d", "requirement", req_r.id, "decreases", "D hits R"),
            ("c-cr", "v-c", "requirement", req_r.id, "changes", "C hits R (unreachable from A)"),
            ("c-az", "v-a", "design_variable", "v-z", "increases", "Dangling to retired Z"),
        ]
        for cid, f_id, t_kind, t_id, eff, expl in couplings:
            conn.execute(
                """
                INSERT INTO design_couplings (
                    id, workspace_id, from_id, to_kind, to_id, effect, explanation, source,
                    lifecycle_state, created_at, updated_at
                ) VALUES (?, 'main', ?, ?, ?, ?, ?, 'user', 'live', ?, ?)
                """,
                (cid, f_id, t_kind, t_id, eff, expl, now, now),
            )
        conn.commit()

    client = TestClient(create_app())
    map_resp = client.get("/project-knowledge/workspaces/main/design-map")
    assert map_resp.status_code == 200
    map_json = map_resp.json()
    assert [c["id"] for c in map_json["dangling_couplings"]] == ["c-az"]
    assert all(c["id"] != "c-az" for c in map_json["couplings"])

    prop_resp = client.get("/project-knowledge/workspaces/main/design-map/propagation/v-a")
    assert prop_resp.status_code == 200
    prop = prop_resp.json()

    reached_by_key = {(n["kind"], n["id"]): n for n in prop["reached"]}
    assert ("design_variable", "v-c") not in reached_by_key
    assert ("design_variable", "v-z") not in reached_by_key
    assert reached_by_key[("design_variable", "v-b")]["depth"] == 1
    assert {h["effect"] for h in reached_by_key[("design_variable", "v-b")]["reaching_couplings"]} == {
        "changes",
        "increases",
    }
    assert reached_by_key[("design_variable", "v-d")]["depth"] == 1
    k_node = reached_by_key[("kpi", "k_missing")]
    assert k_node["depth"] == 1
    assert k_node["kpi_not_in_preferences"] is True

    r_node = reached_by_key[("requirement", req_r.id)]
    assert r_node["depth"] == 2
    assert [h["from_id"] for h in r_node["path"]] == ["v-a", "v-b"]
    assert {h["from_id"] for h in r_node["reaching_couplings"]} == {"v-b", "v-d"}
    assert r_node["requirement"]["basis_kind"] == "stable_constraint"
    assert r_node["requirement"]["horizon"] == "plant"
    assert r_node["requirement"]["scope_note"] == "plant continuous"
    assert [d["id"] for d in prop["linked_decisions"]] == [dec_b.id]
    assert [c["id"] for c in prop["dangling_couplings"]] == ["c-az"]

    # Workspace isolation
    ws2_map = client.get(f"/project-knowledge/workspaces/{ws2.id}/design-map").json()
    assert ws2_map["variables"] == []
    assert client.get(f"/project-knowledge/workspaces/{ws2.id}/design-map/propagation/v-a").status_code == 404

    # AC 9: assistant view matches route and is offered in general group
    assert "design_map" in _VIEW_GROUPS["general"]
    for surface in ("none", "process", "bluecad", "studio", "versions"):
        assert "design_map" in scope_knowledge_views(surface, "What is the design?")
    tool_map = _knowledge_call("main", {"view": "design_map"})
    assert tool_map["variables"] == map_json["variables"]
    assert tool_map["couplings"] == map_json["couplings"]
    assert tool_map["truncated"] is False

    tool_prop = _knowledge_call("main", {"view": "design_map", "node_ref": "v-a"})
    assert tool_prop["reached"] == prop["reached"]
    assert tool_prop["linked_decisions"] == prop["linked_decisions"]
    assert tool_prop["truncated"] is False


def test_ac8_map_writes_leave_validations_and_parameter_history_untouched() -> None:
    initialize_storage(seed_default=True)
    param = create_parameter("main", ParameterCreate(name="Temp", value="310", unit="K"))
    payload_str = '{"T":{"value":310,"unit":"K"}}'
    run = create_simulation_run("main", SimulationRunCreate(status="completed", output_payload=payload_str))
    req = create_requirement(
        "main",
        RequirementCreate(
            statement="T < 350",
            status="active",
            basis_kind="acceptance_criterion",
            criterion_output_name="T",
            criterion_operator="<",
            criterion_expected_value="350",
            criterion_expected_unit="K",
            criterion_rule_version="scalar-v1",
        ),
    )
    rev0 = _apply_ops(
        "main",
        [
            ProjectKnowledgeOperation(
                owner_kind="decision",
                operation_kind="create",
                fields={"title": "Init", "decision_text": "Start"},
            )
        ],
        key_prefix="ac8-init",
    )
    # Create a working revision with a validation row
    d_work = create_draft(
        DraftCreate(
            workspace_id="main",
            parent_revision_id=rev0[0],
            operations=[
                ProjectKnowledgeOperation(
                    owner_kind="design_variable",
                    operation_kind="create",
                    fields={"name": "Inlet T", "state": "open"},
                )
            ],
        )
    )
    p_work = preview_impact("main", d_work.id)
    a_work = approve_draft(
        ApprovalRequest(
            workspace_id="main",
            approval_request_key="ac8-work",
            draft_id=d_work.id,
            expected_draft_revision_token=d_work.revision_token,
            expected_preview_digest=p_work.digest,
        )
    )
    assert a_work.working_revision_id is not None
    with open_sqlite_connection() as conn:
        conn.execute(
            "UPDATE simulation_runs SET project_knowledge_revision_id = ? WHERE id = ?",
            (a_work.working_revision_id, run.id),
        )
        conn.commit()
    import hashlib
    admit_scalar_result(
        ScalarAdmissionRequest(
            workspace_id="main",
            run_id=run.id,
            output_name="T",
            value="310",
            unit="K",
            source_payload_digest=hashlib.sha256(payload_str.encode("utf-8")).hexdigest(),
            extractor_id="e",
            extractor_version="1",
        )
    )
    w_rev = get_revision("main", a_work.working_revision_id)
    w_val = revalidation_status("main", a_work.working_revision_id)
    evaluate_requirement(
        ValidationRequest(
            workspace_id="main",
            working_revision_id=a_work.working_revision_id,
            requirement_id=req.id,
            expected_requirement_updated_at=req.updated_at,
            validated_basis_digest=w_rev.projected_state_digest,
            applicability_set_digest=w_val.applicability_set_digest,
            source_run_id=run.id,
        )
    )
    with open_sqlite_connection() as conn:
        vals_before = [dict(r) for r in conn.execute("SELECT * FROM project_knowledge_validation ORDER BY id").fetchall()]
        params_before = [dict(r) for r in conn.execute("SELECT * FROM parameters ORDER BY id").fetchall()]
        vers_before = [dict(r) for r in conn.execute("SELECT * FROM simulation_result_value_versions ORDER BY id").fetchall()]

    _apply_ops(
        "main",
        [
            ProjectKnowledgeOperation(
                owner_kind="design_variable",
                operation_kind="create",
                fields={"name": "Flow", "state": "open"},
            )
        ],
        key_prefix="ac8-map",
        parent_revision_id=rev0[0],
        target_snapshot_id=rev0[1],
    )
    with open_sqlite_connection() as conn:
        vals_after = [dict(r) for r in conn.execute("SELECT * FROM project_knowledge_validation ORDER BY id").fetchall()]
        params_after = [dict(r) for r in conn.execute("SELECT * FROM parameters ORDER BY id").fetchall()]
        vers_after = [dict(r) for r in conn.execute("SELECT * FROM simulation_result_value_versions ORDER BY id").fetchall()]
    assert vals_after == vals_before
    assert params_after == params_before
    assert vers_after == vers_before
    assert param.id


def test_ac9_assistant_view_bounds_and_truncation() -> None:
    initialize_storage(seed_default=True)
    now = "2026-01-01T00:00:00+00:00"
    with open_sqlite_connection() as conn:
        for idx in range(105):
            conn.execute(
                """
                INSERT INTO design_variables (
                    id, workspace_id, name, state, lifecycle_state, created_at, updated_at
                ) VALUES (?, 'main', ?, 'open', 'live', ?, ?)
                """,
                (f"v-{idx:03d}", f"Var {idx:03d}", now, now),
            )
        conn.commit()
    res = _knowledge_call("main", {"view": "design_map"})
    assert res["truncated"] is True
    assert len(res["variables"]) <= 100


def test_ac10_legacy_pre_474_database_upgrades_with_prior_rows_intact(monkeypatch, tmp_path) -> None:
    monkeypatch.setenv("JARVISOS_DATA_ROOT", str(tmp_path / "legacy-root"))
    from app.core.config import get_settings

    get_settings.cache_clear()
    initialize_database()
    with open_sqlite_connection() as conn:
        conn.execute(
            "INSERT INTO workspaces (id, name, slug, status, created_at, updated_at) "
            "VALUES ('w-old', 'Old', 'old', 'active', 't', 't')"
        )
        conn.execute(
            "INSERT INTO requirements (id, workspace_id, statement, status, created_at, updated_at) "
            "VALUES ('r-old', 'w-old', 'Keep safe', 'active', 't', 't')"
        )
        conn.execute(
            "INSERT INTO decisions (id, workspace_id, title, decision_text, status, created_at, updated_at) "
            "VALUES ('d-old', 'w-old', 'Old Dec', 'Use steel', 'active', 't', 't')"
        )
        for stmt in (
            "DROP TABLE design_couplings",
            "DROP TABLE design_variables",
            "ALTER TABLE requirements DROP COLUMN horizon",
            "ALTER TABLE requirements DROP COLUMN scope_note",
            "ALTER TABLE decisions DROP COLUMN horizon",
            "ALTER TABLE decisions DROP COLUMN scope_note",
            "DELETE FROM schema_migrations WHERE migration_id = ?",
        ):
            if "?" in stmt:
                conn.execute(stmt, (CURRENT_SCHEMA_MIGRATION_ID,))
            else:
                conn.execute(stmt)
        conn.commit()

    info = initialize_database()
    assert info.schema_current.migration_id == CURRENT_SCHEMA_MIGRATION_ID
    with open_sqlite_connection() as conn:
        req = conn.execute("SELECT statement, horizon, scope_note FROM requirements WHERE id = 'r-old'").fetchone()
        dec = conn.execute("SELECT title, horizon, scope_note FROM decisions WHERE id = 'd-old'").fetchone()
        assert tuple(req) == ("Keep safe", None, None)
        assert tuple(dec) == ("Old Dec", None, None)
        assert conn.execute("SELECT COUNT(*) FROM design_variables").fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM design_couplings").fetchone()[0] == 0


def test_direct_modeling_routes_reject_horizon_and_scope_note_bypass() -> None:
    initialize_storage(seed_default=True)
    client = TestClient(create_app())

    base_req_resp = client.post(
        "/workspaces/main/requirements",
        json={"statement": "Direct base req", "status": "active"},
    )
    assert base_req_resp.status_code == 201
    base_req = base_req_resp.json()

    base_dec_resp = client.post(
        "/workspaces/main/decisions",
        json={"title": "Direct base dec", "decision_text": "Use baseline"},
    )
    assert base_dec_resp.status_code == 201
    base_dec = base_dec_resp.json()

    expected_detail = "horizon and scope_note must be written through a Project Knowledge draft and approval."

    for field, value in (("horizon", "plant"), ("scope_note", "plant scope")):
        req_create = client.post(
            "/workspaces/main/requirements",
            json={"statement": f"Bypass {field}", "status": "active", field: value},
        )
        assert req_create.status_code == 400
        assert req_create.json()["detail"] == expected_detail

        req_patch = client.patch(
            f"/requirements/{base_req['id']}",
            json={
                "workspace_id": "main",
                "expected_updated_at": base_req["updated_at"],
                field: value,
            },
        )
        assert req_patch.status_code == 400
        assert req_patch.json()["detail"] == expected_detail

        dec_create = client.post(
            "/workspaces/main/decisions",
            json={"title": f"Bypass {field}", "decision_text": "Skip approval", field: value},
        )
        assert dec_create.status_code == 400
        assert dec_create.json()["detail"] == expected_detail

    # Explicit null clear on PATCH is also rejected outside Project Knowledge approval.
    req_patch_null = client.patch(
        f"/requirements/{base_req['id']}",
        json={
            "workspace_id": "main",
            "expected_updated_at": base_req["updated_at"],
            "horizon": None,
        },
    )
    assert req_patch_null.status_code == 400
    assert req_patch_null.json()["detail"] == expected_detail

    # Confirm nothing bypassed into canonical rows.
    reqs_after = {r.id: r for r in list_requirements("main")}
    decs_after = {d.id: d for d in list_decisions("main")}
    assert reqs_after[base_req["id"]].horizon is None
    assert reqs_after[base_req["id"]].scope_note is None
    assert decs_after[base_dec["id"]].horizon is None
    assert decs_after[base_dec["id"]].scope_note is None
    assert len(reqs_after) == 1
    assert len(decs_after) == 1

    # Project Knowledge draft -> preview -> approve -> reconcile persists horizon and scope_note.
    draft_resp = client.post(
        "/project-knowledge/drafts",
        json={
            "workspace_id": "main",
            "parent_kind": "reconciled",
            "parent_revision_id": None,
            "operations": [
                {
                    "owner_kind": "requirement",
                    "operation_kind": "update",
                    "owner_id": base_req["id"],
                    "expected_updated_at": base_req["updated_at"],
                    "fields": {"horizon": "plant", "scope_note": "continuous plant"},
                },
                {
                    "owner_kind": "decision",
                    "operation_kind": "update",
                    "owner_id": base_dec["id"],
                    "expected_updated_at": base_dec["updated_at"],
                    "fields": {"horizon": "pilot", "scope_note": "pilot run"},
                },
            ],
        },
    )
    assert draft_resp.status_code == 201
    draft = draft_resp.json()

    preview_resp = client.get(f"/project-knowledge/workspaces/main/drafts/{draft['id']}/impact")
    assert preview_resp.status_code == 200
    preview = preview_resp.json()
    assert preview["complete"] is True

    approve_resp = client.post(
        "/project-knowledge/approvals",
        json={
            "workspace_id": "main",
            "approval_request_key": "pk-horizon-approve",
            "draft_id": draft["id"],
            "expected_draft_revision_token": draft["revision_token"],
            "expected_preview_digest": preview["digest"],
            "origin": "operator",
        },
    )
    assert approve_resp.status_code == 200
    working_rev_id = approve_resp.json()["working_revision_id"]
    assert working_rev_id

    rev_resp = client.get(f"/project-knowledge/workspaces/main/revisions/{working_rev_id}")
    reval_resp = client.get(f"/project-knowledge/workspaces/main/revisions/{working_rev_id}/revalidation")
    reconcile_resp = client.post(
        "/project-knowledge/reconcile",
        json={
            "workspace_id": "main",
            "idempotency_key": "pk-horizon-reconcile",
            "working_revision_id": working_rev_id,
            "expected_target_snapshot_id": None,
            "expected_target_digest": rev_resp.json()["projected_state_digest"],
            "expected_selected_validation_set_digest": reval_resp.json()["selected_validation_set_digest"],
        },
    )
    assert reconcile_resp.status_code == 200
    assert reconcile_resp.json()["state"] == "success"

    reqs_final = {r.id: r for r in list_requirements("main")}
    decs_final = {d.id: d for d in list_decisions("main")}
    assert reqs_final[base_req["id"]].horizon == "plant"
    assert reqs_final[base_req["id"]].scope_note == "continuous plant"
    assert decs_final[base_dec["id"]].horizon == "pilot"
    assert decs_final[base_dec["id"]].scope_note == "pilot run"

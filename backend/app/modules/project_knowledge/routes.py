import sqlite3

from fastapi import APIRouter, HTTPException

from app.core.database import open_sqlite_connection
from app.modules.memory.replacement import ParameterReplacementError
from app.modules.modeling.parameter_lifecycle import ParameterLifecycleError
from app.modules.modeling.project_knowledge_owner import ProjectKnowledgeOwnerError
from app.modules.project_knowledge.apply import ProjectBasisApplyError
from app.modules.project_knowledge.blocker_coverage import (
    BlockerCoverageError,
    BlockerCoverageMapRead,
    BlockerCreateRequest,
    BlockerMutationResponse,
    BlockerUndoResponse,
    BlockerUpdateRequest,
    CoverageLinkCreateRequest,
    MeasurementCreateRequest,
    MeasurementUpdateRequest,
    SuggestFromDynamicRequest,
    SuggestFromDynamicResponse,
    create_blocker,
    create_coverage_link,
    create_measurement,
    get_blocker_coverage_map,
    retire_coverage_link,
    retire_measurement,
    suggest_measurements_from_dynamic,
    undo_assistant_write,
    update_blocker,
    update_measurement,
)
from app.modules.project_knowledge.design_map import (
    DesignMapPropagationRead,
    DesignMapRead,
    get_design_map,
    get_variable_propagation,
)
from app.modules.project_knowledge.models import (
    ApprovalRead,
    ApprovalRequest,
    DraftCreate,
    DraftRead,
    DraftUpdate,
    ImpactPreview,
    ReconcileRead,
    ReconcileRequest,
    RevalidationRead,
    RevisionStateCommand,
    ScalarAdmissionRequest,
    ScalarResultRead,
    SimulationResultBatchRead,
    SimulationResultNotificationRead,
    SimulationResultResolveRequest,
    SimulationResultValueRead,
    SnapshotRead,
    ValidationRead,
    ValidationRequest,
    WorkingRevisionRead,
)
from app.modules.project_knowledge.revision_lifecycle import change_revision_state
from app.modules.project_knowledge.service import (
    ProjectKnowledgeError,
    admit_scalar_result,
    approve_draft,
    create_draft,
    evaluate_requirement,
    get_draft,
    get_revision,
    get_snapshot,
    list_revisions,
    list_validations,
    preview_impact,
    reconcile,
    revalidation_status,
    update_draft,
)
from app.modules.project_knowledge.sim_results import (
    ingest_validated_calc_v0_run,
    list_simulation_result_batches,
    list_simulation_result_notifications,
    resolve_simulation_result_exception,
)
from app.modules.project_knowledge.value_history import (
    RunInputsManifestRead,
    ValueComparisonRead,
    ValueHistoryError,
    ValueVersionChainRead,
    compare_value_versions,
    get_parameter_version_chain,
    get_run_inputs_manifest,
    get_sim_result_value_version_chain,
)

router = APIRouter(prefix="/project-knowledge", tags=["project-knowledge"])


def _http_error(exc: Exception) -> HTTPException:
    code = getattr(exc, "code", "project_knowledge_error")
    message = getattr(exc, "message", str(exc))
    conflict_codes = {
        "draft_stale",
        "owner_stale",
        "preview_stale",
        "approval_idempotency_conflict",
        "reconciliation_idempotency_conflict",
        "validation_predecessor_stale",
        "validation_set_stale",
        "target_digest_stale",
        "target_snapshot_stale",
        "applicability_stale",
        "revision_stale",
        "revision_not_working",
        "supersede_successor_not_direct",
    }
    missing_codes = {
        "workspace_not_found",
        "draft_not_found",
        "revision_not_found",
        "working_revision_missing",
        "snapshot_missing",
        "owner_not_found",
        "parameter_not_found",
        "scalar_run_missing",
        "result_batch_not_found",
        "result_value_not_found",
        "design_variable_not_found",
    }
    status_code = 409 if code in conflict_codes else 404 if code in missing_codes else 400
    if isinstance(exc, sqlite3.IntegrityError):
        status_code = 409
        code = "persistence_conflict"
        message = "Persistence constraint rejected the requested state transition."
    return HTTPException(status_code=status_code, detail={"code": code, "message": message})


def _value_history_error(exc: ValueHistoryError) -> HTTPException:
    status_code = 404 if "not_found" in exc.code else 400
    return HTTPException(status_code=status_code, detail={"code": exc.code, "message": exc.message})


def _blocker_http_error(exc: Exception) -> HTTPException:
    if isinstance(exc, BlockerCoverageError):
        return HTTPException(
            status_code=exc.status_code,
            detail={"code": exc.code, "message": exc.message},
        )
    if isinstance(exc, sqlite3.IntegrityError):
        return HTTPException(
            status_code=409,
            detail={
                "code": "persistence_conflict",
                "message": "Persistence constraint rejected the requested state transition.",
            },
        )
    return _http_error(exc)


_DOMAIN_ERRORS = (
    ProjectKnowledgeError,
    ProjectBasisApplyError,
    ProjectKnowledgeOwnerError,
    ParameterLifecycleError,
    ParameterReplacementError,
    sqlite3.IntegrityError,
)


@router.post("/drafts", response_model=DraftRead, status_code=201)
def create_draft_endpoint(payload: DraftCreate) -> DraftRead:
    try:
        return create_draft(payload)
    except _DOMAIN_ERRORS as exc:
        raise _http_error(exc) from exc


@router.get("/workspaces/{workspace_id}/drafts/{draft_id}", response_model=DraftRead)
def get_draft_endpoint(workspace_id: str, draft_id: str) -> DraftRead:
    try:
        return get_draft(workspace_id, draft_id)
    except _DOMAIN_ERRORS as exc:
        raise _http_error(exc) from exc


@router.put("/drafts/{draft_id}", response_model=DraftRead)
def update_draft_endpoint(draft_id: str, payload: DraftUpdate) -> DraftRead:
    try:
        return update_draft(draft_id, payload)
    except _DOMAIN_ERRORS as exc:
        raise _http_error(exc) from exc


@router.get("/workspaces/{workspace_id}/drafts/{draft_id}/impact", response_model=ImpactPreview)
def preview_impact_endpoint(workspace_id: str, draft_id: str) -> ImpactPreview:
    try:
        return preview_impact(workspace_id, draft_id)
    except _DOMAIN_ERRORS as exc:
        raise _http_error(exc) from exc


@router.post("/approvals", response_model=ApprovalRead)
def approve_draft_endpoint(payload: ApprovalRequest) -> ApprovalRead:
    try:
        return approve_draft(payload)
    except _DOMAIN_ERRORS as exc:
        raise _http_error(exc) from exc


@router.get("/workspaces/{workspace_id}/revisions", response_model=list[WorkingRevisionRead])
def list_revisions_endpoint(workspace_id: str) -> list[WorkingRevisionRead]:
    try:
        return list_revisions(workspace_id)
    except _DOMAIN_ERRORS as exc:
        raise _http_error(exc) from exc


@router.get("/workspaces/{workspace_id}/revisions/{revision_id}", response_model=WorkingRevisionRead)
def get_revision_endpoint(workspace_id: str, revision_id: str) -> WorkingRevisionRead:
    try:
        return get_revision(workspace_id, revision_id)
    except _DOMAIN_ERRORS as exc:
        raise _http_error(exc) from exc


@router.post("/revisions/{revision_id}/state", response_model=WorkingRevisionRead)
def change_revision_state_endpoint(revision_id: str, payload: RevisionStateCommand) -> WorkingRevisionRead:
    try:
        return change_revision_state(revision_id, payload)
    except _DOMAIN_ERRORS as exc:
        raise _http_error(exc) from exc


@router.post("/scalars", response_model=ScalarResultRead, status_code=201)
def admit_scalar_result_endpoint(payload: ScalarAdmissionRequest) -> ScalarResultRead:
    try:
        return admit_scalar_result(payload)
    except _DOMAIN_ERRORS as exc:
        raise _http_error(exc) from exc


@router.post("/validation", response_model=ValidationRead)
def validate_requirement_endpoint(payload: ValidationRequest) -> ValidationRead:
    try:
        return evaluate_requirement(payload)
    except _DOMAIN_ERRORS as exc:
        raise _http_error(exc) from exc


@router.get("/workspaces/{workspace_id}/revisions/{revision_id}/revalidation", response_model=RevalidationRead)
def revalidation_endpoint(workspace_id: str, revision_id: str) -> RevalidationRead:
    try:
        return revalidation_status(workspace_id, revision_id)
    except _DOMAIN_ERRORS as exc:
        raise _http_error(exc) from exc


@router.get("/workspaces/{workspace_id}/revisions/{revision_id}/validations", response_model=list[ValidationRead])
def list_validations_endpoint(workspace_id: str, revision_id: str) -> list[ValidationRead]:
    try:
        return list_validations(workspace_id, revision_id)
    except _DOMAIN_ERRORS as exc:
        raise _http_error(exc) from exc


@router.post("/reconcile", response_model=ReconcileRead)
def reconcile_endpoint(payload: ReconcileRequest) -> ReconcileRead:
    try:
        return reconcile(payload)
    except _DOMAIN_ERRORS as exc:
        raise _http_error(exc) from exc


@router.get("/workspaces/{workspace_id}/snapshots/{snapshot_id}", response_model=SnapshotRead)
def snapshot_endpoint(workspace_id: str, snapshot_id: str) -> SnapshotRead:
    try:
        return get_snapshot(workspace_id, snapshot_id)
    except _DOMAIN_ERRORS as exc:
        raise _http_error(exc) from exc


@router.get("/workspaces/{workspace_id}/result-batches", response_model=list[SimulationResultBatchRead])
def list_result_batches_endpoint(workspace_id: str) -> list[SimulationResultBatchRead]:
    try:
        return list_simulation_result_batches(workspace_id)
    except _DOMAIN_ERRORS as exc:
        raise _http_error(exc) from exc


@router.post("/workspaces/{workspace_id}/runs/{run_id}/ingest-results", response_model=SimulationResultBatchRead)
def ingest_run_results_endpoint(workspace_id: str, run_id: str) -> SimulationResultBatchRead:
    try:
        batch = ingest_validated_calc_v0_run(workspace_id, run_id)
        if batch is None:
            raise ProjectKnowledgeError(
                "run_not_eligible_for_ingestion",
                "Simulation run is not an eligible succeeded calc_v0 or studio_calc_v1 run.",
            )
        return batch
    except _DOMAIN_ERRORS as exc:
        raise _http_error(exc) from exc


@router.get("/workspaces/{workspace_id}/result-notifications", response_model=list[SimulationResultNotificationRead])
def list_result_notifications_endpoint(workspace_id: str) -> list[SimulationResultNotificationRead]:
    try:
        return list_simulation_result_notifications(workspace_id)
    except _DOMAIN_ERRORS as exc:
        raise _http_error(exc) from exc


@router.post("/result-values/{value_id}/resolve", response_model=SimulationResultValueRead)
def resolve_result_exception_endpoint(value_id: str, payload: SimulationResultResolveRequest) -> SimulationResultValueRead:
    try:
        return resolve_simulation_result_exception(value_id, payload)
    except _DOMAIN_ERRORS as exc:
        raise _http_error(exc) from exc


@router.get(
    "/workspaces/{workspace_id}/simulation-runs/{simulation_run_id}/values-used",
    response_model=RunInputsManifestRead,
)
def get_run_inputs_manifest_endpoint(
    workspace_id: str,
    simulation_run_id: str,
) -> RunInputsManifestRead:
    with open_sqlite_connection() as connection:
        try:
            return get_run_inputs_manifest(connection, workspace_id, simulation_run_id)
        except ValueHistoryError as exc:
            raise _value_history_error(exc) from exc


@router.get(
    "/workspaces/{workspace_id}/parameters/{parameter_id}/history",
    response_model=ValueVersionChainRead,
)
def get_parameter_history_endpoint(
    workspace_id: str,
    parameter_id: str,
) -> ValueVersionChainRead:
    with open_sqlite_connection() as connection:
        try:
            return get_parameter_version_chain(connection, workspace_id, parameter_id)
        except ValueHistoryError as exc:
            raise _value_history_error(exc) from exc


@router.get(
    "/workspaces/{workspace_id}/result-values/{value_id}/history",
    response_model=ValueVersionChainRead,
)
def get_result_value_history_endpoint(
    workspace_id: str,
    value_id: str,
) -> ValueVersionChainRead:
    with open_sqlite_connection() as connection:
        try:
            return get_sim_result_value_version_chain(connection, workspace_id, value_id)
        except ValueHistoryError as exc:
            raise _value_history_error(exc) from exc


@router.get(
    "/workspaces/{workspace_id}/values/compare",
    response_model=ValueComparisonRead,
)
def compare_values_get_endpoint(
    workspace_id: str,
    value_kind: str | None = None,
    value_id: str | None = None,
    version_a: str | None = None,
    version_b: str | None = None,
    parameter_a_id: str | None = None,
    parameter_b_id: str | None = None,
) -> ValueComparisonRead:
    with open_sqlite_connection() as connection:
        try:
            return compare_value_versions(
                connection,
                workspace_id=workspace_id,
                value_kind=value_kind,
                value_id=value_id,
                version_a=version_a,
                version_b=version_b,
                parameter_a_id=parameter_a_id,
                parameter_b_id=parameter_b_id,
            )
        except ValueHistoryError as exc:
            raise _value_history_error(exc) from exc


@router.get(
    "/workspaces/{workspace_id}/design-map",
    response_model=DesignMapRead,
)
def get_design_map_endpoint(workspace_id: str) -> DesignMapRead:
    with open_sqlite_connection() as connection:
        try:
            return get_design_map(connection, workspace_id)
        except _DOMAIN_ERRORS as exc:
            raise _http_error(exc) from exc


@router.get(
    "/workspaces/{workspace_id}/design-map/propagation/{variable_id}",
    response_model=DesignMapPropagationRead,
)
def get_design_map_propagation_endpoint(
    workspace_id: str,
    variable_id: str,
) -> DesignMapPropagationRead:
    with open_sqlite_connection() as connection:
        try:
            return get_variable_propagation(connection, workspace_id, variable_id)
        except _DOMAIN_ERRORS as exc:
            raise _http_error(exc) from exc


@router.get(
    "/workspaces/{workspace_id}/design-map/blocker-coverage",
    response_model=BlockerCoverageMapRead,
)
def get_blocker_coverage_endpoint(
    workspace_id: str,
    test_article: str | None = None,
) -> BlockerCoverageMapRead:
    with open_sqlite_connection() as connection:
        try:
            return get_blocker_coverage_map(connection, workspace_id, test_article=test_article)
        except (BlockerCoverageError, sqlite3.IntegrityError) as exc:
            raise _blocker_http_error(exc) from exc


@router.post(
    "/workspaces/{workspace_id}/design-map/blockers",
    response_model=BlockerMutationResponse,
    status_code=201,
)
def create_blocker_endpoint(
    workspace_id: str,
    payload: BlockerCreateRequest,
) -> BlockerMutationResponse:
    with open_sqlite_connection() as connection:
        try:
            result = create_blocker(connection, workspace_id, payload, written_by="user")
            connection.commit()
            return result
        except (BlockerCoverageError, sqlite3.IntegrityError) as exc:
            connection.rollback()
            raise _blocker_http_error(exc) from exc


@router.patch(
    "/workspaces/{workspace_id}/design-map/blockers/{blocker_id}",
    response_model=BlockerMutationResponse,
)
def update_blocker_endpoint(
    workspace_id: str,
    blocker_id: str,
    payload: BlockerUpdateRequest,
) -> BlockerMutationResponse:
    with open_sqlite_connection() as connection:
        try:
            result = update_blocker(connection, workspace_id, blocker_id, payload, written_by="user")
            connection.commit()
            return result
        except (BlockerCoverageError, sqlite3.IntegrityError) as exc:
            connection.rollback()
            raise _blocker_http_error(exc) from exc


@router.post(
    "/workspaces/{workspace_id}/design-map/blockers/{blocker_id}/coverage-links",
    response_model=BlockerMutationResponse,
    status_code=201,
)
def create_coverage_link_endpoint(
    workspace_id: str,
    blocker_id: str,
    payload: CoverageLinkCreateRequest,
) -> BlockerMutationResponse:
    with open_sqlite_connection() as connection:
        try:
            result = create_coverage_link(connection, workspace_id, blocker_id, payload, written_by="user")
            connection.commit()
            return result
        except (BlockerCoverageError, sqlite3.IntegrityError) as exc:
            connection.rollback()
            raise _blocker_http_error(exc) from exc


@router.delete(
    "/workspaces/{workspace_id}/design-map/blockers/{blocker_id}/coverage-links/{link_id}",
    response_model=BlockerMutationResponse,
)
def delete_coverage_link_endpoint(
    workspace_id: str,
    blocker_id: str,
    link_id: str,
) -> BlockerMutationResponse:
    with open_sqlite_connection() as connection:
        try:
            result = retire_coverage_link(connection, workspace_id, blocker_id, link_id, written_by="user")
            connection.commit()
            return result
        except (BlockerCoverageError, sqlite3.IntegrityError) as exc:
            connection.rollback()
            raise _blocker_http_error(exc) from exc


@router.post(
    "/workspaces/{workspace_id}/design-map/blockers/{blocker_id}/measurements",
    response_model=BlockerMutationResponse,
    status_code=201,
)
def create_measurement_endpoint(
    workspace_id: str,
    blocker_id: str,
    payload: MeasurementCreateRequest,
) -> BlockerMutationResponse:
    with open_sqlite_connection() as connection:
        try:
            result = create_measurement(connection, workspace_id, blocker_id, payload, written_by="user")
            connection.commit()
            return result
        except (BlockerCoverageError, sqlite3.IntegrityError) as exc:
            connection.rollback()
            raise _blocker_http_error(exc) from exc


@router.patch(
    "/workspaces/{workspace_id}/design-map/blockers/{blocker_id}/measurements/{measurement_id}",
    response_model=BlockerMutationResponse,
)
def update_measurement_endpoint(
    workspace_id: str,
    blocker_id: str,
    measurement_id: str,
    payload: MeasurementUpdateRequest,
) -> BlockerMutationResponse:
    with open_sqlite_connection() as connection:
        try:
            result = update_measurement(
                connection, workspace_id, blocker_id, measurement_id, payload, written_by="user"
            )
            connection.commit()
            return result
        except (BlockerCoverageError, sqlite3.IntegrityError) as exc:
            connection.rollback()
            raise _blocker_http_error(exc) from exc


@router.delete(
    "/workspaces/{workspace_id}/design-map/blockers/{blocker_id}/measurements/{measurement_id}",
    response_model=BlockerMutationResponse,
)
def delete_measurement_endpoint(
    workspace_id: str,
    blocker_id: str,
    measurement_id: str,
) -> BlockerMutationResponse:
    with open_sqlite_connection() as connection:
        try:
            result = retire_measurement(connection, workspace_id, blocker_id, measurement_id, written_by="user")
            connection.commit()
            return result
        except (BlockerCoverageError, sqlite3.IntegrityError) as exc:
            connection.rollback()
            raise _blocker_http_error(exc) from exc


@router.post(
    "/workspaces/{workspace_id}/design-map/blockers/{blocker_id}/measurements/suggest-from-dynamic",
    response_model=SuggestFromDynamicResponse,
)
def suggest_measurements_from_dynamic_endpoint(
    workspace_id: str,
    blocker_id: str,
    payload: SuggestFromDynamicRequest,
) -> SuggestFromDynamicResponse:
    with open_sqlite_connection() as connection:
        try:
            result = suggest_measurements_from_dynamic(
                connection,
                workspace_id,
                blocker_id,
                draft_id=payload.draft_id,
                job_ids=payload.job_ids,
                noise=payload.noise,
                default_rel=payload.default_rel,
                utc_offset_hours=payload.utc_offset_hours,
                persist=payload.persist,
                written_by="user",
            )
            if payload.persist:
                connection.commit()
            return result
        except (BlockerCoverageError, sqlite3.IntegrityError) as exc:
            connection.rollback()
            raise _blocker_http_error(exc) from exc


@router.post(
    "/workspaces/{workspace_id}/design-map/blocker-coverage/undo/{undo_token}",
    response_model=BlockerUndoResponse,
)
def undo_blocker_coverage_endpoint(
    workspace_id: str,
    undo_token: str,
) -> BlockerUndoResponse:
    with open_sqlite_connection() as connection:
        try:
            result = undo_assistant_write(connection, workspace_id, undo_token)
            connection.commit()
            return result
        except (BlockerCoverageError, sqlite3.IntegrityError) as exc:
            connection.rollback()
            raise _blocker_http_error(exc) from exc

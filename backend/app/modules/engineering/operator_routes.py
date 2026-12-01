"""HTTP surface for operator-driven engineering studies and evidence."""

from __future__ import annotations

import math
from typing import Any, Literal

from fastapi import APIRouter, HTTPException, Query, Request

from app.core.database import open_sqlite_connection
from app.modules.ai.context_builder import canonical_digest
from app.modules.engineering import bench_cards, bench_runs_view, case_verdicts, guided_flow
from app.modules.engineering.elasticity_sweep import (
    ElasticitySweepRequest,
    ElasticitySweepResponse,
    run_elasticity_sweep,
)
from app.modules.engineering.multifidelity import MultifidelityStudyRun, escalate_study
from app.modules.engineering.operator_models import CapabilityRead, EscalationRequest, EvaluatorRead
from app.modules.engineering.operator_service import (
    DIGEST,
    MAX_STUDY_BUDGET,
    SAFE_ID,
    RecordConflictError,
    capability_reads,
    digest_file_name,
    evaluator_reads,
    evaluator_registry,
    read_record,
    record_paths,
    study_dir,
    write_once,
)
from app.modules.engineering.process_cad_handoff import ProcessDesignEnvelope, process_design_envelope
from app.modules.engineering.runtime_estimator import estimate_runtime
from app.modules.engineering.studies import StudyDefinition, StudyRun, run_study
from app.modules.workspaces.service import get_workspace

router = APIRouter(prefix="/workspaces/{workspace_id}/engineering", tags=["engineering"])


def _registry(request: Request) -> dict[str, Any]:
    override = getattr(request.app.state, "engineering_evaluator_registry", None)
    return override if override is not None else evaluator_registry()


def _directory(workspace_id: str, study_id: str):
    try:
        return study_dir(workspace_id, study_id)
    except LookupError as exc:
        raise HTTPException(404, detail={"code": "workspace_not_found"}) from exc
    except ValueError as exc:
        raise HTTPException(422, detail={"code": "study_id_invalid"}) from exc


def _bench(call, *args: str) -> dict[str, Any]:
    try:
        return call(*args)
    except bench_runs_view.BenchViewError as exc:
        raise HTTPException(exc.status, detail={"code": exc.code}) from exc


def _persist(path, model: Any) -> None:
    try:
        write_once(path, model)
    except RecordConflictError as exc:
        raise HTTPException(409, detail={"code": "engineering_record_conflict"}) from exc


@router.get("/evaluators", response_model=list[EvaluatorRead])
def list_evaluators(workspace_id: str, request: Request) -> list[EvaluatorRead]:
    _directory(workspace_id, "validation")
    return evaluator_reads(_registry(request))


@router.get("/capabilities", response_model=list[CapabilityRead])
def list_capabilities(workspace_id: str, request: Request) -> list[CapabilityRead]:
    _directory(workspace_id, "validation")
    return capability_reads(_registry(request), request.app.state)


@router.post("/studies", response_model=StudyRun)
def create_study(workspace_id: str, definition: StudyDefinition, request: Request) -> StudyRun:
    _directory(workspace_id, definition.study_ref.object_id)
    if definition.study_ref.workspace_id != workspace_id or definition.subject_ref.workspace_id != workspace_id:
        raise HTTPException(404, detail={"code": "workspace_scope_mismatch"})
    if definition.budget > MAX_STUDY_BUDGET:
        raise HTTPException(422, detail={"code": "study_budget_exceeded", "maximum": MAX_STUDY_BUDGET})
    evaluator = _registry(request).get(definition.evaluator_id)
    if evaluator is None:
        raise HTTPException(404, detail={"code": "evaluator_not_found"})
    run = run_study(definition, evaluator)
    base = _directory(workspace_id, definition.study_ref.object_id)
    _persist(base / "definitions" / digest_file_name(canonical_digest(definition.model_dump(mode="json"))), definition)
    _persist(base / "runs" / digest_file_name(run.content_digest), run)
    return run


@router.get("/studies")
def list_studies(workspace_id: str) -> list[str]:
    directory = _directory(workspace_id, "validation").parent
    return sorted(path.name for path in directory.iterdir() if path.is_dir()) if directory.is_dir() else []


@router.get("/studies/{study_id}/runs", response_model=list[StudyRun])
def list_runs(workspace_id: str, study_id: str) -> list[StudyRun]:
    directory = _directory(workspace_id, study_id) / "runs"
    return [read_record(path, StudyRun) for path in record_paths(directory, "")]


@router.get("/studies/{study_id}/runs/{digest}", response_model=StudyRun)
def get_run(workspace_id: str, study_id: str, digest: str) -> StudyRun:
    if not DIGEST.fullmatch(digest):
        raise HTTPException(404, detail={"code": "study_run_not_found"})
    result = read_record(_directory(workspace_id, study_id) / "runs" / digest_file_name(digest), StudyRun)
    if result is None:
        raise HTTPException(404, detail={"code": "study_run_not_found"})
    return result


@router.post("/studies/{study_id}/runs/{digest}/envelope", response_model=ProcessDesignEnvelope)
def create_envelope(workspace_id: str, study_id: str, digest: str, point_index: int) -> ProcessDesignEnvelope:
    run = get_run(workspace_id, study_id, digest)
    try:
        envelope = process_design_envelope(run, point_index)
    except ValueError as exc:
        raise HTTPException(422, detail={"code": "envelope_point_invalid", "message": str(exc)}) from exc
    _persist(_directory(workspace_id, study_id) / "envelopes" / digest_file_name(envelope.envelope_digest), envelope)
    return envelope


@router.get("/studies/{study_id}/runs/{digest}/envelopes/{envelope_digest}", response_model=ProcessDesignEnvelope)
def get_envelope(workspace_id: str, study_id: str, digest: str, envelope_digest: str) -> ProcessDesignEnvelope:
    if not DIGEST.fullmatch(envelope_digest):
        raise HTTPException(404, detail={"code": "envelope_not_found"})
    _ = get_run(workspace_id, study_id, digest)
    envelope = read_record(_directory(workspace_id, study_id) / "envelopes" / digest_file_name(envelope_digest), ProcessDesignEnvelope)
    if envelope is None or envelope.content_digest != digest:
        raise HTTPException(404, detail={"code": "envelope_not_found"})
    return envelope


@router.post("/studies/{study_id}/runs/{digest}/escalations", response_model=MultifidelityStudyRun)
def create_escalation(
    workspace_id: str, study_id: str, digest: str, payload: EscalationRequest, request: Request
) -> MultifidelityStudyRun:
    run = get_run(workspace_id, study_id, digest)
    definition = read_record(
        _directory(workspace_id, study_id) / "definitions" / digest_file_name(run.definition_digest), StudyDefinition
    )
    if definition is None:
        raise HTTPException(404, detail={"code": "study_definition_not_found"})
    if definition.study_ref.workspace_id != workspace_id or definition.study_ref.object_id != study_id:
        raise HTTPException(404, detail={"code": "workspace_scope_mismatch"})
    if definition.evaluator_id != run.evaluator_id or definition.study_ref != run.study_ref:
        raise HTTPException(422, detail={"code": "study_definition_mismatch"})
    registry = _registry(request)
    unknown = sorted(item for item in payload.evaluator_ids if item not in registry)
    if unknown:
        raise HTTPException(404, detail={"code": "evaluator_not_found", "evaluator_ids": unknown})
    evaluators = tuple(registry[item] for item in payload.evaluator_ids)
    result = escalate_study(definition, run, evaluators, payload.policy)
    _persist(_directory(workspace_id, study_id) / "escalations" / digest_file_name(result.content_digest), result)
    return result


@router.get("/studies/{study_id}/runs/{digest}/escalations", response_model=list[MultifidelityStudyRun])
def list_escalations(workspace_id: str, study_id: str, digest: str) -> list[MultifidelityStudyRun]:
    _ = get_run(workspace_id, study_id, digest)
    directory = _directory(workspace_id, study_id) / "escalations"
    rows = [read_record(path, MultifidelityStudyRun) for path in record_paths(directory, "")]
    return [row for row in rows if row.base_run_digest == digest]


@router.get("/bench/runs")
def list_bench_runs(workspace_id: str) -> dict[str, Any]:
    return _bench(bench_runs_view.list_runs, workspace_id)


@router.get("/bench/cards", response_model=bench_cards.BenchCardCatalog)
def list_bench_cards(workspace_id: str) -> bench_cards.BenchCardCatalog:
    try:
        return bench_cards.BenchCardCatalog.model_validate(bench_cards.list_cards(workspace_id))
    except LookupError as exc:
        raise HTTPException(404, detail={"code": "workspace_not_found"}) from exc


@router.post("/bench/runs", response_model=bench_cards.BenchRunDetail)
def create_bench_card_run(workspace_id: str, payload: bench_cards.CreateBenchRunRequest) -> bench_cards.BenchRunDetail:
    try:
        detail = bench_cards.run_card(workspace_id, payload)
        return bench_cards.BenchRunDetail.model_validate(detail)
    except LookupError as exc:
        raise HTTPException(404, detail={"code": "workspace_not_found"}) from exc
    except ValueError as exc:
        message = str(exc)
        code = "invalid_card_request"
        if message.startswith("unknown_card"):
            code = "card_not_found"
        elif message.startswith("unknown_option"):
            code = "option_invalid"
        elif message.startswith("invalid_input") or message.startswith("invalid_inputs"):
            code = "inputs_invalid"
        raise HTTPException(422, detail={"code": code, "message": message}) from exc
    except bench_runs_view.BenchViewError as exc:
        raise HTTPException(exc.status, detail={"code": exc.code}) from exc


@router.get("/bench/compare")
def compare_bench_runs(workspace_id: str, run_a: str, run_b: str) -> dict[str, Any]:
    return _bench(bench_runs_view.compare, workspace_id, run_a, run_b)


@router.get("/bench/runs/{run_id}")
def show_bench_run(workspace_id: str, run_id: str) -> dict[str, Any]:
    return _bench(bench_runs_view.show, workspace_id, run_id)


@router.post("/bench/elasticity-sweep", response_model=ElasticitySweepResponse)
def post_bench_elasticity_sweep(
    workspace_id: str,
    payload: ElasticitySweepRequest,
    request: Request,
) -> ElasticitySweepResponse:
    _check_workspace(workspace_id)
    try:
        return run_elasticity_sweep(workspace_id, payload, registry=_registry(request))
    except ValueError as exc:
        message = str(exc)
        code = message.split(":", 1)[0].strip() if ":" in message else "invalid_sweep_request"
        raise HTTPException(422, detail={"code": code, "message": message}) from exc


def _check_workspace(workspace_id: str) -> None:
    if not SAFE_ID.fullmatch(workspace_id) or get_workspace(workspace_id) is None:
        raise HTTPException(404, detail={"code": "workspace_not_found"})


@router.get("/guided-questions", response_model=guided_flow.GuidedQuestionsResponse)
def get_guided_questions(workspace_id: str) -> guided_flow.GuidedQuestionsResponse:
    _check_workspace(workspace_id)
    with open_sqlite_connection() as connection:
        raw_questions = guided_flow.list_questions(connection, workspace_id)
        steps_def = guided_flow.get_steps_definition()
        questions: list[guided_flow.DesignQuestionRead] = []
        for q in raw_questions:
            steps = guided_flow.evaluate_all_steps(connection, workspace_id, q)
            next_action = guided_flow.compute_next_action(steps)
            questions.append(
                guided_flow.DesignQuestionRead(
                    **q,
                    steps=steps,
                    next_action=next_action,
                )
            )

        active_question = next((q for q in questions if q.status == "open"), None)
        if active_question is None and questions:
            active_question = questions[0]

        if active_question is not None:
            active_steps = active_question.steps
            active_next = active_question.next_action
            active_id = active_question.id
        else:
            active_steps = guided_flow.evaluate_all_steps(connection, workspace_id, None)
            active_next = guided_flow.compute_next_action(active_steps)
            active_id = None

        return guided_flow.GuidedQuestionsResponse(
            steps_definition=steps_def,
            questions=questions,
            active_question_id=active_id,
            steps=active_steps,
            next_action=active_next,
        )


@router.post("/guided-questions", response_model=guided_flow.DesignQuestionRead, status_code=201)
def create_guided_question(
    workspace_id: str, payload: guided_flow.CreateQuestionRequest
) -> guided_flow.DesignQuestionRead:
    _check_workspace(workspace_id)
    if not payload.title or not payload.title.strip():
        raise HTTPException(
            422, detail={"code": "title_required", "message": "Question title cannot be empty."}
        )
    with open_sqlite_connection() as connection:
        try:
            raw_q = guided_flow.create_question(
                connection,
                workspace_id,
                title=payload.title,
                what_changes=payload.what_changes,
                sensitivity=payload.sensitivity,
                explore_skip_reason=payload.explore_skip_reason,
                linked_decision_id=payload.linked_decision_id,
            )
        except ValueError as exc:
            raise HTTPException(422, detail={"code": "validation_error", "message": str(exc)}) from exc
        steps = guided_flow.evaluate_all_steps(connection, workspace_id, raw_q)
        next_action = guided_flow.compute_next_action(steps)
        return guided_flow.DesignQuestionRead(
            **raw_q,
            steps=steps,
            next_action=next_action,
        )


@router.patch("/guided-questions/{question_id}", response_model=guided_flow.DesignQuestionRead)
def update_guided_question(
    workspace_id: str, question_id: str, payload: guided_flow.UpdateQuestionRequest
) -> guided_flow.DesignQuestionRead:
    _check_workspace(workspace_id)
    if payload.title is not None and not payload.title.strip():
        raise HTTPException(
            422, detail={"code": "title_invalid", "message": "Question title cannot be empty."}
        )
    if payload.status is not None and payload.status not in ("open", "closed"):
        raise HTTPException(
            422, detail={"code": "status_invalid", "message": "Status must be 'open' or 'closed'."}
        )
    with open_sqlite_connection() as connection:
        updates = payload.model_dump(exclude_unset=True)
        try:
            raw_q = guided_flow.update_question(connection, workspace_id, question_id, updates)
        except LookupError as exc:
            raise HTTPException(404, detail={"code": "question_not_found"}) from exc
        except ValueError as exc:
            raise HTTPException(422, detail={"code": "validation_error", "message": str(exc)}) from exc
        steps = guided_flow.evaluate_all_steps(connection, workspace_id, raw_q)
        next_action = guided_flow.compute_next_action(steps)
        return guided_flow.DesignQuestionRead(
            **raw_q,
            steps=steps,
            next_action=next_action,
        )


@router.get("/case-verdicts", response_model=list[case_verdicts.CaseVerdictRead])
def list_case_verdicts(workspace_id: str) -> list[case_verdicts.CaseVerdictRead]:
    return case_verdicts.list_verdicts(workspace_id)


@router.post("/case-verdicts", response_model=case_verdicts.CaseVerdictRead, status_code=201)
def create_case_verdict(
    workspace_id: str, payload: case_verdicts.CreateCaseVerdictRequest
) -> case_verdicts.CaseVerdictRead:
    return case_verdicts.create_verdict(workspace_id, payload)


@router.patch("/case-verdicts/{verdict_id}", response_model=case_verdicts.CaseVerdictRead)
def update_case_verdict(
    workspace_id: str, verdict_id: str, payload: case_verdicts.UpdateCaseVerdictRequest
) -> case_verdicts.CaseVerdictRead:
    return case_verdicts.update_verdict(workspace_id, verdict_id, payload)


@router.get("/runtime-estimate")
def get_runtime_estimate(
    workspace_id: str,
    solver_kind: Literal["cfd", "dynamic", "fem", "runner"],
    physics_key: str | None = None,
    target_size: float | None = Query(default=None, gt=0),
) -> dict[str, Any]:
    _check_workspace(workspace_id)
    if target_size is not None and not math.isfinite(target_size):
        raise HTTPException(422, detail={"code": "target_size_invalid", "message": "target_size must be finite."})
    with open_sqlite_connection(read_only=True) as connection:
        connection.execute("PRAGMA query_only = ON")
        return estimate_runtime(
            connection,
            workspace_id,
            solver_kind,
            physics_key=physics_key,
            target_size=target_size,
        )



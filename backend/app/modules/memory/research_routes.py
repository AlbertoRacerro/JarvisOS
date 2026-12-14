"""FastAPI routes for Spec 467 workspace-scoped background research jobs."""

from __future__ import annotations

from fastapi import APIRouter, HTTPException, Query

from app.modules.memory import research_jobs

router = APIRouter(prefix="/workspaces/{workspace_id}/research-jobs", tags=["research_jobs"])


def _http_error(exc: research_jobs.ResearchJobError) -> HTTPException:
    return HTTPException(status_code=exc.status_code, detail={"code": exc.code, "message": exc.message})


@router.post("", response_model=research_jobs.ResearchJobDetail, status_code=201)
def submit_research_job(
    workspace_id: str,
    payload: research_jobs.ResearchJobSubmitRequest,
) -> research_jobs.ResearchJobDetail:
    """Explicit user action to enqueue a bounded workspace-scoped background research job (spec 467)."""
    try:
        return research_jobs.submit_job(
            workspace_id,
            payload.question,
            thread_id=payload.thread_id,
            include_public_search=payload.include_public_search,
            route_class=payload.route_class,
        )
    except research_jobs.ResearchJobError as exc:
        raise _http_error(exc) from exc


@router.get("", response_model=research_jobs.ResearchJobListResponse)
def list_research_jobs(
    workspace_id: str,
    limit: int = Query(default=20, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    thread_id: str | None = Query(default=None, max_length=128),
) -> research_jobs.ResearchJobListResponse:
    """Paginated persistent list of workspace background research jobs and unacknowledged notices (spec 467)."""
    try:
        return research_jobs.list_jobs(workspace_id, limit=limit, offset=offset, thread_id=thread_id)
    except research_jobs.ResearchJobError as exc:
        raise _http_error(exc) from exc


@router.get("/{job_id}", response_model=research_jobs.ResearchJobDetail)
def get_research_job(workspace_id: str, job_id: str) -> research_jobs.ResearchJobDetail:
    """Read a workspace background research job, its evidence records, and 7-section brief (spec 467)."""
    try:
        return research_jobs.get_job(workspace_id, job_id)
    except research_jobs.ResearchJobError as exc:
        raise _http_error(exc) from exc


@router.post("/{job_id}/acknowledge", response_model=research_jobs.ResearchJobAcknowledgeResponse)
def acknowledge_research_job_notice(workspace_id: str, job_id: str) -> research_jobs.ResearchJobAcknowledgeResponse:
    """Idempotently acknowledge a terminal research job notice without deleting the job (spec 467)."""
    try:
        return research_jobs.acknowledge_notice(workspace_id, job_id)
    except research_jobs.ResearchJobError as exc:
        raise _http_error(exc) from exc

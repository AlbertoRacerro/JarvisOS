"""Spec 467: workspace-scoped background research jobs with source-verified evidence labels.

Durable JSON persistence under ``data_root / "research_jobs" / workspace_id / <job_id>.json``.
Every model synthesis call goes through ``run_ai_task`` (creating an ``ai_jobs`` ledger row)
with existing provider, egress, sensitivity, and budget gates enforced at execution time.
Evidence basis labels (``full_text``, ``abstract_only``, ``company_claim``) are assigned
deterministically by code from the retrieval record, never from model assertions.
"""

from __future__ import annotations

import json
import logging
import os
import re
import sqlite3
import threading
from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal
from urllib.parse import urlsplit
from uuid import uuid4

from pydantic import BaseModel, Field

from app.core.paths import build_paths
from app.modules.agents.hermes.ip_boundary import _KNOWN_SECRET_RE, sanitize_text
from app.modules.agents.hermes.paper_pdf_tool import execute_paper_pdf_read, validate_doi
from app.modules.agents.hermes.paper_search_tool import _EMAIL_RE, _PATH_RE, _URL_RE, execute_paper_search
from app.modules.ai.execution import run_ai_task
from app.modules.events.service import redact_event_payload
from app.modules.memory.literature_search import search_literature_sources
from app.modules.workspaces import service as workspace_service

logger = logging.getLogger(__name__)

JobStatus = Literal["queued", "running", "completed", "failed", "interrupted"]
EvidenceBasis = Literal["full_text", "partial_text", "abstract_only", "company_claim", "stored_claim", "metadata_only"]
RetrievedScope = Literal["full_text", "metadata_abstract", "metadata_only", "stored_claim", "page"]
SectionKey = Literal[
    "state_of_the_art",
    "energy",
    "cost",
    "maturity",
    "who_has_tried_it",
    "open_gap",
    "adjacent_fields",
]

SECTION_SPECS: tuple[tuple[SectionKey, str], ...] = (
    ("state_of_the_art", "Stato dell'arte"),
    ("energy", "Energia"),
    ("cost", "Costi"),
    ("maturity", "Maturità tecnologica"),
    ("who_has_tried_it", "Chi lo ha provato"),
    ("open_gap", "Gap aperti"),
    ("adjacent_fields", "Settori adiacenti"),
)

_ID_RE = re.compile(r"^[A-Za-z0-9_.-]{1,128}$")
_PATH_TEXT = re.compile(r"(?:[A-Za-z]:[\\/][^\s'\"]+|\\\\[^\s'\"]+|(?<![A-Za-z0-9._-])/(?:[^\s'\"/]+/)+[^\s'\"]*)")
_SECRET_KV_RE = re.compile(r"(?i)\b(api[_ -]?key|token|password|secret|bearer|authorization)\s*[:=]\s*\S+")
_MAX_QUESTION_CHARS = 1200
_MAX_WORKERS = 2
_MAX_OUTSTANDING = 6
_MAX_PUBLIC_PAPERS = 5
_MAX_PDF_READS = 2
_MAX_EXCERPT_CHARS = 900
_PUBLIC_SOURCE_ID_RE = re.compile(
    r"(?:europe_pmc:(?:MED|PMC):(?:PMC)?[0-9]+|openalex:W[0-9]+|semantic_scholar:[0-9a-f]{40}"
    r"|https://(?:dx\.)?doi\.org/10\.[^\s/?#]+/[^\s?#]+)"
)

_lock = threading.RLock()
_executor = ThreadPoolExecutor(max_workers=_MAX_WORKERS, thread_name_prefix="jarvis-research")
_futures: dict[str, Future[None]] = {}
_recovery_dispatching = False


class ResearchJobError(Exception):
    def __init__(self, code: str, message: str, status_code: int = 400) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status_code = status_code


class EvidenceRecord(BaseModel):
    evidence_id: str
    source_id: str
    title: str
    url: str | None = None
    locator: str | None = None
    retrieved_scope: RetrievedScope
    retrieval_method: str
    evidence_basis: EvidenceBasis
    company_name: str | None = None
    excerpt: str | None = None
    truncated: bool = False
    error: str | None = None


class BriefItem(BaseModel):
    statement: str
    evidence_id: str
    source_title: str
    source_ref: str
    locator: str | None = None
    retrieved_scope: RetrievedScope
    retrieval_method: str
    evidence_basis: EvidenceBasis
    company_name: str | None = None
    truncated: bool = False
    uncertainty: str | None = None


class BriefSection(BaseModel):
    key: SectionKey
    title: str
    status: Literal["supported", "unavailable"]
    summary: str
    items: list[BriefItem] = Field(default_factory=list)


class ResearchBrief(BaseModel):
    advisory: bool = True
    advisory_note: str = "Rapporto di ricerca esplorativo: non promosso automaticamente a conoscenza accettata."
    sections: list[BriefSection]
    coverage_limits: list[str] = Field(default_factory=list)
    source_errors: dict[str, str] = Field(default_factory=dict)


class ResearchJobNotice(BaseModel):
    job_id: str
    workspace_id: str
    thread_id: str | None = None
    question: str
    status: Literal["completed", "failed", "interrupted"]
    ended_at: str | None = None
    summary: str


class ResearchJobSummary(BaseModel):
    job_id: str
    workspace_id: str
    thread_id: str | None = None
    question: str
    status: JobStatus
    include_public_search: bool = True
    route_class: str | None = None
    created_at: str
    started_at: str | None = None
    ended_at: str | None = None
    notice_created_at: str | None = None
    notice_acknowledged_at: str | None = None
    acknowledged: bool = False
    ai_job_id: str | None = None
    error: str | None = None
    summary: str


class ResearchJobDetail(ResearchJobSummary):
    evidence_records: list[EvidenceRecord] = Field(default_factory=list)
    brief: ResearchBrief | None = None
    source_errors: dict[str, str] = Field(default_factory=dict)
    coverage_limits: list[str] = Field(default_factory=list)


class ResearchJobListResponse(BaseModel):
    workspace_id: str
    total: int
    limit: int
    offset: int
    has_more: bool
    unacknowledged_count: int
    unacknowledged_notices: list[ResearchJobNotice]
    items: list[ResearchJobSummary]


class ResearchJobSubmitRequest(BaseModel):
    question: str
    thread_id: str | None = Field(default=None, max_length=128)
    include_public_search: bool = True
    route_class: str | None = Field(default=None, max_length=64)


class ResearchJobAcknowledgeResponse(BaseModel):
    workspace_id: str
    job_id: str
    acknowledged_at: str
    already_acknowledged: bool


def _now() -> str:
    return datetime.now(UTC).isoformat().replace("+00:00", "Z")


def _validate_id(value: str, code: str, label: str) -> str:
    if not isinstance(value, str) or not _ID_RE.fullmatch(value) or value in {".", ".."}:
        raise ResearchJobError(code, f"{label} was not found.", 404)
    return value


def _scrub(value: Any, limit: int = 400) -> str:
    if value is None:
        return ""
    raw = sanitize_text(str(redact_event_payload(str(value))))
    raw = _SECRET_KV_RE.sub(r"\1=[redacted]", raw)
    raw = _PATH_TEXT.sub("<path>", raw)
    clean = " ".join(raw.split())
    return clean if len(clean) <= limit else clean[: limit - 1] + "…"


def _scrub_with_truncation(value: Any, limit: int) -> tuple[str, bool]:
    # Compare against the same sanitized text, before the display bound is applied.
    clean = _scrub(value, limit=1_000_000)
    return _scrub(clean, limit=limit), len(clean) > limit


def _canonical_doi(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    doi = value.strip()
    doi = re.sub(r"^https?://(?:dx\.)?doi\.org/", "", doi, flags=re.IGNORECASE)
    doi = re.sub(r"^doi:", "", doi, flags=re.IGNORECASE).strip()
    return doi if sanitize_text(doi) == doi and validate_doi(doi) else None


def _valid_source_url(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    url = value.strip()
    try:
        parsed = urlsplit(url)
        port = parsed.port
    except ValueError:
        return None
    if (parsed.scheme not in {"http", "https"} or not parsed.hostname or parsed.username
            or parsed.password or parsed.netloc.endswith(":") or port == 0
            or any(char.isspace() for char in url) or sanitize_text(url) != url):
        return None
    if parsed.hostname.lower() in {"doi.org", "dx.doi.org"} and not _canonical_doi(parsed.path.lstrip("/")):
        return None
    return url


def _validate_question(question: str) -> str:
    cleaned = question.strip()
    if len(cleaned) < 3 or len(cleaned) > _MAX_QUESTION_CHARS:
        raise ResearchJobError("invalid_question", "Question must be between 3 and 1200 characters.", 422)
    if (
        sanitize_text(cleaned) != cleaned
        or _KNOWN_SECRET_RE.search(cleaned)
        or _SECRET_KV_RE.search(cleaned)
        or _PATH_TEXT.search(cleaned)
        or _PATH_RE.search(cleaned)
        or _URL_RE.search(cleaned)
        or _EMAIL_RE.search(cleaned)
    ):
        raise ResearchJobError("unsafe_question", "Question contains private or path-like content.", 422)
    return cleaned


def _outstanding_count() -> int:
    root = _root_dir()
    if not root.is_dir():
        return 0
    return sum(
        1 for path in root.glob("*/*.json")
        if (rec := _read_json(path)) is not None and rec.get("status") in {"queued", "running"}
    )


def _root_dir() -> Path:
    return build_paths().data_root / "research_jobs"


def _workspace_dir(workspace_id: str) -> Path:
    return _root_dir() / workspace_id


def _job_path(workspace_id: str, job_id: str) -> Path:
    return _workspace_dir(workspace_id) / f"{job_id}.json"


def _atomic_write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")
    tmp = path.with_name(f".{path.name}.{uuid4().hex}.tmp")
    try:
        with tmp.open("wb") as stream:
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def _read_json(path: Path) -> dict[str, Any] | None:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    return data if isinstance(data, dict) else None


def _ensure_workspace(workspace_id: str) -> None:
    _validate_id(workspace_id, "workspace_not_found", "Workspace")
    try:
        ws = workspace_service.get_workspace(workspace_id)
    except sqlite3.OperationalError:
        ws = None
    if ws is not None:
        return
    if _workspace_dir(workspace_id).is_dir() or (build_paths().workspaces_dir / workspace_id).is_dir():
        return
    raise ResearchJobError("workspace_not_found", "Workspace was not found.", 404)


def assign_evidence_basis(
    *,
    retrieved_scope: RetrievedScope,
    retrieval_method: str,
    company_name: str | None = None,
) -> EvidenceBasis:
    """Deterministically assign evidence basis from actual retrieval record, never from model claims."""
    if company_name and retrieved_scope == "page" and retrieval_method in {"company_page", "browser_company_claim"}:
        return "company_claim"
    if retrieved_scope == "full_text" and retrieval_method in {
        "paper_pdf_read",
        "workspace_literature_entry",
        "workspace_literature_backing",
    }:
        return "full_text"
    if retrieved_scope == "page" and retrieval_method == "paper_pdf_read":
        return "partial_text"
    if retrieved_scope == "stored_claim" and retrieval_method in {"workspace_literature_entry", "workspace_vendor_claim"}:
        return "stored_claim"
    if retrieved_scope == "metadata_only":
        return "metadata_only"
    return "abstract_only"


def _summary_from_record(rec: dict[str, Any]) -> str:
    status = str(rec.get("status") or "queued")
    if status == "queued":
        return "In coda per la raccolta delle fonti."
    if status == "running":
        return "Raccolta fonti e sintesi in corso."
    if status == "interrupted":
        return _scrub(rec.get("error") or "Interrotta dal riavvio del backend.", limit=200)
    if status == "failed":
        return _scrub(rec.get("error") or "Ricerca non riuscita.", limit=200)
    evidence = rec.get("evidence_records")
    count = len(evidence) if isinstance(evidence, list) else 0
    return f"Completata · {count} fonti raccolte"


def _to_summary(rec: dict[str, Any]) -> ResearchJobSummary:
    ack_at = rec.get("notice_acknowledged_at")
    return ResearchJobSummary(
        job_id=str(rec["job_id"]),
        workspace_id=str(rec["workspace_id"]),
        thread_id=rec.get("thread_id") if isinstance(rec.get("thread_id"), str) else None,
        question=str(rec.get("question") or ""),
        status=rec.get("status", "queued"),
        include_public_search=bool(rec.get("include_public_search", True)),
        route_class=rec.get("route_class") if isinstance(rec.get("route_class"), str) else None,
        created_at=str(rec.get("created_at") or ""),
        started_at=rec.get("started_at") if isinstance(rec.get("started_at"), str) else None,
        ended_at=rec.get("ended_at") if isinstance(rec.get("ended_at"), str) else None,
        notice_created_at=rec.get("notice_created_at") if isinstance(rec.get("notice_created_at"), str) else None,
        notice_acknowledged_at=ack_at if isinstance(ack_at, str) else None,
        acknowledged=bool(ack_at),
        ai_job_id=rec.get("ai_job_id") if isinstance(rec.get("ai_job_id"), str) else None,
        error=rec.get("error") if isinstance(rec.get("error"), str) else None,
        summary=_summary_from_record(rec),
    )


def _to_detail(rec: dict[str, Any]) -> ResearchJobDetail:
    base = _to_summary(rec)
    raw_evidence = rec.get("evidence_records")
    evidence = [EvidenceRecord.model_validate(item) for item in raw_evidence] if isinstance(raw_evidence, list) else []
    raw_brief = rec.get("brief")
    brief = ResearchBrief.model_validate(raw_brief) if isinstance(raw_brief, dict) else None
    # Older durable jobs used inflated labels and saved model prose. Rebuild the
    # presentation from retrieved evidence without changing the saved record.
    legacy_untraceable = 0
    traceable_evidence: list[EvidenceRecord] = []
    for item in evidence:
        _correct_legacy_basis(item)
        # Older jobs saved bounded excerpts without recording the bound. At the
        # boundary, the original length cannot be recovered, so mark it partial.
        if item.excerpt and len(item.excerpt) >= _MAX_EXCERPT_CHARS:
            item.truncated = True
        if item.retrieval_method in {"public_paper_search", "paper_pdf_read"}:
            if not item.truncated and item.excerpt and len(item.excerpt) == 503 and item.excerpt.endswith("..."):
                item.truncated = True
            doi = _canonical_doi(item.source_id) if item.source_id.lower().startswith("doi:") else None
            url = _valid_source_url(item.url)
            source_url = _valid_source_url(item.source_id)
            provider_id = (
                item.source_id if _PUBLIC_SOURCE_ID_RE.fullmatch(item.source_id)
                and sanitize_text(item.source_id) == item.source_id
                and (not item.source_id.startswith("https://") or source_url) else None
            )
            if not doi and not url and not source_url and not provider_id:
                legacy_untraceable += 1
                continue
            item.url = url
            if not doi and not source_url and not provider_id:
                assert url is not None
                item.source_id = url
        traceable_evidence.append(item)
    evidence = traceable_evidence
    if brief:
        by_id = {item.evidence_id: item for item in evidence}
        for section in brief.sections:
            section.items = [
                _brief_item_from_record(source, "Candidato selezionato dal modello; pertinenza e affermazione da verificare sulla fonte.")
                for saved in section.items
                if (source := by_id.get(saved.evidence_id)) is not None
                and source.retrieved_scope != "metadata_only" and _scrub(source.excerpt, limit=360)
            ]
            section.status = "unavailable"
            section.summary = (
                f"Nessun supporto verificato; {len(section.items)} estratti candidati da verificare."
                if section.items else "Nessuna evidenza disponibile per questa sezione."
            )
    raw_errors = rec.get("source_errors")
    source_errors = {str(k): str(v) for k, v in raw_errors.items()} if isinstance(raw_errors, dict) else {}
    raw_limits = rec.get("coverage_limits")
    coverage_limits = [str(item) for item in raw_limits] if isinstance(raw_limits, list) else []
    if legacy_untraceable:
        message = f"{legacy_untraceable} legacy public result(s) have no traceable source reference"
        source_errors["public:legacy_missing_source"] = message
        coverage_limits.append(f"Ricerca pubblica: {message}.")
        if brief:
            brief.source_errors["public:legacy_missing_source"] = message
            brief.coverage_limits.append(f"Ricerca pubblica: {message}.")
    return ResearchJobDetail(
        **base.model_dump(),
        evidence_records=evidence,
        brief=brief,
        source_errors=source_errors,
        coverage_limits=coverage_limits,
    )


def _correct_legacy_basis(item: EvidenceRecord) -> None:
    method = item.retrieval_method
    if not item.excerpt or method == "workspace_literature_metadata":
        item.retrieved_scope = "metadata_only"
    elif method in {"workspace_literature_entry", "workspace_vendor_claim"}:
        item.retrieved_scope = "stored_claim"
    elif method == "public_paper_search":
        item.retrieved_scope = "metadata_abstract"
    elif method == "paper_pdf_read":
        if item.retrieved_scope not in {"page", "full_text"}:
            item.retrieved_scope = "metadata_abstract"
    elif method in {"company_page", "browser_company_claim"}:
        if not (item.retrieved_scope == "page" and item.company_name and item.url):
            item.retrieved_scope = "metadata_only"
    elif method != "workspace_literature_backing" or item.retrieved_scope != "full_text":
        item.retrieved_scope = "metadata_only"
    item.evidence_basis = assign_evidence_basis(
        retrieved_scope=item.retrieved_scope,
        retrieval_method=method,
        company_name=item.company_name,
    )


def _brief_item_from_record(rec: EvidenceRecord, uncertainty: str) -> BriefItem:
    statement, display_truncated = _scrub_with_truncation(rec.excerpt, 360)
    return BriefItem(
        statement=statement,
        evidence_id=rec.evidence_id,
        source_title=rec.title,
        source_ref=rec.url or rec.source_id,
        locator=rec.locator,
        retrieved_scope=rec.retrieved_scope,
        retrieval_method=rec.retrieval_method,
        evidence_basis=rec.evidence_basis,
        company_name=rec.company_name,
        truncated=rec.truncated or display_truncated,
        uncertainty=uncertainty,
    )


def _gather_evidence(
    workspace_id: str,
    question: str,
    *,
    thread_id: str | None,
    include_public_search: bool,
    literature_searcher: Callable[[str, str], list[Any]] | None = None,
    paper_searcher: Callable[..., dict[str, Any]] | None = None,
    pdf_reader: Callable[..., dict[str, Any]] | None = None,
) -> tuple[list[EvidenceRecord], dict[str, str], list[str]]:
    records: list[EvidenceRecord] = []
    source_errors: dict[str, str] = {}
    coverage_limits: list[str] = []
    search_lit = literature_searcher or search_literature_sources
    search_pub = paper_searcher or execute_paper_search
    read_pdf = pdf_reader or execute_paper_pdf_read

    # 1. Existing workspace literature (read-only, never promotes/accepts entries)
    try:
        lit_sources = search_lit(workspace_id, question)
    except Exception as exc:  # noqa: BLE001
        source_errors["workspace_literature"] = _scrub(exc, limit=200)
        coverage_limits.append("Letteratura del workspace non disponibile: " + source_errors["workspace_literature"])
        lit_sources = []

    for src in lit_sources[:5]:
        src_id = sanitize_text(str(getattr(src, "id", "") or getattr(src, "source_ref", "lit")))
        title = _scrub(getattr(src, "title", src_id), limit=200)
        source_kind = str(getattr(src, "source_kind", "") or "")
        publisher = getattr(src, "publisher", None)
        entries = getattr(src, "entries", None) or []
        is_company = source_kind in {"vendor_datasheet", "company_claim", "manufacturer", "web_company"}
        company_name = _scrub(publisher, limit=120) if is_company and publisher else None
        if entries:
            first = entries[0]
            locator_parts = [
                str(getattr(first, "locator_kind", "") or ""),
                str(getattr(first, "locator_start", "") or ""),
            ]
            locator = _scrub(" ".join(p for p in locator_parts if p).strip()) or None
            statement, statement_truncated = _scrub_with_truncation(
                getattr(first, "statement", "") or getattr(first, "context_text", ""), _MAX_EXCERPT_CHARS,
            )
            method = "workspace_literature_entry"
            scope: RetrievedScope = "stored_claim"
            records.append(
                EvidenceRecord(
                    evidence_id=f"ev-{len(records) + 1}",
                    source_id=f"literature_source:{src_id}",
                    title=title,
                    url=None,
                    locator=locator,
                    retrieved_scope=scope,
                    retrieval_method=method,
                    evidence_basis=assign_evidence_basis(
                        retrieved_scope=scope,
                        retrieval_method=method,
                        company_name=company_name,
                    ),
                    company_name=company_name,
                    excerpt=statement or None,
                    truncated=statement_truncated,
                )
            )
        else:
            method = "workspace_literature_metadata"
            scope = "metadata_only"
            records.append(
                EvidenceRecord(
                    evidence_id=f"ev-{len(records) + 1}",
                    source_id=f"literature_source:{src_id}",
                    title=title,
                    url=None,
                    locator=None,
                    retrieved_scope=scope,
                    retrieval_method=method,
                    evidence_basis=assign_evidence_basis(
                        retrieved_scope=scope,
                        retrieval_method=method,
                        company_name=company_name,
                    ),
                    company_name=company_name,
                    excerpt=None,
                    truncated=False,
                )
            )

    # 2. Bounded public paper search with existing egress/privacy guards
    if include_public_search:
        blocked_tokens = [tok for tok in (workspace_id, thread_id) if tok]
        try:
            pub = search_pub(question, limit=_MAX_PUBLIC_PAPERS, source="all", blocked_tokens=blocked_tokens)
        except Exception as exc:  # noqa: BLE001
            pub = {"error": _scrub(exc, limit=200), "papers": []}

        if pub.get("error"):
            err_msg = _scrub(pub.get("message") or pub.get("error"), limit=240)
            source_errors["public_paper_search"] = err_msg
            coverage_limits.append(f"Ricerca pubblica bloccata o non disponibile: {err_msg}")
        raw_sub_errors = pub.get("errors")
        if isinstance(raw_sub_errors, dict):
            for k, v in raw_sub_errors.items():
                k = _scrub(k, limit=80)
                err = _scrub(v, limit=200)
                source_errors[f"public:{k}"] = err
                coverage_limits.append(f"Fonte pubblica {k} non disponibile: {err}")

        pdf_attempts = 0
        raw_papers = pub.get("papers")
        papers: list[Any] = raw_papers if isinstance(raw_papers, list) else []
        untraceable_count = 0
        for paper in papers[:_MAX_PUBLIC_PAPERS]:
            if not isinstance(paper, dict):
                continue
            title = _scrub(paper.get("title") or "Untitled paper", limit=200)
            doi = _canonical_doi(paper.get("doi"))
            url = _valid_source_url(paper.get("oa_pdf_url")) or _valid_source_url(paper.get("url"))
            provider_id = paper.get("source_id")
            source_id_from_provider = (
                provider_id if isinstance(provider_id, str) and _PUBLIC_SOURCE_ID_RE.fullmatch(provider_id)
                and sanitize_text(provider_id) == provider_id
                and (not provider_id.startswith("https://") or _valid_source_url(provider_id)) else None
            )
            if not doi and not url and not source_id_from_provider:
                untraceable_count += 1
                continue
            if doi:
                source_id = f"doi:{doi}"
            elif url:
                source_id = url
            else:
                assert source_id_from_provider is not None
                source_id = source_id_from_provider
            abstract = _scrub(paper.get("abstract") or "", limit=_MAX_EXCERPT_CHARS)
            company_name = _scrub(paper.get("company_name"), limit=120) if paper.get("company_name") else None

            scope = "metadata_abstract" if abstract else "metadata_only"
            method = "public_paper_search"
            paper_locator: str | None = None
            excerpt = abstract or None
            truncated = bool(abstract) and (
                bool(paper.get("abstract_truncated")) or len(str(paper.get("abstract") or "")) > _MAX_EXCERPT_CHARS
            )
            item_error: str | None = None

            if not company_name and doi and paper.get("oa_pdf_url") and pdf_attempts < _MAX_PDF_READS:
                pdf_attempts += 1
                try:
                    pdf_res = read_pdf(doi, pages="1-8")
                except Exception as exc:  # noqa: BLE001
                    pdf_res = {"error": _scrub(exc, limit=180)}
                excerpts = pdf_res.get("excerpts") if isinstance(pdf_res, dict) else None
                valid_excerpts = (
                    [e for e in excerpts if isinstance(e, dict) and isinstance(e.get("text"), str) and e["text"].strip()]
                    if isinstance(excerpts, list) else []
                )
                returned_pages = pdf_res.get("returned_pages") if isinstance(pdf_res, dict) else None
                page_count = pdf_res.get("page_count") if isinstance(pdf_res, dict) else None
                if isinstance(pdf_res, dict) and pdf_res.get("status") == "succeeded" and valid_excerpts and isinstance(returned_pages, list):
                    pages_read = sorted({p for p in returned_pages if isinstance(p, int) and p > 0})
                    excerpt_pages = sorted({int(e["page"]) for e in valid_excerpts if isinstance(e.get("page"), int) and e["page"] > 0})
                    text_body = " ".join(str(e["text"]) for e in valid_excerpts)
                    complete = (
                        isinstance(page_count, int) and page_count > 0
                        and pages_read == excerpt_pages == list(range(1, page_count + 1))
                        and not text_body.endswith("...")
                    )
                    scope = "full_text" if complete else "page"
                    method = "paper_pdf_read"
                    retrieved_url = pdf_res.get("pdf_url")
                    if isinstance(retrieved_url, str) and retrieved_url.startswith("https://"):
                        url = sanitize_text(retrieved_url.strip())
                    excerpt = _scrub(text_body, limit=_MAX_EXCERPT_CHARS)
                    truncated = not complete or len(text_body) > _MAX_EXCERPT_CHARS
                    paper_locator = "pp. " + ", ".join(str(p) for p in pages_read) if pages_read else None
                    if not complete:
                        coverage_limits.append(f"PDF {source_id}: lette solo le pagine {paper_locator or 'disponibili'} su {page_count or 'numero ignoto'}.")
                elif isinstance(pdf_res, dict) and pdf_res.get("error"):
                    item_error = _scrub(pdf_res.get("error"), limit=160)
                elif isinstance(pdf_res, dict):
                    item_error = _scrub(pdf_res.get("status") or "pdf_read_unavailable", limit=160)
                if item_error:
                    source_errors[f"pdf:{source_id}"] = item_error
                    coverage_limits.append(f"PDF {source_id} non disponibile: {item_error}")

            records.append(
                EvidenceRecord(
                    evidence_id=f"ev-{len(records) + 1}",
                    source_id=source_id,
                    title=title,
                    url=url,
                    locator=paper_locator,
                    retrieved_scope=scope,
                    retrieval_method=method,
                    evidence_basis=assign_evidence_basis(
                        retrieved_scope=scope,
                        retrieval_method=method,
                        company_name=company_name,
                    ),
                    company_name=company_name,
                    excerpt=excerpt,
                    truncated=truncated,
                    error=item_error,
                )
            )

        if untraceable_count:
            message = f"{untraceable_count} paper result(s) omitted without DOI, URL or verified provider ID"
            source_errors["public:missing_source"] = message
            coverage_limits.append(f"Ricerca pubblica: {message}.")

    if not records:
        coverage_limits.append("Nessuna fonte recuperata per la domanda; le sezioni restano non supportate.")
    return records, source_errors, coverage_limits


def _parse_model_sections(raw_text: str) -> dict[str, list[dict[str, Any]]]:
    """Extract optional JSON section proposals from model output; tolerate plain/fake text."""
    text = raw_text.strip()
    if not text:
        return {}
    if "```" in text:
        match = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", text, flags=re.DOTALL)
        if match:
            text = match.group(1)
    try:
        parsed = json.loads(text)
    except json.JSONDecodeError:
        return {}
    if not isinstance(parsed, dict):
        return {}
    sections = parsed.get("sections") if isinstance(parsed.get("sections"), dict) else parsed
    out: dict[str, list[dict[str, Any]]] = {}
    if isinstance(sections, dict):
        for key, _title in SECTION_SPECS:
            val = sections.get(key)
            if isinstance(val, list):
                out[key] = [item for item in val if isinstance(item, dict)]
    return out


def _build_brief(
    question: str,
    evidence_records: list[EvidenceRecord],
    model_output_text: str,
    source_errors: dict[str, str],
    coverage_limits: list[str],
) -> ResearchBrief:
    by_id = {rec.evidence_id: rec for rec in evidence_records}
    proposed = _parse_model_sections(model_output_text)
    sections: list[BriefSection] = []

    for key, title in SECTION_SPECS:
        items: list[BriefItem] = []
        for raw in proposed.get(key, []):
            ev_id = str(raw.get("evidence_id") or "")
            rec = by_id.get(ev_id)
            if rec is None:
                continue  # Never accept uncited or invented evidence IDs
            # The model may choose a section, but source identity cannot validate its prose.
            # Display only text actually retrieved from the cited record.
            statement, display_truncated = _scrub_with_truncation(rec.excerpt, 360)
            if not statement:
                continue
            uncertainty = "Candidato selezionato dal modello; pertinenza e affermazione da verificare sulla fonte."
            items.append(
                BriefItem(
                    statement=statement,
                    evidence_id=rec.evidence_id,
                    source_title=rec.title,
                    source_ref=rec.url or rec.source_id,
                    locator=rec.locator,
                    retrieved_scope=rec.retrieved_scope,
                    retrieval_method=rec.retrieval_method,
                    evidence_basis=rec.evidence_basis,
                    company_name=rec.company_name,
                    truncated=rec.truncated or display_truncated,
                    uncertainty=uncertainty,
                )
            )

        # Deterministic fallback for state_of_the_art when fake/non-JSON model output was used
        # and retrieved excerpts exist: show candidates with their actual retrieval labels.
        if not items and key == "state_of_the_art":
            for rec in (rec for rec in evidence_records if rec.excerpt):
                stmt, display_truncated = _scrub_with_truncation(rec.excerpt, 320)
                if not stmt:
                    continue
                items.append(
                    BriefItem(
                        statement=stmt,
                        evidence_id=rec.evidence_id,
                        source_title=rec.title,
                        source_ref=rec.url or rec.source_id,
                        locator=rec.locator,
                        retrieved_scope=rec.retrieved_scope,
                        retrieval_method=rec.retrieval_method,
                        evidence_basis=rec.evidence_basis,
                        company_name=rec.company_name,
                        truncated=rec.truncated or display_truncated,
                        uncertainty="Candidato dalla fonte recuperata; pertinenza e affermazione da verificare.",
                    )
                )
                if len(items) == 3:
                    break

        if items:
            sections.append(
                BriefSection(
                    key=key,
                    title=title,
                    status="unavailable",
                    summary=f"Nessun supporto verificato; {len(items)} estratti candidati da verificare.",
                    items=items,
                )
            )
        else:
            sections.append(
                BriefSection(
                    key=key,
                    title=title,
                    status="unavailable",
                    summary=f"Nessuna evidenza disponibile per '{title}' rispetto a: {_scrub(question, limit=100)}.",
                    items=[],
                )
            )

    return ResearchBrief(
        sections=sections,
        coverage_limits=list(coverage_limits),
        source_errors=dict(source_errors),
    )


def _execute_job(
    workspace_id: str,
    job_id: str,
    *,
    literature_searcher: Callable[[str, str], list[Any]] | None = None,
    paper_searcher: Callable[..., dict[str, Any]] | None = None,
    pdf_reader: Callable[..., dict[str, Any]] | None = None,
    ai_runner: Callable[..., Any] | None = None,
) -> None:
    path = _job_path(workspace_id, job_id)
    with _lock:
        rec = _read_json(path)
        if rec is None or rec.get("status") != "queued":
            return
        # Durably claim running BEFORE any external search or model call
        rec["status"] = "running"
        rec["started_at"] = _now()
        _atomic_write_json(path, rec)

    question = str(rec.get("question") or "")
    thread_id = rec.get("thread_id") if isinstance(rec.get("thread_id"), str) else None
    include_public_search = bool(rec.get("include_public_search", True))
    route_class = rec.get("route_class") if isinstance(rec.get("route_class"), str) else None

    try:
        evidence_records, source_errors, coverage_limits = _gather_evidence(
            workspace_id,
            question,
            thread_id=thread_id,
            include_public_search=include_public_search,
            literature_searcher=literature_searcher,
            paper_searcher=paper_searcher,
            pdf_reader=pdf_reader,
        )

        # Build bounded evidence context for run_ai_task
        evidence_lines = [
            f"[{ev.evidence_id}] ({ev.evidence_basis}, {ev.retrieved_scope}) {ev.title}: {ev.excerpt or 'no excerpt'}"
            for ev in evidence_records
        ]
        prompt = (
            f"Research question: {question}\n"
            "Produce a JSON object with key 'sections' mapping keys "
            "state_of_the_art, energy, cost, maturity, who_has_tried_it, open_gap, adjacent_fields "
            "to lists of {evidence_id, statement, uncertainty}. Cite only provided evidence_id values.\n"
            + ("\n".join(evidence_lines) if evidence_lines else "No sources retrieved.")
        )

        from app.modules.agents.hermes.number_check import BEHIND_SESSION, when_free

        # On this computer's model a brief gives way to the user's questions.
        behind = bool(route_class and route_class.startswith("local:"))
        runner = when_free(ai_runner or run_ai_task) if behind else (ai_runner or run_ai_task)
        outcome = runner(
            user_prompt=prompt,
            task_kind="research_brief",
            route_class=route_class,
            workspace_id=workspace_id,
            metadata={"research_job_id": job_id, "thread_id": thread_id,
                      **({"session": BEHIND_SESSION, "reasoning_effort": "none", "cache_prompt": False} if behind else {})},
        )
        ai_job_id = getattr(outcome, "ledger_id", None) or getattr(outcome, "ai_job_id", None)
        outcome_status = str(getattr(outcome, "status", "failed"))

        if outcome_status not in {"success", "succeeded"}:
            decision = getattr(outcome, "decision", None)
            reason = (
                getattr(outcome, "egress_reason_code", None)
                or getattr(decision, "blocked_reason", None)
                or getattr(outcome, "blocked_reason", None)
                or getattr(outcome, "error_type", None)
                or getattr(outcome, "error_message", None)
                or getattr(decision, "decision_reason", None)
                or f"AI execution blocked or failed ({outcome_status})"
            )
            now = _now()
            with _lock:
                cur = _read_json(path) or rec
                cur["status"] = "failed"
                cur["ended_at"] = now
                cur["notice_created_at"] = cur.get("notice_created_at") or now
                cur["ai_job_id"] = ai_job_id
                cur["error"] = _scrub(reason, limit=300)
                cur["evidence_records"] = [ev.model_dump(mode="json") for ev in evidence_records]
                cur["source_errors"] = source_errors
                cur["coverage_limits"] = coverage_limits
                _atomic_write_json(path, cur)
            return

        resp = getattr(outcome, "response", None)
        output_text = str(
            getattr(resp, "text", None)
            or getattr(resp, "output_text", None)
            or getattr(resp, "content", None)
            or getattr(outcome, "output_text", "")
            or ""
        )
        brief = _build_brief(question, evidence_records, output_text, source_errors, coverage_limits)
        now = _now()
        with _lock:
            cur = _read_json(path) or rec
            cur["status"] = "completed"
            cur["ended_at"] = now
            cur["notice_created_at"] = cur.get("notice_created_at") or now
            cur["ai_job_id"] = ai_job_id
            cur["error"] = None
            cur["evidence_records"] = [ev.model_dump(mode="json") for ev in evidence_records]
            cur["brief"] = brief.model_dump(mode="json")
            cur["source_errors"] = source_errors
            cur["coverage_limits"] = coverage_limits
            _atomic_write_json(path, cur)
    except Exception as exc:  # noqa: BLE001
        logger.error("Background research job %s failed: %s", job_id, _scrub(exc, limit=300))
        now = _now()
        with _lock:
            cur = _read_json(path) or rec
            cur["status"] = "failed"
            cur["ended_at"] = now
            cur["notice_created_at"] = cur.get("notice_created_at") or now
            cur["error"] = _scrub(exc, limit=300) or "Ricerca in secondo piano fallita."
            _atomic_write_json(path, cur)


def submit_job(
    workspace_id: str,
    question: str,
    *,
    thread_id: str | None = None,
    include_public_search: bool = True,
    route_class: str | None = None,
    dispatch: bool = True,
    literature_searcher: Callable[[str, str], list[Any]] | None = None,
    paper_searcher: Callable[..., dict[str, Any]] | None = None,
    pdf_reader: Callable[..., dict[str, Any]] | None = None,
    ai_runner: Callable[..., Any] | None = None,
) -> ResearchJobDetail:
    """Explicit user action: persist a queued research job before returning, then dispatch."""
    _ensure_workspace(workspace_id)
    cleaned = _validate_question(question)
    if thread_id is not None and thread_id.strip():
        _validate_id(thread_id.strip(), "invalid_thread", "Thread")
        thread_id = thread_id.strip()
    else:
        thread_id = None

    job_id = f"res-{uuid4().hex[:16]}"
    now = _now()
    record: dict[str, Any] = {
        "version": 1,
        "job_id": job_id,
        "workspace_id": workspace_id,
        "thread_id": thread_id,
        "question": cleaned,
        "status": "queued",
        "include_public_search": bool(include_public_search),
        "route_class": route_class.strip() if isinstance(route_class, str) and route_class.strip() else None,
        "created_at": now,
        "started_at": None,
        "ended_at": None,
        "notice_created_at": None,
        "notice_acknowledged_at": None,
        "ai_job_id": None,
        "error": None,
        "evidence_records": [],
        "brief": None,
        "source_errors": {},
        "coverage_limits": [],
    }
    with _lock:
        if _outstanding_count() >= _MAX_OUTSTANDING:
            raise ResearchJobError("research_capacity_reached", "Research queue is at capacity. Try again after a job finishes.", 429)
        _atomic_write_json(_job_path(workspace_id, job_id), record)
        if dispatch:
            _futures[job_id] = _executor.submit(
                _execute_job,
                workspace_id,
                job_id,
                literature_searcher=literature_searcher,
                paper_searcher=paper_searcher,
                pdf_reader=pdf_reader,
                ai_runner=ai_runner,
            )
    return _to_detail(record)


def wait_for_job(job_id: str, timeout: float = 10.0) -> None:
    """Wait helper for offline tests."""
    fut = _futures.get(job_id)
    if fut is not None:
        fut.result(timeout=timeout)


def list_jobs(
    workspace_id: str,
    *,
    limit: int = 20,
    offset: int = 0,
    thread_id: str | None = None,
) -> ResearchJobListResponse:
    _ensure_workspace(workspace_id)
    limit = max(1, min(limit, 100))
    offset = max(0, offset)
    ws_dir = _workspace_dir(workspace_id)
    records: list[dict[str, Any]] = []
    if ws_dir.is_dir():
        for path in ws_dir.glob("*.json"):
            rec = _read_json(path)
            if rec is None or rec.get("workspace_id") != workspace_id:
                continue
            if thread_id and rec.get("thread_id") != thread_id:
                continue
            records.append(rec)

    records.sort(key=lambda r: (str(r.get("created_at") or ""), str(r.get("job_id") or "")), reverse=True)
    summaries = [_to_summary(r) for r in records]
    notices: list[ResearchJobNotice] = []
    for item in summaries:
        if item.status in {"completed", "failed", "interrupted"} and not item.acknowledged:
            notices.append(
                ResearchJobNotice(
                    job_id=item.job_id,
                    workspace_id=item.workspace_id,
                    thread_id=item.thread_id,
                    question=item.question,
                    status=item.status,
                    ended_at=item.ended_at,
                    summary=item.summary,
                )
            )
    page = summaries[offset : offset + limit]
    return ResearchJobListResponse(
        workspace_id=workspace_id,
        total=len(summaries),
        limit=limit,
        offset=offset,
        has_more=offset + len(page) < len(summaries),
        unacknowledged_count=len(notices),
        unacknowledged_notices=notices,
        items=page,
    )


def get_job(workspace_id: str, job_id: str) -> ResearchJobDetail:
    _ensure_workspace(workspace_id)
    _validate_id(job_id, "job_not_found", "Research job")
    rec = _read_json(_job_path(workspace_id, job_id))
    if rec is None or rec.get("workspace_id") != workspace_id:
        raise ResearchJobError("job_not_found", "Research job was not found.", 404)
    return _to_detail(rec)


def acknowledge_notice(workspace_id: str, job_id: str) -> ResearchJobAcknowledgeResponse:
    _ensure_workspace(workspace_id)
    _validate_id(job_id, "job_not_found", "Research job")
    path = _job_path(workspace_id, job_id)
    with _lock:
        rec = _read_json(path)
        if rec is None or rec.get("workspace_id") != workspace_id:
            raise ResearchJobError("job_not_found", "Research job was not found.", 404)
        if rec.get("status") not in {"completed", "failed", "interrupted"}:
            raise ResearchJobError("notice_not_ready", "Research completion notice is not ready.", 409)
        existing_ack = rec.get("notice_acknowledged_at")
        if isinstance(existing_ack, str) and existing_ack:
            return ResearchJobAcknowledgeResponse(
                workspace_id=workspace_id,
                job_id=job_id,
                acknowledged_at=existing_ack,
                already_acknowledged=True,
            )
        now = _now()
        rec["notice_acknowledged_at"] = now
        if rec.get("status") in {"completed", "failed", "interrupted"} and not rec.get("notice_created_at"):
            rec["notice_created_at"] = rec.get("ended_at") or now
        _atomic_write_json(path, rec)
        return ResearchJobAcknowledgeResponse(
            workspace_id=workspace_id,
            job_id=job_id,
            acknowledged_at=now,
            already_acknowledged=False,
        )


def _dispatch_recovered_queue() -> int:
    """Fill free submission slots and refill them as recovered jobs finish."""
    global _recovery_dispatching
    with _lock:
        if _recovery_dispatching:
            return 0
        _recovery_dispatching = True
        dispatched = 0
        try:
            while True:
                available = _MAX_OUTSTANDING - sum(not future.done() for future in _futures.values())
                if available <= 0:
                    break
                pending = []
                for path in sorted(_root_dir().glob("*/*.json")):
                    rec = _read_json(path)
                    if (rec is not None and rec.get("status") == "queued" and rec.get("started_at") is None
                            and rec.get("workspace_id") and rec.get("job_id")
                            and rec["job_id"] not in _futures):
                        pending.append((str(rec["workspace_id"]), str(rec["job_id"])))
                        if len(pending) == available:
                            break
                if not pending:
                    break
                for ws_id, job_id in pending:
                    future = _executor.submit(_execute_job, ws_id, job_id)
                    _futures[job_id] = future
                    future.add_done_callback(lambda _finished: _dispatch_recovered_queue())
                    dispatched += 1
        finally:
            _recovery_dispatching = False
        return dispatched


def recover_interrupted(*, dispatch_queued: bool = True) -> dict[str, int]:
    """Startup recovery: running -> interrupted (never replayed); untouched queued -> dispatched; terminal notices reconciled."""
    root = _root_dir()
    interrupted = 0
    dispatched = 0
    reconciled_notices = 0
    if not root.is_dir():
        return {"interrupted": 0, "dispatched": 0, "reconciled_notices": 0}

    with _lock:
        for path in sorted(root.glob("*/*.json")):
            rec = _read_json(path)
            if rec is None:
                continue
            ws_id = str(rec.get("workspace_id") or "")
            job_id = str(rec.get("job_id") or "")
            if not ws_id or not job_id:
                continue
            status = str(rec.get("status") or "")
            if status == "running":
                now = _now()
                rec["status"] = "interrupted"
                rec["ended_at"] = rec.get("ended_at") or now
                rec["notice_created_at"] = rec.get("notice_created_at") or rec["ended_at"]
                rec["error"] = (
                    "Ricerca interrotta dal riavvio del backend; le chiamate esterne incerte "
                    "non sono state ripetute automaticamente."
                )
                _atomic_write_json(path, rec)
                interrupted += 1
            elif status in {"completed", "failed", "interrupted"} and not rec.get("notice_created_at"):
                rec["notice_created_at"] = rec.get("ended_at") or _now()
                _atomic_write_json(path, rec)
                reconciled_notices += 1
        if dispatch_queued:
            dispatched = _dispatch_recovered_queue()

    return {
        "interrupted": interrupted,
        "dispatched": dispatched,
        "reconciled_notices": reconciled_notices,
    }


def list_recent_for_activity(limit: int = 50) -> list[dict[str, Any]]:
    """Bounded recent scan for the global Attività panel (does not limit workspace Ricerche)."""
    root = _root_dir()
    if not root.is_dir():
        return []
    out: list[dict[str, Any]] = []
    for path in root.glob("*/*.json"):
        rec = _read_json(path)
        if rec is not None and rec.get("job_id") and rec.get("workspace_id"):
            out.append(rec)
    out.sort(key=lambda r: str(r.get("created_at") or ""), reverse=True)
    return out[:limit]

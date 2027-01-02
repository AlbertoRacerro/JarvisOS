"""Offline tests for Spec 467 (BACKGROUND-RESEARCH-JOBS-1)."""

from __future__ import annotations

import json
import threading
import time
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from app.core.database import initialize_database, open_sqlite_connection
from app.main import app
from app.modules.ai.execution import run_ai_task
from app.modules.coding import activity
from app.modules.memory import research_jobs, research_routes
from app.modules.memory.literature_models import LiteratureEntryCreate, LiteratureSourceCreate
from app.modules.memory.literature_service import (
    create_literature_entry,
    create_literature_source,
    list_literature_sources,
)
from app.modules.workspaces.service import create_workspace, default_workspace_payload


def _workspace(name: str) -> str:
    initialize_database()
    slug = name.lower().replace(" ", "-")
    payload = default_workspace_payload().model_copy(update={"name": name, "slug": slug})
    return create_workspace(payload).id


def test_workspace_entry_without_source_body_is_stored_claim() -> None:
    ws = _workspace("Excerpt Research")
    src = create_literature_source(
        ws, LiteratureSourceCreate(title="Transfer study", source_kind="paper")
    )
    create_literature_entry(
        ws, src.id, LiteratureEntryCreate(entry_kind="claim", statement="Measured transfer rate.")
    )

    records, errors, _ = research_jobs._gather_evidence(
        ws, "transfer", thread_id=None, include_public_search=False
    )

    assert not errors
    assert len(records) == 1
    assert records[0].excerpt == "Measured transfer rate."
    assert records[0].retrieved_scope == "stored_claim"
    assert records[0].evidence_basis == "stored_claim"


def test_workspace_vendor_without_retrieved_page_is_stored_claim() -> None:
    sources = [
        SimpleNamespace(
            id=f"vendor-{index}", title="Vendor", source_kind="vendor_datasheet", publisher=publisher,
            entries=[SimpleNamespace(statement="Stored claim.")], backing=None,
        )
        for index, publisher in enumerate(("Example Vendor", None))
    ]
    records, errors, _ = research_jobs._gather_evidence(
        "workspace", "vendor", thread_id=None, include_public_search=False,
        literature_searcher=lambda _workspace, _question: sources,
    )

    assert not errors
    assert len(records) == 2
    for record in records:
        assert record.excerpt == "Stored claim."
        assert record.retrieved_scope == "stored_claim"
        assert record.retrieval_method == "workspace_literature_entry"
        assert record.evidence_basis == "stored_claim"
    assert {record.company_name for record in records} == {"Example Vendor", None}


def test_title_only_public_source_is_omitted() -> None:
    records, errors, limits = research_jobs._gather_evidence(
        "workspace", "pilot", thread_id=None, include_public_search=True,
        literature_searcher=lambda _ws, _q: [SimpleNamespace(
            id="lit-1", title="Pilot title", source_kind="paper", entries=[],
        )],
        paper_searcher=lambda _q, **_kw: {"papers": [{"title": "Public title"}]},
    )
    assert len(records) == 1
    assert all(record.excerpt is None for record in records)
    assert all(record.retrieved_scope == "metadata_only" for record in records)
    assert all(record.evidence_basis == "metadata_only" for record in records)
    assert "public:missing_source" in errors
    assert any("without DOI, URL or verified provider ID" in limit for limit in limits)


def test_public_abstract_without_source_is_not_citeable() -> None:
    records, errors, limits = research_jobs._gather_evidence(
        "workspace", "pilot", thread_id=None, include_public_search=True,
        literature_searcher=lambda _ws, _q: [],
        paper_searcher=lambda _q, **_kw: {"papers": [
            {"title": "Untraceable study", "abstract": "Untraceable abstract claim."},
            {"title": "Traceable study", "doi": "10.1000/traceable", "abstract": "Traceable abstract claim."},
        ]},
    )

    assert len(records) == 1
    assert records[0].source_id == "doi:10.1000/traceable"
    assert records[0].excerpt == "Traceable abstract claim."
    assert records[0].evidence_basis == "abstract_only"
    assert errors["public:missing_source"] == "1 paper result(s) omitted without DOI, URL or verified provider ID"
    assert any("without DOI, URL or verified provider ID" in limit for limit in limits)
    assert "Untraceable" not in str((records, errors, limits))


@pytest.mark.parametrize("url", [
    "https://example.org:bad/paper",
    "https://example.org:65536/paper",
    "https://example.org:0/paper",
    "https://example.org:/paper",
])
def test_public_source_url_rejects_unusable_ports(url: str) -> None:
    assert research_jobs._valid_source_url(url) is None
    records, errors, _ = research_jobs._gather_evidence(
        "workspace", "pilot", thread_id=None, include_public_search=True,
        literature_searcher=lambda _ws, _q: [],
        paper_searcher=lambda _q, **_kw: {"papers": [{
            "title": "Invalid port", "url": url, "abstract": "A claim.",
        }]},
    )
    assert records == []
    assert "public:missing_source" in errors


def test_retrieved_secrets_do_not_reach_prompt_result_or_log(caplog: pytest.LogCaptureFixture) -> None:
    ws = _workspace("Secret Research")
    secret = "sk-" + "A" * 24
    source = SimpleNamespace(
        id=f"source-{secret}", title=f"Study {secret}", source_kind="vendor_datasheet",
        publisher=f"Vendor {secret}", entries=[SimpleNamespace(
            statement=f"Finding {secret}", locator_kind=f"section {secret}", locator_start="1",
        )],
    )
    prompts: list[str] = []

    def fake_runner(**kwargs: object) -> SimpleNamespace:
        prompts.append(str(kwargs["user_prompt"]))
        return SimpleNamespace(status="succeeded", output_text=json.dumps({
            "sections": {"state_of_the_art": [{"evidence_id": "ev-1", "statement": f"Claim {secret}"}]}
        }))

    job = research_jobs.submit_job(ws, "secret screening", include_public_search=True, dispatch=False)
    research_jobs._execute_job(
        ws, job.job_id, literature_searcher=lambda _ws, _q: [source],
        paper_searcher=lambda _q, **_kw: {"papers": [{
            "title": f"Public {secret}", "doi": f"10.1000/{secret}",
            "url": f"https://example.org/{secret}", "abstract": f"Abstract {secret}",
        }]},
        ai_runner=fake_runner,
    )
    detail = research_jobs.get_job(ws, job.job_id)
    assert detail.status == "completed"
    assert prompts and secret not in prompts[0]
    assert secret not in json.dumps(detail.model_dump())
    assert secret not in research_jobs._job_path(ws, job.job_id).read_text()

    failed = research_jobs.submit_job(ws, "failed secret screening", include_public_search=False, dispatch=False)

    def failing_runner(**_kwargs: object) -> None:
        raise RuntimeError(f"Provider failed with {secret}")

    research_jobs._execute_job(
        ws, failed.job_id, literature_searcher=lambda _ws, _q: [source], ai_runner=failing_runner,
    )
    assert research_jobs.get_job(ws, failed.job_id).status == "failed"
    assert secret not in research_jobs._job_path(ws, failed.job_id).read_text()
    assert secret not in caplog.text


def test_workspace_isolation_sections_evidence_labels_and_no_auto_accept() -> None:
    ws1 = _workspace("Research WS 1")
    ws2 = _workspace("Research WS 2")

    # Seed one workspace literature source with an entry (unaccepted)
    src = create_literature_source(
        ws1,
        LiteratureSourceCreate(
            title="Tubular Gas-Liquid Mass Transfer Study",
            source_kind="paper",
            citation="Author et al. 2024",
            publisher="Journal of Process Engineering",
            published_year=2024,
        ),
    )
    create_literature_entry(
        ws1,
        src.id,
        LiteratureEntryCreate(
            entry_kind="claim",
            statement="Measured kLa reached 0.045 s^-1 at 0.5 m/s superficial velocity.",
        ),
    )

    def fake_paper_search(query: str, **_kwargs: object) -> dict[str, object]:
        return {
            "papers": [
                {
                    "title": "Abstract-Only Membrane Gas Exchange Review",
                    "doi": "10.1000/abstract-only",
                    "abstract": "Reports specific energy around 0.8 kWh/kg across pilot rigs.",
                },
                {
                    "title": "Open-Access Full PDF Degassing Paper",
                    "doi": "10.1000/oa-pdf",
                    "oa_pdf_url": "https://example.org/oa-degassing.pdf",
                    "abstract": "Short abstract.",
                },
                {
                    "title": "Vendor Membrane Module Brochure",
                    "url": "https://vendor.example.com/module",
                    "company_name": "Acme Separations",
                    "abstract": "Vendor claims 30% lower pressure drop.",
                },
            ],
            "errors": {"semantic_scholar": "HTTP 429 rate limited"},
        }

    def fake_pdf_read(doi: str, *, pages: str) -> dict[str, object]:
        assert doi == "10.1000/oa-pdf"
        assert pages == "1-8"
        return {
            "status": "succeeded", "doi": doi, "pdf_url": "https://example.org/oa-degassing.pdf",
            "page_count": 10, "returned_pages": [1, 2],
            "excerpts": [{"page": 1, "text": "Continuous degassing reduced dissolved oxygen."},
                         {"page": 2, "text": "Pilot apparatus details."}],
        }

    def fake_ai_runner(**kwargs: object) -> SimpleNamespace:
        # Attempt to cite an invented evidence_id ("ev-999") plus real ones
        payload = {
            "sections": {
                "state_of_the_art": [
                    {"evidence_id": "ev-1", "statement": "Workspace literature measured kLa of 0.045 s^-1."},
                    {"evidence_id": "ev-999", "statement": "Invented claim that must be dropped."},
                ],
                "energy": [
                    {"evidence_id": "ev-2", "statement": "Abstract reports ~0.8 kWh/kg specific energy.", "uncertainty": "abstract only"},
                ],
                "who_has_tried_it": [
                    {"evidence_id": "ev-3", "statement": "OA paper demonstrated continuous degassing."},
                    {"evidence_id": "ev-4", "statement": "Vendor claims 30% lower pressure drop."},
                ],
            }
        }
        return SimpleNamespace(status="succeeded", ai_job_id="ai-job-467-1", output_text=json.dumps(payload))

    submitted = research_jobs.submit_job(
        ws1,
        "kLa",
        thread_id="thread-467",
        paper_searcher=fake_paper_search,
        pdf_reader=fake_pdf_read,
        ai_runner=fake_ai_runner,
    )
    assert submitted.status == "queued"
    assert submitted.thread_id == "thread-467"
    research_jobs.wait_for_job(submitted.job_id)

    detail = research_jobs.get_job(ws1, submitted.job_id)
    assert detail.status == "completed"
    assert detail.ai_job_id == "ai-job-467-1"
    assert detail.brief is not None
    assert detail.brief.advisory is True
    assert len(detail.brief.sections) == 7
    sec_map = {s.key: s for s in detail.brief.sections}
    assert set(sec_map.keys()) == {
        "state_of_the_art", "energy", "cost", "maturity", "who_has_tried_it", "open_gap", "adjacent_fields",
    }

    # Invented evidence_id dropped; workspace entry is an excerpt, not a source-body read.
    assert len(sec_map["state_of_the_art"].items) == 1
    assert sec_map["state_of_the_art"].items[0].evidence_basis == "stored_claim"
    assert sec_map["state_of_the_art"].items[0].retrieved_scope == "stored_claim"
    assert sec_map["state_of_the_art"].status == "unavailable"

    # Metadata-only paper NEVER labelled full_text
    assert sec_map["energy"].items[0].evidence_basis == "abstract_only"
    assert sec_map["energy"].items[0].retrieved_scope == "metadata_abstract"
    assert sec_map["energy"].status == "unavailable"

    # A successful bounded PDF read of only two pages is page evidence, not full text.
    tried_by_ev = {item.evidence_id: item for item in sec_map["who_has_tried_it"].items}
    assert tried_by_ev["ev-3"].evidence_basis == "partial_text"
    assert tried_by_ev["ev-3"].retrieved_scope == "page"
    assert tried_by_ev["ev-3"].locator == "pp. 1, 2"
    assert tried_by_ev["ev-3"].truncated is True
    assert tried_by_ev["ev-4"].evidence_basis == "abstract_only"
    assert tried_by_ev["ev-4"].retrieved_scope == "metadata_abstract"
    assert next(record for record in detail.evidence_records if record.evidence_id == "ev-4").retrieval_method == "public_paper_search"
    assert tried_by_ev["ev-4"].company_name == "Acme Separations"
    assert sec_map["who_has_tried_it"].status == "unavailable"

    # Unsupported sections explicitly marked unavailable
    assert sec_map["cost"].status == "unavailable"
    assert sec_map["cost"].items == []
    assert sec_map["adjacent_fields"].status == "unavailable"

    # Source errors preserved
    assert "public:semantic_scholar" in detail.source_errors
    assert any("semantic_scholar" in limit for limit in detail.coverage_limits)
    assert any("PDF doi:10.1000/oa-pdf" in limit for limit in detail.coverage_limits)

    # No accepted literature entries created automatically
    lit_page = list_literature_sources(ws1)
    for item in lit_page.items:
        for entry in item.entries:
            assert entry.status != "accepted"

    # Cross-workspace isolation
    assert research_jobs.list_jobs(ws2).total == 0
    try:
        research_jobs.get_job(ws2, submitted.job_id)
        raise AssertionError("Cross-workspace get_job must fail")
    except research_jobs.ResearchJobError as exc:
        assert exc.status_code == 404


def test_restart_recovery_notices_idempotence_and_activity_window() -> None:
    ws = _workspace("Recovery WS")
    now = datetime.now(UTC)
    old_iso = (now - timedelta(hours=48)).isoformat().replace("+00:00", "Z")

    # Persist 3 raw records simulating pre-restart state:
    # 1. running (must become interrupted, never replayed)
    # 2. completed without notice_created_at (crash before notice -> reconciled once)
    # 3. queued untouched (may dispatch)
    ws_dir = research_jobs._workspace_dir(ws)
    ws_dir.mkdir(parents=True, exist_ok=True)

    research_jobs._atomic_write_json(
        ws_dir / "res-running1.json",
        {
            "version": 1, "job_id": "res-running1", "workspace_id": ws, "thread_id": "t-1",
            "question": "In-flight external search", "status": "running", "include_public_search": True,
            "created_at": old_iso, "started_at": old_iso, "ended_at": None,
            "notice_created_at": None, "notice_acknowledged_at": None, "ai_job_id": None, "error": None,
        },
    )
    research_jobs._atomic_write_json(
        ws_dir / "res-crashednotice.json",
        {
            "version": 1, "job_id": "res-crashednotice", "workspace_id": ws, "thread_id": "t-1",
            "question": "Finished before notice write", "status": "completed", "include_public_search": False,
            "created_at": old_iso, "started_at": old_iso, "ended_at": old_iso,
            "notice_created_at": None, "notice_acknowledged_at": None, "ai_job_id": "ai-old", "error": None,
            "evidence_records": [], "brief": None,
        },
    )
    research_jobs._atomic_write_json(
        ws_dir / "res-queued1.json",
        {
            "version": 1, "job_id": "res-queued1", "workspace_id": ws, "thread_id": "t-1",
            "question": "Untouched queued question", "status": "queued", "include_public_search": False,
            "created_at": now.isoformat().replace("+00:00", "Z"), "started_at": None, "ended_at": None,
            "notice_created_at": None, "notice_acknowledged_at": None, "ai_job_id": None, "error": None,
        },
    )

    stats = research_jobs.recover_interrupted(dispatch_queued=False)
    assert stats == {"interrupted": 1, "dispatched": 0, "reconciled_notices": 1}

    # Repeated recovery cannot duplicate notices or change interrupted state
    stats2 = research_jobs.recover_interrupted(dispatch_queued=False)
    assert stats2 == {"interrupted": 0, "dispatched": 0, "reconciled_notices": 0}

    running_after = research_jobs.get_job(ws, "res-running1")
    assert running_after.status == "interrupted"
    assert running_after.notice_created_at is not None
    assert running_after.error is not None

    listing = research_jobs.list_jobs(ws)
    assert listing.total == 3
    assert listing.unacknowledged_count == 2  # res-running1 + res-crashednotice (48h old still reachable!)

    # Acknowledge one notice: idempotent and never deletes the job
    ack1 = research_jobs.acknowledge_notice(ws, "res-crashednotice")
    assert ack1.already_acknowledged is False
    ack2 = research_jobs.acknowledge_notice(ws, "res-crashednotice")
    assert ack2.already_acknowledged is True
    assert research_jobs.get_job(ws, "res-crashednotice").acknowledged is True
    assert research_jobs.list_jobs(ws).unacknowledged_count == 1

    # Activity shows recent queued/interrupted work, while 48h-old completed job stays in Ricerche
    act = activity.read(now=now)
    act_keys = {row.key for row in act.rows}
    assert "research:res-queued1" in act_keys
    assert "research:res-crashednotice" not in act_keys


def test_real_run_ai_task_ledger_and_paid_denial_and_http_routes() -> None:
    ws = _workspace("Gates WS")

    # 1. Default route (fake/auto) uses real run_ai_task and creates an ai_jobs ledger row
    job_ok = research_jobs.submit_job(
        ws,
        "heat exchanger fouling mitigation",
        include_public_search=False,
        ai_runner=run_ai_task,
    )
    research_jobs.wait_for_job(job_ok.job_id)
    done = research_jobs.get_job(ws, job_ok.job_id)
    assert done.status == "completed"
    assert done.ai_job_id is not None
    with open_sqlite_connection() as conn:
        row = conn.execute("SELECT id, task_kind, status FROM ai_jobs WHERE id = ?", (done.ai_job_id,)).fetchone()
    assert row is not None
    assert row["task_kind"] == "research_brief"

    # 2. Denied paid / external route fails visibly without unauthorized call
    def fake_denied_paid(**_kwargs: object) -> SimpleNamespace:
        return SimpleNamespace(
            status="blocked",
            ai_job_id="ai-denied-1",
            blocked_reason="paid_ai_disabled",
            error_message="Paid AI is disabled by default",
        )

    job_denied = research_jobs.submit_job(
        ws,
        "membrane module cost comparison",
        include_public_search=False,
        route_class="paid_cloud",
        ai_runner=fake_denied_paid,
    )
    research_jobs.wait_for_job(job_denied.job_id)
    failed = research_jobs.get_job(ws, job_denied.job_id)
    assert failed.status == "failed"
    assert failed.error is not None and "paid_ai_disabled" in failed.error
    assert failed.notice_created_at is not None

    # 3. HTTP routes + pagination
    client = TestClient(app)
    res_list = client.get(f"/workspaces/{ws}/research-jobs", params={"limit": 1, "offset": 0})
    assert res_list.status_code == 200
    body = res_list.json()
    assert body["total"] == 2
    assert body["has_more"] is True
    assert body["unacknowledged_count"] == 2

    res_ack = client.post(f"/workspaces/{ws}/research-jobs/{job_ok.job_id}/acknowledge")
    assert res_ack.status_code == 200
    assert res_ack.json()["already_acknowledged"] is False


def test_pdf_reader_inherited_shape_requires_all_pages_for_full_text() -> None:
    def search(_question: str, **_kwargs: object) -> dict[str, object]:
        return {"count": 1, "papers": [{"title": "Pilot", "doi": "10.1000/pilot",
                "oa_pdf_url": "https://example.org/pilot.pdf", "abstract": "Pilot abstract"}]}

    records, errors, limits = research_jobs._gather_evidence(
        "workspace", "pilot membrane", thread_id=None, include_public_search=True,
        literature_searcher=lambda _ws, _q: [], paper_searcher=search,
        pdf_reader=lambda doi, *, pages: {
            "status": "succeeded", "doi": doi, "pdf_url": "https://example.org/pilot.pdf",
            "page_count": 2, "returned_pages": [1, 2],
            "excerpts": [{"page": 1, "text": "First page"}, {"page": 2, "text": "Second page"}],
        },
    )
    assert not errors and not limits
    assert records[0].retrieved_scope == "full_text"
    assert records[0].evidence_basis == "full_text"
    assert records[0].locator == "pp. 1, 2"
    assert records[0].excerpt == "First page Second page"

    partial, _, partial_limits = research_jobs._gather_evidence(
        "workspace", "pilot membrane", thread_id=None, include_public_search=True,
        literature_searcher=lambda _ws, _q: [], paper_searcher=search,
        pdf_reader=lambda doi, *, pages: {
            "status": "succeeded", "doi": doi, "page_count": 2,
            "returned_pages": [1, 2], "excerpts": [{"page": 1, "text": "Only first page"}],
        },
    )
    assert partial[0].retrieved_scope == "page"
    assert partial[0].evidence_basis == "partial_text"
    assert partial_limits


def test_model_statement_cannot_turn_source_identity_into_support() -> None:
    title_only = research_jobs.EvidenceRecord(
        evidence_id="ev-1", source_id="literature_source:1", title="Transfer study",
        retrieved_scope="metadata_only", retrieval_method="workspace_literature_metadata",
        evidence_basis="metadata_only",
    )
    excerpt = title_only.model_copy(update={
        "evidence_id": "ev-2", "source_id": "literature_source:2",
        "excerpt": "The pilot measured 2 kWh per kg.",
    })
    proposal = json.dumps({"sections": {
        "energy": [
            {"evidence_id": "ev-1", "statement": "The pilot measured 99 kWh per kg."},
            {"evidence_id": "ev-2", "statement": "The pilot measured 99 kWh per kg."},
        ],
    }})
    brief = research_jobs._build_brief("pilot energy", [title_only, excerpt], proposal, {}, [])
    energy = next(section for section in brief.sections if section.key == "energy")
    assert energy.status == "unavailable"
    assert [item.evidence_id for item in energy.items] == ["ev-2"]
    assert energy.items[0].statement == "The pilot measured 2 kWh per kg."
    assert "99" not in json.dumps(brief.model_dump())
    assert "verificare" in energy.summary

    wrong_section = research_jobs._build_brief(
        "reactor energy", [excerpt], json.dumps({"sections": {
            "energy": [{"evidence_id": "ev-2", "statement": "The reactor was painted blue"}],
        }}), {}, [],
    )
    energy = next(section for section in wrong_section.sections if section.key == "energy")
    assert energy.status == "unavailable"
    assert energy.items[0].statement == "The pilot measured 2 kWh per kg."
    assert all(section.status != "supported" for section in wrong_section.sections)

    empty = research_jobs._build_brief("pilot energy", [title_only], proposal, {}, [])
    assert all(section.status == "unavailable" for section in empty.sections)


def test_persisted_legacy_brief_is_not_presented_as_supported_abstract() -> None:
    old = research_jobs.EvidenceRecord(
        evidence_id="ev-1", source_id="literature_source:1", title="Pilot",
        retrieved_scope="metadata_abstract", retrieval_method="workspace_literature_entry",
        evidence_basis="abstract_only", excerpt="Stored claim.",
    )
    brief = research_jobs._build_brief(
        "pilot", [old], json.dumps({"sections": {"energy": [{"evidence_id": "ev-1"}]}}), {}, [],
    )
    section = next(s for s in brief.sections if s.key == "energy")
    section.status = "supported"
    detail = research_jobs._to_detail({
        "job_id": "job-1", "workspace_id": "workspace", "question": "pilot", "status": "completed",
        "evidence_records": [old.model_dump()], "brief": brief.model_dump(),
    })
    assert detail.evidence_records[0].retrieved_scope == "stored_claim"
    assert detail.evidence_records[0].evidence_basis == "stored_claim"
    shown = next(s for s in detail.brief.sections if s.key == "energy")
    assert shown.status == "unavailable"
    assert shown.items[0].evidence_basis == "stored_claim"
    assert shown.items[0].uncertainty


@pytest.mark.parametrize(("url", "expected_ref"), [
    (None, None),
    ("https://example.org/pilot", "https://example.org/pilot"),
])
def test_saved_public_invalid_doi_uses_only_traceable_locator(
    url: str | None, expected_ref: str | None,
) -> None:
    ws = _workspace("Saved Public Locator")
    job_id = "res-saved-public"
    evidence = {
        "evidence_id": "ev-1", "source_id": "doi:not-a-doi", "title": "Pilot",
        "url": url, "retrieved_scope": "metadata_abstract",
        "retrieval_method": "public_paper_search", "evidence_basis": "abstract_only",
        "excerpt": "A pilot claim.",
    }
    saved_item = {
        "statement": "Unsupported claim", "evidence_id": "ev-1", "source_title": "Pilot",
        "source_ref": "doi:not-a-doi", "retrieved_scope": "metadata_abstract",
        "retrieval_method": "public_paper_search", "evidence_basis": "abstract_only",
    }
    record = {
        "job_id": job_id, "workspace_id": ws, "question": "pilot", "status": "completed",
        "evidence_records": [evidence], "brief": {"sections": [{
            "key": "energy", "title": "Energia", "status": "supported",
            "summary": "Saved summary", "items": [saved_item],
        }]},
    }
    path = research_jobs._job_path(ws, job_id)
    research_jobs._atomic_write_json(path, record)

    detail = research_jobs.get_job(ws, job_id)
    items = detail.brief.sections[0].items
    if expected_ref is None:
        assert detail.evidence_records == []
        assert items == []
        assert "public:legacy_missing_source" in detail.source_errors
        assert any("no traceable source reference" in limit for limit in detail.coverage_limits)
    else:
        assert len(detail.evidence_records) == 1
        assert detail.evidence_records[0].source_id == expected_ref
        assert items[0].source_ref == expected_ref
        assert "public:legacy_missing_source" not in detail.source_errors
    assert detail.brief.sections[0].status == "unavailable"
    assert research_jobs._read_json(path) == record


def test_saved_public_provider_id_remains_traceable() -> None:
    evidence = research_jobs.EvidenceRecord(
        evidence_id="ev-1", source_id="openalex:W12345", title="Pilot",
        url=None, retrieved_scope="metadata_abstract", retrieval_method="public_paper_search",
        evidence_basis="abstract_only", excerpt="A pilot claim.",
    )
    detail = research_jobs._to_detail({
        "job_id": "res-provider", "workspace_id": "workspace", "question": "pilot",
        "status": "completed", "evidence_records": [evidence.model_dump()],
    })
    assert detail.evidence_records[0].source_id == "openalex:W12345"
    assert detail.source_errors == {}


@pytest.mark.parametrize(("method", "scope", "old_basis", "expected_scope", "expected_basis"), [
    ("workspace_literature_entry", "full_text", "full_text", "stored_claim", "stored_claim"),
    ("workspace_literature_entry", "page", "company_claim", "stored_claim", "stored_claim"),
    ("workspace_literature_entry", "metadata_abstract", "company_claim", "stored_claim", "stored_claim"),
    ("workspace_vendor_claim", "page", "company_claim", "stored_claim", "stored_claim"),
    ("public_paper_search", "full_text", "full_text", "metadata_abstract", "abstract_only"),
])
def test_legacy_read_uses_evidence_excerpt_and_method_not_saved_brief(
    method: str, scope: str, old_basis: str, expected_scope: str, expected_basis: str,
) -> None:
    ws = _workspace("Legacy Research")
    job_id = "res-legacy"
    excerpt = "The pilot measured 2 kWh per kg."
    source_id = "doi:10.1000/pilot" if method == "public_paper_search" else "literature_source:1"
    evidence = {
        "evidence_id": "ev-1", "source_id": source_id, "title": "Pilot source",
        "url": None, "locator": "p. 4", "retrieved_scope": scope,
        "retrieval_method": method, "evidence_basis": old_basis,
        "company_name": "Example Vendor", "excerpt": excerpt, "truncated": True,
    }
    saved_item = {
        "statement": "The pilot measured 99 kWh per kg.", "evidence_id": "ev-1",
        "source_title": "Wrong source", "source_ref": "https://wrong.example.org",
        "locator": "p. 99", "retrieved_scope": scope, "retrieval_method": method,
        "evidence_basis": old_basis, "company_name": "Wrong Vendor", "truncated": False,
    }
    record = {
        "job_id": job_id, "workspace_id": ws, "question": "pilot energy", "status": "completed",
        "evidence_records": [evidence], "brief": {"sections": [{
            "key": "energy", "title": "Energia", "status": "supported",
            "summary": "Verified: 99 kWh per kg", "items": [saved_item],
        }]},
    }
    path = research_jobs._job_path(ws, job_id)
    research_jobs._atomic_write_json(path, record)

    detail = research_jobs.get_job(ws, job_id)
    source = detail.evidence_records[0]
    item = detail.brief.sections[0].items[0]
    assert (source.retrieved_scope, source.evidence_basis) == (expected_scope, expected_basis)
    assert item.statement == excerpt
    assert (item.retrieved_scope, item.evidence_basis) == (expected_scope, expected_basis)
    assert (item.source_title, item.source_ref, item.locator) == ("Pilot source", source_id, "p. 4")
    assert item.company_name == "Example Vendor" and item.truncated is True
    assert detail.brief.sections[0].status == "unavailable"
    assert "99" not in json.dumps(detail.brief.model_dump())
    assert research_jobs._read_json(path) == record


def test_legacy_read_drops_candidates_without_matching_retrieved_excerpt() -> None:
    evidence = {
        "evidence_id": "ev-1", "source_id": "literature_source:1", "title": "Title only",
        "retrieved_scope": "full_text", "retrieval_method": "workspace_literature_entry",
        "evidence_basis": "full_text", "excerpt": None,
    }
    item = {
        "statement": "Unsupported 99 kWh per kg", "evidence_id": "ev-1",
        "source_title": "Title only", "source_ref": "literature_source:1",
        "retrieved_scope": "full_text", "retrieval_method": "workspace_literature_entry",
        "evidence_basis": "full_text",
    }
    missing = {**item, "evidence_id": "ev-missing"}
    citation = {**evidence, "evidence_id": "ev-2", "retrieval_method": "workspace_literature_metadata",
                "retrieved_scope": "metadata_abstract", "evidence_basis": "abstract_only", "excerpt": "Pilot citation."}
    citation_item = {**item, "evidence_id": "ev-2", "statement": "Unsupported citation claim"}
    detail = research_jobs._to_detail({
        "job_id": "res-legacy", "workspace_id": "workspace", "question": "energy", "status": "completed",
        "evidence_records": [evidence, citation], "brief": {"sections": [{
            "key": "energy", "title": "Energia", "status": "supported",
            "summary": "Verified", "items": [item, missing, citation_item],
        }]},
    })
    assert detail.evidence_records[0].retrieved_scope == "metadata_only"
    assert detail.evidence_records[0].evidence_basis == "metadata_only"
    assert detail.evidence_records[1].retrieved_scope == "metadata_only"
    assert detail.brief.sections[0].items == []
    assert detail.brief.sections[0].status == "unavailable"


def test_pdf_evidence_uses_retrieved_url_and_partial_basis() -> None:
    records, _, limits = research_jobs._gather_evidence(
        "workspace", "pilot", thread_id=None, include_public_search=True,
        literature_searcher=lambda _ws, _q: [],
        paper_searcher=lambda _q, **_kw: {"papers": [{
            "title": "Pilot", "doi": "10.1000/pilot", "oa_pdf_url": "https://example.org/landing",
            "abstract": "Pilot abstract",
        }]},
        pdf_reader=lambda _doi, *, pages: {
            "status": "succeeded", "pdf_url": "https://example.org/retrieved.pdf",
            "page_count": 9, "returned_pages": [1],
            "excerpts": [{"page": 1, "text": "The pilot measured 2 kWh per kg."}],
        },
    )
    assert records[0].url == "https://example.org/retrieved.pdf"
    assert records[0].retrieved_scope == "page"
    assert records[0].evidence_basis == "partial_text"
    assert records[0].locator == "pp. 1"
    assert limits


def test_workspace_literature_failure_reports_coverage_limit() -> None:
    def fail(_workspace: str, _question: str) -> list[object]:
        raise RuntimeError("index unavailable")

    records, errors, limits = research_jobs._gather_evidence(
        "workspace", "pilot", thread_id=None, include_public_search=False,
        literature_searcher=fail,
    )
    assert records == []
    assert errors["workspace_literature"] == "index unavailable"
    assert any("index unavailable" in limit for limit in limits)


def test_early_acknowledgement_is_rejected_and_terminal_notice_survives() -> None:
    ws = _workspace("Notice Timing")
    job = research_jobs.submit_job(ws, "membrane performance", include_public_search=False, dispatch=False)
    with pytest.raises(HTTPException) as exc:
        research_routes.acknowledge_research_job_notice(ws, job.job_id)
    assert exc.value.status_code == 409
    assert exc.value.detail["code"] == "notice_not_ready"
    assert research_jobs.get_job(ws, job.job_id).notice_acknowledged_at is None
    path = research_jobs._job_path(ws, job.job_id)
    running = research_jobs._read_json(path)
    assert running is not None
    running["status"] = "running"
    research_jobs._atomic_write_json(path, running)
    with pytest.raises(HTTPException) as exc:
        research_routes.acknowledge_research_job_notice(ws, job.job_id)
    assert exc.value.status_code == 409
    running["status"] = "queued"
    research_jobs._atomic_write_json(path, running)
    research_jobs._execute_job(ws, job.job_id, literature_searcher=lambda _ws, _q: [],
                               ai_runner=lambda **_kw: SimpleNamespace(status="succeeded", output_text="{}"))
    listing = research_jobs.list_jobs(ws)
    assert listing.unacknowledged_count == 1
    assert listing.unacknowledged_notices[0].job_id == job.job_id
    research_routes.acknowledge_research_job_notice(ws, job.job_id)
    assert research_jobs.list_jobs(ws).unacknowledged_count == 0


@pytest.mark.parametrize("question", [
    "Compare token=example-secret in /private/project/report.pdf",
    "Review sk-abcdefghijklmnopqrstuvwxyz0123456789",
    "Summarize C:\\private\\project\\report.pdf",
    "Review ~/private/report.pdf",
    "Review https://private.example.org/report",
])
def test_sensitive_question_rejected_without_persistence_or_echo(question: str) -> None:
    ws = _workspace("Question Safety")
    with pytest.raises(HTTPException) as exc:
        research_routes.submit_research_job(ws, research_jobs.ResearchJobSubmitRequest(
            question=question, include_public_search=False))
    assert exc.value.status_code == 422
    assert exc.value.detail["code"] == "unsafe_question"
    assert question not in json.dumps(exc.value.detail)
    assert research_jobs.list_jobs(ws).total == 0
    assert question not in json.dumps(research_jobs.list_jobs(ws).model_dump())
    assert not list(research_jobs._workspace_dir(ws).glob("*.json"))


def test_outstanding_capacity_counts_running_and_queued_jobs() -> None:
    ws = _workspace("Queue Capacity")
    release = threading.Event()
    started = threading.Event()
    calls = 0
    calls_lock = threading.Lock()

    def blocked_runner(**_kwargs: object) -> SimpleNamespace:
        nonlocal calls
        with calls_lock:
            calls += 1
            if calls == research_jobs._MAX_WORKERS:
                started.set()
        assert release.wait(10)
        return SimpleNamespace(status="succeeded", output_text="{}")

    created = []
    try:
        for i in range(research_jobs._MAX_OUTSTANDING):
            created.append(research_jobs.submit_job(
                ws, f"research question {i}", include_public_search=False,
                literature_searcher=lambda _ws, _q: [], ai_runner=blocked_runner))
        assert started.wait(5)
        assert research_jobs.list_jobs(ws).total == research_jobs._MAX_OUTSTANDING
        assert {j.status for j in research_jobs.list_jobs(ws).items} == {"running", "queued"}
        with pytest.raises(research_jobs.ResearchJobError) as exc:
            research_jobs.submit_job(ws, "one more question", dispatch=False)
        assert exc.value.code == "research_capacity_reached"
        assert exc.value.status_code == 429
        with pytest.raises(HTTPException) as routed:
            research_routes.submit_research_job(
                ws, research_jobs.ResearchJobSubmitRequest(question="another question", include_public_search=False))
        assert routed.value.status_code == 429
        assert routed.value.detail["code"] == "research_capacity_reached"
        assert research_jobs.list_jobs(ws).total == research_jobs._MAX_OUTSTANDING
    finally:
        release.set()
        for job in created:
            research_jobs.wait_for_job(job.job_id)

    replacement = research_jobs.submit_job(ws, "replacement question", dispatch=False)
    assert replacement.status == "queued"
    assert research_jobs.list_jobs(ws).total == research_jobs._MAX_OUTSTANDING + 1


def test_recovery_dispatches_bounded_persisted_queue(monkeypatch: pytest.MonkeyPatch) -> None:
    ws = _workspace("Recovered Queue")
    jobs = [research_jobs.submit_job(ws, f"queued research {i}", include_public_search=False,
                                     dispatch=False) for i in range(research_jobs._MAX_OUTSTANDING)]
    monkeypatch.setattr(research_jobs, "search_literature_sources", lambda _ws, _q: [])
    monkeypatch.setattr(research_jobs, "run_ai_task", lambda **_kw: SimpleNamespace(
        status="succeeded", output_text="{}"))

    stats = research_jobs.recover_interrupted()
    assert stats["dispatched"] == research_jobs._MAX_OUTSTANDING
    for job in jobs:
        research_jobs.wait_for_job(job.job_id)
        assert research_jobs.get_job(ws, job.job_id).status == "completed"
    assert research_jobs.recover_interrupted()["dispatched"] == 0
    assert research_jobs.list_jobs(ws).unacknowledged_count == research_jobs._MAX_OUTSTANDING


def test_recovery_drains_legacy_queue_beyond_current_capacity(monkeypatch: pytest.MonkeyPatch) -> None:
    ws = _workspace("Legacy Queue")
    first = research_jobs.submit_job(ws, "legacy research", include_public_search=False, dispatch=False)
    template = research_jobs._read_json(research_jobs._job_path(ws, first.job_id))
    assert template is not None
    job_ids = [first.job_id]
    for index in range(research_jobs._MAX_OUTSTANDING + 2):
        record = dict(template, job_id=f"res-legacy-{index}", question=f"legacy research {index}")
        research_jobs._atomic_write_json(research_jobs._job_path(ws, record["job_id"]), record)
        job_ids.append(record["job_id"])
    uncertain = dict(template, job_id="res-uncertain", status="running", started_at=research_jobs._now())
    research_jobs._atomic_write_json(research_jobs._job_path(ws, uncertain["job_id"]), uncertain)

    started = threading.Event()
    release = threading.Event()
    calls: list[str] = []

    def blocked_runner(**kwargs: object) -> SimpleNamespace:
        calls.append(str(kwargs["user_prompt"]))
        started.set()
        assert release.wait(5)
        return SimpleNamespace(status="succeeded", output_text="{}")

    monkeypatch.setattr(research_jobs, "search_literature_sources", lambda _ws, _q: [])
    monkeypatch.setattr(research_jobs, "run_ai_task", blocked_runner)
    try:
        stats = research_jobs.recover_interrupted()
        assert stats["interrupted"] == 1
        assert stats["dispatched"] == research_jobs._MAX_OUTSTANDING
        assert started.wait(5)
        assert sum(not future.done() for future in research_jobs._futures.values()) <= research_jobs._MAX_OUTSTANDING
        assert research_jobs.get_job(ws, uncertain["job_id"]).status == "interrupted"
        assert len([job_id for job_id in job_ids if research_jobs.get_job(ws, job_id).status == "queued"]) >= 2
    finally:
        release.set()

    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        if all(research_jobs.get_job(ws, job_id).status == "completed" for job_id in job_ids):
            break
        time.sleep(0.01)
    assert all(research_jobs.get_job(ws, job_id).status == "completed" for job_id in job_ids)
    assert len(calls) == len(job_ids)
    assert research_jobs.get_job(ws, uncertain["job_id"]).status == "interrupted"


def test_local_research_job_opts_out_of_prompt_cache() -> None:
    ws = _workspace("Research Cache Opt Out")
    seen: list[dict[str, object]] = []

    def capture_runner(**kwargs: object) -> SimpleNamespace:
        meta = kwargs.get("metadata")
        seen.append(dict(meta) if isinstance(meta, dict) else {})
        return SimpleNamespace(status="succeeded", output_text="{}")

    local_job = research_jobs.submit_job(
        ws, "local cache opt out question", include_public_search=False, route_class="local:llamacpp", dispatch=False
    )
    research_jobs._execute_job(
        ws, local_job.job_id, literature_searcher=lambda _ws, _q: [], ai_runner=capture_runner
    )
    non_local_job = research_jobs.submit_job(
        ws, "non local research question", include_public_search=False, route_class="auto", dispatch=False
    )
    research_jobs._execute_job(
        ws, non_local_job.job_id, literature_searcher=lambda _ws, _q: [], ai_runner=capture_runner
    )
    assert len(seen) == 2
    assert seen[0]["cache_prompt"] is False
    assert seen[0]["reasoning_effort"] == "none"
    assert "cache_prompt" not in seen[1]

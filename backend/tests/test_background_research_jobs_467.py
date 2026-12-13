"""Offline tests for Spec 467 (BACKGROUND-RESEARCH-JOBS-1)."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

from fastapi.testclient import TestClient

from app.core.database import initialize_database, open_sqlite_connection
from app.main import app
from app.modules.ai.execution import run_ai_task
from app.modules.coding import activity
from app.modules.memory import research_jobs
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


def test_workspace_entry_without_source_body_is_abstract_only() -> None:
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
    assert records[0].retrieved_scope == "metadata_abstract"
    assert records[0].evidence_basis == "abstract_only"


def test_workspace_vendor_without_retrieved_page_is_abstract_only() -> None:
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
        assert record.retrieved_scope == "metadata_abstract"
        assert record.retrieval_method == "workspace_literature_entry"
        assert record.evidence_basis == "abstract_only"
    assert {record.company_name for record in records} == {"Example Vendor", None}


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
            "source_errors": {"semantic_scholar": "HTTP 429 rate limited"},
        }

    def fake_pdf_read(url: str) -> dict[str, object]:
        assert url == "https://example.org/oa-degassing.pdf"
        return {
            "text": "Full text section 3: Continuous degassing reduced dissolved oxygen below 140% saturation.",
            "pages": 8,
            "truncated": True,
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
    assert sec_map["state_of_the_art"].items[0].evidence_basis == "abstract_only"
    assert sec_map["state_of_the_art"].items[0].retrieved_scope == "metadata_abstract"

    # Metadata-only paper NEVER labelled full_text
    assert sec_map["energy"].items[0].evidence_basis == "abstract_only"
    assert sec_map["energy"].items[0].retrieved_scope == "metadata_abstract"

    # OA PDF read is full_text; a company search hit remains metadata only.
    tried_by_ev = {item.evidence_id: item for item in sec_map["who_has_tried_it"].items}
    assert tried_by_ev["ev-3"].evidence_basis == "full_text"
    assert tried_by_ev["ev-3"].truncated is True
    assert tried_by_ev["ev-4"].evidence_basis == "abstract_only"
    assert tried_by_ev["ev-4"].retrieved_scope == "metadata_abstract"
    assert next(record for record in detail.evidence_records if record.evidence_id == "ev-4").retrieval_method == "public_paper_search"
    assert tried_by_ev["ev-4"].company_name == "Acme Separations"

    # Unsupported sections explicitly marked unavailable
    assert sec_map["cost"].status == "unavailable"
    assert sec_map["cost"].items == []
    assert sec_map["adjacent_fields"].status == "unavailable"

    # Source errors preserved
    assert "public:semantic_scholar" in detail.source_errors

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

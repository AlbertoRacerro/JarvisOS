"""Bounded offline regression tests for traceable research evidence."""

from __future__ import annotations

import copy
from types import SimpleNamespace

import pytest

from app.modules.agents.hermes import paper_search_tool
from app.modules.memory import research_jobs


def test_long_untruncated_abstract_marks_display_only_cut() -> None:
    records, errors, _ = research_jobs._gather_evidence(
        "workspace", "public question", thread_id=None, include_public_search=True,
        literature_searcher=lambda _ws, _q: [],
        paper_searcher=lambda _q, **_kw: {"papers": [{
            "title": "Long abstract", "doi": "10.1000/long-abstract", "abstract": "A" * 500,
        }]},
    )
    assert not errors
    assert records[0].truncated is False
    proposed = '{"sections": {"energy": [{"evidence_id": "ev-1"}]}}'
    brief = research_jobs._build_brief("public question", records, proposed, {}, [])
    assert brief.sections[1].items[0].truncated is True
    assert len(brief.sections[1].items[0].statement) == 360
    fallback = research_jobs._build_brief("public question", records, "", {}, [])
    assert fallback.sections[0].items[0].truncated is True
    assert len(fallback.sections[0].items[0].statement) == 320
    saved = {
        "job_id": "res-old", "workspace_id": "workspace", "question": "public question", "status": "completed",
        "evidence_records": [records[0].model_dump()], "brief": brief.model_dump(),
    }
    detail = research_jobs._to_detail(saved)
    assert detail.evidence_records[0].truncated is False
    assert detail.brief is not None
    assert detail.brief.sections[1].items[0].truncated is True


def test_long_stored_claim_marks_evidence_and_legacy_boundary() -> None:
    records, _, _ = research_jobs._gather_evidence(
        "workspace", "claim", thread_id=None, include_public_search=False,
        literature_searcher=lambda _ws, _q: [SimpleNamespace(
            id="source-1", title="Stored source", source_kind="paper",
            entries=[SimpleNamespace(statement="B" * 1000)],
        )],
    )
    assert len(records[0].excerpt or "") == 900
    assert records[0].truncated is True
    legacy = records[0].model_dump()
    legacy["truncated"] = False
    brief = research_jobs._build_brief("claim", [records[0]], "", {}, [])
    detail = research_jobs._to_detail({
        "job_id": "res-old", "workspace_id": "workspace", "question": "claim", "status": "completed",
        "evidence_records": [legacy], "brief": brief.model_dump(),
    })
    assert detail.evidence_records[0].truncated is True
    assert detail.brief is not None
    assert detail.brief.sections[0].items[0].truncated is True


@pytest.mark.parametrize(("fallback", "expected"), [
    ({"url": "https://example.org/study"}, "https://example.org/study"),
    ({"source_id": "openalex:W12345678"}, "openalex:W12345678"),
    ({"url": "https://[bad"}, None),
    ({"source_id": "https://doi.org/10.invalid/study"}, None),
    ({}, None),
])
def test_malformed_provider_doi_uses_verified_fallback_or_reports_omission(
    fallback: dict[str, str], expected: str | None,
) -> None:
    records, errors, limits = research_jobs._gather_evidence(
        "workspace", "public question", thread_id=None, include_public_search=True,
        literature_searcher=lambda _ws, _q: [],
        paper_searcher=lambda _q, **_kw: {"papers": [{
            "title": "Malformed DOI study", "doi": "not-a-doi", "abstract": "Reported result.", **fallback,
        }]},
    )
    if expected is None:
        assert records == []
        assert "public:missing_source" in errors
        assert any("without DOI, URL or verified provider ID" in item for item in limits)
    else:
        assert len(records) == 1
        assert records[0].source_id == expected
        assert records[0].truncated is False
        assert not errors


def test_prefixed_doi_is_normalized_before_citation() -> None:
    records, errors, _ = research_jobs._gather_evidence(
        "workspace", "public question", thread_id=None, include_public_search=True,
        literature_searcher=lambda _ws, _q: [],
        paper_searcher=lambda _q, **_kw: {"papers": [{
            "title": "Prefixed DOI", "doi": "https://doi.org/10.1000/prefixed", "abstract": "Result.",
        }]},
    )
    assert not errors
    assert records[0].source_id == "doi:10.1000/prefixed"


@pytest.mark.parametrize(("source", "payload", "expected"), [
    ("europe_pmc", {"resultList": {"result": [{
        "source": "MED", "id": "12345678", "title": "Public study", "abstractText": "Measured result.",
    }]}}, "europe_pmc:MED:12345678"),
    ("openalex", {"results": [{
        "id": "https://openalex.org/W12345678", "title": "Public study", "abstract": "Measured result.",
    }]}, "openalex:W12345678"),
    ("semantic_scholar", {"data": [{
        "paperId": "a" * 40, "title": "Public study", "abstract": "Measured result.",
    }]}, "semantic_scholar:" + "a" * 40),
    ("crossref", {"message": {"items": [{
        "URL": "https://doi.org/10.1000/example", "title": ["Public study"], "abstract": "Measured result.",
    }]}}, "https://doi.org/10.1000/example"),
])
def test_provider_reference_survives_to_research_evidence(
    monkeypatch: pytest.MonkeyPatch, source: str, payload: dict, expected: str,
) -> None:
    monkeypatch.setattr(paper_search_tool, "_safe_fetch_json", lambda _url, **_kw: payload)
    search = getattr(paper_search_tool, f"search_{source}")
    papers = search("public question")
    assert papers[0]["source_id"] == expected
    records, errors, _ = research_jobs._gather_evidence(
        "workspace", "public question", thread_id=None, include_public_search=True,
        literature_searcher=lambda _ws, _q: [],
        paper_searcher=lambda _q, **_kw: {"papers": papers},
    )
    assert not errors
    assert len(records) == 1
    assert records[0].source_id == expected
    assert records[0].evidence_basis == "abstract_only"


def test_unverified_provider_reference_is_omitted() -> None:
    records, errors, limits = research_jobs._gather_evidence(
        "workspace", "public question", thread_id=None, include_public_search=True,
        literature_searcher=lambda _ws, _q: [],
        paper_searcher=lambda _q, **_kw: {"papers": [{
            "title": "Untraceable", "abstract": "Unsupported claim.", "source_id": "paper:1",
        }]},
    )
    assert records == []
    assert "public:missing_source" in errors
    assert any("verified provider ID" in item for item in limits)


def test_truncated_abstract_is_marked_in_evidence_and_candidate(monkeypatch: pytest.MonkeyPatch) -> None:
    payload = {"results": [{
        "id": "https://openalex.org/W12345678", "title": "Long abstract",
        "abstract": "A" * (paper_search_tool.MAX_ABSTRACT_CHARS + 1),
    }]}
    monkeypatch.setattr(paper_search_tool, "_safe_fetch_json", lambda _url, **_kw: payload)
    papers = paper_search_tool.search_openalex("public question")
    assert papers[0]["abstract_truncated"] is True
    records, _, _ = research_jobs._gather_evidence(
        "workspace", "public question", thread_id=None, include_public_search=True,
        literature_searcher=lambda _ws, _q: [],
        paper_searcher=lambda _q, **_kw: {"papers": papers},
    )
    assert records[0].truncated is True
    detail = research_jobs._to_detail({
        "job_id": "res-1", "workspace_id": "workspace", "question": "public question", "status": "completed",
        "evidence_records": [records[0].model_dump()],
        "brief": {"sections": [{"key": "energy", "title": "Energia", "status": "supported",
                               "summary": "Unsupported", "items": [{"evidence_id": "ev-1", "statement": "Unsupported",
                               "source_title": "Long abstract", "source_ref": "openalex:W12345678",
                               "retrieved_scope": "metadata_abstract", "retrieval_method": "public_paper_search",
                               "evidence_basis": "abstract_only"}]}]},
    })
    assert detail.brief is not None
    assert detail.brief.sections[0].items[0].truncated is True


def test_legacy_untraceable_candidate_removed_without_rewriting_history() -> None:
    saved = {
        "job_id": "res-old", "workspace_id": "workspace", "question": "public question", "status": "completed",
        "evidence_records": [{"evidence_id": "ev-1", "source_id": "paper:1", "title": "Old result",
                              "retrieved_scope": "metadata_abstract", "retrieval_method": "public_paper_search",
                              "evidence_basis": "abstract_only", "excerpt": "Untraceable abstract."}],
        "brief": {"sections": [{"key": "energy", "title": "Energia", "status": "supported",
                               "summary": "Unsupported", "items": [{"evidence_id": "ev-1", "statement": "Unsupported",
                               "source_title": "Old result", "source_ref": "paper:1",
                               "retrieved_scope": "metadata_abstract", "retrieval_method": "public_paper_search",
                               "evidence_basis": "abstract_only"}]}]},
    }
    original = copy.deepcopy(saved)
    detail = research_jobs._to_detail(saved)
    assert detail.brief is not None
    assert detail.brief.sections[0].items == []
    assert detail.evidence_records[0].excerpt is None
    assert detail.evidence_records[0].error
    assert "public:legacy_missing_source" in detail.source_errors
    assert detail.coverage_limits
    assert saved == original


def test_legacy_truncation_inferred_from_adapter_boundary() -> None:
    excerpt = "A" * paper_search_tool.MAX_ABSTRACT_CHARS + "..."
    detail = research_jobs._to_detail({
        "job_id": "res-old", "workspace_id": "workspace", "question": "public question", "status": "completed",
        "evidence_records": [{"evidence_id": "ev-1", "source_id": "doi:10.1000/example",
                              "title": "Old abstract", "retrieved_scope": "metadata_abstract",
                              "retrieval_method": "public_paper_search", "evidence_basis": "abstract_only",
                              "excerpt": excerpt, "truncated": False}],
        "brief": {"sections": [{"key": "energy", "title": "Energia", "status": "supported",
                               "summary": "Unsupported", "items": [{"evidence_id": "ev-1", "statement": "Unsupported",
                               "source_title": "Old abstract", "source_ref": "doi:10.1000/example",
                               "retrieved_scope": "metadata_abstract", "retrieval_method": "public_paper_search",
                               "evidence_basis": "abstract_only"}]}]},
    })
    assert detail.evidence_records[0].truncated is True
    assert detail.brief is not None
    assert detail.brief.sections[0].items[0].truncated is True

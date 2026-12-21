"""Spec 498 D1.1 and D1.5 regression tests for coding pipeline state."""
from __future__ import annotations

import json

import pytest

from app.modules.coding.pipeline_state import (
    DevelopmentPipelineStateService,
    _parse_status_row,
    _review_stage,
)
from app.modules.coding.repository_truth import RepositoryTruthResult

REPOSITORY = "AlbertoRacerro/JarvisOS"
HEAD = "a" * 40
BASE = "b" * 40
MASTER = "c" * 40


def _truth(
    operation: str,
    payload: dict[str, object],
    *,
    sha: str | None = HEAD,
    partial: bool = False,
) -> RepositoryTruthResult:
    return RepositoryTruthResult(
        provider="github",
        repository=REPOSITORY,
        operation=operation,
        requested_ref=None,
        resolved_sha=sha,
        partial=partial,
        payload=payload,
        observed_at="2026-12-20T00:00:00+00:00",
    )


def _green_checks(*, extra_runs: list[dict[str, object]] | None = None) -> RepositoryTruthResult:
    runs: list[dict[str, object]] = [
        {
            "id": idx,
            "name": name,
            "status": "completed",
            "conclusion": "success",
            "head_sha": HEAD,
            "stale": False,
        }
        for idx, name in enumerate(("backend", "gen-check", "doc-paths", "leak-guard"), start=1)
    ]
    if extra_runs:
        runs.extend(extra_runs)
    return _truth("check_truth", {"check_runs": runs})


class _MultiPrTruth:
    def __init__(
        self,
        *,
        pr_number: int,
        pr_cell: str,
        master_status: str = "merged",
        merged: bool = True,
        comments: RepositoryTruthResult | None = None,
        checks: RepositoryTruthResult | None = None,
    ) -> None:
        self.pr_number = pr_number
        self.pr_cell = pr_cell
        self.master_status = master_status
        self.merged = merged
        self.comments = comments or _truth("pull_request_comments_truth", {"comments": []})
        self.checks = checks or _green_checks()

    def pull_request_truth(self, repository: str, pr_number: int) -> RepositoryTruthResult:
        assert repository == REPOSITORY and pr_number == self.pr_number
        return _truth(
            "pull_request_truth",
            {
                "number": pr_number,
                "state": "closed" if self.merged else "open",
                "draft": False,
                "merged": self.merged,
                "head_ref": "impl/492-freecad-named-parameters",
                "head_sha": HEAD,
                "base_ref": "master",
                "base_sha": BASE,
            },
            sha=HEAD,
        )

    def file_preview(self, repository: str, ref: str, path: str) -> RepositoryTruthResult:
        assert repository == REPOSITORY and path == "docs/specs/STATUS.md"
        status = self.master_status if ref == MASTER else "in_review"
        text = (
            "| Spec | Status | Implementation PR | Name | Depends on | Description |\n"
            "| --- | --- | --- | --- | --- | --- |\n"
            f"| 492 | {status} | {self.pr_cell} | FREECAD-PARAMS-1 | — | desc |\n"
        )
        return _truth("file_preview", {"text": text}, sha=ref)

    def check_truth(
        self, repository: str, pr_number: int, *, expected_head_sha: str
    ) -> RepositoryTruthResult:
        assert repository == REPOSITORY and pr_number == self.pr_number and expected_head_sha == HEAD
        return self.checks

    def pull_request_comments_truth(
        self, repository: str, pr_number: int, *, expected_head_sha: str
    ) -> RepositoryTruthResult:
        assert repository == REPOSITORY and pr_number == self.pr_number and expected_head_sha == HEAD
        return self.comments

    def repository_ref_truth(self, repository: str, ref: str) -> RepositoryTruthResult:
        assert repository == REPOSITORY and ref == "master"
        return _truth("repository_ref_truth", {"sha": MASTER}, sha=MASTER)


def _stage_map(result: dict[str, object]) -> dict[str, dict[str, object]]:
    stages = result["stages"]
    assert isinstance(stages, list)
    return {str(s["name"]): s for s in stages if isinstance(s, dict)}


@pytest.mark.parametrize(
    "pr_cell",
    [
        "[#615], [#621]",
        "[#615](https://github.com/AlbertoRacerro/JarvisOS/pull/615), "
        "[#621](https://github.com/AlbertoRacerro/JarvisOS/pull/621)",
    ],
)
@pytest.mark.parametrize("pr_number", [615, 621])
def test_d1_1_multi_pr_status_row_reconciles_all_listed_prs(
    pr_cell: str, pr_number: int
) -> None:
    """D1.1: Every PR number in a multi-PR STATUS.md row matches implementation and reconciliation."""
    row, reason = _parse_status_row(
        f"| 492 | merged | {pr_cell} | FREECAD-PARAMS-1 | — | desc |\n",
        "492",
    )
    assert reason == "status_row_exact"
    assert row is not None
    assert row.implementation_prs == (615, 621)

    result = DevelopmentPipelineStateService(
        _MultiPrTruth(pr_number=pr_number, pr_cell=pr_cell)  # type: ignore[arg-type]
    ).inspect(repository=REPOSITORY, pr_number=pr_number, spec_id="492")
    stages = _stage_map(result)
    assert stages["implementation"]["state"] == "complete"
    assert stages["reconciliation"]["state"] == "complete"
    assert stages["merge"]["state"] == "complete"


def test_d1_1_unlisted_pr_fails_closed_against_multi_pr_row() -> None:
    result = DevelopmentPipelineStateService(
        _MultiPrTruth(pr_number=999, pr_cell="[#615], [#621]")  # type: ignore[arg-type]
    ).inspect(repository=REPOSITORY, pr_number=999, spec_id="492")
    stages = _stage_map(result)
    assert stages["implementation"]["state"] == "unknown"
    assert stages["reconciliation"]["state"] == "unknown"


def test_d1_5_merged_pr_without_legacy_review_marker_does_not_stay_pending_or_unknown() -> None:
    """D1.5: A merged PR with no legacy PR-comment marker or with an old nonterminal check
    must not stay stuck in pending/stale/unknown independent_review."""
    checks_with_pending_review = _green_checks(
        extra_runs=[
            {
                "id": 99,
                "name": "Claude Expert Review",
                "status": "in_progress",
                "conclusion": None,
                "head_sha": HEAD,
                "stale": False,
            }
        ]
    )
    stale_marker = json.dumps(
        {
            "schema": "jarvis.claude-review.v3.2",
            "head_sha": "0" * 40,
            "base_sha": BASE,
            "verdict": "APPROVE",
            "findings": [],
        }
    )
    comments = _truth(
        "pull_request_comments_truth",
        {"comments": [{"id": 1, "author": "bot", "body": f"JARVIS_CLAUDE_REVIEW_V3_2_JSON:{stale_marker}"}]},
    )

    result = DevelopmentPipelineStateService(
        _MultiPrTruth(
            pr_number=621,
            pr_cell="[#615], [#621]",
            merged=True,
            comments=comments,
            checks=checks_with_pending_review,
        )  # type: ignore[arg-type]
    ).inspect(repository=REPOSITORY, pr_number=621, spec_id="492")
    review_stage = _stage_map(result)["independent_review"]
    assert review_stage["state"] == "not_applicable"
    assert review_stage["reason"] == "pr_merged_without_legacy_marker"

    # Unmerged PRs with the same evidence still fail closed
    open_stage = _review_stage(comments, checks_with_pending_review, head_sha=HEAD, base_sha=BASE, merged=False)
    assert open_stage["state"] == "stale"


def test_merged_pr_with_unavailable_or_partial_comments_fails_closed() -> None:
    """Unavailable or partial review comment collections on a merged PR must remain unknown,
    not be treated as closed/not_applicable without complete evidence."""
    unavailable = _review_stage(None, None, head_sha=HEAD, base_sha=BASE, merged=True)
    assert unavailable["state"] == "unknown"
    assert unavailable["reason"] == "review_marker_evidence_unavailable"

    partial_comments = _truth("pull_request_comments_truth", {"comments": []}, partial=True)
    partial = _review_stage(partial_comments, None, head_sha=HEAD, base_sha=BASE, merged=True)
    assert partial["state"] == "unknown"
    assert partial["reason"] == "review_comment_collection_partial"

    complete_empty = _truth("pull_request_comments_truth", {"comments": []}, partial=False)
    merged_without_marker = _review_stage(complete_empty, None, head_sha=HEAD, base_sha=BASE, merged=True)
    assert merged_without_marker["state"] == "not_applicable"
    assert merged_without_marker["reason"] == "pr_merged_without_legacy_marker"

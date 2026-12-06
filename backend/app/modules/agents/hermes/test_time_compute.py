"""Deterministic test-time compute selection for HermesSupervisor turns (Spec 438)."""

from __future__ import annotations

import math
import os
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from app.modules.agents.hermes.provenance import extract_assistant_numbers, pre_answer_findings

MAX_TEST_TIME_ATTEMPTS = 5
_AGREEMENT_REL_TOL = 0.01
_AGREEMENT_ABS_TOL = 1e-9


@dataclass(frozen=True)
class AttemptCandidate:
    """Scored candidate from a single HermesSupervisor turn attempt."""

    index: int
    response: dict[str, Any]
    status: str
    finding_count: int
    numbers: tuple[float, ...]
    evidence_ledger: list[Any]
    tool_outcomes: list[Any]


def resolve_test_time_attempts(override: int | None = None) -> int:
    """Resolve the number of sequential attempts from override or JARVIS_TEST_TIME_ATTEMPTS."""
    if override is not None:
        raw_int = int(override)
        return max(1, min(MAX_TEST_TIME_ATTEMPTS, raw_int))

    raw_env = os.environ.get("JARVIS_TEST_TIME_ATTEMPTS")
    if raw_env is None:
        return 1
    try:
        parsed = int(raw_env.strip())
    except ValueError:
        return 1
    return max(1, min(MAX_TEST_TIME_ATTEMPTS, parsed))


def _extract_answer_text(response: dict[str, Any]) -> str:
    return str(response.get("final_response") or response.get("text") or response.get("answer") or "")


def _resolve_status(response: dict[str, Any]) -> str:
    if response.get("completed") is True or response.get("status") == "completed":
        return "completed"
    raw_status = response.get("status")
    if raw_status and raw_status != "success":
        return str(raw_status)
    return "failed"


def score_attempt(
    index: int,
    response: dict[str, Any],
    evidence_ledger: Sequence[Any],
    tool_outcomes: Sequence[Any],
) -> AttemptCandidate:
    """Score one turn attempt using Spec 428 provenance checks and extracted numbers."""
    answer_text = _extract_answer_text(response)
    dict_outcomes = [item for item in tool_outcomes if isinstance(item, dict)]
    findings = pre_answer_findings(answer_text, list(evidence_ledger), dict_outcomes)
    numbers = tuple(value for _, value in extract_assistant_numbers(answer_text))
    return AttemptCandidate(
        index=index,
        response=response,
        status=_resolve_status(response),
        finding_count=len(findings),
        numbers=numbers,
        evidence_ledger=list(evidence_ledger),
        tool_outcomes=list(tool_outcomes),
    )


def _numbers_agree(a: float, b: float) -> bool:
    if not (math.isfinite(a) and math.isfinite(b)):
        return a == b
    return abs(a - b) <= max(_AGREEMENT_ABS_TOL, _AGREEMENT_REL_TOL * max(abs(a), abs(b)))


def _pairwise_agreement_scores(candidates: Sequence[AttemptCandidate]) -> list[float]:
    completed_indices = [idx for idx, c in enumerate(candidates) if c.status == "completed"]
    scores = [0.0] * len(candidates)
    if len(completed_indices) < 2:
        return scores

    other_count = len(completed_indices) - 1
    for idx in completed_indices:
        cand = candidates[idx]
        if not cand.numbers:
            continue
        total_fraction = 0.0
        for other_idx in completed_indices:
            if other_idx == idx:
                continue
            other = candidates[other_idx]
            matched = sum(
                1 for num in cand.numbers if any(_numbers_agree(num, other_num) for other_num in other.numbers)
            )
            total_fraction += matched / len(cand.numbers)
        scores[idx] = total_fraction / other_count
    return scores


def select_best_attempt(candidates: Sequence[AttemptCandidate]) -> tuple[AttemptCandidate, dict[str, Any]]:
    """Select the best candidate deterministically by completion, findings, agreement, and index."""
    if not candidates:
        raise ValueError("candidates must not be empty")

    scores = _pairwise_agreement_scores(candidates)
    scored = list(zip(candidates, scores, strict=True))
    winner, _ = min(
        scored,
        key=lambda item: (
            0 if item[0].status == "completed" else 1,
            item[0].finding_count,
            -item[1],
            item[0].index,
        ),
    )
    completed_count = sum(1 for c in candidates if c.status == "completed")
    summary: dict[str, Any] = {
        "attempts_requested": len(candidates),
        "attempts_completed": completed_count,
        "selected_index": winner.index,
        "candidates": [
            {
                "index": c.index,
                "status": c.status,
                "finding_count": c.finding_count,
                "agreement_score": round(score, 4),
                "number_count": len(c.numbers),
            }
            for c, score in scored
        ],
    }
    return winner, summary

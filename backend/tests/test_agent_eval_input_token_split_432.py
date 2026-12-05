"""Offline tests for the saved agent-eval input-token breakdown."""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from scripts.benchmarks.agent_eval.input_token_split import analyze, render  # noqa: E402


def test_split_keeps_estimates_and_unseparable_later_inputs_explicit() -> None:
    results = {
        "set_id": "fixture",
        "tasks": {
            "tiny": {
                "repetitions": [
                    {
                        "role_id": "isaac",
                        "first_actual_input_tokens": 5000,
                        "input_tokens": 6300,
                        "step_metrics": {
                            "input_tokens_reread": 1300,
                            "steps": [
                                {"input_tokens": 5000},
                                {"input_tokens": 1300},
                            ],
                        },
                    }
                ]
            }
        },
    }
    task_data = {"tasks": [{"id": "tiny", "prompt": "Estimate the result."}]}

    [row] = analyze(results, task_data)
    estimated_prompt_parts = sum(row[key] for key in ("instructions", "schemas", "prompt"))
    assert row["repetitions"] == 1
    assert row["total"] == 6300
    assert row["later"] == 1300
    assert row["remainder"] == pytest.approx(6300 - estimated_prompt_parts - 1300)
    report = render([row], set_id="fixture")
    assert "character counts / 3.5 estimates" in report
    assert "tool_path has no result text" in report
    assert "tool results, reread history" in report
    assert "cannot be separated in the saved results" in report

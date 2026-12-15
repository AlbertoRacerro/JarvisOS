from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from scripts.benchmarks import pageindex_bench as bench  # noqa: E402

from tests.fixtures.synthetic_pdf import write_pdf  # noqa: E402

TREE = {"structure": [{"node_id": "0001", "title": "Creep", "start_index": 2, "end_index": 3}]}


@pytest.mark.parametrize("url", ["http://127.0.0.1:8080/v1", "http://127.9.9.9/v1", "https://localhost/v1",
                                 "http://[::1]:11434/v1"])
def test_loopback_endpoints_accepted(url: str) -> None:
    assert bench.check_environment({"OPENAI_BASE_URL": url})


@pytest.mark.parametrize("url", ["https://api.openai.com/v1", "http://10.0.0.5/v1", "ftp://127.0.0.1/",
                                 "127.0.0.1:8080", "http://localhost.evil.example/v1", ""])
def test_non_loopback_endpoint_refused(url: str) -> None:
    with pytest.raises(bench.GuardError):
        bench.check_environment({"OPENAI_BASE_URL": url})


@pytest.mark.parametrize("env", [{"ANTHROPIC_API_KEY": "x"}, {"OPENROUTER_API_KEY": "x"},
                                 {"OPENAI_API_KEY": "sk-real"}])
def test_other_provider_keys_refused(env: dict[str, str]) -> None:
    with pytest.raises(bench.GuardError):
        bench.check_environment({"OPENAI_BASE_URL": "http://127.0.0.1:1/v1", **env})


def test_prepare_environment_pins_dummy_key_and_cost_map() -> None:
    env = {"OPENAI_BASE_URL": "http://localhost:1/v1", "OPENAI_API_KEY": bench.DUMMY_KEY,
           "_PAGEINDEX_LOCAL_MODEL_MAP": "True", "LITELLM_MODEL_COST_MAP_URL": "https://example.invalid/map.json"}
    assert bench.prepare_environment(env) == "localhost"
    assert env["LITELLM_LOCAL_MODEL_COST_MAP"] == "True"
    assert "_PAGEINDEX_LOCAL_MODEL_MAP" not in env and "LITELLM_MODEL_COST_MAP_URL" not in env
    assert env["OPENAI_API_KEY"] == bench.DUMMY_KEY


def test_scoring_range_file_and_title() -> None:
    selection = {"file": "a.pdf", "start": 2, "end": 4, "title": "Creep"}
    assert bench.selection_matches("a.pdf#p3", selection)
    assert not bench.selection_matches("a.pdf#p5", selection)
    assert not bench.selection_matches("b.pdf#p3", selection)
    assert bench.selection_matches("a.pdf", selection)
    assert bench.selection_matches("a.pdf — Creep", selection)


def _run(tmp_path: Path, select_fn: object, questions: list[dict]) -> dict:
    write_pdf(tmp_path / "a.pdf", ["one", "two", "three"])
    return bench.run_questions(
        questions, tmp_path, index_fn=lambda pdf: (TREE, {"calls": 4, "tokens": 100}), select_fn=select_fn,
        model="m", library_version=None, endpoint_host="127.0.0.1")


def test_run_scores_with_fake_library_and_keeps_missing_missing(tmp_path: Path) -> None:
    def select(query: str, trees: dict) -> tuple[list[dict], dict]:
        assert list(trees) == ["a.pdf"]
        if query == "boom":
            raise RuntimeError("model down")
        return [{"file": "a.pdf", "start": 1, "end": 1}, {"file": "a.pdf", "start": 2, "end": 3, "title": "Creep"}], {
            "calls": 1, "tokens": None}

    questions = [{"id": "hit", "query": "x", "expected_ids": ["a.pdf#p3"]},
                 {"id": "miss", "query": "y", "expected_ids": ["a.pdf#p9"]},
                 {"id": "err", "query": "boom", "expected_ids": ["a.pdf#p1"]}]
    result = _run(tmp_path, select, questions)
    hit, miss, err = result["questions"]
    assert (hit["first_matching_rank"], hit["range_width"], hit["tokens"]) == (2, 1, None)
    assert miss["hit"] is False and err["hit"] is False and "model down" in err["error"]
    assert result["index_calls"] == 4 and result["index_tokens"] == 100
    assert result["retrieval_path"] == "tree_prompt" and result["endpoint_host"] == "127.0.0.1"
    summary = bench.summarize_arm(result)
    assert (summary["questions"], summary["answered"], summary["errors"]) == (3, 2, 1)
    assert summary["top1"] == 0 and summary["top3"] == pytest.approx(1 / 3)


def test_report_compares_bench_arms_and_pageindex(tmp_path: Path) -> None:
    bench_arm = {"questions": [{"first_matching_rank": 1, "wall_seconds": 0.5},
                               {"first_matching_rank": None, "wall_seconds": 1.5}],
                 "errors": [{"id": "z", "error": "bad"}], "index_build_seconds": 2.0}
    first = tmp_path / "pages.json"
    first.write_text(json.dumps(bench_arm))
    second = tmp_path / "pi.json"
    second.write_text(json.dumps(_run(tmp_path, lambda q, t: ([{"file": "a.pdf", "start": 1, "end": 3}], {
        "calls": None, "tokens": None}), [{"query": "x", "expected_ids": ["a.pdf#p2"]}])))
    rows = bench.build_report([first, second])
    pages, pageindex = rows
    assert pages["questions"] == 3 and pages["errors"] == 1 and pages["median_wall_seconds"] == 1.0
    assert pages["top1"] == pytest.approx(1 / 3) and pages["index_tokens"] is None
    assert pageindex["median_range_width"] == 3 and pageindex["median_question_tokens"] is None
    assert "missing" in bench.format_report(rows)

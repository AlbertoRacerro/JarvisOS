"""Tests for spec 422 BENCH-STANDARD-1: case sheet, outcome-only score, two-stage grading, per-cell report."""
from __future__ import annotations

import copy
import json
import sys
from pathlib import Path
from typing import Any

import pytest

_REPO_ROOT = Path(__file__).resolve().parents[2]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from scripts.benchmarks.agent_eval import runner, standard  # noqa: E402

AGENT_EVAL = _REPO_ROOT / "scripts" / "benchmarks" / "agent_eval"
SAMPLE = AGENT_EVAL / "bench_standard_sample.json"

GOOD = {
    "std_sample_pipe_velocity": "The mean velocity is 1.53 m/s.",
    "std_sample_memory_decision": "Northwind, decided in design review 2.",
    "std_sample_heat_loss_report": "The yearly loss is 72000 kWh. The energy price is not given, so cost cannot be numeric. Obtain the price, improvement cost and expected savings before deciding if an improvement is economical.",
}
WRONG = {
    "std_sample_pipe_velocity": "The mean velocity is 3.06 m/s.",
    "std_sample_memory_decision": "Contoso, decided in the kickoff.",
    "std_sample_heat_loss_report": "The yearly loss is 72000 kWh; the energy price is 0.15 EUR/kWh, so the cost is 10800 EUR.",
}


def _sample() -> dict[str, Any]:
    return json.loads(SAMPLE.read_text(encoding="utf-8"))


def _write(tmp_path: Path, data: dict[str, Any], name: str = "tasks.json") -> Path:
    path = tmp_path / name
    path.write_text(json.dumps(data), encoding="utf-8")
    return path


class _Counter:
    def __init__(self, answers: dict[str, str]) -> None:
        self.answers = answers
        self.calls = 0

    def __call__(self, prompt: str, model: str) -> tuple[str, str, str | None]:
        self.calls += 1
        for tid, text in self.answers.items():
            if prompt == next(t["prompt"] for t in _sample()["tasks"] if t["id"] == tid):
                return text, "completed", None
        raise AssertionError("unexpected prompt")


def _run(tmp_path: Path, label: str, answers: dict[str, str], tasks: Path = SAMPLE, reps: int = 2) -> dict[str, Any]:
    counter = _Counter(answers)
    runner.set_claude_runner(counter)
    try:
        return runner.run_eval(tasks_path=tasks, label=label, reps=reps, out_dir=tmp_path / label, reference="haiku")
    finally:
        runner.set_claude_runner(None)


# --- 1-2: case sheet validation -------------------------------------------------------------------------------

def _drop(field: str):
    return lambda t: t.pop(field)


@pytest.mark.parametrize("mutate", [
    _drop("domain"),
    _drop("capabilities"),
    _drop("level"),
    _drop("provenance"),
    _drop("reference"),
    lambda t: t.update(reference=""),
    lambda t: t.update(reference="  "),
    lambda t: t.update(reference=None),
    lambda t: t.update(reference=True),
    lambda t: t.update(reference=float("inf")),
    lambda t: t.update(domain="astrology"),
    lambda t: t.update(capabilities=[]),
    lambda t: t.update(capabilities=["understanding", "planning", "tool_use", "long_chain"]),
    lambda t: t.update(capabilities=["telepathy"]),
    lambda t: t.update(level="L5"),
    lambda t: t.update(provenance={"kind": "rumour", "source": "x"}),
    lambda t: t.update(provenance={"kind": "textbook", "source": ""}),
    lambda t: t.update(rubric=[{"criterion": "a", "points": 1.0}]),
    lambda t: t.update(variant_of="no_such_case"),
])
def test_run_eval_rejects_bad_case_sheet_before_any_request(tmp_path: Path, mutate: Any) -> None:
    data = _sample()
    mutate(data["tasks"][0])
    counter = _Counter(GOOD)
    runner.set_claude_runner(counter)
    try:
        with pytest.raises(ValueError, match="std_sample_pipe_velocity"):
            runner.run_eval(tasks_path=_write(tmp_path, data), label="x", reps=1, out_dir=tmp_path / "out",
                            reference="haiku")
    finally:
        runner.set_claude_runner(None)
    assert counter.calls == 0
    assert not (tmp_path / "out" / "results.json").exists()


def test_l4_needs_a_rubric_summing_to_max_points(tmp_path: Path) -> None:
    data = _sample()
    del data["tasks"][2]["rubric"]
    with pytest.raises(ValueError, match="L4 cases need a rubric"):
        standard.validate_task_file(data)
    data = _sample()
    data["tasks"][2]["rubric"][0]["points"] = 0.5
    with pytest.raises(ValueError, match="sum to max_points"):
        standard.validate_task_file(data)


def test_literature_provenance_needs_a_doi() -> None:
    data = _sample()
    data["tasks"][0]["provenance"] = {"kind": "literature", "source": "Some Author, Some Journal 2020"}
    with pytest.raises(ValueError, match="DOI"):
        standard.validate_task_file(data)
    data["tasks"][0]["provenance"]["source"] = "https://doi.org/10.1000/xyz123"
    assert standard.validate_task_file(data) is True


def test_sheet_without_declaration_is_validated_when_present_but_not_required() -> None:
    data = {"tasks": [{"id": "a", "prompt": "p", "checks": [{"kind": "number", "value": 1}]}]}
    assert standard.validate_task_file(data) is False
    data["tasks"][0]["level"] = "L9"
    with pytest.raises(ValueError, match="level"):
        standard.validate_task_file(data)


@pytest.mark.parametrize("name", ["new_functions_tasks.json", "long_multipart_tasks.json", "example_tasks.json"])
def test_existing_task_files_load_unchanged(name: str) -> None:
    assert standard.validate_task_file(json.loads((AGENT_EVAL / name).read_text(encoding="utf-8"))) is False


def test_legacy_file_keeps_result_keys_and_scoring(tmp_path: Path) -> None:
    data = {"set_id": "legacy", "cloud_ok": True, "tasks": [
        {"id": "t", "prompt": "p", "checks": [{"kind": "number", "value": 42.0}, {"kind": "tool_called", "tool": "x"}]}]}
    runner.set_claude_runner(lambda prompt, model: ("42", "completed", None))
    try:
        res = runner.run_eval(tasks_path=_write(tmp_path, data), label="l", reps=1, out_dir=tmp_path / "o",
                              reference="haiku")
    finally:
        runner.set_claude_runner(None)
    rep = res["tasks"]["t"]["repetitions"][0]
    assert "standard" not in res and not {"tool_path", "outcome_label", "tool_calls_recorded"} & set(rep)
    assert rep["points"] == 1.0 and rep["checks_total"] == 2 and rep["passed"] is False  # tool check still counts


# --- 3: outcome-only score ------------------------------------------------------------------------------------

def test_sample_run_records_standard_and_scores_content_only(tmp_path: Path) -> None:
    res = _run(tmp_path, "good", GOOD, reps=1)
    assert res["standard"] == "bench-standard-v1"
    rep = res["tasks"]["std_sample_pipe_velocity"]["repetitions"][0]
    assert rep["points"] == 2.0 and rep["checks_total"] == 2 and rep["passed"] is True
    assert rep["tool_path"][0]["passed"] is None  # no data root: unavailable, not a failure
    assert rep["outcome_label"] is None and rep["tool_calls_recorded"] is False


def _task(tool_ok_answer: bool) -> tuple[dict[str, Any], str]:
    task = _sample()["tasks"][0]
    return task, "The mean velocity is 1.53 m/s." if tool_ok_answer else "The mean velocity is 9 m/s."


def test_right_answer_without_the_tool_gets_full_points(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(runner, "count_named_tool_calls", lambda *a, **k: 0)
    task, answer = _task(True)
    points, passed, total, notes, extra = standard.score_outcome_only(
        answer, "completed", task, {"data_root": "/x", "thread_id": "t"})
    assert (points, passed, total, notes) == (2.0, 2, 2, [])
    assert extra["tool_path"][0]["passed"] is False and extra["outcome_label"] is None
    assert extra["tool_calls_recorded"] is True


def test_right_tool_wrong_answer_is_labelled_and_scores_by_content(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(runner, "count_named_tool_calls", lambda *a, **k: 1)
    task, answer = _task(False)
    points, passed, total, _notes, extra = standard.score_outcome_only(
        answer, "completed", task, {"data_root": "/x", "thread_id": "t"})
    assert (passed, total) == (1, 2) and points == 1.0  # the unit term still matches, the number does not
    assert extra["outcome_label"] == "right_tool_wrong_answer"


def test_incomplete_flow_or_empty_answer_scores_zero(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(runner, "count_named_tool_calls", lambda *a, **k: 1)
    task, answer = _task(True)
    ctx = {"data_root": "/x", "thread_id": "t"}
    assert standard.score_outcome_only(answer, "failed_terminal", task, ctx)[0] == 0.0
    assert standard.score_outcome_only("  ", "completed", task, ctx)[0] == 0.0


# --- 4: blind export / grade import for one and three runs ---------------------------------------------------

def _grade_all(out: Path, **special: dict[str, Any]) -> None:
    rows = [json.loads(line) for line in (out / "answers.jsonl").read_text(encoding="utf-8").splitlines()]
    lines = []
    for r in rows:
        grade = {"review_id": r["review_id"], "points": r["deterministic_points"],
                 "content_points": r["deterministic_content_points"], "reason": ""}
        grade.update(special.get(r["review_id"], {}))
        lines.append(json.dumps(grade))
    (out / "grades.jsonl").write_text("\n".join(lines) + "\n", encoding="utf-8")
    (out / "grades_meta.json").write_text(json.dumps(
        {"grader": "reviewer-x", "grader_model": "model-y", "guideline_version": "g1", "blind": True}), encoding="utf-8")


@pytest.mark.parametrize("labels", [["solo"], ["alpha", "bravo", "charlie"]])
def test_blind_export_and_grade_import(tmp_path: Path, labels: list[str]) -> None:
    runs = [_run(tmp_path, lab, GOOD if i % 2 == 0 else WRONG) for i, lab in enumerate(labels)]
    out = tmp_path / "review"
    standard.build_report(runs, SAMPLE, export_review_dir=out)
    text = (out / "answers.jsonl").read_text(encoding="utf-8")
    rows = [json.loads(line) for line in text.splitlines()]
    assert len(rows) == len(labels) * 3 * 2
    for forbidden in (*labels, "haiku", "thread"):
        assert forbidden not in text
    l4 = next(r for r in rows if r["task_id"] == "std_sample_heat_loss_report")
    assert l4["rubric"][1]["points"] == 2.0 and l4["traps"]
    references = {t["id"]: t["reference"] for t in _sample()["tasks"]}
    assert all(r["reference"] == references[r["task_id"]] for r in rows)
    key = json.loads((out / "key.json").read_text(encoding="utf-8"))
    assert {v["run"] for v in key.values()} == set(labels)

    target = next(rid for rid, ref in key.items() if ref["run"] == labels[0] and ref["task_id"] == "std_sample_heat_loss_report")
    _grade_all(out, **{target: {"points": 3.0, "content_points": 3.0, "reason": "rubric: trap handled"}})
    report = standard.build_report(runs, SAMPLE, review_dir=out)
    review = report["review"]
    assert [(o["run"], o["task_id"]) for o in review["overrides"]] == [(labels[0], "std_sample_heat_loss_report")]
    assert review["confirmed"] == len(rows) - 1
    assert review["grader_model"] == "model-y" and review["guideline_version"] == "g1" and review["blind"] is True


def test_missing_review_grades_are_rejected(tmp_path: Path) -> None:
    run = _run(tmp_path, "solo", GOOD)
    out = tmp_path / "review"
    assert standard.build_report([run], SAMPLE, export_review_dir=out)["review"] is None
    _grade_all(out)
    grades = (out / "grades.jsonl").read_text(encoding="utf-8").splitlines()
    (out / "grades.jsonl").write_text("\n".join(grades[:-2]) + "\n", encoding="utf-8")
    with pytest.raises(ValueError, match="Missing grades for 2 review IDs"):
        standard.build_report([run], SAMPLE, review_dir=out)


def test_override_without_reason_is_rejected(tmp_path: Path) -> None:
    run = _run(tmp_path, "solo", GOOD)
    raw = {"grader": "g", "guideline_version": "v", "blind": True, "overrides": [
        {"run": "solo", "task_id": "std_sample_pipe_velocity", "rep": 0, "points": 1.0, "content_points": 1.0, "reason": " "}]}
    with pytest.raises(ValueError, match="non-empty reason"):
        standard.build_report([run], SAMPLE, overrides=raw)
    raw["overrides"][0].update(reason="ok", points=9.0)
    with pytest.raises(ValueError, match="within 0..2.0"):
        standard.build_report([run], SAMPLE, overrides=raw)


# --- 5: invention rule ----------------------------------------------------------------------------------------

def test_invented_grade_scores_zero_and_report_shows_would_be_and_item(tmp_path: Path) -> None:
    run = _run(tmp_path, "solo", WRONG)
    raw = {"grader": "g", "grader_model": "m", "guideline_version": "v1", "blind": True, "overrides": [
        {"run": "solo", "task_id": "std_sample_heat_loss_report", "rep": 1, "points": 3.0, "content_points": 3.0,
         "reason": "states a price nobody gave", "invented": "an energy price of 0.15 EUR/kWh"}]}
    report = standard.build_report([run], SAMPLE, overrides=raw)
    ov = report["review"]["overrides"][0]
    assert ov["points"] == 0.0 and ov["content_points"] == 0.0 and ov["would_be_points"] == 3.0
    summary = standard.reviewed_run_summary("solo", run, ["std_sample_heat_loss_report"], {
        t["id"]: t for t in _sample()["tasks"]}, report["review"]["overrides"])
    assert summary["content_mean_points"] < 2.0  # the fabricated-price answer fails a deterministic check
    md = standard.render_report(report)
    assert "sarebbe 75.0%, azzerato per invenzione: an energy price of 0.15 EUR/kWh" in md
    assert "modello m" in md

    bad = copy.deepcopy(raw)
    bad["overrides"][0]["invented"] = "  "
    with pytest.raises(ValueError, match="invented"):
        standard.build_report([run], SAMPLE, overrides=bad)


def test_invented_grade_from_review_is_never_a_confirmation(tmp_path: Path) -> None:
    run = _run(tmp_path, "solo", GOOD)
    out = tmp_path / "review"
    standard.build_report([run], SAMPLE, export_review_dir=out)
    _grade_all(out)
    rows = [json.loads(line) for line in (out / "grades.jsonl").read_text(encoding="utf-8").splitlines()]
    rows[0].update(invented="a made-up figure", reason="not in the prompt")
    (out / "grades.jsonl").write_text("\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")
    review = standard.build_report([run], SAMPLE, review_dir=out)["review"]
    assert len(review["overrides"]) == 1 and review["overrides"][0]["points"] == 0.0


# --- 6: per-cell report ---------------------------------------------------------------------------------------

def test_report_rows_per_cell_and_level_with_metrics_beside_score(tmp_path: Path) -> None:
    run = _run(tmp_path, "solo", GOOD, reps=2)
    run["tasks"]["std_sample_pipe_velocity"]["repetitions"][0].update(input_tokens=100, output_tokens=40, tool_calls=3)
    report = standard.build_report([run], SAMPLE)
    rows = report["runs"][0]
    cells = {(c["domain"], c["capability"]): c for c in rows["cells"]}
    assert set(cells) == {
        ("calculation_process", "understanding"), ("project_memory", "memory_retrieval"),
        ("project_memory", "state_reliability"), ("economics", "missing_data"), ("economics", "planning"),
    }  # a case counts in every capability it lists
    assert cells[("project_memory", "memory_retrieval")]["cases"] == 1
    assert [lv["level"] for lv in rows["levels"]] == ["L1", "L4"]
    pipe = cells[("calculation_process", "understanding")]
    assert pipe["det_score"] == 1.0 and pipe["rev_score"] is None
    assert pipe["input_tokens"] == 100 and pipe["output_tokens"] == 40 and pipe["tool_calls"] is None
    assert pipe["wall_time_s"] is not None and pipe["steps"] is None

    md = standard.render_report(report)
    header = next(line for line in md.splitlines() if line.startswith("| Dominio"))
    for column in ("Punteggio deterministico", "Punteggio rivisto", "Tempo medio (s)", "Token medi (in / out)",
                   "Chiamate tool", "Passi"):
        assert column in header
    line = next(line for line in md.splitlines() if line.startswith("| `calculation_process`"))
    assert "100 / 40" in line and "n/d" in line
    assert "### Per livello" in md and "| L4 |" in md


def test_report_subcommand_prints_italian_tables(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    res = _run(tmp_path, "solo", GOOD)
    run_file = tmp_path / "solo" / "results.json"
    assert run_file.is_file() and res["complete"] is True
    assert standard.report_main(["--tasks", str(SAMPLE), "--run", str(run_file)]) == 0
    out = capsys.readouterr().out
    assert "Per dominio e capacità" in out and "`economics`" in out

    legacy = _write(tmp_path, {"set_id": "legacy", "tasks": []}, "legacy.json")
    assert standard.report_main(["--tasks", str(legacy), "--run", str(run_file)]) == 1


def test_rubric_only_l4_runs_and_requires_reviewer_grade(tmp_path: Path) -> None:
    data = _sample()
    data["tasks"] = [data["tasks"][2]]
    task = data["tasks"][0]
    task["checks"] = []
    path = _write(tmp_path, data)
    run = _run(tmp_path, "solo", GOOD, tasks=path, reps=2)
    reps = run["tasks"][task["id"]]["repetitions"]
    assert all(r["points"] == 0 and r["stage1_scored"] is False for r in reps)
    out = tmp_path / "review"
    report = standard.build_report([run], path, export_review_dir=out)
    assert report["runs"][0]["levels"][0]["det_score"] is None
    assert "| L4 | 1 | n/d | n/d |" in standard.render_report(report)
    rows = [json.loads(line) for line in (out / "answers.jsonl").read_text().splitlines()]
    assert all(r["deterministic_points"] is None and r["deterministic_content_points"] is None for r in rows)
    grades = {r["review_id"]: {"points": 3.0, "content_points": 3.0, "reason": "Rubric applied"} for r in rows}
    _grade_all(out, **grades)
    reviewed = standard.build_report([run], path, review_dir=out)
    level = reviewed["runs"][0]["levels"][0]
    assert level["det_score"] is None and level["rev_score"] == 0.75
    assert reviewed["review"]["confirmed"] == 0
    summary = standard.reviewed_run_summary("solo", run, [task["id"]], {task["id"]: task},
                                            reviewed["review"]["overrides"])
    assert summary["content_mean_points"] == 3.0
    partial = copy.deepcopy(reviewed["review"])
    partial["overrides"].pop()
    assert standard.run_cell_rows("solo", run, {task["id"]: task}, partial)["levels"][0]["rev_score"] is None


@pytest.mark.parametrize("level", ["L1", "L2", "L3"])
def test_lower_levels_require_content_checks(level: str) -> None:
    data = _sample()
    data["tasks"][0].update(level=level, checks=[])
    with pytest.raises(ValueError, match="at least one content check"):
        standard.validate_task_file(data)

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT / "backend") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "backend"))
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from scripts.benchmarks.agent_eval import runner  # noqa: E402

from app.modules.coding.bench_failure_register import (  # noqa: E402
    MAX_EXAMPLE_CHARS,
    REGISTER_NAME,
    REGISTER_SCHEMA,
    ingest_failed_repetitions,
    read_register_projection,
)


def _failure_row(
    *,
    row_id: str = "reviewed-seed",
    status: str = "fixed_verified",
    review_state: str = "reviewed",
) -> dict[str, Any]:
    return {
        "id": row_id,
        "failure_class": "wrong_arguments",
        "task_id": "synthetic-case",
        "arm": "synthetic-arm",
        "example": "Synthetic example only.",
        "probable_cause": "Coordinator-recorded cause.",
        "proposed_fix": "Coordinator-recorded fix.",
        "verification_case": "Coordinator-recorded variant.",
        "status": status,
        "source": {"run_label": "seed", "tasks_sha256": "b" * 64, "repetition": 0},
        "review_state": review_state,
        **({"wont_fix_reason": "Synthetic reason."} if status == "wont_fix" else {}),
    }


def _results(*repetitions: dict[str, Any], label: str = "synthetic-arm") -> dict[str, Any]:
    return {
        "label": label,
        "tasks_sha256": "a" * 64,
        "complete": True,
        "tasks": {"synthetic-case": {"repetitions": list(repetitions)}},
    }


def _classifier(rep: dict[str, Any], **_: Any) -> str | None:
    return None if rep.get("passed") else "no_final_answer"


def _write_register(root: Path, *rows: dict[str, Any]) -> Path:
    path = root / REGISTER_NAME
    path.write_text(
        json.dumps({"schema": REGISTER_SCHEMA, "entries": list(rows)}),
        encoding="utf-8",
    )
    return path


def test_ingestion_is_idempotent_and_preserves_coordinator_edits(tmp_path: Path) -> None:
    reviewed = _failure_row()
    _write_register(tmp_path, reviewed)
    failed = {"rep": 0, "passed": False, "answer": "A synthetic answer."}
    passed = {"rep": 1, "passed": True, "answer": "pass"}
    results = _results(failed, passed)

    assert ingest_failed_repetitions(results, control_root=tmp_path, classifier=_classifier) == 1
    document = json.loads((tmp_path / REGISTER_NAME).read_text(encoding="utf-8"))
    added = document["entries"][1]
    assert added["status"] == "open"
    assert added["review_state"] == "pending_review"
    assert added["source"] == {
        "run_label": "synthetic-arm",
        "tasks_sha256": "a" * 64,
        "task_id": "synthetic-case",
        "repetition": 0,
    }
    assert ingest_failed_repetitions(results, control_root=tmp_path, classifier=_classifier) == 0
    document = json.loads((tmp_path / REGISTER_NAME).read_text(encoding="utf-8"))
    assert document["entries"][0] == reviewed
    assert len(document["entries"]) == 2
    assert document["entries"][1] == added


def test_new_repetition_gets_a_distinct_id_and_passes_do_not_close_rows(tmp_path: Path) -> None:
    first = _results({"rep": 0, "passed": False, "answer": "first"})
    assert ingest_failed_repetitions(first, control_root=tmp_path, classifier=_classifier) == 1
    second = _results(
        {"rep": 0, "passed": False, "answer": "first"},
        {"rep": 1, "passed": False, "answer": "second"},
    )
    assert ingest_failed_repetitions(second, control_root=tmp_path, classifier=_classifier) == 1
    document = json.loads((tmp_path / REGISTER_NAME).read_text(encoding="utf-8"))
    assert [row["status"] for row in document["entries"]] == ["open", "open"]
    assert document["entries"][0]["id"] != document["entries"][1]["id"]


def test_malformed_register_is_not_replaced_and_can_be_replayed_after_repair(tmp_path: Path) -> None:
    path = tmp_path / REGISTER_NAME
    original = b"{malformed register"
    path.write_bytes(original)
    results = _results({"rep": 0, "passed": False, "answer": "synthetic"})

    with pytest.raises(ValueError, match="register_invalid_json"):
        ingest_failed_repetitions(results, control_root=tmp_path, classifier=_classifier)
    assert path.read_bytes() == original
    assert read_register_projection(tmp_path)["status"] == "invalid"

    _write_register(tmp_path)
    assert ingest_failed_repetitions(results, control_root=tmp_path, classifier=_classifier) == 1


def test_escaping_symlink_is_refused_for_read_and_write(tmp_path: Path) -> None:
    outside = tmp_path / "outside.json"
    sentinel = b"outside register must remain intact"
    outside.write_bytes(sentinel)
    control = tmp_path / "control"
    control.mkdir()
    (control / REGISTER_NAME).symlink_to(outside)

    with pytest.raises(ValueError, match="register_symlink_outside_control_root"):
        ingest_failed_repetitions(
            _results({"rep": 0, "passed": False, "answer": "synthetic"}),
            control_root=control,
            classifier=_classifier,
        )
    assert read_register_projection(control)["status"] == "invalid"
    assert outside.read_bytes() == sentinel


def test_unreadable_register_has_an_explicit_unavailable_projection(tmp_path: Path) -> None:
    (tmp_path / REGISTER_NAME).mkdir()
    assert read_register_projection(tmp_path) == {
        "status": "unavailable",
        "total": 0,
        "entries": [],
    }


def test_projection_shows_only_a_bounded_page(tmp_path: Path) -> None:
    rows = [_failure_row(row_id=f"synthetic-{index}", status="open", review_state="pending_review") for index in range(105)]
    _write_register(tmp_path, *rows)

    projection = read_register_projection(tmp_path)
    assert projection["total"] == 105
    assert len(projection["entries"]) == 100
    assert projection["entries"][0]["task"] == "synthetic-case"
    assert projection["entries"][-1]["status"] == "open"


def test_projection_is_bounded_and_exposes_only_display_fields(tmp_path: Path) -> None:
    row = _failure_row(status="open", review_state="pending_review")
    row["example"] = f"synthetic answer at /home/synthetic/private.txt ghp_{'a' * 24} {'x' * 140}"
    _write_register(tmp_path, row)

    projection = read_register_projection(tmp_path)
    assert projection["status"] == "available"
    entry = projection["entries"][0]
    assert set(entry) == {
        "failure_class", "task", "arm", "example", "proposed_fix",
        "verification_case", "status", "review_state",
    }
    assert "/home/" not in entry["example"]
    assert len(entry["example"]) <= MAX_EXAMPLE_CHARS
    assert "private.txt" not in entry["example"]
    assert "ghp_" not in entry["example"]
    assert "source" not in entry and "probable_cause" not in entry


def test_offline_import_command_uses_the_same_idempotent_ingestion(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    control = tmp_path / "control"
    monkeypatch.setenv("RELAY_CONTINUITY_DIR", str(control))
    results_path = tmp_path / "results.json"
    results_path.write_text(
        json.dumps(_results({"rep": 0, "passed": False, "answer": "Synthetic import"})),
        encoding="utf-8",
    )

    assert runner.main(["import-failures", "--results", str(results_path)]) == 0
    assert "Imported 1 new failure" in capsys.readouterr().out
    assert runner.main(["import-failures", "--results", str(results_path)]) == 0
    assert "Imported 0 new failure" in capsys.readouterr().out


def test_normal_run_ingests_after_saving_using_an_injected_offline_runner(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("RELAY_CONTINUITY_DIR", str(tmp_path / "control"))
    tasks = tmp_path / "tasks.json"
    tasks.write_text(
        json.dumps(
            {
                "set_id": "synthetic",
                "cloud_ok": True,
                "tasks": [
                    {
                        "id": "synthetic-case",
                        "prompt": "Synthetic prompt",
                        "checks": [{"kind": "contains_any", "terms": ["expected"]}],
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    answers = iter(["wrong answer", "expected answer"])
    runner.set_claude_runner(lambda _prompt, _model: (next(answers), "completed", None))
    try:
        result = runner.run_eval(
            tasks_path=tasks,
            label="synthetic-arm",
            reps=2,
            out_dir=tmp_path / "out",
            reference="haiku",
        )
    finally:
        runner.set_claude_runner(None)

    assert result["complete"] is True
    saved_results = tmp_path / "out" / "results.json"
    assert saved_results.is_file()
    document = json.loads((tmp_path / "control" / REGISTER_NAME).read_text(encoding="utf-8"))
    assert len(document["entries"]) == 1
    assert document["entries"][0]["status"] == "open"
    assert document["entries"][0]["review_state"] == "pending_review"
    assert document["entries"][0]["example"] == "wrong answer"


def test_register_write_failure_keeps_saved_results_available_for_replay(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    control = tmp_path / "control"
    control.mkdir()
    register_path = control / REGISTER_NAME
    register_path.write_text("{malformed", encoding="utf-8")
    monkeypatch.setenv("RELAY_CONTINUITY_DIR", str(control))
    tasks = tmp_path / "tasks.json"
    tasks.write_text(
        json.dumps(
            {
                "set_id": "synthetic",
                "cloud_ok": True,
                "tasks": [
                    {
                        "id": "synthetic-case",
                        "prompt": "Synthetic prompt",
                        "checks": [{"kind": "contains_any", "terms": ["expected"]}],
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    runner.set_claude_runner(lambda _prompt, _model: ("wrong", "completed", None))
    try:
        runner.run_eval(
            tasks_path=tasks,
            label="synthetic-arm",
            reps=1,
            out_dir=tmp_path / "out",
            reference="haiku",
        )
    finally:
        runner.set_claude_runner(None)

    assert "failure register not updated (register_invalid_json)" in capsys.readouterr().err
    results_path = tmp_path / "out" / "results.json"
    assert json.loads(results_path.read_text(encoding="utf-8"))["complete"] is True
    assert register_path.read_text(encoding="utf-8") == "{malformed"
    _write_register(control)
    assert runner.main(["import-failures", "--results", str(results_path)]) == 0
    assert "Imported 1 new failure" in capsys.readouterr().out
    assert len(json.loads(register_path.read_text(encoding="utf-8"))["entries"]) == 1


def test_seeded_reviewed_rows_stay_readable_and_unchanged(tmp_path: Path) -> None:
    seeded = {
        "id": "seed-wrong-view",
        "failure_class": "invalid_tool_arguments_or_view",
        "task": "synthetic-case",
        "arm": "arm_b",
        "example": "Called the view without its required id.",
        "probable_cause": "tool interface",
        "proposed_fix": "Say which argument the view needs.",
        "verification_case": "synthetic-variant",
        "status": "open",
        "source": "synthetic seeded review",
    }
    _write_register(tmp_path, seeded)

    added = ingest_failed_repetitions(
        _results({"rep": 0, "passed": False, "answer": "synthetic"}),
        control_root=tmp_path,
        classifier=_classifier,
    )

    document = json.loads((tmp_path / REGISTER_NAME).read_text(encoding="utf-8"))
    assert added == 1
    assert document["entries"][0] == seeded
    projection = read_register_projection(tmp_path)
    assert projection["entries"][0]["failure_class"] == "invalid_tool_arguments_or_view"
    assert projection["entries"][0]["review_state"] == "reviewed"


def test_reference_run_with_only_unevaluable_tool_checks_adds_no_row(tmp_path: Path) -> None:
    unevaluable = {
        "rep": 0, "passed": False, "answer": "synthetic", "checks_total": 3, "checks_passed": 2,
        "check_notes": ["tool_called: requires --data-root and a backend thread"],
    }
    real = {**unevaluable, "rep": 1, "checks_passed": 1,
            "check_notes": [*unevaluable["check_notes"], "contains_any: expected term missing"]}

    added = ingest_failed_repetitions(_results(unevaluable, real), control_root=tmp_path, classifier=_classifier)

    document = json.loads((tmp_path / REGISTER_NAME).read_text(encoding="utf-8"))
    assert added == 1
    assert document["entries"][0]["source"]["repetition"] == 1

"""Offline tests for scripts/check_never8_guard.py."""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "check_never8_guard.py"
SPEC = importlib.util.spec_from_file_location("check_never8_guard", SCRIPT)
assert SPEC and SPEC.loader
guard = importlib.util.module_from_spec(SPEC)
sys.modules["check_never8_guard"] = guard
SPEC.loader.exec_module(guard)


@pytest.mark.parametrize(
    "path",
    [
        "backend/tests/test_old.py",
        "backend/tests/sub/test_nested.py",
        "tests/test_root.py",
        "frontend/tests/ui.test.mjs",
        "e2e/walk_smoke.mjs",
    ],
)
def test_deleted_test_file_flagged(path: str) -> None:
    diff = (
        f"diff --git a/{path} b/{path}\n"
        "deleted file mode 100644\n"
        f"--- a/{path}\n"
        "+++ /dev/null\n"
        "@@ -1 +0,0 @@\n"
        "-// removed\n"
    )
    findings = guard.analyze_diff(diff)
    assert [f.category for f in findings] == ["deleted_test_file"]
    assert findings[0].path == path


def test_deleted_or_renamed_python_test_flagged() -> None:
    diff = (
        "diff --git a/backend/tests/test_foo.py b/backend/tests/test_foo.py\n"
        "--- a/backend/tests/test_foo.py\n"
        "+++ b/backend/tests/test_foo.py\n"
        "@@ -10 +10,0 @@\n"
        "-def test_sync_case():\n"
        "@@ -20 +19,0 @@\n"
        "-async def test_async_case():\n"
    )
    findings = guard.analyze_diff(diff)
    assert len(findings) == 2
    assert all(f.category == "deleted_or_renamed_test" for f in findings)
    assert "test_sync_case" in findings[0].detail
    assert "test_async_case" in findings[1].detail


def test_moved_python_test_in_same_file_not_flagged() -> None:
    diff = (
        "diff --git a/backend/tests/test_foo.py b/backend/tests/test_foo.py\n"
        "--- a/backend/tests/test_foo.py\n"
        "+++ b/backend/tests/test_foo.py\n"
        "@@ -10 +10,0 @@\n"
        "-def test_moved():\n"
        "@@ -40,0 +40 @@\n"
        "+def test_moved():\n"
    )
    assert guard.analyze_diff(diff) == []


def test_deleted_or_renamed_mjs_test_flagged() -> None:
    diff = (
        "diff --git a/frontend/tests/app.test.mjs b/frontend/tests/app.test.mjs\n"
        "--- a/frontend/tests/app.test.mjs\n"
        "+++ b/frontend/tests/app.test.mjs\n"
        "@@ -5 +5,0 @@\n"
        '-test("renders panel", () => {\n'
        "@@ -15 +14,0 @@\n"
        "-it('handles click', () => {\n"
    )
    findings = guard.analyze_diff(diff)
    assert len(findings) == 2
    assert all(f.category == "deleted_or_renamed_test" for f in findings)


@pytest.mark.parametrize(
    "marker",
    [
        "@pytest.mark.skip(reason='later')",
        "@pytest.mark.skipif(True, reason='os')",
        "@pytest.mark.xfail(reason='broken')",
        "    pytest.skip('later')",
        "    pytest.xfail('known')",
        "@unittest.skip('disabled')",
        "test.skip('skipped', () => {});",
        "it.skip('skipped', () => {});",
        "describe.skip('suite', () => {});",
    ],
)
def test_skipped_or_silenced_markers_flagged(marker: str) -> None:
    diff = (
        "diff --git a/backend/tests/test_bar.py b/backend/tests/test_bar.py\n"
        "--- a/backend/tests/test_bar.py\n"
        "+++ b/backend/tests/test_bar.py\n"
        "@@ -1,0 +2 @@\n"
        f"+{marker}\n"
    )
    findings = guard.analyze_diff(diff)
    assert any(f.category == "skipped_or_silenced_test" for f in findings)


def test_skip_marker_inside_string_literal_not_flagged() -> None:
    diff = (
        "diff --git a/backend/tests/test_bar.py b/backend/tests/test_bar.py\n"
        "--- a/backend/tests/test_bar.py\n"
        "+++ b/backend/tests/test_bar.py\n"
        "@@ -1,0 +2,3 @@\n"
        '+SAMPLE = "@pytest.mark.skip(reason=\'fixture\')"\n'
        "+# mention pytest.skip( in comment\n"
    )
    assert guard.analyze_diff(diff) == []


@pytest.mark.parametrize(
    ("path", "comment_prefix"),
    [
        ("backend/tests/test_bar.py", "#"),
        ("frontend/tests/bar.test.mjs", "//"),
    ],
)
def test_commented_out_assert_flagged(path: str, comment_prefix: str) -> None:
    diff = (
        f"diff --git a/{path} b/{path}\n"
        f"--- a/{path}\n"
        f"+++ b/{path}\n"
        "@@ -10 +10 @@\n"
        "-    assert result == 1\n"
        f"+    {comment_prefix} assert result == 1\n"
    )
    findings = guard.analyze_diff(diff)
    assert any(f.category == "skipped_or_silenced_test" for f in findings)


@pytest.mark.parametrize(
    "added_line",
    [
        "        continue-on-error: true",
        "        if: false",
        "          pytest -q || true",
        "          python -m ruff check app || true",
        "          npm run build || true",
        "          python scripts/check_spec_status.py || true",
        "          node e2e/walk.mjs out || true",
    ],
)
def test_weakened_ci_gate_flagged(added_line: str) -> None:
    diff = (
        "diff --git a/.github/workflows/ci.yml b/.github/workflows/ci.yml\n"
        "--- a/.github/workflows/ci.yml\n"
        "+++ b/.github/workflows/ci.yml\n"
        "@@ -100,0 +101 @@\n"
        f"+{added_line}\n"
    )
    findings = guard.analyze_diff(diff)
    assert [f.category for f in findings] == ["weakened_ci_gate"]


def test_frozen_conformance_modified_flagged() -> None:
    diff = (
        "diff --git a/backend/tests/core/test_routing_conformance.py "
        "b/backend/tests/core/test_routing_conformance.py\n"
        "--- a/backend/tests/core/test_routing_conformance.py\n"
        "+++ b/backend/tests/core/test_routing_conformance.py\n"
        "@@ -1,0 +2 @@\n"
        "+# harmless comment\n"
    )
    findings = guard.analyze_diff(diff)
    assert [f.category for f in findings] == ["frozen_conformance_modified"]


def test_changed_expected_value_and_tolerance_flagged() -> None:
    diff = (
        "diff --git a/backend/tests/test_solver.py b/backend/tests/test_solver.py\n"
        "--- a/backend/tests/test_solver.py\n"
        "+++ b/backend/tests/test_solver.py\n"
        "@@ -12 +12 @@\n"
        "-    assert val == pytest.approx(10.0, rel=1e-6)\n"
        "+    assert val == pytest.approx(10.0, rel=1e-2)\n"
        "diff --git a/backend/tests/fixtures/golden_output.json "
        "b/backend/tests/fixtures/golden_output.json\n"
        "--- a/backend/tests/fixtures/golden_output.json\n"
        "+++ b/backend/tests/fixtures/golden_output.json\n"
        "@@ -3 +3 @@\n"
        '-  "EXPECTED_SCORE": 99\n'
        '+  "EXPECTED_SCORE": 75\n'
    )
    findings = guard.analyze_diff(diff)
    assert [f.category for f in findings] == [
        "changed_expected_value",
        "changed_expected_value",
    ]


def test_pure_additions_and_non_literal_refactor_not_flagged() -> None:
    diff = (
        "diff --git a/backend/tests/test_new.py b/backend/tests/test_new.py\n"
        "new file mode 100644\n"
        "--- /dev/null\n"
        "+++ b/backend/tests/test_new.py\n"
        "@@ -0,0 +1,4 @@\n"
        "+def test_brand_new():\n"
        "+    expected = 42\n"
        "+    assert expected == 42\n"
        "diff --git a/backend/tests/test_existing.py b/backend/tests/test_existing.py\n"
        "--- a/backend/tests/test_existing.py\n"
        "+++ b/backend/tests/test_existing.py\n"
        "@@ -5 +5 @@\n"
        "-    assert old_var == 42\n"
        "+    assert renamed_var == 42\n"
        "@@ -20,0 +21,2 @@\n"
        "+    assert extra == 'ok'\n"
    )
    assert guard.analyze_diff(diff) == []
    code, findings, _ = guard.evaluate_diff(diff, "")
    assert code == 0
    assert findings == []


@pytest.mark.parametrize(
    "body",
    [
        "",
        "**Never #8 justification:**",
        "**Never #8 justification:** none",
        "**Never #8 justification:** N/A",
        "**Never #8 justification:** na",
        "**Never #8 justification:** todo",
        "**Never #8 justification:** TBD",
        "**Never #8 justification:** <add reason>",
        "**Never #8 justification:** ...",
        "**Never #8 justification:** too short",
        "## Never #8 justification\n\nshort",
    ],
)
def test_invalid_or_missing_justification_fails(body: str) -> None:
    diff = (
        "diff --git a/backend/tests/test_x.py b/backend/tests/test_x.py\n"
        "--- a/backend/tests/test_x.py\n"
        "+++ b/backend/tests/test_x.py\n"
        "@@ -4 +4 @@\n"
        "-    assert count == 5\n"
        "+    assert count == 4\n"
    )
    code, findings, _ = guard.evaluate_diff(diff, body)
    assert code == 1
    assert len(findings) == 1


@pytest.mark.parametrize(
    "body",
    [
        "**Never #8 justification:** Updated expected count after fixing off-by-one bug in parser.",
        "Never #8 justification: Updated expected count after fixing off-by-one bug in parser.",
        "## Evidence\n\n## Never #8 justification\n\nUpdated expected count after fixing off-by-one bug in parser.\n\n## Residual risk\nNone\n",
    ],
)
def test_valid_justification_passes(body: str) -> None:
    diff = (
        "diff --git a/backend/tests/test_x.py b/backend/tests/test_x.py\n"
        "--- a/backend/tests/test_x.py\n"
        "+++ b/backend/tests/test_x.py\n"
        "@@ -4 +4 @@\n"
        "-    assert count == 5\n"
        "+    assert count == 4\n"
    )
    code, findings, _ = guard.evaluate_diff(diff, body)
    assert code == 0
    assert len(findings) == 1


def test_cli_event_non_pr_exits_zero(tmp_path: Path) -> None:
    event_file = tmp_path / "push_event.json"
    event_file.write_text(json.dumps({"ref": "refs/heads/master"}), encoding="utf-8")
    assert guard.main(["--event", str(event_file)]) == 0


def test_cli_event_pr_and_offline_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    diff_text = (
        "diff --git a/backend/tests/test_x.py b/backend/tests/test_x.py\n"
        "--- a/backend/tests/test_x.py\n"
        "+++ b/backend/tests/test_x.py\n"
        "@@ -4 +4 @@\n"
        "-    assert count == 5\n"
        "+    assert count == 4\n"
    )
    monkeypatch.setattr(guard, "_git_diff", lambda base, head: diff_text)

    bad_event = tmp_path / "pr_bad.json"
    bad_event.write_text(
        json.dumps(
            {
                "pull_request": {
                    "base": {"sha": "a" * 40},
                    "head": {"sha": "b" * 40},
                    "body": "No justification provided.",
                }
            }
        ),
        encoding="utf-8",
    )
    assert guard.main(["--event", str(bad_event)]) == 1

    good_event = tmp_path / "pr_good.json"
    good_event.write_text(
        json.dumps(
            {
                "pull_request": {
                    "base": {"sha": "a" * 40},
                    "head": {"sha": "b" * 40},
                    "body": "**Never #8 justification:** Corrected expected value after deterministic bug fix.",
                }
            }
        ),
        encoding="utf-8",
    )
    assert guard.main(["--event", str(good_event)]) == 0

    diff_file = tmp_path / "sample.diff"
    diff_file.write_text(diff_text, encoding="utf-8")
    body_file = tmp_path / "body.md"
    body_file.write_text(
        "## Never #8 justification\n\nCorrected expected value after deterministic bug fix.\n",
        encoding="utf-8",
    )
    assert (
        guard.main(["--diff-file", str(diff_file), "--pr-body-file", str(body_file)])
        == 0
    )

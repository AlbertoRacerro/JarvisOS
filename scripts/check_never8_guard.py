#!/usr/bin/env python3
"""Mechanical CI guard for AGENTS.md Never #8 (no silent test/expectation weakening)."""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath

REPO_ROOT = Path(__file__).resolve().parents[1]

DIFF_GIT_RE = re.compile(r"^diff --git a/(.+?) b/(.+)$")
HUNK_RE = re.compile(r"^@@ -\d+(?:,\d+)? \+\d+(?:,\d+)? @@")

PY_TEST_DEF_RE = re.compile(r"^\s*(?:async\s+)?def\s+(test_[A-Za-z0-9_]+)\s*\(")
JS_TEST_CALL_RE = re.compile(r"""^\s*(?:test|it)\s*\(\s*(['"`])(.+?)\1""")
COMMENTED_ASSERT_RE = re.compile(r"(?:#|//)\s*assert\b")

QUOTED_STR_RE = re.compile(
    r'"(?:\\.|[^"\\])*"'
    r"|'(?:\\.|[^'\\])*'"
    r"|`(?:\\.|[^`\\])*`"
)

SKIP_MARKERS = (
    "@pytest.mark.skip",
    "@pytest.mark.skipif",
    "@pytest.mark.xfail",
    "pytest.skip(",
    "pytest.xfail(",
    "unittest.skip",
    "test.skip(",
    "it.skip(",
    "describe.skip(",
)

CI_GATE_COMMANDS = ("pytest", "ruff", "npm run build", "check_", "node e2e/")
OR_TRUE_RE = re.compile(r"\|\|\s*true\b")
CONTINUE_ON_ERROR_RE = re.compile(r"\bcontinue-on-error:\s*true\b")
IF_FALSE_RE = re.compile(r"^\s*if:\s*false\b")

EXPECTATION_MARKERS = (
    "assert",
    "pytest.approx",
    "assertEqual",
    "assertAlmostEqual",
    "assert.equal",
    "assert.strictEqual",
    "assert.deepStrictEqual",
    "expected",
    "EXPECTED",
    "GOLDEN",
    "tol",
    "rtol",
    "atol",
    "rel=",
    "abs=",
)

LITERAL_RE = re.compile(
    r'"(?:\\.|[^"\\])*"'
    r"|'(?:\\.|[^'\\])*'"
    r"|`(?:\\.|[^`\\])*`"
    r"|\b\d+(?:\.\d+)?(?:[eE][+-]?\d+)?\b"
    r"|\b(?:True|False|None|true|false|null)\b"
)

INLINE_JUSTIFICATION_RE = re.compile(
    r"^\s*(?:\*\*Never\s*#8\s+justification:\*\*|Never\s*#8\s+justification:)[ \t]*(.*)$",
    re.IGNORECASE | re.MULTILINE,
)
SECTION_JUSTIFICATION_RE = re.compile(
    r"^##\s+Never\s*#8\s+justification\s*$\n(.*?)(?=^##\s|\Z)",
    re.IGNORECASE | re.MULTILINE | re.DOTALL,
)
PLACEHOLDER_EXACT = {"none", "n/a", "na", "todo", "tbd", "..."}
PLACEHOLDER_BRACKET_RE = re.compile(r"^<[^>]*>$")
MIN_JUSTIFICATION_CHARS = 20


class GuardError(RuntimeError):
    """Raised when inputs to the Never #8 guard cannot be read or parsed."""


@dataclass(frozen=True)
class Finding:
    path: str
    category: str
    detail: str


@dataclass
class DiffHunk:
    removed: list[str] = field(default_factory=list)
    added: list[str] = field(default_factory=list)


@dataclass
class FileDiff:
    path: str
    is_deleted: bool = False
    is_new: bool = False
    hunks: list[DiffHunk] = field(default_factory=list)


def _strip_diff_quotes(raw: str) -> str:
    if raw.startswith('"') and raw.endswith('"'):
        return raw[1:-1]
    return raw


def parse_unified_diff(diff_text: str) -> list[FileDiff]:
    """Parse git unified diff output into structured per-file hunks."""
    files: list[FileDiff] = []
    current_file: FileDiff | None = None
    current_hunk: DiffHunk | None = None

    for line in diff_text.splitlines():
        if line.startswith("diff --git "):
            match = DIFF_GIT_RE.match(line)
            if match:
                path_b = _strip_diff_quotes(match.group(2))
                current_file = FileDiff(path=path_b)
            else:
                parts = line.split()
                raw_path = parts[-1] if parts else ""
                raw_path = raw_path.removeprefix("b/")
                current_file = FileDiff(path=_strip_diff_quotes(raw_path))
            files.append(current_file)
            current_hunk = None
            continue

        if current_file is None:
            continue

        if current_hunk is None:
            if line.startswith("deleted file mode "):
                current_file.is_deleted = True
            elif line.startswith("new file mode "):
                current_file.is_new = True
            elif line.startswith("+++ /dev/null"):
                current_file.is_deleted = True
            elif line.startswith("+++ b/"):
                current_file.path = _strip_diff_quotes(line[6:])
            elif HUNK_RE.match(line):
                current_hunk = DiffHunk()
                current_file.hunks.append(current_hunk)
            continue

        if HUNK_RE.match(line):
            current_hunk = DiffHunk()
            current_file.hunks.append(current_hunk)
        elif line.startswith("-") and not line.startswith("--- "):
            current_hunk.removed.append(line[1:])
        elif line.startswith("+") and not line.startswith("+++ "):
            current_hunk.added.append(line[1:])

    return files


def _is_python_test_file(path: str) -> bool:
    p = PurePosixPath(path)
    parts = p.parts
    in_tests = parts[:2] == ("backend", "tests") or (len(parts) >= 2 and parts[0] == "tests")
    return in_tests and p.name.startswith("test_") and p.name.endswith(".py")


def _is_frontend_mjs_test_file(path: str) -> bool:
    p = PurePosixPath(path)
    parts = p.parts
    return len(parts) >= 3 and parts[:2] == ("frontend", "tests") and p.name.endswith(".mjs")


def _is_e2e_mjs_file(path: str) -> bool:
    p = PurePosixPath(path)
    parts = p.parts
    return len(parts) >= 2 and parts[0] == "e2e" and p.name.endswith(".mjs")


def _is_deletable_test_file(path: str) -> bool:
    return _is_python_test_file(path) or _is_frontend_mjs_test_file(path) or _is_e2e_mjs_file(path)


def _is_any_test_file(path: str) -> bool:
    p = PurePosixPath(path)
    parts = p.parts
    if parts[:2] == ("backend", "tests") or (len(parts) >= 2 and parts[0] == "tests"):
        return True
    if parts[:2] == ("frontend", "tests"):
        return True
    return len(parts) >= 2 and parts[0] == "e2e" and p.name.endswith(".mjs")


def _is_frozen_conformance_file(path: str) -> bool:
    p = PurePosixPath(path)
    return (
        p.parts[:2] == ("backend", "tests")
        and p.name.startswith("test_")
        and p.name.endswith("_conformance.py")
    )


def _is_workflow_file(path: str) -> bool:
    p = PurePosixPath(path)
    return p.parts[:2] == ("." + "github", "workflows") and p.suffix in {".yml", ".yaml"}


def _is_expected_or_golden_file(path: str) -> bool:
    name = PurePosixPath(path).name.lower()
    return "expected" in name or "golden" in name


def _check_deleted_or_renamed_tests(fdiff: FileDiff) -> list[Finding]:
    findings: list[Finding] = []
    if fdiff.is_deleted:
        return findings

    if _is_python_test_file(fdiff.path):
        removed_names: list[str] = []
        added_names: set[str] = set()
        for hunk in fdiff.hunks:
            for line in hunk.removed:
                m = PY_TEST_DEF_RE.match(line)
                if m and m.group(1) not in removed_names:
                    removed_names.append(m.group(1))
            for line in hunk.added:
                m = PY_TEST_DEF_RE.match(line)
                if m:
                    added_names.add(m.group(1))
        for name in removed_names:
            if name not in added_names:
                findings.append(
                    Finding(
                        fdiff.path,
                        "deleted_or_renamed_test",
                        f"removed Python test `{name}` without matching addition",
                    )
                )
    elif _is_frontend_mjs_test_file(fdiff.path):
        removed_names = []
        added_names = set()
        for hunk in fdiff.hunks:
            for line in hunk.removed:
                m = JS_TEST_CALL_RE.match(line)
                if m and m.group(2) not in removed_names:
                    removed_names.append(m.group(2))
            for line in hunk.added:
                m = JS_TEST_CALL_RE.match(line)
                if m:
                    added_names.add(m.group(2))
        for name in removed_names:
            if name not in added_names:
                findings.append(
                    Finding(
                        fdiff.path,
                        "deleted_or_renamed_test",
                        f"removed JS test {name!r} without matching addition",
                    )
                )

    return findings


def _check_skipped_or_silenced(fdiff: FileDiff) -> list[Finding]:
    if not _is_any_test_file(fdiff.path):
        return []
    findings: list[Finding] = []
    for hunk in fdiff.hunks:
        for line in hunk.added:
            stripped = line.lstrip()
            if not stripped.startswith(("#", "//")):
                code_only = QUOTED_STR_RE.sub("", line)
                for marker in SKIP_MARKERS:
                    if marker in code_only:
                        findings.append(
                            Finding(
                                fdiff.path,
                                "skipped_or_silenced_test",
                                f"added skip/xfail marker `{marker}`",
                            )
                        )
                        break
        has_removed_assert = any("assert" in line for line in hunk.removed)
        has_commented_assert = any(COMMENTED_ASSERT_RE.search(line) for line in hunk.added)
        if has_removed_assert and has_commented_assert:
            findings.append(
                Finding(
                    fdiff.path,
                    "skipped_or_silenced_test",
                    "commented out assertion in test hunk",
                )
            )
    return findings


def _check_weakened_ci_gate(fdiff: FileDiff) -> list[Finding]:
    if not _is_workflow_file(fdiff.path):
        return []
    findings: list[Finding] = []
    for hunk in fdiff.hunks:
        for line in hunk.added:
            stripped = line.strip()
            if stripped.startswith("#"):
                continue
            if CONTINUE_ON_ERROR_RE.search(line):
                findings.append(
                    Finding(
                        fdiff.path,
                        "weakened_ci_gate",
                        "added `continue-on-error: true` in workflow",
                    )
                )
            elif IF_FALSE_RE.search(line):
                findings.append(
                    Finding(
                        fdiff.path,
                        "weakened_ci_gate",
                        "added `if: false` in workflow",
                    )
                )
            elif OR_TRUE_RE.search(line) and any(cmd in line for cmd in CI_GATE_COMMANDS):
                findings.append(
                    Finding(
                        fdiff.path,
                        "weakened_ci_gate",
                        f"added `|| true` on CI gate command: `{stripped}`",
                    )
                )
    return findings


def _extract_literals(lines: list[str]) -> list[str]:
    literals: list[str] = []
    for line in lines:
        literals.extend(LITERAL_RE.findall(line))
    return literals


def _check_changed_expected_value(fdiff: FileDiff) -> list[Finding]:
    if fdiff.is_deleted:
        return []
    if not (_is_any_test_file(fdiff.path) or _is_expected_or_golden_file(fdiff.path)):
        return []
    findings: list[Finding] = []
    for hunk in fdiff.hunks:
        if not hunk.removed or not hunk.added:
            continue
        if not any(marker in line for line in hunk.removed for marker in EXPECTATION_MARKERS):
            continue
        removed_literals = _extract_literals(hunk.removed)
        added_literals = _extract_literals(hunk.added)
        if removed_literals != added_literals and (removed_literals or added_literals):
            findings.append(
                Finding(
                    fdiff.path,
                    "changed_expected_value",
                    "modified assertion or expectation literal/tolerance in existing hunk",
                )
            )
    return findings


def analyze_diff(diff_text: str) -> list[Finding]:
    """Inspect a unified diff and return all Never #8 findings."""
    findings: list[Finding] = []
    for fdiff in parse_unified_diff(diff_text):
        if fdiff.is_deleted and _is_deletable_test_file(fdiff.path):
            findings.append(
                Finding(fdiff.path, "deleted_test_file", "deleted test file")
            )
        if _is_frozen_conformance_file(fdiff.path):
            findings.append(
                Finding(
                    fdiff.path,
                    "frozen_conformance_modified",
                    "modified frozen conformance test file",
                )
            )
        findings.extend(_check_deleted_or_renamed_tests(fdiff))
        findings.extend(_check_skipped_or_silenced(fdiff))
        findings.extend(_check_weakened_ci_gate(fdiff))
        findings.extend(_check_changed_expected_value(fdiff))
    return findings


def extract_justification(pr_body: str) -> str | None:
    """Extract Never #8 justification text from a PR body, if present."""
    inline = INLINE_JUSTIFICATION_RE.search(pr_body)
    if inline:
        text = inline.group(1).strip()
        if text:
            return text
    section = SECTION_JUSTIFICATION_RE.search(pr_body)
    if section:
        text = section.group(1).strip()
        if text:
            return text
    return None


def is_valid_justification(text: str | None) -> bool:
    """Return True if the justification is non-placeholder and >= 20 non-whitespace chars."""
    if not text:
        return False
    stripped = text.strip()
    lowered = stripped.lower()
    if lowered in PLACEHOLDER_EXACT:
        return False
    if PLACEHOLDER_BRACKET_RE.fullmatch(stripped):
        return False
    non_ws = re.sub(r"\s+", "", stripped)
    return len(non_ws) >= MIN_JUSTIFICATION_CHARS


def evaluate_diff(diff_text: str, pr_body: str = "") -> tuple[int, list[Finding], str]:
    """Evaluate diff and PR body; return (exit_code, findings, status_message)."""
    findings = analyze_diff(diff_text)
    if not findings:
        return 0, [], "check_never8_guard: OK (no test/expectation weakening detected)"

    justification = extract_justification(pr_body)
    if is_valid_justification(justification):
        return (
            0,
            findings,
            "check_never8_guard: OK (findings acknowledged with explicit Never #8 justification)",
        )

    return (
        1,
        findings,
        (
            "check_never8_guard: FAIL: Never #8 findings require an explicit justification in the PR body.\n"
            "Add `**Never #8 justification:** <specific reason (>= 20 non-whitespace chars)>` "
            "or a `## Never #8 justification` section explaining why the change is valid."
        ),
    )


def _git_diff(base_sha: str, head_sha: str) -> str:
    proc = subprocess.run(
        ["git", "diff", "--unified=0", "--no-renames", base_sha, head_sha],
        cwd=REPO_ROOT,
        text=True,
        capture_output=True,
        check=False,
    )
    if proc.returncode != 0:
        raise GuardError(
            f"git diff {base_sha}..{head_sha} failed: {proc.stderr.strip()}"
        )
    return proc.stdout


def self_test() -> None:
    """Run built-in self-tests for all finding categories and justification rules."""
    deleted_file_diff = (
        "diff --git a/backend/tests/test_sample.py b/backend/tests/test_sample.py\n"
        "deleted file mode 100644\n"
        "--- a/backend/tests/test_sample.py\n"
        "+++ /dev/null\n"
        "@@ -1,2 +0,0 @@\n"
        "-def test_old():\n"
        "-    assert True\n"
    )
    assert any(f.category == "deleted_test_file" for f in analyze_diff(deleted_file_diff))

    removed_fn_diff = (
        "diff --git a/backend/tests/test_sample.py b/backend/tests/test_sample.py\n"
        "--- a/backend/tests/test_sample.py\n"
        "+++ b/backend/tests/test_sample.py\n"
        "@@ -10 +10,0 @@\n"
        "-def test_alpha():\n"
    )
    assert any(
        f.category == "deleted_or_renamed_test" for f in analyze_diff(removed_fn_diff)
    )

    skip_diff = (
        "diff --git a/backend/tests/test_sample.py b/backend/tests/test_sample.py\n"
        "--- a/backend/tests/test_sample.py\n"
        "+++ b/backend/tests/test_sample.py\n"
        "@@ -5,0 +6 @@\n"
        "+@pytest.mark.skip(reason='flaky')\n"
    )
    assert any(
        f.category == "skipped_or_silenced_test" for f in analyze_diff(skip_diff)
    )

    ci_diff = (
        "diff --git a/.github/workflows/ci.yml b/.github/workflows/ci.yml\n"
        "--- a/.github/workflows/ci.yml\n"
        "+++ b/.github/workflows/ci.yml\n"
        "@@ -20,0 +21 @@\n"
        "+          pytest -q || true\n"
    )
    assert any(f.category == "weakened_ci_gate" for f in analyze_diff(ci_diff))

    conformance_diff = (
        "diff --git a/backend/tests/test_api_conformance.py b/backend/tests/test_api_conformance.py\n"
        "--- a/backend/tests/test_api_conformance.py\n"
        "+++ b/backend/tests/test_api_conformance.py\n"
        "@@ -1 +1 @@\n"
        "-x = 1\n"
        "+x = 2\n"
    )
    assert any(
        f.category == "frozen_conformance_modified"
        for f in analyze_diff(conformance_diff)
    )

    changed_expected_diff = (
        "diff --git a/backend/tests/test_math.py b/backend/tests/test_math.py\n"
        "--- a/backend/tests/test_math.py\n"
        "+++ b/backend/tests/test_math.py\n"
        "@@ -8 +8 @@\n"
        "-    assert score == pytest.approx(0.95, rel=1e-6)\n"
        "+    assert score == pytest.approx(0.95, rel=1e-2)\n"
    )
    assert any(
        f.category == "changed_expected_value"
        for f in analyze_diff(changed_expected_diff)
    )

    pure_addition_diff = (
        "diff --git a/backend/tests/test_math.py b/backend/tests/test_math.py\n"
        "--- a/backend/tests/test_math.py\n"
        "+++ b/backend/tests/test_math.py\n"
        "@@ -12,0 +13,3 @@\n"
        "+def test_new_case():\n"
        "+    assert 2 + 2 == 4\n"
    )
    assert analyze_diff(pure_addition_diff) == []

    code, _, _ = evaluate_diff(changed_expected_diff, "**Never #8 justification:** TBD")
    assert code == 1
    code, _, _ = evaluate_diff(
        changed_expected_diff,
        "**Never #8 justification:** Tolerance relaxed after fixing unit conversion bug in solver.",
    )
    assert code == 0
    print("check_never8_guard: self-test OK")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Guard CI against silent AGENTS.md Never #8 test/expectation weakening."
    )
    parser.add_argument("--self-test", action="store_true")
    parser.add_argument("--event", type=Path)
    parser.add_argument("--base-sha")
    parser.add_argument("--head-sha")
    parser.add_argument("--diff-file", type=Path)
    parser.add_argument("--pr-body-file", type=Path)
    args = parser.parse_args(argv)

    try:
        if args.self_test:
            self_test()
            return 0

        pr_body = ""
        event_base: str | None = None
        event_head: str | None = None

        if args.event is not None:
            event_data = json.loads(args.event.read_text(encoding="utf-8"))
            pr = event_data.get("pull_request") if isinstance(event_data, dict) else None
            if not isinstance(pr, dict):
                print("check_never8_guard: OK (non-pull_request event)")
                return 0
            event_base = str((pr.get("base") or {}).get("sha") or "")
            event_head = str((pr.get("head") or {}).get("sha") or "")
            pr_body = str(pr.get("body") or "")

        if args.pr_body_file is not None:
            pr_body = args.pr_body_file.read_text(encoding="utf-8")

        if args.diff_file is not None:
            diff_text = args.diff_file.read_text(encoding="utf-8")
        else:
            base_sha = args.base_sha or event_base
            head_sha = args.head_sha or event_head
            if not base_sha or not head_sha:
                raise GuardError(
                    "provide --diff-file, --base-sha and --head-sha, or a pull_request --event"
                )
            diff_text = _git_diff(base_sha, head_sha)

        code, findings, message = evaluate_diff(diff_text, pr_body)
        for finding in findings:
            print(f"- [{finding.category}] {finding.path}: {finding.detail}")
        print(message)
        return code
    except (GuardError, OSError, json.JSONDecodeError, AssertionError) as exc:
        print(f"check_never8_guard: FAIL: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())

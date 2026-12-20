"""Tests for scripts/check_spec_status.py: spec registry gating rules."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "check_spec_status.py"
SPEC = importlib.util.spec_from_file_location("check_spec_status", SCRIPT)
assert SPEC and SPEC.loader
css = importlib.util.module_from_spec(SPEC)
sys.modules["check_spec_status"] = css
SPEC.loader.exec_module(css)


def make_registry(*rows: str) -> str:
    header = [
        "# Spec status and roadmap",
        "",
        "## Registry",
        "| Spec | Status | Implementation PR | Name | Depends on | Description |",
        "| --- | --- | --- | --- | --- | --- |",
    ]
    return "\n".join(header + list(rows))


def test_unlisted_dependency_parses_ok() -> None:
    """A row depending on an unlisted spec parses OK."""
    text = make_registry(
        "| 042 | in_review | [#100](https://example.com/pull/100) | Test | 999 | desc |"
    )
    rows = css.parse_registry(text)
    assert "042" in rows
    assert rows["042"]["deps"] == ["999"]


def test_implementation_passes_when_dependency_unlisted() -> None:
    """implementation() passes for an in_review row with the current PR whose only dependency is unlisted."""
    text = make_registry(
        "| 042 | in_review | [#100](https://example.com/pull/100) | Test | 999 | desc |"
    )
    rows = css.parse_registry(text)
    result = css.implementation(rows, 100, "042")
    assert result == "spec-status: PR #100 -> implementation 042: OK"


def test_implementation_fails_when_listed_dependency_is_ready() -> None:
    """implementation() still fails when a listed dependency is ready."""
    text = make_registry(
        "| 001 | ready | — | Base spec | — | base desc |",
        "| 042 | in_review | [#100](https://example.com/pull/100) | Test | 001 | desc |",
    )
    rows = css.parse_registry(text)
    with pytest.raises(css.GateError, match="unmerged dependencies: 001=ready"):
        css.implementation(rows, 100, "042")


def test_self_dependency_fails() -> None:
    """Self-dependency still fails in parse_registry."""
    text = make_registry(
        "| 042 | in_review | [#100](https://example.com/pull/100) | Test | 042 | desc |"
    )
    with pytest.raises(css.GateError, match="spec 042: self-dependency"):
        css.parse_registry(text)


def test_implementation_passes_when_row_is_merged() -> None:
    """implementation() passes for a merged row carrying the current PR."""
    text = make_registry(
        "| 042 | merged | [#100](https://example.com/pull/100) | Test | — | desc |"
    )
    rows = css.parse_registry(text)
    result = css.implementation(rows, 100, "042")
    assert result == "spec-status: PR #100 -> implementation 042: OK"


def test_implementation_fails_when_row_is_ready() -> None:
    """implementation() fails when the row is ready."""
    text = make_registry(
        "| 042 | ready | — | Test | — | desc |"
    )
    rows = css.parse_registry(text)
    with pytest.raises(css.GateError, match=r"spec 042: expected in_review or merged, found ready"):
        css.implementation(rows, 100, "042")


def test_open_specs_carry_a_plain_maintainer_sentence(tmp_path: Path) -> None:
    files = {
        "100-ok.md": "# 100\n\nStatus: ready\nPer il maintainer: avvisi solo quando serve una tua\ndecisione.\n\n## Goal\n",
        "101-missing.md": "# 101\n\n## Goal\n",
        "102-ref.md": "# 102\n\nPer il maintainer: segue il lavoro di #871.\n",
        "103-file.md": "# 103\n\nPer il maintainer: cambia scripts/relay_observe.py per il riepilogo.\n",
        "104-long.md": "# 104\n\nPer il maintainer: " + "parola " * 30 + "\n",
        "105-merged.md": "# 105\n\n## Goal\n",
        "106-spec.md": "# 106\n\nPer il maintainer: completa la Spec 490 sul riepilogo.\n",
    }
    for name, text in files.items():
        (tmp_path / name).write_text(text, encoding="utf-8")
    rows = css.parse_registry(make_registry(
        "| 100 | ready | — | OK | — | [Spec](100-ok.md): x |",
        "| 101 | planned | — | MISSING | — | [Spec](101-missing.md): x |",
        "| 102 | blocked | — | REF | — | [Spec](102-ref.md): x |",
        "| 103 | in_progress | — | FILE | — | [Spec](103-file.md): x |",
        "| 104 | planned | — | LONG | — | [Spec](104-long.md): x |",
        "| 105 | merged | — | MERGED | — | [Spec](105-merged.md): x |",
        "| 106 | planned | — | SPEC | — | [Spec](106-spec.md): x |",
        "| 107 | planned | — | NOFILE | — | no spec file yet |",
    ))
    problems = css.purpose_problems(rows, tmp_path)
    assert [p.split(":")[0] for p in problems] == ["spec 101", "spec 102", "spec 103", "spec 104", "spec 106"]
    assert "missing" in problems[0] and "longer than 160" in problems[3]


def test_every_open_spec_on_this_branch_has_its_sentence() -> None:
    registry = Path(__file__).resolve().parents[2] / "docs" / "specs" / "STATUS.md"
    assert css.purpose_problems(css.parse_registry(registry.read_text(encoding="utf-8")), registry.parent) == []


def test_purpose_gate_is_at_least_as_strict_as_the_digest_filter() -> None:
    ro_spec = importlib.util.spec_from_file_location("relay_observe", SCRIPT.parent / "relay_observe.py")
    relay_observe = importlib.util.module_from_spec(ro_spec)
    sys.modules["relay_observe"] = relay_observe
    ro_spec.loader.exec_module(relay_observe)
    for sentence in ("migliora backend/app senza blocchi.", "il codice ABCDEF1 cambia.", "vedi il file run.log.",
                     "lo script avvio.ps1 parte.", "la missione m-20261215 riparte."):
        assert relay_observe.machine_marker(sentence)
        assert css.PURPOSE_FORBIDDEN.search(sentence), sentence
    assert not css.PURPOSE_FORBIDDEN.search("il lavoro accadde senza intoppi.")

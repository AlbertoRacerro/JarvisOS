"""A compaction in the middle of a turn keeps, word for word, what the answer rests on."""

from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Any

from app.modules.agents.hermes import compaction_keeps as keeps
from app.modules.agents.hermes.worker_shim import format_turn_plan_summary

FORMULA = "Re = rho * v * D / mu  # Reynolds, Perry 8th ed. eq 6-5"
LAST_FORMULA = "dp = f * (L / D) * rho * v**2 / 2  # Darcy-Weisbach, f from Colebrook"
VISCOSITY = "viscosity = 8.9e-4 Pa s at 25 C"
PAGE = "https://example.org/pipe-flow"
ARCHIVE = "session-1_20261229_ab12cd34.json"


def _turn() -> list[dict[str, Any]]:
    """The user's message, thirty calculation steps with their answers, an archived result and a page read."""
    asked = ("Size the line. Flow 3.2 m3/h of water, pipe D = 0.025 m, length 40 m.\n" + ("Background text. " * 300) + "\n"
             + VISCOSITY + "\nWrite the pressure drop in kPa.")
    turns: list[dict[str, Any]] = [{"role": "user", "content": asked}]
    for step in range(30):
        code = FORMULA if step < 29 else LAST_FORMULA
        turns.append({"role": "assistant", "content": None, "tool_calls": [{"id": f"c{step}", "type": "function", "function": {
            "name": "mcp__jarvis__jarvis_python", "arguments": json.dumps({"grant_id": "g", "code": code})}}]})
        turns.append({"role": "tool", "tool_call_id": f"c{step}", "content": f"Re = {40000 + step}"})
    turns.append({"role": "assistant", "content": None, "tool_calls": [{"id": "w", "type": "function", "function": {
        "name": "mcp__jarvis__jarvis_browser_page_read", "arguments": json.dumps({"url": PAGE})}}]})
    turns.append({"role": "tool", "tool_call_id": "w",
                  "content": f"[Output archiviato: browser_page_read (90000 char) - contiene: a table. full result: {ARCHIVE}"})
    return turns


def _hermes_sections(summary: str, turns: list[dict[str, Any]]) -> str:
    """What Hermes appends itself: the user's messages, each cut at 4000 characters."""
    user = next(turn["content"] for turn in turns if turn["role"] == "user")
    cut = user[:4000] + " ...[elided]..." if len(user) > 4000 else user
    return summary + "\n\n## User Messages (verbatim, newest first)\n> " + cut.replace("\n", "\n> ")


def _compressor(*, keeping: bool) -> Any:
    compressor = SimpleNamespace(_augment_summary_lean=_hermes_sections)
    if keeping:
        keeps.keep_the_work(compressor)
    return compressor


def _kept(summary: str) -> dict[str, bool]:
    return {"current message whole": "Write the pressure drop in kPa." in summary,
            "number after the cut": VISCOSITY in summary,
            "formula as last used": LAST_FORMULA in summary,
            "its source note": "Darcy-Weisbach, f from Colebrook" in summary,
            "its result": "Re = 40029" in summary,
            "archive to reopen": ARCHIVE in summary,
            "page address": PAGE in summary}


def test_what_the_answer_rests_on_survives_a_compaction() -> None:
    turns = _turn()
    paraphrase = "## Found\nPressure drop from the friction factor and the Reynolds number."
    before = _kept(_compressor(keeping=False)._augment_summary_lean(paraphrase, turns))
    after = _kept(_compressor(keeping=True)._augment_summary_lean(paraphrase, turns))
    assert not any(before[name] for name in ("number after the cut", "formula as last used", "archive to reopen", "page address"))
    assert all(after.values()), after


def test_the_same_code_is_kept_once_with_its_last_result_and_the_rest_is_pointed_to() -> None:
    summary = _compressor(keeping=True)._augment_summary_lean("## Found\nx", _turn())
    assert summary.count(FORMULA) == 1 and "Re = 40028" in summary  # run 28 was the last to run that code
    assert "Re = 40000" not in summary  # replaced by the later run of the same code


def test_older_runs_that_do_not_fit_are_one_line_each(monkeypatch: Any) -> None:
    monkeypatch.setattr(keeps, "CALC_BUDGET_CHARS", 400)
    turns: list[dict[str, Any]] = []
    for step in range(12):
        turns.append({"role": "assistant", "content": None, "tool_calls": [{"id": f"c{step}", "type": "function", "function": {
            "name": "mcp__jarvis__jarvis_python", "arguments": json.dumps({"code": f"x{step} = {step} * 3.14159"})}}]})
        turns.append({"role": "tool", "tool_call_id": f"c{step}", "content": str(step)})
    summary = keeps.work_sections(turns, "")
    assert "x11 = 11 * 3.14159" in summary and "- jarvis_python step 2:" in summary and "x0 = 0 * 3.14159" in summary


def test_a_second_compaction_carries_the_first_ones_sections_forward() -> None:
    first = _compressor(keeping=True)._augment_summary_lean("## Found\nx", _turn())
    later = [{"role": "user", "content": "Now with a 60 m line."}, {"role": "assistant", "content": first},
             {"role": "assistant", "content": None, "tool_calls": [{"id": "n", "type": "function", "function": {
                 "name": "mcp__jarvis__jarvis_python", "arguments": json.dumps({"code": "L = 60  # m"})}}]},
             {"role": "tool", "tool_call_id": "n", "content": "ok"}]
    second = _compressor(keeping=True)._augment_summary_lean("## Found\nparaphrase again", later)
    assert LAST_FORMULA in second and "L = 60  # m" in second and ARCHIVE in second and PAGE in second


def test_nothing_is_added_twice_when_the_summary_already_has_it() -> None:
    turns = _turn()
    once = _compressor(keeping=True)._augment_summary_lean("## Found\nx", turns)
    assert keeps.work_sections(turns, once) == ""


def test_a_failure_in_the_harness_sections_never_costs_the_summary() -> None:
    compressor = SimpleNamespace(_augment_summary_lean=lambda summary, _turns: summary + "\n\nHermes' own")
    keeps.keep_the_work(compressor)
    assert compressor._augment_summary_lean("S", [{"role": "assistant", "tool_calls": 5}]) == "S\n\nHermes' own"
    keeps.keep_the_work(compressor)  # asking twice does not wrap twice


def test_findings_of_the_saved_plan_are_never_cut() -> None:
    value = "dp = f * (L / D) * rho * v**2 / 2 with f = 0.0256 from Colebrook at Re = 40029 and roughness 4.5e-5 m " * 3
    plan = {"steps": [{"id": f"s{n}", "title": "A step of the plan " * 6, "status": "done"} for n in range(40)],
            "findings": [{"key": "pressure_drop_formula", "value": value, "source_ref": "Perry 6-5"}]}
    summary = format_turn_plan_summary(plan, max_len=600)
    assert f"- pressure_drop_formula: {value} (Perry 6-5)" in summary
    assert "more steps]" in summary and summary.index("Findings:") > summary.index("Steps:")


def test_findings_that_do_not_fit_leave_oldest_first_with_the_way_to_read_them() -> None:
    plan = {"findings": [{"key": f"k{n}", "value": "v" * 100, "source_ref": "src"} for n in range(30)]}
    summary = format_turn_plan_summary(plan, max_len=1200)
    assert "k29: " + "v" * 100 in summary and "k0: " not in summary and len(summary) <= 1200
    assert "older findings: jarvis_turn_plan read_plan lists them whole" in summary

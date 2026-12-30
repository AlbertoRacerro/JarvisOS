"""The engineering library: format, levels, examples, equations, search, tool, sandbox."""

from __future__ import annotations

import json
import math
import os
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from app.modules import engineering_library as lib
from app.modules.engineering_library import equation_check, evaluate, local, packages, registry
from app.modules.engineering_library.units import to_unit
from tests.engineering_library_requests import EXACT_SETS, INSERT_REQUESTS, NEW_AREA_REQUESTS, NOT_IN_LIBRARY, REQUESTS

CATALOG = registry.load()
ENTRIES = [e for e in CATALOG.entries.values() if e["level"] != "package"]  # the entries kept and checked in the repository
REVIEWED_ONLY = CATALOG.entries["helical-critical-re-schmidt"]  # one reader so far, so it never reaches official


def test_there_are_entries_and_problem_types():
    assert len(ENTRIES) >= 35 and len(CATALOG.problems) >= 2
    assert {e["level"] for e in ENTRIES} <= set(registry.REPO_LEVELS)


@pytest.mark.parametrize("entry", ENTRIES, ids=lambda e: e["id"])
def test_entry_format_and_level_are_supported_by_recorded_checks(entry):
    assert registry.entry_problems(entry) == []
    assert registry.level_problems(entry) == []


def test_a_level_without_the_checks_that_support_it_is_refused():
    entry = dict(REVIEWED_ONLY)
    assert registry.level_problems({**entry, "checks": []})
    official = {**entry, "level": "official"}
    assert any("two readers" in p for p in registry.level_problems(official))
    one_reader = [c for c in entry["checks"] if c["kind"] != "source_read"] + \
        [{"kind": "source_read", "who": "reader-b", "when": "2026-12-29", "how": "read"}]
    assert any("two readers" in p for p in registry.level_problems({**official, "checks": one_reader}))
    assert registry.level_problems({**entry, "level": "draft"})  # drafts cannot live in the repository
    unopened = {**entry, "source": [{**entry["source"][0], "opened": False}]}
    assert any("not opened" in p for p in registry.level_problems(unopened))


def test_official_needs_two_readers_and_an_independent_rewrite_compared():
    entry = dict(REVIEWED_ONLY)
    checks = [c for c in entry["checks"] if c["kind"] != "source_read"] + [
        {"kind": "source_read", "who": "reader-b", "when": "2026-12-29", "how": "read the source cold"},
        {"kind": "source_read", "who": "reader-c", "when": "2026-12-29", "how": "read the source cold"}]
    official = {**entry, "level": "official", "checks": checks}
    assert any("independent rewrite" in p for p in registry.level_problems(official))
    compared = {"kind": "independent_rewrite_compared", "who": "reader-c", "when": "2026-12-29",
                "how": "rewritten from source and name only", "points": 60, "max_rel_diff": 1e-9, "tolerance": 1e-6}
    assert registry.level_problems({**official, "checks": checks + [compared]}) == []
    assert registry.level_problems({**official, "checks": checks + [{**compared, "points": 10}]})


def test_the_authors_reading_counts_as_the_first_of_the_two_readers_of_an_official_entry():
    entry = dict(REVIEWED_ONLY)
    own = [c for c in entry["checks"] if c["kind"] == "source_read"][0]
    second = {"kind": "source_read", "who": "reader-b", "when": "2026-12-29", "how": "read the source cold"}
    compared = {"kind": "independent_rewrite_compared", "who": "reader-b", "when": "2026-12-29",
                "how": "rewritten from source and name only", "points": 60, "max_rel_diff": 1e-9, "tolerance": 1e-6}
    rest = [c for c in entry["checks"] if c["kind"] != "independent_rewrite_compared"]
    official = {**entry, "level": "official"}
    assert registry.level_problems({**official, "checks": [*rest, second, compared]}) == []
    assert any("two readers" in p for p in registry.level_problems({**official, "checks": [*rest, compared]}))
    assert any("independent rewrite" in p for p in registry.level_problems({**official, "checks": [*rest, second]}))
    assert own["who"] == entry["author"]


def test_a_reported_problem_demotes_the_entry():
    entry = CATALOG.entries["nu-petukhov"]
    assert registry.effective_level(entry, []) == "reviewed"
    assert registry.effective_level(entry, [{"id": "nu-petukhov", "text": "wrong exponent"}]) == "draft"
    official = CATALOG.entries["blasius"]
    assert registry.effective_level(official, []) == "official"
    assert registry.effective_level(official, [{"id": "blasius"}]) == "reviewed"


@pytest.mark.parametrize("entry", ENTRIES, ids=lambda e: e["id"])
def test_worked_examples_are_reproduced(entry):
    assert evaluate.example_problems(entry) == []


@pytest.mark.parametrize("entry", ENTRIES, ids=lambda e: e["id"])
def test_the_readable_equation_is_the_function(entry):
    result = equation_check.compare(entry)
    if entry.get("equation_check") == "reader":
        assert result["checked"] == "reader" and entry["equation_check_note"]
    else:
        assert result["checked"] == "sympy" and result["points"] >= 10
        assert result["max_rel_diff"] < 1e-6, result


def test_variables_have_one_unit_and_one_definition():
    variables = registry.variables()
    for entry in ENTRIES:
        for item in entry["inputs"]:
            assert item["symbol"] in variables, f"{entry['id']}: {item['symbol']} is not in the registry"
            assert item["unit"] == variables[item["symbol"]]["unit"]


def test_problem_types_are_compact_and_their_links_resolve():
    from app.modules.consult.method_sheets import METHOD_SHEETS

    sheets = {sheet["id"] for sheet in METHOD_SHEETS}
    for problem in CATALOG.problems.values():
        assert registry.problem_format(problem) == []
        assert all(f in CATALOG.entries for f in problem["formulas"])
        assert problem.get("method_sheet") in sheets
    served = CATALOG.serves["nu-gnielinski"]
    assert "problem-tube-heat-transfer" in served
    assert "problems" not in CATALOG.entries["nu-gnielinski"]  # the link is stored in one place only
    card = lib.card("problem-tube-heat-transfer")
    assert card["note"] and "checks" not in card


def test_a_long_or_commanding_problem_note_is_refused():
    problem = dict(next(iter(CATALOG.problems.values())))
    assert registry.problem_format({**problem, "steps": ["a"] * 9})
    assert registry.problem_format({**problem, "steps": ["You must check this", "b", "c"]})


def test_tube_outlet_temperature_matches_a_numerical_integration_of_the_balance():
    h, D, L, m, cp, t_in, t_w = 800.0, 0.01, 1.2, 0.008, 4180.0, 293.15, 373.15
    T, steps = t_in, 20000
    for _ in range(steps):
        T += h * math.pi * D * (L / steps) * (t_w - T) / (m * cp)
    got = lib.calc("tube-outlet-temperature-isothermal-wall", h=h, D=D, L=L, m_dot=m, cp=cp, T_in=t_in, T_wall=t_w)
    assert got["T_out"] == pytest.approx(T, rel=1e-4)


# ---------------------------------------------------------------- search

def _ids(answer):
    return [row["id"] for row in answer.get("entries", [])]


def test_retrieval_hit_rate_in_the_first_three():
    misses = []
    for request, wanted in REQUESTS:
        top = _ids(lib.find(request))[:3]
        if not wanted & set(top):
            misses.append((request, sorted(wanted), top))
    total = len(REQUESTS)
    rate = 1 - len(misses) / total
    print(f"\nretrieval: {total - len(misses)}/{total} = {rate:.0%} in the first 3")
    for miss in misses:
        print("  MISS", miss)
    assert total >= 40 and rate >= 0.9


def test_retrieval_of_the_inserts_and_the_coil_words():
    misses = [(r, sorted(w), _ids(lib.find(r))[:3]) for r, w in INSERT_REQUESTS if not w & set(_ids(lib.find(r))[:3])]
    print(f"\ninsert retrieval: {len(INSERT_REQUESTS) - len(misses)}/{len(INSERT_REQUESTS)}")
    assert len(INSERT_REQUESTS) >= 15 and not misses, misses


def test_retrieval_of_fittings_pumps_stirred_vessels_mechanics_and_external_convection():
    misses = [(r, sorted(w), _ids(lib.find(r))[:3]) for r, w in NEW_AREA_REQUESTS if not w & set(_ids(lib.find(r))[:3])]
    print(f"\nnew-area retrieval: {len(NEW_AREA_REQUESTS) - len(misses)}/{len(NEW_AREA_REQUESTS)}")
    assert len(NEW_AREA_REQUESTS) >= 30 and len(misses) <= 0.1 * len(NEW_AREA_REQUESTS), misses


def test_a_wide_request_in_a_new_area_answers_with_branches_and_counts_not_a_cut_list():
    answer = lib.find("stirred tank")
    assert answer.get("branches") or answer["found"] <= lib.search.BROAD, answer.get("found")
    assert not (answer["found"] > answer["shown"] and not answer.get("branches"))


def test_the_subjects_line_groups_by_area_and_stays_short():
    line = "; ".join(lib.subjects())
    assert "mechanics of materials (" in line and "stirred tanks (" in line and len(line) < 300, line


def test_coil_alone_shows_both_groups_and_says_so():
    answer = lib.find("coil in a tube, Nusselt")
    ids = _ids(answer)
    assert any(i.startswith("wire-coil") for i in ids) and any(i.startswith("nu-helical") for i in ids)
    assert "ambiguous" in answer
    named = lib.find("wire coil insert, Nusselt")
    assert not any(i.startswith("nu-helical") for i in _ids(named)) and "ambiguous" not in named
    assert any("coiled tube" in line for line in named["not_listed"])


def test_what_the_request_leaves_out_is_named_with_counts():
    answer = lib.find("Nusselt number in a tube, laminar")
    text = " ".join(answer["not_listed"])
    assert "twisted tape" in text and "wire coil" in text and "helically coiled tube" in text
    assert "turbulent" in text  # entries of the other regime are named, not silently dropped


def test_what_the_library_does_not_have_is_said_and_written_to_the_missing_list(tmp_path: Path):
    for request in NOT_IN_LIBRARY:
        answer = lib.find(request, local_dir=tmp_path)
        assert answer.get("answer") in (lib.NOT_IN_LIBRARY, lib.NOTHING_WHOLE), (request, _ids(answer))
        assert (answer["answer"] == lib.NOTHING_WHOLE) == bool(answer.get("weaker_matches", {}).get("branches"))  # named, not only counted
        assert not answer.get("entries")
    rows = local.missing_list(tmp_path)
    assert len(rows) == len(NOT_IN_LIBRARY)
    assert all(set(row) == {"words", "at"} for row in rows)  # search words only


def test_a_filter_shows_everything_that_applies_and_nothing_of_other_subjects():
    for request, expected in EXACT_SETS:
        shown = {i for i in _ids(lib.find(request)) if registry.load().entries[i]["level"] != "package"}
        assert shown == expected, (request, shown ^ expected)


def test_a_broad_request_shows_branches_with_counts_not_a_silent_cut(monkeypatch):
    monkeypatch.setattr("app.modules.engineering_library.search.BROAD", 5)
    answer = lib.find("friction factor")
    assert answer["found"] > 5 and answer["shown"] == 0 and answer["branches"]
    assert sum(row["entries"] for row in answer["branches"]) == answer["found"]


def test_calculated_answer_with_spread_and_missing_inputs_named():
    known = {"rho": 998, "u": "2 m/s", "D": "10 mm", "mu": "1e-3 Pa s", "cp": 4180, "k": 0.6}
    answer = lib.find("turbulent nusselt number in a tube", known=known)
    valid = [row for row in answer["entries"] if "value" in row and "outside_range" not in row]
    assert len(valid) >= 3 and answer["spread_among_valid"][0]["quantity"] == "Nu"
    needs = {row["id"]: row["needs"] for row in answer["entries"] if "needs" in row}
    assert needs["nu-hausen-turbulent-entry"] == ["L [m]"]
    assert answer["they_differ_by"] and "valid" in answer["they_differ_by"]
    assert any("Re worked out" in note for note in answer["derived"])


def test_outside_the_validity_range_it_still_calculates_and_says_so():
    answer = lib.find("colburn nusselt", known={"Re": 2e4, "Pr": 7})
    row = next(r for r in answer["entries"] if r["id"] == "nu-colburn")
    assert row["value"]["Nu"] > 0 and row["outside_range"]


def test_the_water_tube_case_is_derived_from_the_given_values():
    known = {"fluid": "water", "D": "10 mm", "L": "1.5 m", "Q": "0.5 L/min", "T_wall": "100 degC", "T_in": "20 degC"}
    answer = lib.find("heat transfer coefficient in a tube", known=known)
    notes = " ".join(answer["derived"])
    assert "Re worked out" in notes and "Pr worked out" in notes
    outlet = lib.use("nu-gnielinski", known)
    assert outlet["result"]["value"]["Nu"] > 0


def test_suggest_is_a_cheap_pointer_that_never_returns_a_body():
    hint = lib.suggest("che coefficiente di scambio ho in un tubo turbolento?")
    assert hint["branches"] and all("open" in row for row in hint["branches"])
    assert "steps" not in json.dumps(hint) and "mistakes" not in json.dumps(hint)
    assert lib.suggest("buongiorno, che tempo fa oggi") == {}
    assert lib.suggest("") == {}


def test_package_functions_are_listed_after_the_curated_entries_and_are_callable():
    answer = lib.find("helical coil turbulent nusselt")
    levels = [row["level"] for row in answer["entries"]]
    assert "package" in levels and levels == sorted(levels, key=lambda level: level == "package")  # packages come last
    package = next(row for row in answer["entries"] if row["level"] == "package")
    assert package["id"].startswith(("fluids.", "ht.")) and "value" not in package
    assert registry.load().entries[package["id"]]["source"]
    value = lib.calc("fluids.friction.friction_factor_curved", Re=1e5, Di=0.01, Dc=0.2)
    assert value > 0


def test_drafts_are_only_reported_as_already_found(tmp_path: Path):
    local.save_draft(tmp_path, "Churchill friction factor all regimes", "Churchill 1977, Chem. Eng. 84(24)")
    answer = lib.find("churchill friction factor all regimes", local_dir=tmp_path)
    draft = answer["drafts_found"][0]
    assert draft["level"] == "draft" and "value" not in draft and draft["source"].startswith("Churchill")


def test_a_reported_problem_takes_the_entry_off_the_formula_list(tmp_path: Path):
    local.report_problem(tmp_path, "nu-petukhov", "exponent looks wrong")
    answer = lib.find("petukhov kirillov popov nusselt", local_dir=tmp_path)
    assert "nu-petukhov" not in _ids(answer)
    assert any(d["level"] == "draft" for d in answer["drafts_found"])


def test_browse_names_sub_branches_and_the_planned_empty_ones():
    root = lib.browse("")
    assert {row["name"] for row in root["sub_branches"]} >= {"fluid-mechanics", "heat-transfer"}
    assert root["planned_empty_branches"] == list(registry.PLANNED_BRANCHES)  # a branch with entries is no longer planned
    leaf = lib.browse("heat-transfer/internal-convection/laminar")
    assert {e["id"] for e in leaf["entries"]} >= {"nu-hausen-laminar-entry"}


def test_a_function_can_be_called_and_its_source_printed():
    value = lib.calc("nu-dittus-boelter", Re=1e5, Pr=1.2)
    assert value == pytest.approx(247.40036409449127) and value.warnings == ["heating = 1 assumed"]
    assert "def nu_dittus_boelter" in lib.source("nu-dittus-boelter")
    with pytest.raises(ValueError, match="missing inputs: Pr"):
        lib.calc("nu-dittus-boelter", Re=1e5)


# ---------------------------------------------------------------- tool

def _call(arguments: dict):
    from app.modules.ai.agent_contracts import AgentSessionRef, StructuredToolCall

    now = datetime.now(UTC)
    return StructuredToolCall(
        call_id="c1", capability_id="jarvis.formulas", grant_id="session-turn", correlation_id="c1", arguments=arguments,
        session_ref=AgentSessionRef(jarvis_thread_id="t", hermes_session_id="h", profile_id="default", workspace_id="ws",
                                    generation=1, upstream_revision="test"),
        requested_at=now, deadline_at=now + timedelta(minutes=1))


def test_the_tool_finds_uses_browses_records_and_refuses_bad_arguments(isolated_data_root):
    from app.modules.agents.hermes.formulas_tool import dispatch_formulas_tool

    found, error = dispatch_formulas_tool(_call({"q": "gnielinski", "known": {"Re": 5e4, "Pr": 7}}))
    assert error == "" and "nu-gnielinski" in _ids(found)
    card, _ = dispatch_formulas_tool(_call({"id": "nu-gnielinski"}))
    assert card["kind"] == "formula" and "example" not in card and "lib.calc('nu-gnielinski'" in card["call"]
    history, _ = dispatch_formulas_tool(_call({"id": "nu-gnielinski", "history": True}))
    assert history["example"]["origin"] and history["checks"]
    tree, _ = dispatch_formulas_tool(_call({"branch": "heat-transfer"}))
    assert tree["sub_branches"]
    reported, _ = dispatch_formulas_tool(_call({"id": "nu-petukhov", "report": "check the exponent"}))
    assert reported["level"] == "draft"
    saved, _ = dispatch_formulas_tool(_call({"draft": {"title": "X correlation", "source": "Y 1999"}}))
    assert "saved" in saved
    assert dispatch_formulas_tool(_call({"q": "x", "known": {"a": [1]}})) == (None, "invalid_arguments")
    assert dispatch_formulas_tool(_call({"bogus": 1})) == (None, "invalid_arguments")
    missing, _ = dispatch_formulas_tool(_call({"q": "melting point of aluminium"}))
    assert missing["answer"] == lib.NOTHING_WHOLE and missing["missing_recorded"] and missing["weaker_matches"]["branches"]


def test_the_tool_is_registered_everywhere_a_tool_must_be():
    from app.modules.agents.hermes.broker_mcp import _TOOLS
    from app.modules.agents.hermes.supervisor import _TOOL_CAPABILITIES, HERMES_TOOL_ALLOWLIST
    from app.modules.agents.hermes.worker_shim import ADMITTED_TOOLS

    assert any(t["name"] == "jarvis_formulas" for t in _TOOLS)
    assert _TOOL_CAPABILITIES["jarvis_formulas"] == "jarvis.formulas"
    assert "jarvis_formulas" in HERMES_TOOL_ALLOWLIST and "jarvis_formulas" in ADMITTED_TOOLS


# ---------------------------------------------------------------- the real sandbox

@pytest.fixture()
def sandbox(monkeypatch):
    """The runtime when the host can run bubblewrap, else None: those tests then check the mount arguments instead."""
    from app.core.config import get_settings
    from app.modules.studio_runtime import runtime

    monkeypatch.setenv("JARVISOS_STUDIO_USER_CODE_ENABLED", "1")
    get_settings.cache_clear()
    usable = os.getenv("JARVISOS_STUDIO_CI_SANDBOX_UNAVAILABLE") != "1" and runtime.status()["available"]
    yield runtime if usable else None
    get_settings.cache_clear()


def _mounts_the_library_read_only(tmp_path):
    from pathlib import Path

    from app.modules.studio_runtime import runtime

    args = runtime._args("bwrap", Path("/venv"), Path("/worker.py"), tmp_path)
    at = args.index("/opt/lib/engineering_library")
    return args[at - 2] == "--ro-bind" and args[at - 1].endswith("engineering_library")


def test_the_library_is_importable_and_callable_in_the_real_sandbox(sandbox, tmp_path):
    assert _mounts_the_library_read_only(tmp_path)
    if sandbox is None:
        return  # no bubblewrap here (CI runner): the mount arguments above are all that can be checked
    source = (
        "def main(inputs):\n"
        " import engineering_library as lib\n"
        " nu = lib.calc('nu-gnielinski', Re=5e4, Pr=7)\n"
        " answer = lib.find('pressure drop straight pipe', known={'rho': 998, 'u': '0.1 m/s', 'D': '10 mm', 'L': '1.5 m', 'mu': 1e-3})\n"
        " return {'nu': float(nu), 'src': lib.source('blasius').splitlines()[0], 'first': [e['id'] for e in answer['entries']][:1]}\n")
    run = sandbox.run(sandbox.RunRequest(source=source))
    assert run.classification == "ok", run.stderr
    assert run.result["nu"] == pytest.approx(lib.calc("nu-gnielinski", Re=5e4, Pr=7))
    assert run.result["src"].startswith("def blasius") and run.result["first"] == ["pressure-drop-straight-pipe"]


def test_the_library_cannot_be_written_from_the_sandbox(sandbox, tmp_path):
    assert _mounts_the_library_read_only(tmp_path)
    if sandbox is None:
        return
    source = ("def main(inputs):\n import engineering_library as lib, pathlib\n"
              " try:\n  (pathlib.Path(lib.__file__).parent / 'x.txt').write_text('x')\n  return 'written'\n"
              " except OSError:\n  return 'read-only'\n")
    run = sandbox.run(sandbox.RunRequest(source=source))
    assert run.classification == "ok" and run.result == "read-only"


def test_the_review_script_compares_an_independent_rewrite_and_records_only_a_pass(tmp_path, monkeypatch):
    from app.modules.engineering_library import review

    monkeypatch.setattr(registry, "CHECKS_DIR", tmp_path)
    good = tmp_path / "good.py"
    good.write_text("def f(Re, Pr, heating=1.0):\n    return 0.023 * Re ** 0.8 * Pr ** (0.3 + 0.1 * heating)\n")
    bad = tmp_path / "bad.py"
    bad.write_text("def f(Re, Pr, heating=1.0):\n    return 0.024 * Re ** 0.8 * Pr ** 0.4\n")
    assert review.main(["compare", "nu-dittus-boelter", str(good), "f", "--who", "reader-b"]) == 0
    recorded = json.loads((tmp_path / "nu-dittus-boelter.json").read_text())
    assert recorded[0]["points"] >= 50 and recorded[0]["kind"] == "independent_rewrite_compared"
    assert review.main(["compare", "nu-dittus-boelter", str(bad), "f", "--who", "reader-b"]) == 1
    assert len(json.loads((tmp_path / "nu-dittus-boelter.json").read_text())) == 1
    assert review.main(["compare", "nu-dittus-boelter", str(good), "f", "--who", "claude-sonnet-5.6 builder session"]) == 2


def test_geometry_that_cannot_exist_is_refused_with_a_clear_message():
    got = evaluate.run(CATALOG.entries["k-sudden-expansion"], {"D_small": 0.2, "D_large": 0.1})
    assert got["status"] == "error" and "D_large" in got["error"] and "larger" in got["error"]
    got = evaluate.run(CATALOG.entries["thick-wall-cylinder-lame"], {"P_int": 1e6, "r_in": 0.05, "r_out": 0.08, "r_at": 0.1})
    assert got["status"] == "error" and "between r_in" in got["error"]
    got = evaluate.run(CATALOG.entries["thick-wall-cylinder-lame"], {"P_int": 1e6, "r_in": 0.08, "r_out": 0.05, "r_at": 0.06})
    assert got["status"] == "error" and "r_out" in got["error"]


def test_a_range_flags_the_value_and_never_blocks_it():
    bend = evaluate.run(CATALOG.entries["k-bend-rounded-crane"], {"D": 0.1, "r_bend": 2.5, "bend_angle": 90.0})  # r/D = 25
    assert bend["status"] == "ok" and bend["values"][0]["value"] > 0 and not bend["in_range"]
    assert any(item["on"] == "r_over_D" for item in bend["outside_range"])
    cylinder = evaluate.run(CATALOG.entries["nu-churchill-bernstein-cylinder"], {"Re": 0.1, "Pr": 0.5})  # Re Pr = 0.05
    assert cylinder["status"] == "ok" and not cylinder["in_range"]
    plate = evaluate.run(CATALOG.entries["nu-flat-plate-turbulent-schlichting"], {"Re": 2e7, "Pr": 0.7})
    assert plate["status"] == "ok" and not plate["in_range"]
    ft = evaluate.run(CATALOG.entries["ft-crane-fully-turbulent-friction-factor"], {"D": 2.0})
    assert ft["status"] == "ok" and not ft["in_range"]


def test_the_second_reading_of_the_new_entries_is_recorded_only_where_the_source_is_firm():
    official = {e["id"] for e in ENTRIES if e["level"] == "official"}
    assert {"k-sudden-expansion", "euler-critical-load", "nu-churchill-chu-vertical-plate"} <= official
    for weak in ("k-bend-rounded-crane", "ft-crane-fully-turbulent-friction-factor", "k-sudden-contraction",
                 "blend-time-turbulent", "power-number-turbulent-rushton", "k-entrance-sharp"):
        assert CATALOG.entries[weak]["level"] == "reviewed", weak


def test_a_speed_in_turns_is_never_read_as_an_angular_speed():
    power = {"Np": 5, "rho": 1000, "Di": 0.3}
    for speed in ("150 rpm", "2.5 1/s", "2.5 rev/s", 2.5, "15.707963267948966 rad/s", "2.5 Hz"):
        assert lib.calc("impeller-power-from-power-number", N=speed, **power) == pytest.approx(189.84, rel=1e-3), speed
    assert lib.calc("fluids.mixing.Power_number" if "fluids.mixing.Power_number" in CATALOG.entries else "fluids.core.Power_number",
                    P="180 W", L=0.01, N="150 rpm", rho=800.0) == pytest.approx(180 / (800 * 2.5**3 * 0.01**5), rel=1e-6)


def test_a_temperature_difference_is_not_an_absolute_temperature():
    water = dict(rhol=957.854, rhog=0.595593, mul=2.79e-4, kl=0.680, Cpl=4217, Hvap=2.257e6, sigma=0.0589, Csf=0.011, n=1.26)
    assert lib.calc("ht.boiling_nucleic.Rohsenow", Te="4.9 °C", **water) == pytest.approx(lib.calc("ht.boiling_nucleic.Rohsenow", Te=4.9, **water))
    assert to_unit("9 degF", "K", difference=True) == pytest.approx(5.0)
    assert to_unit("20 °C", "K") == pytest.approx(293.15)


def test_a_small_positive_value_is_possible_and_zero_is_not():
    assert lib.calc("schmidt-number", nu=1e-6, D_diff=6.7e-10) == pytest.approx(1492.5, rel=1e-3)
    with pytest.raises(ValueError, match="must be positive"):
        lib.calc("schmidt-number", nu=1e-6, D_diff=0.0)


def test_the_printed_call_of_a_package_function_gives_the_calculated_result():
    known = {"V": "0.5 m/s", "L": "2 mm", "rho": 1000, "sigma": "0.072 N/m"}
    shown = lib.use("fluids.core.Weber", known)
    scope: dict = {"lib": lib}
    printed = shown["call"].replace("import engineering_library as lib\n", "")
    assert eval(printed, scope) == pytest.approx(next(iter(shown["result"]["value"].values())), rel=1e-5)  # noqa: S307 - our own text
    for value in known.values():
        assert repr(value) in shown["call"]


def test_defaults_misnamed_inputs_and_unchecked_ranges_are_said():
    bed = dict(dp=8e-4, voidage=0.4, vs=1e-3, rho=1e3, mu=1e-3)
    value = lib.calc("fluids.packed_bed.Ergun", H="2 m", **bed)
    said = " | ".join(value.warnings)
    assert "L = 1" in said and "H was given but this function does not use it" in said and "range not checked" in said
    result = lib.use("fluids.packed_bed.Ergun", {"H": "2 m", **bed})["result"]
    assert result["not_used"] == ["H"] and result["assumed"] and result["range_checked"] is False
    assert lib.calc("nu-gnielinski", Re=5e4, Pr=7).warnings == ["eD = 0 assumed"]  # a smooth pipe: said, not hidden


def test_flags_are_read_as_true_or_false():
    case = dict(Thi=100.0, Tho=60.0, Tci=30.0, Tco=40.2)
    parallel = lib.calc("ht.core.LMTD", counterflow=False, **case)
    assert parallel == pytest.approx(39.75, abs=0.01)
    assert lib.calc("ht.core.LMTD", counterflow="no", **case) == parallel != lib.calc("ht.core.LMTD", **case)
    with pytest.raises(ValueError, match="true or false"):
        lib.calc("ht.core.LMTD", counterflow="maybe", **case)


def test_a_function_that_solves_for_what_is_left_out():
    entry = CATALOG.entries["fluids.compressible.Weymouth"]
    case = dict(entry["examples"][0]["inputs"])
    flow = lib.calc(entry["id"], **case)
    assert flow == pytest.approx(entry["examples"][0]["expect"]["Q"])
    diameter = case.pop("D")
    assert lib.calc(entry["id"], Q=float(flow), **case) == pytest.approx(diameter, rel=1e-6)
    with pytest.raises(ValueError, match="all but one"):
        lib.calc(entry["id"], **case)


def test_the_search_does_not_say_missing_when_something_is_there():
    for words, wanted in {"void fraction bubble column": "voidage", "ebollizione nucleata": "boiling_nucleic", "Weymouth": "Weymouth",
                          "LMTD scambiatore controcorrente": "ht.core.LMTD",
                          "coefficiente di scambio termico ebollizione nucleata": "boiling_nucleic"}.items():
        answer = lib.find(words)
        assert wanted in str(answer), words
        assert "does not have" not in answer.get("answer", "") and not answer.get("too_broad", "").startswith("0 "), words
        assert not answer["request"]["typos_fixed"], words
    assert not lib.find("drift flux")["request"]["typos_fixed"]  # a word only a docstring uses is not a typing mistake


def test_units_the_docstrings_print_wrong_are_corrected():
    entry = CATALOG.entries["ht.boiling_nucleic.h_nucleic"]
    assert next(i["unit"] for i in entry["inputs"] if i["symbol"] == "Tsat") == "K" and entry["gives"][0]["unit"] == "W/m^2/K"
    for (name, _), unit in packages.UNIT_FIXES.items():  # a fix for a function that is gone or renamed is stale
        assert any(e["id"].endswith(f".{name}") and unit in str(e["inputs"]) + str(e["gives"]) for e in CATALOG.entries.values()), name


def test_a_value_that_cannot_be_read_is_not_called_missing():
    with pytest.raises(ValueError, match="cannot read '150 bananas'"):
        lib.calc("impeller-power-from-power-number", N="150 bananas", Np=5, rho=1000, Di=0.3)


def test_the_tool_takes_a_flag():
    from app.modules.agents.hermes.formulas_tool import dispatch_formulas_tool

    case = {"Thi": 100.0, "Tho": 60.0, "Tci": 30.0, "Tco": 40.2, "counterflow": False}
    answer, code = dispatch_formulas_tool(_call({"id": "ht.core.LMTD", "known": case}))
    assert code == "" and next(iter(answer["result"]["value"].values())) == pytest.approx(39.75, abs=0.01)

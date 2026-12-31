"""Local book folder of the engineering library: tables and curves read from the data folder, with invented data only."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from app.modules import engineering_library as lib
from app.modules.engineering_library import book, registry

SOURCE = "Invented Book, Table 1"
TABLE = {
    "id": "inv-metals", "title": "Invented metals", "kind": "table", "source": SOURCE, "section": "Materials / metals",
    "columns": [{"name": "name"}, {"name": "T", "unit": "degC"}, {"name": "k", "unit": "W/(m.K)", "what": "Heat conductivity (thermal conductivity)"}],
    "rows": [["Alpha steel", 0.0, 10.0], ["Alpha steel", 100.0, 20.0], ["Beta alloy", 0.0, 100.0], ["Beta alloy", 100.0, 80.0]],
}
WATER = {
    "id": "inv-water", "title": "Invented water properties", "kind": "table", "source": SOURCE, "section": "Materials / water",
    "columns": [{"name": "T", "unit": "degC"}, {"name": "rho", "unit": "kg/m3"}, {"name": "label"}],
    "rows": [[0.0, 1000.0, "cold"], [10.0, 990.0, "cool"], [20.0, 970.0, "cool"]],
}
CURVES = {
    "id": "inv-drag", "title": "Invented drag curves", "kind": "curves", "source": SOURCE, "section": "Charts",
    "x": {"name": "Re", "log": True}, "y": {"name": "C_D", "log": True},
    "curves": [{"label": "round body", "points": [[1.0, 100.0], [10.0, 10.0], [100.0, 1.0]], "error": {"decades": 0.1}},
               {"label": "flat disc", "points": [[1.0, 50.0], [100.0, 5.0]], "error": {"abs": 0.5}}],
}


@pytest.fixture
def folder(tmp_path: Path) -> Path:
    (tmp_path / "book").mkdir()
    (tmp_path / "book" / "a.json").write_text(json.dumps([TABLE, WATER]), encoding="utf-8")
    (tmp_path / "book" / "b.json").write_text(json.dumps(CURVES), encoding="utf-8")
    return tmp_path


def test_an_absent_book_folder_shows_nothing_and_raises_nothing(tmp_path: Path):
    answer = lib.find("thermal conductivity of steel", local_dir=tmp_path)
    assert "book" not in answer and "book_problems" not in answer
    assert lib.browse("", tmp_path)["sub_branches"] == lib.browse("")["sub_branches"]
    assert lib.use("inv-metals", {}, tmp_path)["error"].startswith("unknown id")


def test_tables_and_curves_are_found_with_their_source_and_the_matching_rows(folder: Path):
    answer = lib.find("heat conductivity of beta alloy", local_dir=folder)
    hit = answer["book"]["entries"][0]
    assert hit["id"] == "inv-metals" and hit["source"] == SOURCE and hit["level"] == "book"
    assert hit["matching_rows"] == ["Beta alloy"] and "k [W/(m.K)]" in hit["holds"]
    assert [e["id"] for e in lib.find("invented drag curves", local_dir=folder)["book"]["entries"]] == ["inv-drag"]
    assert "answer" not in answer  # something was found, so the library does not say it has nothing


def test_a_table_is_read_whole_at_a_row_and_interpolated_on_a_numeric_column(folder: Path):
    whole = lib.use("inv-metals", None, folder)
    assert len(whole["rows"]) == 4 and whole["source"] == SOURCE
    at_row = lib.use("inv-metals", {"row": "beta alloy", "T": 25}, folder)
    assert at_row["row"] == pytest.approx(["Beta alloy", 25.0, 95.0]) and "interpolation" in at_row["note"]
    outside = lib.use("inv-water", {"T": 50}, folder)
    assert outside["row"] == [20.0, 970.0, "cool"] and "outside the table" in outside["note"]
    assert lib.use("inv-metals", {"T": 25}, folder)["error"].startswith("T is not a single-valued numeric axis")
    assert "no row has all the words" in lib.use("inv-metals", {"row": "gamma"}, folder)["error"]


def test_a_curve_gives_its_value_with_the_stated_error_and_never_refuses(folder: Path):
    read = lib.use("inv-drag", {"x": 3.16227766, "curve": "round"}, folder)["read"][0]
    assert read["value"] == pytest.approx(10 ** 1.5, rel=1e-6) and "25.9 %" in read["reading_error"] and "0.1 decades" in read["reading_error"]
    both = lib.use("inv-drag", {"x": 10}, folder)["read"]
    assert [r["curve"] for r in both] == ["round body", "flat disc"] and both[1]["reading_error"] == "+-0.5 in y"
    beyond = lib.use("inv-drag", {"x": 1e6, "curve": "disc"}, folder)["read"][0]
    assert beyond["value"] == 5.0 and "outside the curve" in beyond["note"]
    assert lib.use("inv-drag", {}, folder)["curves"][0]["points"] == CURVES["curves"][0]["points"]  # nothing cut when not read at x
    assert "x must be a number" in lib.use("inv-drag", {"x": "abc"}, folder)["error"]


def test_a_large_table_is_never_cut_and_a_large_hit_list_is_shown_as_branches_with_counts(tmp_path: Path):
    rows = [[float(i), float(i) * 2.0] for i in range(500)]
    items = [{"id": "big", "title": "Invented big table of pumps", "kind": "table", "section": "Pumps / big", "columns": [{"name": "x"}, {"name": "y"}], "rows": rows}]
    items += [{"id": f"p{n}", "title": f"Invented pump chart {n}", "kind": "table", "section": f"Pumps / group {n % 3}",
               "columns": [{"name": "x"}, {"name": "y"}], "rows": [[1.0, 2.0]]} for n in range(30)]
    (tmp_path / "book").mkdir()
    (tmp_path / "book" / "p.json").write_text(json.dumps(items), encoding="utf-8")
    assert len(lib.use("big", {}, tmp_path)["rows"]) == 500
    answer = lib.find("invented pump", local_dir=tmp_path)["book"]
    assert answer["found"] == 31 and "entries" not in answer and sum(b["entries"] for b in answer["branches"]) == 31
    assert {b["branch"] for b in answer["branches"]} == {"book/pumps/big", "book/pumps/group-0", "book/pumps/group-1", "book/pumps/group-2"}
    assert lib.browse("book/pumps", tmp_path)["sub_branches"][0] == {"name": "big", "entries": 1}


def test_the_book_is_one_more_branch_of_the_root_and_malformed_files_are_reported(folder: Path):
    assert {"name": "book", "entries": 3} in lib.browse("", folder)["sub_branches"]
    assert {e["id"] for e in lib.browse("book/materials/metals", folder)["entries"]} == {"inv-metals"}
    (folder / "book" / "bad.json").write_text("{not json", encoding="utf-8")
    (folder / "book" / "odd.json").write_text(json.dumps({"id": "x", "title": "t", "kind": "table"}), encoding="utf-8")
    problems = lib.find("invented drag curves", local_dir=folder)["book_problems"]
    assert any(p.startswith("bad.json") for p in problems) and any("odd.json: a table needs columns and rows" in p for p in problems)
    assert book.load(folder)[0] and len(book.load(folder)[0]) == 3


def test_the_tool_reaches_the_book_through_the_same_arguments(folder: Path, monkeypatch):
    from app.modules.agents.hermes import formulas_tool

    monkeypatch.setattr(formulas_tool, "_local_dir", lambda: folder)
    from datetime import UTC, datetime, timedelta

    from app.modules.ai.agent_contracts import AgentSessionRef, StructuredToolCall

    def call(arguments: dict) -> dict:
        now = datetime.now(UTC)
        built = StructuredToolCall(
            call_id="c1", capability_id="jarvis.formulas", grant_id="session-turn", correlation_id="c1", arguments=arguments,
            session_ref=AgentSessionRef(jarvis_thread_id="t", hermes_session_id="h", profile_id="default", workspace_id="ws",
                                        generation=1, upstream_revision="test"),
            requested_at=now, deadline_at=now + timedelta(minutes=1))
        return formulas_tool.dispatch_formulas_tool(built)[0]

    assert call({"q": "invented drag curves"})["book"]["entries"][0]["id"] == "inv-drag"
    assert call({"id": "inv-drag", "known": {"x": 10, "curve": "round"}})["read"][0]["value"] == pytest.approx(10.0)
    assert call({"branch": "book/charts"})["entries"][0]["id"] == "inv-drag"


# ---------------------------------------------------------------- formulas of the data book (the page is a source, no table or chart is held)

def test_the_data_book_formulas_give_the_printed_numbers_and_flag_the_printed_ranges():
    assert lib.calc("tube-turbulent-nu", Re=1e5, Pr=7.0) == pytest.approx(0.027 * 1e5 ** 0.8 * 7.0 ** (1 / 3), rel=1e-6)
    assert lib.calc("tube-turbulent-sh", Re=1e5, Sc=700.0) == pytest.approx(0.027 * 1e5 ** 0.8 * 700.0 ** (1 / 3), rel=1e-6)
    assert lib.calc("tube-turbulent-nu", Re=5e3, Pr=7.0).warnings  # printed range Re > 1e4: calculated, and said
    assert lib.calc("tube-laminar-developing-local-nu", Gz_inv=0.01) == pytest.approx(1.08 * 0.01 ** (-1 / 3), rel=1e-6)


def test_the_t_junction_exponent_misprint_is_corrected_and_the_correction_is_checked_on_the_traced_curves():
    # sharp corner (r/D = 0): the page's traced curve reads 0.455 at Q2/Q3 = 0.5, i.e. 1.09 - 0.53 q - 1.48 q^2 with q = 0.5
    assert lib.calc("k-tee-converging-2-3", r_Dj=0.0, Q1_Q3=0.5) == pytest.approx(1.09 - 0.53 * 0.5 - 1.48 * 0.25, rel=1e-9)


def test_the_data_book_is_a_source_of_new_entries_and_of_entries_that_already_held_the_formula():
    cited = {e["id"] for e in registry.load().entries.values() if any("mt.248" in s.get("ref", "") for s in e.get("source", []))}
    assert len(cited) >= 80 and {"darcy-laminar", "blasius", "minor-loss-pressure-drop", "k-tee-converging-1-3"} <= cited
    for entry_id in cited:
        entry = registry.load().entries[entry_id]
        assert entry["level"] in ("reviewed", "official") and all(s["opened"] for s in entry["source"])


def test_a_search_says_how_many_share_only_part_of_the_words_and_names_them_all_when_asked() -> None:
    answer = lib.find("bubble rise velocity")
    count = answer["weaker_matches"]["found"]
    assert count > 10 and "branches" not in answer["weaker_matches"]
    named = lib.find("bubble rise velocity", weaker=True)["weaker_matches"]["branches"]
    assert sum(len(row["ids"]) for row in named) == count


def test_a_package_docstring_is_kept_whole_and_its_type_is_read_as_a_word() -> None:
    from app.modules.engineering_library import packages

    assert packages._kind("IntegratedSurfaceDatabaseStation") is None and packages._kind("float or None") == "number"
    assert packages._kind("float function") is None
    rows = {row["id"]: row for row in packages.entries()}
    assert max(len(row["pitfalls"]) for row in rows.values()) > 2_000
    assert rows["fluids.friction.material_roughness"]["pitfalls"].startswith("A name that is not in the table")
    assert not any("geocode" in name for name in rows)

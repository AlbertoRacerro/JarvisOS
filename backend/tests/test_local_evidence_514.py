"""Private chat distinguishes the population, the page and the grouping unit."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from app.modules.agents.hermes.document_chat import document_request
from app.modules.agents.hermes.document_counts import DocumentCounts, comparison_check
from app.modules.agents.hermes.local_documents import read_documents


def test_reporting_requires_configuration_and_clear_intent(monkeypatch, tmp_path: Path):
    monkeypatch.delenv("JARVISOS_DOCUMENT_ROOTS", raising=False)
    assert not document_request("Cosa mostra Adesso nel runtime?")
    monkeypatch.setenv("JARVISOS_DOCUMENT_ROOTS", json.dumps({"work": str(tmp_path)}))
    for prompt in ("Cosa mostra Adesso nel runtime?", "A che punto è l’analisi delle direttive?",
                   "Stato del supervisor", "come procede il lavoro?", "Registro degli impegni",
                   "Quali direttive restano aperte?"):
        assert document_request(prompt)
    for prompt in ("Adesso modifica il grafico", "stato termodinamico", "fai un’analisi",
                   "Calcola il lavoro fra lo stato iniziale e quello finale",
                   "Il lavoro è stato approvato. Aggiorna il progetto."):
        assert not document_request(prompt)


def test_counts_across_pages_and_files(tmp_path: Path):
    (tmp_path / "entries.jsonl").write_text('{"id":"a"}\n{"id":"b"}\n{"id":"c"}')
    (tmp_path / "final.md").write_text("| ID | note |\n| --- | --- |\n| `d` | x |\n| e | x |\n| f | x |\n")
    (tmp_path / "groups.json").write_text('{"items":[{"source_ids":["a","b"]},{"source_ids":["f"]}]}')
    counts = DocumentCounts()

    def read(name):
        out, status = read_documents({"work": tmp_path}, {"path": "work/" + name, "op": "read",
                                                         "max_lines": 1}, counts=counts)
        assert status == "ok" and out
        return out

    first = read("entries.jsonl")
    assert first["truncated"] and first["whole_file"]["distinct_ids"] == 3
    second = read("final.md")
    assert second["whole_file"]["literal_id_matches"] == [
        {"other": "work/entries.jsonl", "intersection": 0, "union": 6}]
    grouped = read("groups.json")
    evidence = grouped["whole_file"]
    assert evidence["id_to_group_reduction"] == 1 and evidence["multiple_id_rows"] == 1
    assert [r["intersection"] for r in evidence["literal_id_matches"]] == [2, 1]
    correction = comparison_check("Three sets of 3", [first, second, grouped])
    assert correction and "Answer:" in correction
    assert not comparison_check("Intersections 0, 2 and 1, reduction 1", [first, second, grouped])
    counts = DocumentCounts()
    assert not read("groups.json")["whole_file"]["literal_id_matches"]


@pytest.mark.parametrize("data", ['{"id": 1}\n{', '[', '{"items":0}', '[' * 2000])
def test_bad_files_have_no_totals(data):
    assert DocumentCounts().measure("x.json", data, bool) == {"counts_unavailable": True}


def test_missing_duplicates_and_private_fields(tmp_path: Path):
    (tmp_path / "rows.jsonl").write_text('{"id":"a","password":"withheld"}\n{"id":"a"}\n{}')
    out, _ = read_documents({"w": tmp_path}, {"path": "w/rows.jsonl", "op": "read"}, counts=DocumentCounts())
    assert out and "withheld" not in str(out)
    counts = out["whole_file"]
    assert counts["rows"] == 3 and counts["incomplete_rows"] == counts["duplicate_occurrences"] == 1
    assert "literal_id_matches" not in counts


def test_ambiguous_groups_and_examples_are_not_evidence():
    counts = DocumentCounts()
    data = '[{"id":1,"source_ids":[1,2]}, {"id":1,"source_ids":[3]}]'
    result = counts.measure("g.json", data, bool)["whole_file"]
    assert result["distinct_groups"] == 1 and "id_to_group_reduction" not in result
    assert counts.measure("g.json", '[{"id":"a","id":"b"}]', bool)["counts_unavailable"]
    table = "| ID | note |\n| --- | --- |\n| 8 | x |\n"
    assert counts.measure("x.md", "~~~\n" + table + "~~~\n" + table, bool)["whole_file"]["rows"] == 1
    assert counts.measure("x.md", table + r"| abc\|def | text |", bool)["counts_unavailable"]
    assert counts.measure("x.md", "| ID | note |\n| no |", bool)["counts_unavailable"]


def test_project_tree_and_plain_italian(monkeypatch, tmp_path: Path):
    from app.modules.agents.hermes.document_chat import project_branches
    from app.modules.agents.hermes.local_documents import project_tree

    tmp_path = tmp_path / "materials"
    tmp_path.mkdir()
    roots = {"Atlas": tmp_path, "atlas-notes": tmp_path / "absent", "other": tmp_path}
    monkeypatch.setenv("JARVISOS_DOCUMENT_ROOTS", json.dumps({k: str(v) for k, v in roots.items()}))
    for prompt in ("Hai accesso ad Atlas?", "Quali materiali hai su Atlas?", "Che cosa sai di Atlas?"):
        assert document_request(prompt)
        assert project_branches(prompt, roots) == ["Atlas", "atlas-notes"]
    assert not document_request("Quali materiali useresti per il serbatoio di Atlas?")
    assert not document_request("Cerca sul web Atlas")
    assert not document_request("Calcola l’indice di efficienza di Atlas")
    assert not document_request("Che relazione c’è tra portata e pressione per Atlas?")
    monkeypatch.setenv("JARVISOS_DOCUMENT_ROOTS", json.dumps({"Atlas-notes": str(tmp_path)}))
    assert document_request("Mostrami i documenti di Atlas")
    assert document_request("Leggi i file di Atlas")
    assert not document_request("network-atlas-notes/file.md")
    monkeypatch.setenv("JARVISOS_DOCUMENT_ROOTS", json.dumps({k: str(v) for k, v in roots.items()}))
    assert document_request("Confronta Atlas/source.md con una pagina online")
    (tmp_path / "reports").mkdir()
    (tmp_path / "secret.txt").write_text("hidden")
    (tmp_path / "shortcut").symlink_to(tmp_path / "reports")
    (tmp_path / "index.md").write_text("private body")
    tree = project_tree(roots, ["Atlas", "atlas-notes"])
    assert tree["branches"] == {"Atlas": {"files": ["index.md"], "directories": ["reports"], "partial": False},
                                "atlas-notes": {"unavailable": True}}
    assert str(tmp_path) not in str(tree)


def test_parallel_reads_are_compared_once():
    from concurrent.futures import ThreadPoolExecutor

    counts = DocumentCounts()
    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(lambda i: counts.measure(f"{i}.json", '[{"id":1}]', bool), range(4)))
    assert sum(len(row["whole_file"]["literal_id_matches"]) for row in results) == 6

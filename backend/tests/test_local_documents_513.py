"""Offline checks for the filesystem side of the local chat grant."""
from __future__ import annotations

import json
import os
import zipfile
from pathlib import Path
from typing import Any

import pytest

from app.modules.agents.hermes.local_documents import read_documents
from app.modules.ai.agent_contracts import MAX_JSON_PAYLOAD_CHARS
from app.modules.ai.thread_attachments import MAX_FILE_BYTES


def _ok(root: Path, op: str, path: str = "", **kwargs: Any) -> dict[str, Any]:
    value, status = read_documents({"work": root}, {"op": op, "path": path, **kwargs})
    assert value is not None and status == "ok"
    assert value["scope"] == "local" and value["confidentiality"] == "local_only"
    assert str(root) not in json.dumps(value)
    assert len(json.dumps(value)) <= MAX_JSON_PAYLOAD_CHARS
    return value


def test_discovery_and_search(tmp_path: Path) -> None:
    tmp_path = tmp_path / "documents"
    tmp_path.mkdir()
    docs = tmp_path / "Notes"
    docs.mkdir()
    (docs / "Summary.md").write_text("Overview\r\nFlow rate\r\nTotal flow", encoding="utf-8")
    (tmp_path / "sheet.csv").write_text("Category,Amount")
    assert _ok(tmp_path, "list")["directories"] == ["work"]
    listing = _ok(tmp_path, "list", "work/")
    assert listing["directories"] == ["work/Notes"] and listing["files"] == ["work/sheet.csv"]
    path = "work/Notes/Summary.md"
    assert _ok(tmp_path, "list", query="SUM")["files"] == [path]
    assert _ok(tmp_path, "list", "work", limit=1)["truncated"]
    found = _ok(tmp_path, "search", "work", query="FLOW", limit=1)
    assert found["matches"] == [{"path": path, "line": 2, "snippet": "Flow rate"}]
    assert found["truncated"]
    assert len(_ok(tmp_path, "search", path, query="flow")["matches"]) == 2
    assert _ok(tmp_path, "search", path, query="flow", max_lines=1)["matches"] == found["matches"]
    selected = _ok(tmp_path, "read", path, start_line=2, max_lines=1)
    assert selected["content"] == "Flow rate\n" and selected["end_line"] == 2
    assert _ok(tmp_path, "read", path, offset=selected["next_offset"])["content"] == "Total flow"


def test_read_past_attachment_limit(tmp_path: Path) -> None:
    raw = json.dumps({"data": "🌍" * 210_000, "tail": "done"}, ensure_ascii=False)
    (tmp_path / "large.json").write_text(raw, encoding="utf-8")
    value = _ok(tmp_path, "read", "work/large.json")
    assert value["truncated"] and value["content"] == raw[:value["next_offset"]]
    end = _ok(tmp_path, "read", "work/large.json", offset=210_000)
    assert end["content"] == raw[210_000:] and not end["truncated"]
    with (tmp_path / "big.md").open("wb") as stream:
        stream.truncate(MAX_FILE_BYTES + 1)
    assert read_documents({"work": tmp_path}, {"op": "read", "path": "work/big.md"})[0] is None
    assert _ok(tmp_path, "search", "work", query="absent")["truncated"]


def test_office_extraction_reports_clipping(tmp_path: Path) -> None:
    with zipfile.ZipFile(tmp_path / "report.docx", "w") as archive:
        archive.writestr("word/document.xml", "<document><p><t>Report" + "A" * 210_000 + "</t></p></document>")
    report = _ok(tmp_path, "read", "work/report.docx")
    assert report["content"].startswith("Report") and report["extraction_truncated"]


def test_containment_on_all_operations(tmp_path: Path) -> None:
    root = tmp_path / "shared"
    root.mkdir()
    outside = tmp_path / "outside.txt"
    outside.write_text("unavailable")
    (root / "alias.txt").symlink_to(outside)
    (root / "parent").symlink_to(tmp_path, target_is_directory=True)
    (root / "second.txt").hardlink_to(outside)
    os.mkfifo(root / "pipe.txt")
    for folder in (".git", "AppData"):
        (root / folder).mkdir()
        (root / folder / "info.txt").write_text("unavailable")
    for name in (".env.txt", "credentials.json", "passwords.md", "id_ed25519.txt", "other.key"):
        (root / name).write_text("unavailable")
    listing = _ok(root, "list", "work")
    assert not listing["directories"] and not listing["files"]
    assert not _ok(root, "list", query="txt")["files"]
    assert not _ok(root, "search", query="unavailable")["matches"]
    for path in ["../outside.txt", "parent/outside.txt", ".git/info.txt", "AppData/info.txt",
                 *(p.name for p in root.iterdir())]:
        assert read_documents({"work": root}, {"op": "read", "path": "work/" + path})[0] is None
    assert read_documents({"work": root / "parent"}, {"op": "list", "path": "work"})[0] is None


def test_screening_precedes_slice_and_search(tmp_path: Path) -> None:
    marker = "unavailable"
    (tmp_path / "notes.md").write_text(
        f'opening\n"password": "{marker}"\naccess_token={marker}\nclosing', encoding="utf-8")
    for offset in (0, 10, 21):
        result = _ok(tmp_path, "read", "work/notes.md", offset=offset)
        assert marker not in result["content"] and "closing" in result["content"]
    (tmp_path / "example.json").write_text(json.dumps({"private_key": marker}))
    assert marker not in _ok(tmp_path, "read", "work/example.json")["content"]
    assert not _ok(tmp_path, "search", query=marker)["matches"]


@pytest.mark.parametrize("args", [
    {"op": "list", "path": "/"}, {"op": "list", "path": "work/../"}, {"op": "list", "path": "work\\x"},
    {"op": "read", "path": "work/file.txt", "max_lines": True},
    {"op": "read", "path": "work/file.txt", "offset": -1},
    {"op": "list", "scope": "public"}, {"op": "search", "query": ""}, {"op": "write"},
])
def test_bad_calls(tmp_path: Path, args: dict[str, Any]) -> None:
    (tmp_path / "file.txt").write_text("example")
    assert read_documents({"work": tmp_path}, args) == (None, "invalid_arguments")


@pytest.mark.parametrize(("suffix", "record"), [
    ("txt", "Bearer\n{value}"),
    ("json", '"password"\n: "{value}"'),
    ("yaml", "password: |\n  {value}"),
    ("py", 'password = """\n{value}\n"""'),
    ("toml", 'password = """\n{value}\n"""'),
    ("xml", "<password>{value}</password>"),
    ("csv", "user,password\nname,{value}"),
    ("tsv", "user\tapi_key\nname\t{value}"),
    ("md", "| user | password |\n| name | {value} |"),
])
def test_multiline_and_structured_fields_are_withheld(tmp_path: Path, suffix: str, record: str) -> None:
    marker = "unavailable_value"
    name = f"document.{suffix}"
    (tmp_path / name).write_text(record.format(value=marker))
    roots = {"work": tmp_path}
    for arguments in ({"op": "read", "offset": 3}, {"op": "search", "query": marker}):
        assert read_documents(roots, {"path": "work/" + name, **arguments}) == (None, "invalid_arguments")
    assert not _ok(tmp_path, "search", "work", query=marker)["matches"]


def test_table_headers_guard_values_in_other_cells(tmp_path: Path) -> None:
    with zipfile.ZipFile(tmp_path / "table.xlsx", "w") as archive:
        archive.writestr("xl/workbook.xml", '<workbook><sheet name="Demo" id="1"/></workbook>')
        archive.writestr("xl/_rels/workbook.xml.rels", '<rels><link Id="1" Target="worksheets/sheet.xml"/></rels>')
        archive.writestr("xl/worksheets/sheet.xml", '<sheet><row><c r="A1"><v>password</v></c>'
                         '<c r="B1"><v>unavailable</v></c></row></sheet>')
    assert read_documents({"work": tmp_path}, {"path": "work/table.xlsx", "op": "read"})[0] is None

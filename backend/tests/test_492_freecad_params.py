"""Offline contract, route, rollback, and Hermes tool tests for Spec 492 (FREECAD-PARAMS-1)."""

from __future__ import annotations

import contextlib
import hashlib
import io
import json
import stat
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.core.bootstrap import initialize_storage
from app.core.database import open_sqlite_connection
from app.main import app as fastapi_app
from app.modules.agents.hermes import broker_mcp
from app.modules.agents.hermes import supervisor as supervisor_module
from app.modules.agents.hermes.provenance import _READ_TOOL_NAMES, extract_tool_numeric_evidence
from app.modules.agents.hermes.supervisor import (
    _TOOL_CAPABILITIES,
    HERMES_TOOL_ALLOWLIST,
    UPSTREAM_REVISION,
    dispatch_tool,
)
from app.modules.agents.hermes.tool_disclosure import TOOL_AREAS
from app.modules.agents.hermes.worker_shim import ADMITTED_TOOLS, pinned_config
from app.modules.ai.agent_contracts import AgentSessionRef, StructuredToolCall
from app.modules.ai.thread_service import _TOOL_ACTIVITY, _install_surface_grants, _turn_tools
from app.modules.bluecad import freecad_bridge, freecad_relay
from app.modules.bluecad.freecad_bridge import FreecadBridge, FreecadBridgeError
from app.modules.workspace_actions import service as wa_service
from app.modules.workspace_actions.models import SurfaceBrief, SurfaceRef
from app.modules.workspaces.service import list_workspaces


class FakeUnit:
    def __init__(self, signature: str) -> None:
        self.Signature = signature

    def __eq__(self, other: object) -> bool:
        return isinstance(other, FakeUnit) and self.Signature == other.Signature


class FakeQuantity:
    def __init__(self, value_mm_or_internal: float, factor: float, user_unit: str, signature: str) -> None:
        self.Value = value_mm_or_internal
        self._factor = factor
        self._user_unit = user_unit
        self.Unit = FakeUnit(signature)

    def getUserPreferred(self) -> tuple[str, float, str]:
        display = self.Value / self._factor if self._factor != 0 else self.Value
        return (f"{display:g} {self._user_unit}", self._factor, self._user_unit)


class FakeUnitsModule:
    _UNITS: dict[str, tuple[float, float, str, str]] = {
        "mm": (1.0, 1.0, "mm", "(1,0,0,0,0,0,0,0)"),
        "m": (1000.0, 1000.0, "m", "(1,0,0,0,0,0,0,0)"),
        "cm": (10.0, 10.0, "cm", "(1,0,0,0,0,0,0,0)"),
        "kg": (1.0, 1.0, "kg", "(0,1,0,0,0,0,0,0)"),
        "deg": (1.0, 1.0, "deg", "(0,0,0,0,0,0,0,1)"),
    }

    @classmethod
    def Quantity(cls, expr: str) -> FakeQuantity:
        text = expr.strip()
        if text.startswith("="):
            raise ValueError("not a literal")
        parts = text.split()
        if len(parts) == 1:
            try:
                num = float(parts[0])
            except ValueError:
                for unit_name, (scale, factor, user_unit, sig) in cls._UNITS.items():
                    if parts[0].endswith(unit_name):
                        val = float(parts[0][: -len(unit_name)])
                        return FakeQuantity(val * scale, factor, user_unit, sig)
                raise
            return FakeQuantity(num, 1.0, "", "(0,0,0,0,0,0,0,0)")
        if len(parts) == 2 and parts[1] in cls._UNITS:
            val = float(parts[0])
            scale, factor, user_unit, sig = cls._UNITS[parts[1]]
            return FakeQuantity(val * scale, factor, user_unit, sig)
        raise ValueError(f"unsupported quantity {expr!r}")


class FakeSpreadsheet:
    TypeId = "Spreadsheet::Sheet"

    def __init__(self, name: str = "Params", label: str = "Params") -> None:
        self.Name = name
        self.Label = label
        # cell -> {"alias": str | None, "contents": str, "value": Any}
        self._cells: dict[str, dict[str, Any]] = {
            "A1": {"alias": None, "contents": "Width label", "value": "Width label"},
            "B1": {"alias": "width", "contents": "1 m", "value": FakeQuantity(1000.0, 1000.0, "m", "(1,0,0,0,0,0,0,0)")},
            "B2": {"alias": "height", "contents": "200 mm", "value": FakeQuantity(200.0, 1.0, "mm", "(1,0,0,0,0,0,0,0)")},
            "B3": {"alias": "empty_param", "contents": "", "value": None},
            "B4": {"alias": "zero_factor_len", "contents": "42 mm", "value": FakeQuantity(42.0, 0.0, "mm", "(1,0,0,0,0,0,0,0)")},
            "B5": {"alias": "count", "contents": "4", "value": 4},
            "B6": {"alias": "mass", "contents": "2 kg", "value": FakeQuantity(2.0, 1.0, "kg", "(0,1,0,0,0,0,0,0)")},
        }
        self.fail_on_cell: dict[str, str] = {}
        self.coerce_restore_cell: str | None = None
        self.coerce_restore_expr: str | None = None
        self.last_set_calls: list[tuple[str, str]] = []

    @property
    def PropertiesList(self) -> list[str]:
        aliases = [info["alias"] for info in self._cells.values() if info["alias"]]
        return ["Label", "ExpressionEngine", *aliases]

    def getUsedCells(self) -> list[str]:
        # Intentionally omit empty aliased cell B3 to prove PropertiesList + getCellFromAlias catches it.
        return [cell for cell, info in self._cells.items() if info["contents"] != ""]

    def getAlias(self, cell: str) -> str | None:
        info = self._cells.get(cell)
        return info["alias"] if info else None

    def getCellFromAlias(self, alias: str) -> str | None:
        for cell, info in self._cells.items():
            if info["alias"] == alias:
                return cell
        return None

    def getContents(self, cell: str) -> str:
        return self._cells[cell]["contents"]

    def get(self, cell: str) -> Any:
        info = self._cells[cell]
        if info.get("eval_error"):
            raise RuntimeError("/opt/fake-host/secret-doc.FCStd: eval error")
        return info["value"]

    def set(self, cell: str, expr: str) -> None:
        # Must always receive a cell coordinate (e.g. "B1"), never an alias name!
        assert cell in self._cells, f"sheet.set must be called with resolved cell coordinate, got {cell!r}"
        self.last_set_calls.append((cell, expr))
        if (
            self.coerce_restore_cell == cell
            and (self.coerce_restore_expr is None or expr == self.coerce_restore_expr)
            and expr != self.fail_on_cell.get(cell)
        ):
            self.coerce_restore_cell = None
            self.coerce_restore_expr = None
            self._cells[cell]["contents"] = expr + " /* coerced */"
            return
        if cell in self.fail_on_cell and expr == self.fail_on_cell[cell]:
            self._cells[cell]["contents"] = expr
            raise RuntimeError("simulated set error")
        self._cells[cell]["contents"] = expr
        if expr == "=broken_formula":
            self._cells[cell]["eval_error"] = True
            return
        self._cells[cell]["eval_error"] = False
        if expr.lstrip().startswith("="):
            if expr.strip() == "=mass":
                self._cells[cell]["value"] = self._cells["B6"]["value"]
            elif expr.strip() == "=height * 2":
                self._cells[cell]["value"] = FakeQuantity(400.0, 1.0, "mm", "(1,0,0,0,0,0,0,0)")
            else:
                self._cells[cell]["value"] = 123.0
        else:
            try:
                qty = FakeUnitsModule.Quantity(expr)
                if qty.Unit.Signature == "(0,0,0,0,0,0,0,0)" and "." not in expr:
                    self._cells[cell]["value"] = int(float(expr))
                elif qty.Unit.Signature == "(0,0,0,0,0,0,0,0)":
                    self._cells[cell]["value"] = float(expr)
                else:
                    self._cells[cell]["value"] = qty
            except Exception:
                self._cells[cell]["value"] = expr


class FakeBodyObject:
    def __init__(self, name: str, type_id: str = "PartDesign::Body", valid: bool = True, state: list[str] | None = None) -> None:
        self.Name = name
        self.Label = name
        self.TypeId = type_id
        self._valid = valid
        self.State = state or []

    def isValid(self) -> bool:
        return self._valid

    def getStatusString(self) -> str:
        return "/opt/fake-host/secret-doc.FCStd: sensitive kernel message"


class FakeDocument:
    def __init__(self) -> None:
        self.Name = "Demo"
        self.sheet = FakeSpreadsheet()
        self.body = FakeBodyObject("Body")
        self.pre_broken = FakeBodyObject("PreBroken", valid=False, state=["Invalid"])
        self.Objects: list[Any] = [self.body, self.pre_broken, self.sheet]
        self.recompute_should_break_body = False
        self.recompute_leaves_body_broken_on_rollback = False
        self.recompute_count = 0

    def getObject(self, name: str) -> Any:
        for obj in self.Objects:
            if obj.Name == name:
                return obj
        return None

    def recompute(self) -> None:
        self.recompute_count += 1
        width_expr = self.sheet.getContents("B1")
        if self.recompute_should_break_body and width_expr == "999 mm":
            self.body._valid = False
            self.body.State = ["Invalid", "Error"]
        elif not self.recompute_leaves_body_broken_on_rollback:
            self.body._valid = True
            self.body.State = []

    def getErrorDescription(self, _obj: object) -> str:
        return r"C:\secret\user\path.FCStd: error description"


class FakeApp:
    Units = FakeUnitsModule

    def __init__(self) -> None:
        self.doc = FakeDocument()

    def getDocument(self, name: str) -> FakeDocument | None:
        return self.doc if name == "Demo" else None

    def listDocuments(self) -> dict[str, FakeDocument]:
        return {"Demo": self.doc}


@pytest.fixture
def freecad_peer(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    fake_app = FakeApp()
    calls: list[dict[str, Any]] = []
    token = "secret-mcp-token-492"

    class FakeResponse:
        status = 200

        def __init__(self, body: bytes, content_type: str = "application/json", status: int = 200) -> None:
            self.body = body
            self.content_type = content_type
            self.status = status

        def getheader(self, name: str, default: str = "") -> str:
            return self.content_type if name == "Content-Type" else default

        def read(self, size: int) -> bytes:
            return self.body[:size]

    class FakeConnection:
        def __init__(self, host: str, port: int, timeout: float) -> None:
            assert (host, port) == ("127.0.0.1", 39280)

        def request(self, verb: str, path: str, body: bytes, headers: dict[str, str]) -> None:
            req = json.loads(body)
            calls.append({"verb": verb, "path": path, "headers": headers, "request": req})
            self.req = req

        def getresponse(self) -> FakeResponse:
            args = self.req["params"]["arguments"]
            name = self.req["params"]["name"]
            assert name == "execute_python"
            output = io.StringIO()
            with contextlib.redirect_stdout(output):
                exec(args["code"], {"App": fake_app, "FreeCAD": fake_app})
            payload = {"has_more": False, "page": [{"stream": "stdout", "text": output.getvalue()}]}
            envelope = {"jsonrpc": "2.0", "id": 1, "result": {"content": [{"type": "text", "text": json.dumps(payload)}]}}
            return FakeResponse(json.dumps(envelope).encode("utf-8"))

        def close(self) -> None:
            pass

    monkeypatch.setattr(freecad_relay.http.client, "HTTPConnection", FakeConnection)

    class FakeProcess:
        def __init__(self, argv: list[str], **_kwargs: object) -> None:
            assert token not in json.dumps(argv)

        def communicate(self, request_line: str, timeout: float) -> tuple[str, None]:
            old_stdin = sys.stdin
            output = io.StringIO()
            sys.stdin = io.StringIO(request_line)
            try:
                with contextlib.redirect_stdout(output):
                    freecad_relay.main()
            finally:
                sys.stdin = old_stdin
            return output.getvalue(), None

    monkeypatch.setattr(freecad_bridge.subprocess, "Popen", FakeProcess)
    executable = tmp_path / "fake-python"
    executable.write_text("#!/bin/sh\nexec python3 \"$1\"\n", encoding="utf-8")
    executable.chmod(executable.stat().st_mode | stat.S_IXUSR)
    token_file = tmp_path / "token"
    token_file.write_text(token, encoding="utf-8")
    token_file.chmod(0o600)
    monkeypatch.setenv("JARVISOS_FREECAD_PYTHON_PATH", str(executable))
    monkeypatch.setenv("JARVISOS_FREECAD_PYTHON_SHA256", hashlib.sha256(executable.read_bytes()).hexdigest())
    monkeypatch.setenv("JARVISOS_FREECAD_MCP_TOKEN_FILE", str(token_file))
    yield fake_app, calls, token


def test_allowlist_script_structure_and_common_recompute_invariant() -> None:
    expected = (
        "ping",
        "list_documents",
        "get_objects",
        "get_object",
        "edit_object",
        "list_spreadsheets",
        "get_spreadsheet_params",
        "set_spreadsheet_params",
    )
    assert freecad_relay.FREECAD_ALLOWLIST == expected
    assert freecad_bridge.FREECAD_ALLOWLIST == expected
    assert "eight fixed FreeCAD scripts" in (freecad_relay.__doc__ or "")
    assert "recompute(" not in freecad_relay._COMMON
    for original in ("ping", "list_documents", "get_objects", "get_object", "edit_object"):
        assert "recompute(" not in freecad_relay._TEMPLATES[original]
    set_script = freecad_relay._script(
        "set_spreadsheet_params",
        {
            "doc_name": "Demo",
            "sheet_name": "Params",
            "edits": [{"alias": "width", "expected_expression": "1 m", "expression": "2 m"}],
        },
        expires_at=9999999999.0,
    )
    assert "sheet.getCellFromAlias(" in set_script
    assert "sheet.set(cell," in set_script
    assert "doc.recompute()" in set_script
    assert set_script.count("json.loads(") == 1


def test_validation_rejects_bad_identifiers_expressions_cross_doc_and_duplicates(freecad_peer) -> None:
    _, calls, _ = freecad_peer
    bridge = FreecadBridge()

    for bad_method in ("run_macro", "execute_python"):
        with pytest.raises(FreecadBridgeError) as err:
            bridge.request(bad_method, {})
        assert err.value.code == "FREECAD_METHOD_NOT_ALLOWED"

    for bad_id in ("Bad Name", "123abc", "Sheet\nX", "a" * 129, ""):
        with pytest.raises(FreecadBridgeError) as err:
            bridge.request("get_spreadsheet_params", {"doc_name": "Demo", "sheet_name": bad_id})
        assert err.value.code == "FREECAD_INVALID_IDENTIFIER"
        with pytest.raises(FreecadBridgeError) as err2:
            bridge.request(
                "set_spreadsheet_params",
                {
                    "doc_name": "Demo",
                    "sheet_name": "Params",
                    "edits": [{"alias": bad_id, "expected_expression": "1", "expression": "2"}],
                },
            )
        assert err2.value.code == "FREECAD_INVALID_IDENTIFIER"

    # Batch bounds 0 and 51, duplicate aliases
    for bad_edits in ([], [{"alias": f"a{i}", "expected_expression": "1", "expression": "2"} for i in range(51)]):
        with pytest.raises(FreecadBridgeError) as err:
            bridge.request("set_spreadsheet_params", {"doc_name": "Demo", "sheet_name": "Params", "edits": bad_edits})
        assert err.value.code == "FREECAD_INVALID_EDIT"
    with pytest.raises(FreecadBridgeError) as dup:
        bridge.request(
            "set_spreadsheet_params",
            {
                "doc_name": "Demo",
                "sheet_name": "Params",
                "edits": [
                    {"alias": "width", "expected_expression": "1 m", "expression": "2 m"},
                    {"alias": "width", "expected_expression": "1 m", "expression": "3 m"},
                ],
            },
        )
    assert dup.value.code == "FREECAD_INVALID_EDIT"

    # Bad expressions: control chars, newline, leading single-quote, >256 chars, empty
    for bad_expr in ("", "   ", "10\nmm", "10\x00mm", "10\x7fmm", "'text", " 'text", "1" * 257):
        with pytest.raises(FreecadBridgeError) as err:
            bridge.request(
                "set_spreadsheet_params",
                {
                    "doc_name": "Demo",
                    "sheet_name": "Params",
                    "edits": [{"alias": "width", "expected_expression": "1 m", "expression": bad_expr}],
                },
            )
        assert err.value.code == "FREECAD_INVALID_EXPRESSION"

    # Cross-document refs refused
    for cross_doc in ("=OtherDoc#Params.width", "=<<OtherDoc>>#Box.Length", "=<<Box>>.Length"):
        with pytest.raises(FreecadBridgeError) as err:
            bridge.request(
                "set_spreadsheet_params",
                {
                    "doc_name": "Demo",
                    "sheet_name": "Params",
                    "edits": [{"alias": "width", "expected_expression": "1 m", "expression": cross_doc}],
                },
            )
        assert err.value.code == "FREECAD_CROSS_DOCUMENT_REFUSED"

    # None of the pre-flight rejections touched the FreeCAD MCP peer
    assert calls == []


def test_list_spreadsheets_and_get_params_quantity_and_empty_alias(freecad_peer) -> None:
    bridge = FreecadBridge()
    sheets = bridge.request("list_spreadsheets", {"doc_name": "Demo"})
    assert sheets == [{"Name": "Params", "Label": "Params", "TypeId": "Spreadsheet::Sheet", "alias_count": 6}]

    with pytest.raises(FreecadBridgeError) as missing_doc:
        bridge.request("list_spreadsheets", {"doc_name": "Missing"})
    assert missing_doc.value.code == "FREECAD_DOCUMENT_NOT_FOUND"

    with pytest.raises(FreecadBridgeError) as missing_sheet:
        bridge.request("get_spreadsheet_params", {"doc_name": "Demo", "sheet_name": "MissingSheet"})
    assert missing_sheet.value.code == "FREECAD_SHEET_NOT_FOUND"

    params = bridge.request("get_spreadsheet_params", {"doc_name": "Demo", "sheet_name": "Params"})
    aliases = [item["alias"] for item in params]
    # Sorted by (alias, cell); unaliased A1 ("Width label") is never exposed; empty aliased B3 is included.
    assert aliases == ["count", "empty_param", "height", "mass", "width", "zero_factor_len"]
    by_alias = {item["alias"]: item for item in params}
    assert by_alias["width"]["value"] == 1.0
    assert by_alias["width"]["unit"] == "m"
    assert by_alias["width"]["internal_value"] == 1000.0
    assert by_alias["width"]["unit_signature"] == "(1,0,0,0,0,0,0,0)"
    assert by_alias["width"]["recompute_error"] is None

    assert by_alias["zero_factor_len"]["value"] == 42.0
    assert by_alias["zero_factor_len"]["recompute_error"] is None

    assert by_alias["empty_param"]["cell"] == "B3"
    assert by_alias["empty_param"]["value"] is None
    assert by_alias["empty_param"]["recompute_error"] == "FREECAD_CELL_EVAL_ERROR"


def test_unit_mismatch_preexisting_invalid_stale_expired_and_verified_rollback(
    freecad_peer, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake_app, _, token = freecad_peer
    bridge = FreecadBridge()

    # 1. Literal unit mismatch refused before write
    with pytest.raises(FreecadBridgeError) as mismatch:
        bridge.request(
            "set_spreadsheet_params",
            {
                "doc_name": "Demo",
                "sheet_name": "Params",
                "edits": [{"alias": "width", "expected_expression": "1 m", "expression": "10 kg"}],
            },
        )
    assert mismatch.value.code == "FREECAD_PROPERTY_UNIT_MISMATCH"
    assert fake_app.doc.sheet.getContents("B1") == "1 m"

    # 2. Compatible unit conversion (500 mm for 1 m) succeeds even with pre-existing invalid PreBroken
    ok = bridge.request(
        "set_spreadsheet_params",
        {
            "doc_name": "Demo",
            "sheet_name": "Params",
            "edits": [{"alias": "width", "expected_expression": "1 m", "expression": "500 mm"}],
        },
    )
    assert ok["success"] is True
    assert ok["mutation_outcome"] == "applied"
    assert ok["parameters"][0]["value"] == 500.0
    assert ok["parameters"][0]["unit"] == "mm"
    assert fake_app.doc.sheet.last_set_calls[-1] == ("B1", "500 mm")

    # 3. Single-doc formula unit mismatch post-recompute triggers verified rollback
    rb_formula = bridge.request(
        "set_spreadsheet_params",
        {
            "doc_name": "Demo",
            "sheet_name": "Params",
            "edits": [{"alias": "width", "expected_expression": "500 mm", "expression": "=mass"}],
        },
    )
    assert rb_formula["success"] is False
    assert rb_formula["mutation_outcome"] == "rolled_back"
    assert rb_formula["error_code"] == "FREECAD_PROPERTY_UNIT_MISMATCH"
    assert rb_formula["failed_aliases"] == [{"alias": "width", "cell": "B1", "error_code": "FREECAD_PROPERTY_UNIT_MISMATCH"}]
    assert fake_app.doc.sheet.getContents("B1") == "500 mm"

    # 4. Newly invalid object during doc.recompute() triggers verified rollback without leaking paths
    fake_app.doc.recompute_should_break_body = True
    rb_body = bridge.request(
        "set_spreadsheet_params",
        {
            "doc_name": "Demo",
            "sheet_name": "Params",
            "edits": [{"alias": "width", "expected_expression": "500 mm", "expression": "999 mm"}],
        },
    )
    assert rb_body["success"] is False
    assert rb_body["mutation_outcome"] == "rolled_back"
    assert rb_body["error_code"] == "FREECAD_RECOMPUTE_FAILED"
    assert rb_body["invalid_objects"] == [{"name": "Body", "type_id": "PartDesign::Body", "state": ["Invalid", "Error"]}]
    assert fake_app.doc.sheet.getContents("B1") == "500 mm"
    dumped = json.dumps(rb_body)
    assert "/opt/fake-host" not in dumped
    assert "secret-doc" not in dumped
    assert token not in dumped
    fake_app.doc.recompute_should_break_body = False

    # 5. Stale preview and unknown alias
    with pytest.raises(FreecadBridgeError) as stale:
        bridge.request(
            "set_spreadsheet_params",
            {
                "doc_name": "Demo",
                "sheet_name": "Params",
                "edits": [{"alias": "width", "expected_expression": "1 m", "expression": "2 m"}],
            },
        )
    assert stale.value.code == "FREECAD_STALE_PREVIEW"

    with pytest.raises(FreecadBridgeError) as missing_alias:
        bridge.request(
            "set_spreadsheet_params",
            {
                "doc_name": "Demo",
                "sheet_name": "Params",
                "edits": [{"alias": "nonexistent", "expected_expression": "1 m", "expression": "2 m"}],
            },
        )
    assert missing_alias.value.code == "FREECAD_ALIAS_NOT_FOUND"

    # 6. Expired edit window
    monkeypatch.setattr(freecad_relay, "_EDIT_WINDOW_S", -1.0)
    with pytest.raises(FreecadBridgeError) as expired:
        bridge.request(
            "set_spreadsheet_params",
            {
                "doc_name": "Demo",
                "sheet_name": "Params",
                "edits": [{"alias": "width", "expected_expression": "500 mm", "expression": "600 mm"}],
            },
        )
    assert expired.value.code == "FREECAD_EDIT_EXPIRED"
    assert fake_app.doc.sheet.getContents("B1") == "500 mm"
    monkeypatch.setattr(freecad_relay, "_EDIT_WINDOW_S", 30.0)

    # 7. Unconfirmed rollback (contents coercion OR post-rollback invalid object remains) emits FREECAD_ROLLBACK_FAILED
    fake_app.doc.sheet.fail_on_cell["B1"] = "888 mm"
    fake_app.doc.sheet.coerce_restore_cell = "B1"
    with pytest.raises(FreecadBridgeError) as rb_failed:
        bridge.request(
            "set_spreadsheet_params",
            {
                "doc_name": "Demo",
                "sheet_name": "Params",
                "edits": [{"alias": "width", "expected_expression": "500 mm", "expression": "888 mm"}],
            },
        )
    assert rb_failed.value.code == "FREECAD_ROLLBACK_FAILED"

    # Reset B1, verify post-rollback invalid object remaining also emits FREECAD_ROLLBACK_FAILED
    fake_app.doc.sheet._cells["B1"]["contents"] = "500 mm"
    fake_app.doc.recompute_should_break_body = True
    fake_app.doc.recompute_leaves_body_broken_on_rollback = True
    with pytest.raises(FreecadBridgeError) as rb_invalid_remains:
        bridge.request(
            "set_spreadsheet_params",
            {
                "doc_name": "Demo",
                "sheet_name": "Params",
                "edits": [{"alias": "width", "expected_expression": "500 mm", "expression": "999 mm"}],
            },
        )
    assert rb_invalid_remains.value.code == "FREECAD_ROLLBACK_FAILED"


def test_http_routes_source_user_enforcement_single_call_and_history(freecad_peer) -> None:
    fake_app, calls, token = freecad_peer
    initialize_storage()
    workspace_id = list_workspaces()[0].id
    client = TestClient(fastapi_app)

    # Unknown workspace returns 404
    assert client.get("/workspaces/missing-ws/bluecad/freecad/documents/Demo/spreadsheets").status_code == 404

    sheets_resp = client.get(f"/workspaces/{workspace_id}/bluecad/freecad/documents/Demo/spreadsheets")
    assert sheets_resp.status_code == 200
    assert sheets_resp.json()[0]["Name"] == "Params"

    params_resp = client.get(f"/workspaces/{workspace_id}/bluecad/freecad/documents/Demo/spreadsheets/Params/parameters")
    assert params_resp.status_code == 200
    params_body = params_resp.json()
    assert params_body["snapshot_digest"].startswith("sha256:")
    assert len(params_body["parameters"]) == 6

    # Preview returns diff + snapshot_digest, and rejects literal unit mismatch
    bad_preview = client.post(
        f"/workspaces/{workspace_id}/bluecad/freecad/spreadsheets/preview",
        json={"document": "Demo", "sheet": "Params", "edits": [{"alias": "width", "expression": "10 kg"}]},
    )
    assert bad_preview.status_code == 409
    assert bad_preview.json()["detail"]["code"] == "FREECAD_PROPERTY_UNIT_MISMATCH"

    preview_resp = client.post(
        f"/workspaces/{workspace_id}/bluecad/freecad/spreadsheets/preview",
        json={"document": "Demo", "sheet": "Params", "edits": [{"alias": "width", "expression": "=height * 2"}]},
    )
    assert preview_resp.status_code == 200
    preview = preview_resp.json()
    assert preview["edits"][0]["old_expression"] == "1 m"
    assert preview["edits"][0]["old_value"] == 1.0
    assert preview["edits"][0]["unit"] == "m"
    assert preview["edits"][0]["new_expression"] == "=height * 2"

    # HTTP apply forbids client-supplied source
    forged_source = client.post(
        f"/workspaces/{workspace_id}/bluecad/freecad/spreadsheets/apply",
        json={
            "document": "Demo",
            "sheet": "Params",
            "edits": [{"alias": "width", "expected_expression": "1 m", "expression": "=height * 2"}],
            "source": "chat",
        },
    )
    assert forged_source.status_code == 422

    # Valid apply makes ONE single set_spreadsheet_params MCP call (no extra get_spreadsheet_params call)
    before_calls = len(calls)
    apply_resp = client.post(
        f"/workspaces/{workspace_id}/bluecad/freecad/spreadsheets/apply",
        json={
            "document": "Demo",
            "sheet": "Params",
            "snapshot_digest": preview["snapshot_digest"],
            "edits": [{"alias": "width", "expected_expression": "1 m", "expression": "=height * 2"}],
        },
    )
    assert apply_resp.status_code == 200
    apply_body = apply_resp.json()
    assert len(calls) - before_calls == 1
    assert "set_spreadsheet_params" in calls[-1]["request"]["params"]["arguments"]["code"]
    assert apply_body["source"] == "user"
    assert apply_body["outcome"] == {"success": True, "mutation_outcome": "applied"}
    assert apply_body["parameters"][0]["value"] == 400.0
    assert fake_app.doc.sheet.getContents("B1") == "=height * 2"
    applied_edit = apply_body["edits"][0]
    assert applied_edit["before_expression"] == "1 m"
    assert applied_edit["before_value"] == 1.0
    assert applied_edit["before_unit"] == "m"
    assert applied_edit["after_expression"] == "=height * 2"
    assert applied_edit["after_value"] == 400.0
    assert applied_edit["after_unit"] == "mm"

    # Ledger event FreecadSpreadsheetParamsApplied carries before/after expression, value, and unit
    with open_sqlite_connection(read_only=True) as connection:
        row = connection.execute(
            "SELECT payload FROM events WHERE workspace_id = ? AND event_type = 'FreecadSpreadsheetParamsApplied' ORDER BY rowid DESC LIMIT 1",
            (workspace_id,),
        ).fetchone()
    assert row is not None
    event_payload = json.loads(row["payload"])
    event_edit = event_payload["edits"][0]
    assert event_edit["before_expression"] == "1 m"
    assert event_edit["before_value"] == 1.0
    assert event_edit["before_unit"] == "m"
    assert event_edit["after_expression"] == "=height * 2"
    assert event_edit["after_value"] == 400.0
    assert event_edit["after_unit"] == "mm"

    # History route returns the logged FreecadSpreadsheetParamsApplied event without host paths or tokens
    history_resp = client.get(f"/workspaces/{workspace_id}/bluecad/freecad/spreadsheets/history")
    assert history_resp.status_code == 200
    history = history_resp.json()
    assert len(history) == 1
    assert history[0]["source"] == "user"
    assert history[0]["document"] == "Demo"
    assert history[0]["sheet"] == "Params"
    assert history[0]["outcome"]["mutation_outcome"] == "applied"
    hist_edit = history[0]["edits"][0]
    assert hist_edit["before_expression"] == "1 m"
    assert hist_edit["before_value"] == 1.0
    assert hist_edit["before_unit"] == "m"
    assert hist_edit["after_expression"] == "=height * 2"
    assert hist_edit["after_value"] == 400.0
    assert hist_edit["after_unit"] == "mm"
    assert token not in json.dumps(history)
    assert "/opt/fake-host" not in json.dumps(history)


def test_snapshot_digest_refuses_when_non_edited_alias_changes(freecad_peer) -> None:
    fake_app, _, _ = freecad_peer
    initialize_storage()
    workspace_id = list_workspaces()[0].id
    client = TestClient(fastapi_app)

    preview_resp = client.post(
        f"/workspaces/{workspace_id}/bluecad/freecad/spreadsheets/preview",
        json={"document": "Demo", "sheet": "Params", "edits": [{"alias": "width", "expression": "2 m"}]},
    )
    assert preview_resp.status_code == 200
    snapshot_digest = preview_resp.json()["snapshot_digest"]

    # Mutate a different, non-edited alias ('height' in B2) after preview.
    fake_app.doc.sheet.set("B2", "250 mm")
    set_calls_before = len(fake_app.doc.sheet.last_set_calls)
    recomputes_before = fake_app.doc.recompute_count

    stale_resp = client.post(
        f"/workspaces/{workspace_id}/bluecad/freecad/spreadsheets/apply",
        json={
            "document": "Demo",
            "sheet": "Params",
            "snapshot_digest": snapshot_digest,
            "edits": [{"alias": "width", "expected_expression": "1 m", "expression": "2 m"}],
        },
    )
    assert stale_resp.status_code == 409
    assert stale_resp.json()["detail"]["code"] == "FREECAD_STALE_PREVIEW"
    # Refusal happened atomically before any write or recompute; sheet is unchanged.
    assert len(fake_app.doc.sheet.last_set_calls) == set_calls_before
    assert fake_app.doc.recompute_count == recomputes_before
    assert fake_app.doc.sheet.getContents("B1") == "1 m"
    assert fake_app.doc.sheet.getContents("B2") == "250 mm"


def test_rolled_back_apply_logs_before_values_in_event_and_history(freecad_peer) -> None:
    fake_app, _, _ = freecad_peer
    initialize_storage()
    workspace_id = list_workspaces()[0].id
    client = TestClient(fastapi_app)

    preview_resp = client.post(
        f"/workspaces/{workspace_id}/bluecad/freecad/spreadsheets/preview",
        json={"document": "Demo", "sheet": "Params", "edits": [{"alias": "width", "expression": "999 mm"}]},
    )
    assert preview_resp.status_code == 200
    snapshot_digest = preview_resp.json()["snapshot_digest"]

    fake_app.doc.recompute_should_break_body = True
    rb_resp = client.post(
        f"/workspaces/{workspace_id}/bluecad/freecad/spreadsheets/apply",
        json={
            "document": "Demo",
            "sheet": "Params",
            "snapshot_digest": snapshot_digest,
            "edits": [{"alias": "width", "expected_expression": "1 m", "expression": "999 mm"}],
        },
    )
    fake_app.doc.recompute_should_break_body = False
    assert rb_resp.status_code == 200
    rb_body = rb_resp.json()
    assert rb_body["outcome"]["mutation_outcome"] == "rolled_back"
    assert rb_body["edits"][0]["before_expression"] == "1 m"
    assert rb_body["edits"][0]["before_value"] == 1.0
    assert rb_body["edits"][0]["before_unit"] == "m"
    assert rb_body["edits"][0]["after_expression"] is None
    assert rb_body["edits"][0]["after_value"] is None

    with open_sqlite_connection(read_only=True) as connection:
        row = connection.execute(
            "SELECT payload FROM events WHERE workspace_id = ? AND event_type = 'FreecadSpreadsheetParamsApplied' ORDER BY rowid DESC LIMIT 1",
            (workspace_id,),
        ).fetchone()
    assert row is not None
    ev_edit = json.loads(row["payload"])["edits"][0]
    assert ev_edit["before_expression"] == "1 m"
    assert ev_edit["before_value"] == 1.0
    assert ev_edit["before_unit"] == "m"
    assert ev_edit["after_expression"] is None
    assert ev_edit["after_value"] is None

    history_resp = client.get(f"/workspaces/{workspace_id}/bluecad/freecad/spreadsheets/history")
    assert history_resp.status_code == 200
    hist_edit = history_resp.json()[0]["edits"][0]
    assert hist_edit["before_expression"] == "1 m"
    assert hist_edit["before_value"] == 1.0
    assert hist_edit["before_unit"] == "m"
    assert hist_edit["after_expression"] is None
    assert hist_edit["after_value"] is None


def test_failed_rollback_preserves_structured_evidence_through_relay_bridge_service_and_ledger(
    freecad_peer,
) -> None:
    fake_app, _, token = freecad_peer
    initialize_storage()
    workspace_id = list_workspaces()[0].id
    client = TestClient(fastapi_app)

    # Scenario A: recompute invalidates Body and rollback fails to clear the invalid state.
    preview_a = client.post(
        f"/workspaces/{workspace_id}/bluecad/freecad/spreadsheets/preview",
        json={"document": "Demo", "sheet": "Params", "edits": [{"alias": "width", "expression": "999 mm"}]},
    )
    assert preview_a.status_code == 200
    digest_a = preview_a.json()["snapshot_digest"]

    fake_app.doc.recompute_should_break_body = True
    fake_app.doc.recompute_leaves_body_broken_on_rollback = True
    resp_a = client.post(
        f"/workspaces/{workspace_id}/bluecad/freecad/spreadsheets/apply",
        json={
            "document": "Demo",
            "sheet": "Params",
            "snapshot_digest": digest_a,
            "edits": [{"alias": "width", "expected_expression": "1 m", "expression": "999 mm"}],
        },
    )
    fake_app.doc.recompute_should_break_body = False
    fake_app.doc.recompute_leaves_body_broken_on_rollback = False
    assert resp_a.status_code == 502
    detail_a = resp_a.json()["detail"]
    assert detail_a["code"] == "FREECAD_ROLLBACK_FAILED"
    assert detail_a["cause_error_code"] == "FREECAD_RECOMPUTE_FAILED"
    assert detail_a["invalid_objects"] == [{"name": "Body", "type_id": "PartDesign::Body", "state": ["Invalid", "Error"]}]
    assert "/opt/fake-host" not in resp_a.text
    assert "secret-doc" not in resp_a.text
    assert token not in resp_a.text

    # Scenario B: post-recompute cell eval error (=broken_formula) + coerced rollback restore.
    fake_app.doc.sheet._cells["B1"]["contents"] = "1 m"
    fake_app.doc.sheet._cells["B1"]["value"] = FakeQuantity(1000.0, 1000.0, "m", "(1,0,0,0,0,0,0,0)")
    fake_app.doc.sheet._cells["B1"]["eval_error"] = False
    fake_app.doc.body._valid = True
    fake_app.doc.body.State = []
    preview_b = client.post(
        f"/workspaces/{workspace_id}/bluecad/freecad/spreadsheets/preview",
        json={"document": "Demo", "sheet": "Params", "edits": [{"alias": "width", "expression": "=broken_formula"}]},
    )
    assert preview_b.status_code == 200
    digest_b = preview_b.json()["snapshot_digest"]

    fake_app.doc.sheet.coerce_restore_cell = "B1"
    fake_app.doc.sheet.coerce_restore_expr = "1 m"
    resp_b = client.post(
        f"/workspaces/{workspace_id}/bluecad/freecad/spreadsheets/apply",
        json={
            "document": "Demo",
            "sheet": "Params",
            "snapshot_digest": digest_b,
            "edits": [{"alias": "width", "expected_expression": "1 m", "expression": "=broken_formula"}],
        },
    )
    assert resp_b.status_code == 502
    detail_b = resp_b.json()["detail"]
    assert detail_b["code"] == "FREECAD_ROLLBACK_FAILED"
    assert detail_b["cause_error_code"] == "FREECAD_CELL_EVAL_ERROR"
    assert detail_b["failed_aliases"] == [{"alias": "width", "cell": "B1", "error_code": "FREECAD_CELL_EVAL_ERROR"}]

    with open_sqlite_connection(read_only=True) as connection:
        rows = connection.execute(
            "SELECT payload FROM events WHERE workspace_id = ? AND event_type = 'FreecadSpreadsheetParamsApplied' ORDER BY rowid ASC",
            (workspace_id,),
        ).fetchall()
    assert len(rows) == 2
    ev_a = json.loads(rows[0]["payload"])
    assert ev_a["outcome"] == {
        "success": False,
        "mutation_outcome": "unknown",
        "error_code": "FREECAD_ROLLBACK_FAILED",
        "cause_error_code": "FREECAD_RECOMPUTE_FAILED",
    }
    assert ev_a["document_unchanged"] is False
    assert ev_a["invalid_objects"] == [{"name": "Body", "type_id": "PartDesign::Body", "state": ["Invalid", "Error"]}]
    assert ev_a["failed_aliases"] == []
    assert ev_a["edits"][0]["cell"] == "B1"
    assert ev_a["edits"][0]["before_expression"] == "1 m"
    assert ev_a["edits"][0]["before_value"] == 1.0
    assert ev_a["edits"][0]["before_unit"] == "m"
    assert ev_a["edits"][0]["after_expression"] is None
    assert ev_a["edits"][0]["after_value"] is None

    ev_b = json.loads(rows[1]["payload"])
    assert ev_b["outcome"] == {
        "success": False,
        "mutation_outcome": "unknown",
        "error_code": "FREECAD_ROLLBACK_FAILED",
        "cause_error_code": "FREECAD_CELL_EVAL_ERROR",
    }
    assert ev_b["document_unchanged"] is False
    assert ev_b["failed_aliases"] == [{"alias": "width", "cell": "B1", "error_code": "FREECAD_CELL_EVAL_ERROR"}]
    assert ev_b["edits"][0]["cell"] == "B1"
    assert ev_b["edits"][0]["before_expression"] == "1 m"
    assert ev_b["edits"][0]["before_value"] == 1.0
    assert ev_b["edits"][0]["before_unit"] == "m"

    history_resp = client.get(f"/workspaces/{workspace_id}/bluecad/freecad/spreadsheets/history")
    assert history_resp.status_code == 200
    history = history_resp.json()
    assert len(history) == 2
    assert history[0]["outcome"] == ev_b["outcome"]
    assert history[0]["failed_aliases"] == ev_b["failed_aliases"]
    assert history[1]["outcome"] == ev_a["outcome"]
    assert history[1]["invalid_objects"] == ev_a["invalid_objects"]
    dumped_history = json.dumps(history)
    assert "/opt/fake-host" not in dumped_history
    assert "secret-doc" not in dumped_history
    assert "C:\\secret" not in dumped_history
    assert token not in dumped_history


def test_structured_spreadsheet_failures_and_relay_sanitization(
    freecad_peer, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake_app, _, token = freecad_peer
    initialize_storage()
    workspace_id = list_workspaces()[0].id
    client = TestClient(fastapi_app)

    # 1. Pre-write FREECAD_STALE_PREVIEW preserves failed_aliases and live before_parameters in ledger.
    fake_app.doc.sheet.set("B1", "2 m")
    stale_resp = client.post(
        f"/workspaces/{workspace_id}/bluecad/freecad/spreadsheets/apply",
        json={
            "document": "Demo",
            "sheet": "Params",
            "edits": [{"alias": "width", "expected_expression": "1 m", "expression": "3 m"}],
        },
    )
    assert stale_resp.status_code == 409
    assert stale_resp.json()["detail"]["code"] == "FREECAD_STALE_PREVIEW"

    # 2. Pre-write FREECAD_PROPERTY_UNIT_MISMATCH preserves failed_aliases and live before_parameters in ledger.
    mismatch_resp = client.post(
        f"/workspaces/{workspace_id}/bluecad/freecad/spreadsheets/apply",
        json={
            "document": "Demo",
            "sheet": "Params",
            "edits": [{"alias": "width", "expected_expression": "2 m", "expression": "10 kg"}],
        },
    )
    assert mismatch_resp.status_code == 409
    assert mismatch_resp.json()["detail"]["code"] == "FREECAD_PROPERTY_UNIT_MISMATCH"

    history = client.get(f"/workspaces/{workspace_id}/bluecad/freecad/spreadsheets/history").json()
    assert len(history) == 2
    assert history[0]["outcome"] == {
        "success": False,
        "mutation_outcome": "unchanged",
        "error_code": "FREECAD_PROPERTY_UNIT_MISMATCH",
    }
    assert history[0]["document_unchanged"] is True
    assert history[0]["failed_aliases"] == [{"alias": "width", "cell": "B1", "error_code": "FREECAD_PROPERTY_UNIT_MISMATCH"}]
    assert history[0]["edits"][0]["cell"] == "B1"
    assert history[0]["edits"][0]["before_expression"] == "2 m"
    assert history[0]["edits"][0]["before_value"] == 2.0
    assert history[0]["edits"][0]["before_unit"] == "m"

    assert history[1]["outcome"] == {
        "success": False,
        "mutation_outcome": "unchanged",
        "error_code": "FREECAD_STALE_PREVIEW",
    }
    assert history[1]["document_unchanged"] is True
    assert history[1]["failed_aliases"] == [{"alias": "width", "cell": "B1", "error_code": "FREECAD_STALE_PREVIEW"}]
    assert history[1]["edits"][0]["before_expression"] == "2 m"
    assert history[1]["edits"][0]["before_value"] == 2.0
    assert history[1]["edits"][0]["before_unit"] == "m"

    # 3. Real relay stdin/stdout parsing strips spoofed mutation_outcome, unlisted error codes, and path leaks.
    crafted = {
        "success": False,
        "code": "FREECAD_ROLLBACK_FAILED",
        "mutation_outcome": "rolled_back",
        "error_code": "FREECAD_UNLISTED_SECRET",
        "message": "/opt/fake-host/secret-doc.FCStd",
        "before_parameters": [
            {
                "alias": "width",
                "cell": "B1",
                "expression": "2 m",
                "value": "/opt/fake-host/secret.FCStd",
                "unit": "m",
                "internal_value": 2000.0,
                "unit_signature": "(1,0,0,0,0,0,0,0)",
                "recompute_error": "FREECAD_UNLISTED_CELL_ERR",
            }
        ],
        "invalid_objects": [
            {"name": "/etc/passwd", "type_id": "PartDesign::Body", "state": ["Invalid"]},
            {"name": "Body", "type_id": "PartDesign::Body", "state": ["Invalid", "/bad/path"]},
        ],
        "failed_aliases": [
            {"alias": "width", "cell": "B1", "error_code": "FREECAD_UNLISTED_ALIAS_ERR"},
            {"alias": "/bad/alias", "cell": "B2", "error_code": "FREECAD_CELL_EVAL_ERROR"},
        ],
    }
    page = {
        "has_more": False,
        "page": [{"stream": "stdout", "text": "JARVIS_FREECAD_RESULT:" + json.dumps(crafted) + "\n"}],
    }
    monkeypatch.setattr(freecad_relay, "_http_call", lambda *_a, _p=page, **_kw: _p)
    bridge = FreecadBridge()
    with pytest.raises(FreecadBridgeError) as err:
        bridge.request(
            "set_spreadsheet_params",
            {
                "doc_name": "Demo",
                "sheet_name": "Params",
                "edits": [{"alias": "width", "expected_expression": "2 m", "expression": "3 m"}],
            },
        )
    assert err.value.code == "FREECAD_ROLLBACK_FAILED"
    assert err.value.details["mutation_outcome"] == "unknown"
    assert "error_code" not in err.value.details
    assert err.value.details["invalid_objects"] == [{"name": "Body", "type_id": "PartDesign::Body", "state": ["Invalid"]}]
    assert err.value.details["failed_aliases"] == [{"alias": "width", "cell": "B1", "error_code": "FREECAD_CELL_EVAL_ERROR"}]
    assert err.value.details["before_parameters"][0]["value"] is None
    assert err.value.details["before_parameters"][0]["recompute_error"] is None
    dumped_err = json.dumps({"msg": str(err.value), "details": err.value.details})
    assert "/opt/fake-host" not in dumped_err
    assert "/etc/passwd" not in dumped_err
    assert "/bad/path" not in dumped_err
    assert "FREECAD_UNLISTED" not in dumped_err
    assert token not in dumped_err

    # 4. Non-spreadsheet methods emit plain {"code": ...} without details.
    monkeypatch.setattr(
        freecad_relay,
        "_http_call",
        lambda *_a, **_kw: {
            "has_more": False,
            "page": [{"stream": "stdout", "text": 'JARVIS_FREECAD_RESULT:{"success":false,"code":"FREECAD_STALE_PREVIEW","mutation_outcome":"unchanged","failed_aliases":[{"alias":"x"}]}\n'}],
        },
    )
    output = io.StringIO()
    old_stdin = sys.stdin
    sys.stdin = io.StringIO(
        json.dumps(
            {
                "id": 1,
                "method": "edit_object",
                "params": {"doc_name": "Demo", "obj_name": "Box", "property": "Length", "old_value": 10, "value": 20},
                "token": "tok",
            }
        )
        + "\n"
    )
    try:
        with contextlib.redirect_stdout(output):
            freecad_relay.main()
    finally:
        sys.stdin = old_stdin
    assert json.loads(output.getvalue()) == {"id": 1, "ok": False, "error": {"code": "FREECAD_STALE_PREVIEW"}}


def test_relay_unknown_error_code_maps_to_generic_error_without_echoing(
    freecad_peer, monkeypatch: pytest.MonkeyPatch
) -> None:
    _fake_app, _calls, _token = freecad_peer
    bridge = FreecadBridge()

    for raw_payload in (
        {"success": False, "code": "FREECAD_UNKNOWN_INTERNAL_LEAK", "message": "/secret/host/file.FCStd"},
        {"success": False, "code": "RAW_UNLISTED_CODE", "message": "secret stack detail"},
    ):
        page = {
            "has_more": False,
            "page": [{"stream": "stdout", "text": "JARVIS_FREECAD_RESULT:" + json.dumps(raw_payload) + "\n"}],
        }
        monkeypatch.setattr(freecad_relay, "_http_call", lambda *_a, _p=page, **_kw: _p)
        with pytest.raises(FreecadBridgeError) as err:
            bridge.request("ping")
        assert err.value.code == "FREECAD_BRIDGE_PROTOCOL_ERROR"
        assert raw_payload["code"] not in err.value.code
        assert raw_payload["code"] not in str(err.value)
        assert raw_payload["message"] not in str(err.value)

    # main() must also map unlisted exception strings to FREECAD_BRIDGE_PROTOCOL_ERROR without echoing.
    monkeypatch.setattr(freecad_relay, "_call", lambda *_a, **_kw: (_ for _ in ()).throw(ValueError("FREECAD_SECRET_CODE /host/path")))
    output = io.StringIO()
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps({"id": 1, "method": "ping", "params": {}, "token": "tok"})))
    monkeypatch.setattr(sys, "stdout", output)
    freecad_relay.main()
    parsed = json.loads(output.getvalue())
    assert parsed == {"id": 1, "ok": False, "error": {"code": "FREECAD_BRIDGE_PROTOCOL_ERROR"}}
    assert "FREECAD_SECRET_CODE" not in output.getvalue()
    assert "/host/path" not in output.getvalue()


def test_hermes_ordinary_turn_tools_grants_and_confirm_tier_apply(freecad_peer) -> None:
    fake_app, _, token = freecad_peer
    initialize_storage()
    workspace_id = list_workspaces()[0].id

    # 1. Tool admission across broker, supervisor, worker_shim, tool_disclosure, provenance, thread_service
    tool_names = {tool["name"] for tool in broker_mcp._TOOLS}
    assert {"jarvis_freecad_params_read", "jarvis_freecad_params_act"} <= tool_names
    assert {"mcp__jarvis__jarvis_freecad_params_read", "mcp__jarvis__jarvis_freecad_params_act"} <= HERMES_TOOL_ALLOWLIST
    assert {"mcp__jarvis__jarvis_freecad_params_read", "mcp__jarvis__jarvis_freecad_params_act"} <= ADMITTED_TOOLS
    assert _TOOL_CAPABILITIES["jarvis_freecad_params_read"] == "jarvis.freecad_params_read"
    assert _TOOL_CAPABILITIES["jarvis_freecad_params_act"] == "jarvis.freecad_params_act"
    assert "jarvis_freecad_params_read" in TOOL_AREAS["cad_fem"]["tools"]
    assert "jarvis_freecad_params_act" in TOOL_AREAS["cad_fem"]["tools"]
    assert "jarvis_freecad_params_read" in _READ_TOOL_NAMES
    assert "jarvis_freecad_params_read" in _TOOL_ACTIVITY
    assert "jarvis_freecad_params_act" in _TOOL_ACTIVITY
    cfg = pinned_config("http://127.0.0.1:1", "token")
    assert "jarvis_freecad_params_read" in cfg["mcp_servers"]["jarvis"]["tools"]["include"]
    assert "jarvis_freecad_params_act" in cfg["mcp_servers"]["jarvis"]["tools"]["include"]

    # _turn_tools exposes both tools when FreeCAD parameter keywords appear
    turn_tools = _turn_tools("none", "Leggi e modifica i parametri FreeCAD nello spreadsheet")
    assert "mcp__jarvis__jarvis_freecad_params_read" in turn_tools
    assert "mcp__jarvis__jarvis_freecad_params_act" in turn_tools
    assert len(turn_tools) <= 7

    # _install_surface_grants issues grants across surfaces (including surface='none')
    worker = SimpleNamespace(live_grants={}, step_deadline_seconds=240, turn_cap=10)
    brief = SurfaceBrief(
        surface="none",
        route_id="home",
        workspace_id=workspace_id,
        summary="Home",
        text="",
        digest="sha256:" + "0" * 64,
    )
    grant_text = _install_surface_grants(worker, workspace_id, "thread-492", SurfaceRef(route_id="home"), brief)
    assert "jarvis_freecad_params_read" in grant_text
    assert "jarvis_freecad_params_act" in grant_text
    read_grant = next(g for g in worker.live_grants.values() if g.capability_id == "jarvis.freecad_params_read")
    act_grant = next(g for g in worker.live_grants.values() if g.capability_id == "jarvis.freecad_params_act")

    session = AgentSessionRef(
        jarvis_thread_id="thread-492",
        hermes_session_id="hermes-492",
        profile_id="default",
        workspace_id=workspace_id,
        generation=1,
        upstream_revision=UPSTREAM_REVISION,
    )
    now = datetime.now(UTC)

    def _call(call_id: str, cap_id: str, grant_id: str, args: dict[str, Any]) -> StructuredToolCall:
        return StructuredToolCall(
            call_id=call_id,
            capability_id=cap_id,
            grant_id=grant_id,
            arguments=args,
            correlation_id=f"corr-{call_id}",
            requested_at=now,
            deadline_at=now + timedelta(seconds=30),
            session_ref=session,
        )

    # 2. Dispatch read ops via supervisor.dispatch_tool
    status_res = dispatch_tool(
        _call("c1", "jarvis.freecad_params_read", read_grant.grant_id, {"op": "status"}),
        live_grants=worker.live_grants,
        interaction_id="int-492",
    )
    assert status_res.status == "succeeded" and status_res.result["connected"] is True

    docs_res = dispatch_tool(
        _call("c2", "jarvis.freecad_params_read", read_grant.grant_id, {"op": "list_documents"}),
        live_grants=worker.live_grants,
        interaction_id="int-492",
    )
    assert docs_res.status == "succeeded" and docs_res.result == {"documents": ["Demo"]}

    params_res = dispatch_tool(
        _call(
            "c3",
            "jarvis.freecad_params_read",
            read_grant.grant_id,
            {"op": "get_parameters", "document": "Demo", "sheet": "Params"},
        ),
        live_grants=worker.live_grants,
        interaction_id="int-492",
    )
    assert params_res.status == "succeeded"
    assert params_res.result["snapshot_digest"].startswith("sha256:")
    ev = extract_tool_numeric_evidence(
        tool_name="jarvis_freecad_params_read",
        call_id="c3",
        arguments={"op": "get_parameters", "document": "Demo", "sheet": "Params"},
        result=params_res.result,
    )
    assert any(item.value == 1.0 for item in ev)

    # 3. Preview via jarvis_freecad_params_act
    preview_res = dispatch_tool(
        _call(
            "c4",
            "jarvis.freecad_params_act",
            act_grant.grant_id,
            {
                "op": "preview",
                "document": "Demo",
                "sheet": "Params",
                "edits": [{"alias": "width", "expression": "2 m"}],
            },
        ),
        live_grants=worker.live_grants,
        interaction_id="int-492",
    )
    assert preview_res.status == "succeeded"
    assert preview_res.result["dry_run"] is True
    assert fake_app.doc.sheet.getContents("B1") == "1 m"

    # 4. Apply without expected_expression is refused
    missing_expected = dispatch_tool(
        _call(
            "c5",
            "jarvis.freecad_params_act",
            act_grant.grant_id,
            {
                "op": "apply",
                "document": "Demo",
                "sheet": "Params",
                "edits": [{"alias": "width", "expression": "2 m"}],
            },
        ),
        live_grants=worker.live_grants,
        interaction_id="int-492",
    )
    assert missing_expected.status == "refused"
    assert missing_expected.error_code == "invalid_arguments"

    # 5. Apply with expected_expression creates a confirm-tier proposal (does NOT mutate until confirmed)
    propose_res = dispatch_tool(
        _call(
            "c6",
            "jarvis.freecad_params_act",
            act_grant.grant_id,
            {
                "op": "apply",
                "document": "Demo",
                "sheet": "Params",
                "snapshot_digest": params_res.result["snapshot_digest"],
                "edits": [{"alias": "width", "expected_expression": "1 m", "expression": "2 m"}],
            },
        ),
        live_grants=worker.live_grants,
        interaction_id="int-492",
    )
    assert propose_res.status == "succeeded"
    assert propose_res.result["state"] == "proposed"
    assert propose_res.result["tier"] == "confirm"
    assert propose_res.result["applied"] is False
    assert fake_app.doc.sheet.getContents("B1") == "1 m"

    # Confirm via workspace_actions.apply -> applies with source="chat" fixed server-side and logs history
    applied = wa_service.apply(workspace_id, propose_res.result["action_id"])
    assert applied.state == "applied"
    assert fake_app.doc.sheet.getContents("B1") == "2 m"

    history_res = dispatch_tool(
        _call("c7", "jarvis.freecad_params_read", read_grant.grant_id, {"op": "history"}),
        live_grants=worker.live_grants,
        interaction_id="int-492",
    )
    assert history_res.status == "succeeded"
    hist = history_res.result["history"]
    assert len(hist) == 1
    assert hist[0]["source"] == "chat"
    assert hist[0]["outcome"]["mutation_outcome"] == "applied"
    assert token not in json.dumps(hist)
    assert "/opt/fake-host" not in json.dumps(hist)

    # Guard against stale unused import warning
    assert supervisor_module.HERMES_TOOL_ALLOWLIST is HERMES_TOOL_ALLOWLIST


def test_hermes_tools_enforce_validation_staleness_rollback_and_no_host_leaks(freecad_peer) -> None:
    fake_app, _, token = freecad_peer
    initialize_storage()
    workspace_id = list_workspaces()[0].id

    worker = SimpleNamespace(live_grants={}, step_deadline_seconds=240, turn_cap=10)
    brief = SurfaceBrief(
        surface="bluecad",
        route_id="design-bluecad",
        workspace_id=workspace_id,
        summary="BlueCad",
        text="",
        digest="sha256:" + "0" * 64,
    )
    _install_surface_grants(worker, workspace_id, "thread-492-contracts", SurfaceRef(route_id="design-bluecad"), brief)
    read_grant = next(g for g in worker.live_grants.values() if g.capability_id == "jarvis.freecad_params_read")
    act_grant = next(g for g in worker.live_grants.values() if g.capability_id == "jarvis.freecad_params_act")

    session = AgentSessionRef(
        jarvis_thread_id="thread-492-contracts",
        hermes_session_id="hermes-492-contracts",
        profile_id="default",
        workspace_id=workspace_id,
        generation=1,
        upstream_revision=UPSTREAM_REVISION,
    )
    now = datetime.now(UTC)

    def _call(call_id: str, cap_id: str, grant_id: str, args: dict[str, Any]) -> StructuredToolCall:
        return StructuredToolCall(
            call_id=call_id,
            capability_id=cap_id,
            grant_id=grant_id,
            arguments=args,
            correlation_id=f"corr-{call_id}",
            requested_at=now,
            deadline_at=now + timedelta(seconds=30),
            session_ref=session,
        )

    sheets_res = dispatch_tool(
        _call("s1", "jarvis.freecad_params_read", read_grant.grant_id, {"op": "list_spreadsheets", "document": "Demo"}),
        live_grants=worker.live_grants,
        interaction_id="int-492-contracts",
    )
    assert sheets_res.status == "succeeded"
    assert sheets_res.result["spreadsheets"][0]["Name"] == "Params"

    missing_doc_res = dispatch_tool(
        _call("s1b", "jarvis.freecad_params_read", read_grant.grant_id, {"op": "list_spreadsheets", "document": "Missing"}),
        live_grants=worker.live_grants,
        interaction_id="int-492-contracts",
    )
    assert missing_doc_res.status == "refused"
    assert missing_doc_res.error_code == "freecad_document_not_found"

    # Shared validation refuses cross-doc refs and unit mismatches in preview
    cross_doc_res = dispatch_tool(
        _call(
            "s2",
            "jarvis.freecad_params_act",
            act_grant.grant_id,
            {
                "op": "preview",
                "document": "Demo",
                "sheet": "Params",
                "edits": [{"alias": "width", "expression": "=Other#Box.Length"}],
            },
        ),
        live_grants=worker.live_grants,
        interaction_id="int-492-contracts",
    )
    assert cross_doc_res.status == "refused"
    assert cross_doc_res.error_code == "freecad_cross_document_refused"

    unit_res = dispatch_tool(
        _call(
            "s3",
            "jarvis.freecad_params_act",
            act_grant.grant_id,
            {
                "op": "preview",
                "document": "Demo",
                "sheet": "Params",
                "edits": [{"alias": "width", "expression": "5 kg"}],
            },
        ),
        live_grants=worker.live_grants,
        interaction_id="int-492-contracts",
    )
    assert unit_res.status == "refused"
    assert unit_res.error_code == "freecad_property_unit_mismatch"

    # Stale apply proposed through chat -> refused as stale on confirm
    stale_proposal = dispatch_tool(
        _call(
            "s4",
            "jarvis.freecad_params_act",
            act_grant.grant_id,
            {
                "op": "apply",
                "document": "Demo",
                "sheet": "Params",
                "edits": [{"alias": "width", "expected_expression": "999 m", "expression": "2 m"}],
            },
        ),
        live_grants=worker.live_grants,
        interaction_id="int-492-contracts",
    )
    assert stale_proposal.status == "succeeded"
    stale_applied = wa_service.apply(workspace_id, stale_proposal.result["action_id"])
    assert stale_applied.state == "stale"
    assert stale_applied.reason_code == "FREECAD_STALE_PREVIEW"
    assert fake_app.doc.sheet.getContents("B1") == "1 m"

    # Recompute failure through chat -> verified rollback, source='chat' recorded, no host paths leaked
    rb_proposal = dispatch_tool(
        _call(
            "s5",
            "jarvis.freecad_params_act",
            act_grant.grant_id,
            {
                "op": "apply",
                "document": "Demo",
                "sheet": "Params",
                "edits": [{"alias": "width", "expected_expression": "1 m", "expression": "999 mm"}],
            },
        ),
        live_grants=worker.live_grants,
        interaction_id="int-492-contracts-rb",
    )
    assert rb_proposal.status == "succeeded"
    fake_app.doc.recompute_should_break_body = True
    rb_applied = wa_service.apply(workspace_id, rb_proposal.result["action_id"])
    fake_app.doc.recompute_should_break_body = False
    assert rb_applied.state == "refused"
    assert rb_applied.reason_code == "FREECAD_RECOMPUTE_FAILED"
    assert fake_app.doc.sheet.getContents("B1") == "1 m"

    history_res = dispatch_tool(
        _call("s6", "jarvis.freecad_params_read", read_grant.grant_id, {"op": "history"}),
        live_grants=worker.live_grants,
        interaction_id="int-492-contracts",
    )
    assert history_res.status == "succeeded"
    hist = history_res.result["history"]
    assert len(hist) == 2
    assert hist[0]["source"] == "chat"
    assert hist[0]["outcome"]["mutation_outcome"] == "rolled_back"
    assert hist[0]["outcome"]["error_code"] == "FREECAD_RECOMPUTE_FAILED"
    assert hist[0]["invalid_objects"] == [{"name": "Body", "type_id": "PartDesign::Body", "state": ["Invalid", "Error"]}]
    assert hist[1]["source"] == "chat"
    assert hist[1]["outcome"]["error_code"] == "FREECAD_STALE_PREVIEW"
    dumped = json.dumps(hist)
    assert token not in dumped
    assert "/opt/fake-host" not in dumped
    assert "secret-doc" not in dumped


def test_spreadsheet_error_sanitizer_rejects_host_paths_in_expression_and_unit() -> None:
    """Host paths in before_parameters.expression or unit are rejected; legitimate ratio units/expressions survive."""
    from app.modules.bluecad.freecad_relay import sanitize_spreadsheet_error_details

    sanitized = sanitize_spreadsheet_error_details(
        "FREECAD_ROLLBACK_FAILED",
        {
            "mutation_outcome": "rolled_back",
            "before_parameters": [
                {
                    "alias": "leaked_expr",
                    "cell": "B1",
                    "expression": "/opt/private/model.FCStd",
                    "value": 1.0,
                    "unit": "mm",
                },
                {
                    "alias": "leaked_unit",
                    "cell": "B2",
                    "expression": "10 m/s",
                    "value": 10.0,
                    "unit": "/home/user/private",
                },
                {
                    "alias": "leaked_win_expr",
                    "cell": "B4",
                    "expression": "=1+C:/secret",
                    "value": 1.0,
                    "unit": "mm",
                },
                {
                    "alias": "leaked_win_unit",
                    "cell": "B5",
                    "expression": "10 m/s",
                    "value": 10.0,
                    "unit": "m*C:/secret",
                },
                {
                    "alias": "clean_ratio",
                    "cell": "B3",
                    "expression": "=length / 2",
                    "value": 2.5,
                    "unit": "kg/m^3",
                },
            ],
        },
    )
    assert sanitized["mutation_outcome"] == "unknown"
    by_alias = {item["alias"]: item for item in sanitized["before_parameters"]}
    assert "leaked_expr" not in by_alias
    assert "leaked_win_expr" not in by_alias
    assert by_alias["leaked_unit"]["unit"] is None
    assert by_alias["leaked_win_unit"]["unit"] is None
    assert by_alias["clean_ratio"]["expression"] == "=length / 2"
    assert by_alias["clean_ratio"]["unit"] == "kg/m^3"
    serialized = json.dumps(sanitized)
    assert "/opt/private" not in serialized
    assert "/home/user" not in serialized
    assert "C:/secret" not in serialized


def test_http_errors_preserve_diagnostics_across_list_read_preview_apply_without_leaks(
    freecad_peer, monkeypatch: pytest.MonkeyPatch
) -> None:
    """HTTP error responses on list/read/preview/apply preserve sanitized diagnostics and strip host leaks."""
    from app.modules.bluecad import freecad_params as params_mod

    initialize_storage()
    workspace_id = list_workspaces()[0].id
    client = TestClient(fastapi_app)

    # 1. Preview preflight unit mismatch and missing alias preserve failed_aliases
    unit_preview = client.post(
        f"/workspaces/{workspace_id}/bluecad/freecad/spreadsheets/preview",
        json={"document": "Demo", "sheet": "Params", "edits": [{"alias": "width", "expression": "10 kg"}]},
    )
    assert unit_preview.status_code == 409
    assert unit_preview.json()["detail"]["code"] == "FREECAD_PROPERTY_UNIT_MISMATCH"
    assert unit_preview.json()["detail"]["failed_aliases"] == [
        {"alias": "width", "cell": "B1", "error_code": "FREECAD_PROPERTY_UNIT_MISMATCH"}
    ]

    alias_preview = client.post(
        f"/workspaces/{workspace_id}/bluecad/freecad/spreadsheets/preview",
        json={"document": "Demo", "sheet": "Params", "edits": [{"alias": "missing_alias", "expression": "10 mm"}]},
    )
    assert alias_preview.status_code == 404
    assert alias_preview.json()["detail"]["code"] == "FREECAD_ALIAS_NOT_FOUND"
    assert alias_preview.json()["detail"]["failed_aliases"] == [
        {"alias": "missing_alias", "cell": None, "error_code": "FREECAD_ALIAS_NOT_FOUND"}
    ]

    # 2. Poisoned FreecadBridgeError on list, read, preview, and apply preserves clean diagnostics & strips leaks
    poisoned_details = {
        "cause_error_code": "FREECAD_RECOMPUTE_FAILED",
        "invalid_objects": [
            {"name": "/etc/passwd", "type_id": "PartDesign::Body", "state": ["Invalid"]},
            {"name": "Pad001", "type_id": "PartDesign::Pad", "state": ["Invalid", "/opt/secret"]},
        ],
        "failed_aliases": [
            {"alias": "width", "cell": "B1", "error_code": "FREECAD_CELL_EVAL_ERROR"},
            {"alias": "/bad/alias", "cell": "B2", "error_code": "FREECAD_CELL_EVAL_ERROR"},
        ],
    }

    def _raise_poisoned(*_args: Any, **_kwargs: Any) -> Any:
        raise FreecadBridgeError(
            "FREECAD_ROLLBACK_FAILED",
            "FreeCAD non ha confermato il ripristino del valore precedente.",
            502,
            details=dict(poisoned_details),
        )

    for method, url, payload in (
        ("GET", f"/workspaces/{workspace_id}/bluecad/freecad/documents/Demo/spreadsheets", None),
        ("GET", f"/workspaces/{workspace_id}/bluecad/freecad/documents/Demo/spreadsheets/Params/parameters", None),
        ("POST", f"/workspaces/{workspace_id}/bluecad/freecad/spreadsheets/preview", {"document": "Demo", "sheet": "Params", "edits": [{"alias": "width", "expression": "2 m"}]}),
        ("POST", f"/workspaces/{workspace_id}/bluecad/freecad/spreadsheets/apply", {"document": "Demo", "sheet": "Params", "edits": [{"alias": "width", "expected_expression": "1 m", "expression": "2 m"}]}),
    ):
        with monkeypatch.context() as mp:
            if url.endswith("/spreadsheets"):
                mp.setattr(params_mod, "list_spreadsheets", _raise_poisoned)
            elif url.endswith("/parameters"):
                mp.setattr(params_mod, "get_spreadsheet_params", _raise_poisoned)
            elif url.endswith("/preview"):
                mp.setattr(params_mod, "preview_spreadsheet_params", _raise_poisoned)
            else:
                mp.setattr(params_mod, "apply_spreadsheet_params", _raise_poisoned)
            resp = client.get(url) if method == "GET" else client.post(url, json=payload)
        assert resp.status_code == 502
        detail = resp.json()["detail"]
        assert detail["code"] == "FREECAD_ROLLBACK_FAILED"
        assert detail["cause_error_code"] == "FREECAD_RECOMPUTE_FAILED"
        assert detail["invalid_objects"] == [{"name": "Pad001", "type_id": "PartDesign::Pad", "state": ["Invalid"]}]
        assert detail["failed_aliases"] == [{"alias": "width", "cell": "B1", "error_code": "FREECAD_CELL_EVAL_ERROR"}]
        assert "/etc/passwd" not in resp.text
        assert "/opt/secret" not in resp.text
        assert "/bad/alias" not in resp.text

    # 3. Unlisted cause_error_code is rejected by _freecad_error
    def _raise_unlisted_cause(*_args: Any, **_kwargs: Any) -> Any:
        raise FreecadBridgeError(
            "FREECAD_ROLLBACK_FAILED",
            "FreeCAD non ha confermato il ripristino del valore precedente.",
            502,
            details={"cause_error_code": "FREECAD_SECRET_INTERNAL"},
        )

    with monkeypatch.context() as mp:
        mp.setattr(params_mod, "list_spreadsheets", _raise_unlisted_cause)
        resp_unlisted = client.get(f"/workspaces/{workspace_id}/bluecad/freecad/documents/Demo/spreadsheets")
    assert resp_unlisted.status_code == 502
    assert "cause_error_code" not in resp_unlisted.json()["detail"]
    assert "FREECAD_SECRET_INTERNAL" not in resp_unlisted.text

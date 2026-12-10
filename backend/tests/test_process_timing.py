"""Spec 481 slice 1: per-request timing spans, the `Server-Timing` header and the solve-record timing."""

from __future__ import annotations

import hashlib
import json
import re
import textwrap
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.core.database import initialize_database
from app.main import app
from app.modules.process_stack import draft, solve_jobs, timing
from app.modules.process_stack.dwsim_mcp import DwsimMcpClient


def _fake_peer(path: Path) -> tuple[Path, str]:
    executable = path / "fake-dwsim"
    executable.write_text(
        "#!/usr/bin/env python3\n" + textwrap.dedent(
            """
            import json, sys
            for line in sys.stdin:
                request = json.loads(line)
                method = request.get("method")
                if method == "notifications/initialized":
                    continue
                params = request.get("params", {})
                if method == "initialize":
                    result = {"protocolVersion": "2024-11-05", "serverInfo": {"name": "fake", "version": "10.2.9"}, "capabilities": {}}
                elif method == "tools/call":
                    name, args = params["name"], params["arguments"]
                    if name == "dwsim_flowsheet_save":
                        open(args["filepath"], "wb").write(b"PK fake native case " + args["filepath"].encode())
                        result = {"ok": True}
                    elif name in ("dwsim_flowsheet_create", "dwsim_flowsheet_load"):
                        result = {"flowsheet_id": "flow-1"}
                    elif name == "dwsim_flowsheet_list_objects":
                        result = {"objects": [{"name": "Unit1", "id": "id-1", "type": "Mixer", "x": 20, "y": 30,
                                               "calculated": True, "error": ""}]}
                    else:
                        result = {"ok": True}
                    result = {"structuredContent": result}
                else:
                    continue
                print(json.dumps({"jsonrpc": "2.0", "id": request["id"], "result": result}), flush=True)
            """
        ),
        encoding="utf-8",
    )
    executable.chmod(0o755)
    return executable, hashlib.sha256(executable.read_bytes()).hexdigest()


def _spans(header: str) -> dict[str, float]:
    return {name: float(dur) for name, dur in re.findall(r"([a-z_0-9]+);dur=([0-9.]+)", header)}


def test_recorder_is_a_no_op_outside_recording() -> None:
    with timing.span("digest"):
        pass
    with timing.recording() as spans:
        pass
    assert spans == []


def test_span_records_vocabulary_names_and_drops_unknown_ones() -> None:
    with timing.recording() as spans:
        with timing.span("digest"):
            pass
        with timing.span("digest"):
            pass
        with timing.span("/etc/secret"):
            pass
        with timing.span(timing.call_span_name("dwsim_solve_run")):
            pass
        with timing.span(timing.call_span_name("dwsim_made_up_tool")):
            pass
    assert [name for name, _ in spans] == ["digest", "digest", "call_dwsim_solve_run", "call_other"]
    assert set(timing.as_record(spans)) == {"digest", "call_dwsim_solve_run", "call_other"}
    assert all(name in timing.SPAN_NAMES for name, _ in spans)


def test_header_sums_repeated_names_with_one_decimal_and_the_record_holds_seconds() -> None:
    spans = [("start", 0.5), ("call_other", 0.001), ("start", 0.25)]
    assert timing.server_timing(spans) == "start;dur=750.0, call_other;dur=1.0"
    assert timing.as_record(spans) == {"start": 0.75, "call_other": 0.001}


def test_spans_recorded_in_a_worker_thread_with_a_copied_context_reach_the_recorder() -> None:
    import contextvars

    with timing.recording() as spans:
        context = contextvars.copy_context()
        def record() -> None:
            with timing.span("save"):
                pass

        thread = threading.Thread(target=context.run, args=(record,))
        thread.start()
        thread.join()
    assert [name for name, _ in spans] == ["save"]


def test_client_records_digest_start_call_and_stop(tmp_path: Path) -> None:
    executable, digest = _fake_peer(tmp_path)
    with timing.recording() as spans:
        with DwsimMcpClient(executable, digest) as client:
            client.call("dwsim_flowsheet_create", {"name": "x"}, 10)
            client.call("not_a_known_tool", {}, 10)
    assert [name for name, _ in spans] == ["digest", "start", "call_dwsim_flowsheet_create", "call_other", "stop"]


@pytest.fixture()
def api(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Any:
    executable, digest = _fake_peer(tmp_path)
    monkeypatch.setenv("JARVISOS_DWSIM_MCP_PATH", str(executable))
    monkeypatch.setenv("JARVISOS_DWSIM_MCP_SHA256", digest)
    initialize_database()
    with TestClient(app) as client:
        workspace = client.post("/workspaces", json={"name": "481 timing", "slug": f"timing-481-{time.time_ns()}"})
        workspace.raise_for_status()
        yield client, f"/workspaces/{workspace.json()['id']}"


def test_editor_edit_returns_server_timing_without_identifiers(api: Any) -> None:
    client, workspace = api
    created = client.post(f"{workspace}/process/dwsim/cases", json={"name": "Secret Case Name"})
    assert created.status_code == 200, created.text
    case = created.json()
    edit = client.post(
        f"{workspace}/process/dwsim/cases/{case['case_id']}/commands",
        json={"kind": "move", "expected_revision": case["revision"], "object": "Unit1", "x": 20, "y": 30},
    )
    assert edit.status_code == 200, edit.text
    # The create starts a worker; the edit reuses it warm, so it pays no start (spec 481 slice 2).
    for response, paid in ((created, {"start"}), (edit, set())):
        header = response.headers["server-timing"]
        names = set(_spans(header))
        assert names <= timing.SPAN_NAMES
        assert {"digest", "save", "revision_write", "total"} | paid <= names
        assert "stop" not in names
        assert any(name.startswith("call_dwsim_") for name in names)
        assert not re.search(r"[/\\]|Secret|Unit1|flow-1|" + re.escape(case["case_id"]), header)
        assert response.headers["timing-allow-origin"]
    assert {"case_load", "projection"} <= set(_spans(edit.headers["server-timing"]))


def test_non_process_routes_carry_no_timing_header(api: Any) -> None:
    client, _workspace = api
    for response in (client.get("/health"), client.get("/workspaces")):
        assert "server-timing" not in response.headers
        assert "timing-allow-origin" not in response.headers


def test_process_route_without_dwsim_work_carries_no_header(api: Any) -> None:
    client, workspace = api
    response = client.get(f"{workspace}/process/dwsim/cases")
    assert response.status_code == 200
    assert "server-timing" not in response.headers


def test_asynchronous_solve_record_holds_timing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def perform(_prepared: Any, observer: Any = None) -> dict[str, Any]:
        with timing.span("digest"):
            pass
        with timing.span("start"):
            pass
        return {"run": {"status": "completed"}}

    monkeypatch.setattr(draft, "perform", perform)
    solve_jobs._write(tmp_path / "solve.json", {"run_id": "r1", "state": "running"})
    prepared = SimpleNamespace(run={"run_id": "r1"})
    solve_jobs._perform(prepared, tmp_path, threading.Event())  # type: ignore[arg-type]
    record = json.loads((tmp_path / "solve.json").read_text(encoding="utf-8"))
    assert record["state"] == "finished"
    assert set(record["timing"]) == {"digest", "start"}
    assert all(isinstance(value, float) and value >= 0 for value in record["timing"].values())

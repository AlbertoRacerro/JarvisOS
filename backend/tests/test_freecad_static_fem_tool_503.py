"""Spec 503 PR 2: Hermes tools jarvis_freecad_fem_read / _act, setup undo, run proposal and the new routes (fake worker)."""

from __future__ import annotations

import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from app.modules.agents.hermes import broker_mcp, provenance
from app.modules.agents.hermes.supervisor import (
    _TOOL_CAPABILITIES,
    HERMES_TOOL_ALLOWLIST,
    PRODUCTION_CAPABILITY_REGISTRY,
    HermesSupervisor,
    dispatch_tool,
)
from app.modules.agents.hermes.tool_disclosure import TOOL_AREAS
from app.modules.agents.hermes.worker_shim import ADMITTED_TOOLS, pinned_config
from app.modules.ai.agent_contracts import AgentSessionRef, StructuredToolCall
from app.modules.ai.thread_service import _install_surface_grants, _turn_tools
from app.modules.bluecad.freecad_fem import service as fem_service
from app.modules.bluecad.freecad_fem import settings as fem
from app.modules.workspace_actions.models import SurfaceBrief, SurfaceRef
from tests.test_freecad_static_fem_503 import BASE, _client, _full_values, env  # noqa: F401

NAMES = ("jarvis_freecad_fem_read", "jarvis_freecad_fem_act")


def _worker_and_session(question: str):
    worker = HermesSupervisor(sys.executable)
    brief = SurfaceBrief(surface="none", route_id="none", workspace_id="main", summary="Home", text="", digest="sha256:" + "0" * 64)
    _install_surface_grants(worker, "main", "thread-503", SurfaceRef(route_id="none"), brief, question=question)
    session = AgentSessionRef(jarvis_thread_id="thread-503", hermes_session_id="hermes-503", profile_id="isaac",
                              workspace_id="main", generation=1, upstream_revision="test")
    return worker, session


def _call(worker: HermesSupervisor, session: AgentSessionRef, capability: str, arguments: dict, call_id: str):
    grant = next(g for g in worker.live_grants.values() if g.capability_id == capability)
    now = datetime.now(UTC)
    result = dispatch_tool(
        StructuredToolCall(call_id=call_id, capability_id=capability, grant_id=grant.grant_id, correlation_id=f"corr-{call_id}",
                           session_ref=session, arguments=arguments, requested_at=now, deadline_at=now + timedelta(seconds=60)),
        live_grants=worker.live_grants)
    return (result.result, "") if result.status == "succeeded" else (None, result.error_code)


def test_tools_are_wired_across_hermes() -> None:
    assert {t["name"] for t in broker_mcp._TOOLS} >= set(NAMES)
    assert {f"mcp__jarvis__{n}" for n in NAMES} <= HERMES_TOOL_ALLOWLIST
    assert {f"mcp__jarvis__{n}" for n in NAMES} <= ADMITTED_TOOLS
    assert _TOOL_CAPABILITIES["jarvis_freecad_fem_read"] == "jarvis.freecad_fem_read"
    assert _TOOL_CAPABILITIES["mcp__jarvis__jarvis_freecad_fem_act"] == "jarvis.freecad_fem_act"
    assert set(NAMES) <= set(TOOL_AREAS["cad_fem"]["tools"])
    assert {"jarvis.freecad_fem_read", "jarvis.freecad_fem_act"} <= {c.capability_id for c in PRODUCTION_CAPABILITY_REGISTRY.for_route("ai-threads")}
    assert set(NAMES) <= set(pinned_config("http://127.0.0.1:1/v1", "key", "model")["mcp_servers"]["jarvis"]["tools"]["include"])
    assert "jarvis_freecad_fem_read" in provenance._READ_TOOL_NAMES
    assert provenance.derive_source_ref_and_route("jarvis_freecad_fem_act", "c1", {}) == ("freecad_fem:c1", "/design/project")
    tools = _turn_tools("none", "Lancia una analisi FEM statica con CalculiX")
    assert {f"mcp__jarvis__{n}" for n in NAMES} <= set(tools)
    assert not {f"mcp__jarvis__{n}" for n in NAMES} & set(_turn_tools("none", "How is the weather"))
    worker, _ = _worker_and_session("Run a FEM analysis")
    assert {"jarvis.freecad_fem_read", "jarvis.freecad_fem_act"} <= {g.capability_id for g in worker.live_grants.values()}


def test_every_settable_field_is_visible_in_the_contract_the_tool_reads(env) -> None:  # noqa: F811
    _, digest = env
    worker, session = _worker_and_session("FEM statica")
    contract, error = _call(worker, session, "jarvis.freecad_fem_read", {"op": "settings_contract"}, "r1")
    assert error == "" and contract == fem_service.contract()
    assert set(contract["editable"]) == set(fem.EDITABLE_FIELDS) and contract["not_yet_editable"] == fem.DEFERRED_SETTINGS
    status, _ = _call(worker, session, "jarvis.freecad_fem_read", {"op": "status"}, "r2")
    assert status["ready"] is True
    files, _ = _call(worker, session, "jarvis.freecad_fem_read", {"op": "list_files"}, "r3")
    assert files == {"files": []}  # no candidate reference registered in this fixture
    setup, _ = _call(worker, session, "jarvis.freecad_fem_read", {"op": "setup", "file_sha256": digest}, "r4")
    assert set(setup["sources"].values()) == {"default"} and setup["undo_token"] is None


def test_set_setup_is_labelled_chat_validated_and_undoable(env) -> None:  # noqa: F811
    _, digest = env
    worker, session = _worker_and_session("FEM statica")
    with _client() as client:
        client.put(f"{BASE}/setup", json={"file_sha256": digest, "values": {"mesh_max_length_mm": 4.0}})
        out, error = _call(worker, session, "jarvis.freecad_fem_act",
                           {"op": "set_setup", "file_sha256": digest, "values": {"mesh_max_length_mm": 2.5, "solver_cpus": 1}}, "a1")
        assert error == "" and out["applied"] is True and out["source"] == "chat"
        assert out["sources"]["mesh_max_length_mm"] == "chat" and out["sources"]["mesh_element_order"] == "default"
        token = out["undo_token"]
        shown = client.get(f"{BASE}/setup", params={"file_sha256": digest}).json()
        assert shown["values"]["mesh_max_length_mm"] == 2.5 and shown["sources"]["solver_cpus"] == "chat" and shown["undo_token"] == token
        undone = client.post(f"{BASE}/setup/undo", json={"file_sha256": digest, "undo_token": token})
        assert undone.status_code == 200
        assert undone.json()["values"]["mesh_max_length_mm"] == 4.0 and undone.json()["sources"]["mesh_max_length_mm"] == "user"
        again = client.post(f"{BASE}/setup/undo", json={"file_sha256": digest, "undo_token": token})
        assert again.status_code == 404 and again.json()["detail"]["code"] == "UNDO_TOKEN_NOT_FOUND"


def test_chat_cannot_choose_its_source_and_undo_through_the_tool_is_refused_once_superseded(env) -> None:  # noqa: F811
    _, digest = env
    worker, session = _worker_and_session("FEM statica")
    act = "jarvis.freecad_fem_act"
    for bad in ({"op": "set_setup", "file_sha256": digest, "values": {"mesh_max_length_mm": 2.0}, "source": "user"},
                {"op": "set_setup", "file_sha256": digest, "values": {"mesh_max_length_mm": 2.0}, "sources": {"a": "user"}},
                {"op": "set_setup", "file_sha256": digest, "values": {}}, {"op": "set_setup", "file_sha256": digest},
                {"op": "run", "file_sha256": digest, "values": {}}, {"op": "other", "file_sha256": digest}):
        assert _call(worker, session, act, bad, "b")[1] == "invalid_arguments"
    first, _ = _call(worker, session, act, {"op": "set_setup", "file_sha256": digest, "values": {"mesh_max_length_mm": 3.0}}, "a1")
    with _client() as client:
        client.put(f"{BASE}/setup", json={"file_sha256": digest, "values": {"mesh_max_length_mm": 1.0}})
    refused, error = _call(worker, session, act, {"op": "undo", "file_sha256": digest, "undo_token": first["undo_token"]}, "a2")
    assert refused is None and error == "undo_superseded"
    second, _ = _call(worker, session, act, {"op": "set_setup", "file_sha256": digest, "values": {"solver_cpus": 1}}, "a3")
    restored, error = _call(worker, session, act, {"op": "undo", "file_sha256": digest, "undo_token": second["undo_token"]}, "a4")
    assert error == "" and restored["sources"]["solver_cpus"] == "default" and restored["sources"]["mesh_max_length_mm"] == "user"


@pytest.mark.parametrize(("values", "code"), [
    ({"mesh_max_length_mm": -1}, "setting_out_of_bounds"), ({"mesh_element_order": 3}, "setting_out_of_bounds"),
    ({"contact": True}, "setting_deferred"), ({"ccx_cards": "*NODE"}, "setting_deferred"), ({"run_script": "x"}, "setting_unknown"),
    ({"solver_cpus": 10**6}, "setting_out_of_bounds"), ({"fixed": [{"faces": [{"face": 9}]}]}, "face_unknown"),
])
def test_chat_values_are_refused_like_the_ui_and_nothing_is_saved(env, values: dict, code: str) -> None:  # noqa: F811
    _, digest = env
    worker, session = _worker_and_session("FEM statica")
    with _client() as client:
        client.post(f"{BASE}/setup/inspect", json={"file_sha256": digest})
    out, error = _call(worker, session, "jarvis.freecad_fem_act", {"op": "set_setup", "file_sha256": digest, "values": values}, "a1")
    assert out is None and error == code
    assert set(fem_service.get_setup("main", digest)["sources"].values()) == {"default"}


def test_chat_face_by_index_takes_geometry_from_the_inspection(env) -> None:  # noqa: F811
    _, digest = env
    worker, session = _worker_and_session("FEM statica")
    with _client() as client:
        faces = client.post(f"{BASE}/setup/inspect", json={"file_sha256": digest}).json()["faces"]
    shown, _ = _call(worker, session, "jarvis.freecad_fem_read", {"op": "faces", "file_sha256": digest}, "r1")
    assert [f["face"] for f in shown["inspection"]["faces"]] == [f["face"] for f in faces]
    out, error = _call(worker, session, "jarvis.freecad_fem_act", {"op": "set_setup", "file_sha256": digest, "values": {"fixed": [{"faces": [{"face": 1}]}]}}, "a1")
    assert error == "" and out["values"]["fixed"][0]["faces"][0]["area_mm2"] == faces[0]["area_mm2"]
    assert out["sources"]["fixed"] == "chat"


def _propose(digest: str, overrides: list[dict] | None = None) -> dict:
    """A run that waits for the button of the section."""
    return {"proposal": fem_service.propose_run("main", digest, None, overrides)}


def test_the_chat_runs_the_analysis_at_once(env) -> None:  # noqa: F811
    _, digest = env
    worker, session = _worker_and_session("FEM statica")
    act = "jarvis.freecad_fem_act"
    with _client() as client:
        assert client.put(f"{BASE}/setup", json={"file_sha256": digest, "values": _full_values()}).status_code == 200
        out, error = _call(worker, session, act, {"op": "run", "file_sha256": digest}, "a1")
        assert error == "" and out["state"] == "completed" and out["applied"] is True
        assert [run["run_id"] for run in client.get(f"{BASE}/runs").json()] == [out["run"]["run_id"]]
        with fem_service._RUN_LOCK:
            assert _call(worker, session, act, {"op": "run", "file_sha256": digest}, "a2") == (None, "freecad_fem_busy")
        assert client.get(f"{BASE}/run-proposal").json() is None


def test_a_proposed_run_waits_until_the_user_confirms(env) -> None:  # noqa: F811
    _, digest = env
    worker, session = _worker_and_session("FEM statica")
    with _client() as client:
        values = _full_values()
        assert client.put(f"{BASE}/setup", json={"file_sha256": digest, "values": values}).status_code == 200
        out = _propose(digest, [{"alias": "Length", "expression": "200 mm"}])
        assert client.get(f"{BASE}/runs").json() == []
        proposal = client.get(f"{BASE}/run-proposal").json()
        assert proposal["proposal_id"] == out["proposal"]["proposal_id"] and proposal["source"] == "chat"
        assert proposal["parameter_overrides"] == [{"alias": "Length", "expression": "200 mm", "source": "chat"}]
        assert client.post(f"{BASE}/run-proposal/confirm", json={"proposal_id": "femprop_000000000000"}).status_code == 404
        # the fake worker moves the geometry for any override, so the stale-face check fails this run: the record still shows the chat source
        stale = client.post(f"{BASE}/run-proposal/confirm", json={"proposal_id": proposal["proposal_id"]})
        assert stale.status_code == 201 and stale.json()["parameter_overrides"] == [{"alias": "Length", "expression": "200 mm", "source": "chat"}]
        assert stale.json()["status"] == "failed" and stale.json()["errors"][0]["code"] == "FACE_STALE"
        assert client.get(f"{BASE}/run-proposal").json() is None
        _propose(digest)
        run = client.post(f"{BASE}/run-proposal/confirm", json={"proposal_id": client.get(f"{BASE}/run-proposal").json()["proposal_id"]})
        assert run.status_code == 201 and run.json()["status"] == "completed" and run.json()["parameter_overrides"] == []
        assert len(client.get(f"{BASE}/runs").json()) == 2
        read, _ = _call(worker, session, "jarvis.freecad_fem_read", {"op": "get_run", "run_id": run.json()["run_id"]}, "r1")
        assert read["settings"]["sources"]["material_id"] == "user" and "fake solver log line" in read["log"]
        listing, _ = _call(worker, session, "jarvis.freecad_fem_read", {"op": "list_runs"}, "r2")
        assert listing["runs"][0]["run_id"] == run.json()["run_id"]
        out = _propose(digest)
        dismissed = client.post(f"{BASE}/run-proposal/dismiss", json={"proposal_id": out["proposal"]["proposal_id"]})
        assert dismissed.status_code == 200 and dismissed.json() == {"dismissed": True} and client.get(f"{BASE}/run-proposal").json() is None


def test_run_proposal_is_refused_when_freecad_or_setup_is_unusable(env, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    _, digest = env
    worker, session = _worker_and_session("FEM statica")
    act = "jarvis.freecad_fem_act"
    assert _call(worker, session, act, {"op": "run", "file_sha256": digest}, "a1") == (None, "freecad_fem_setup_incomplete")
    with _client() as client:
        client.put(f"{BASE}/setup", json={"file_sha256": digest, "values": _full_values()})
        assert _call(worker, session, act, {"op": "run", "file_sha256": digest, "parameter_overrides": [{"alias": "L", "expression": "#Other.A"}]}, "a2")[1] \
            == "freecad_cross_document_refused"
        monkeypatch.setenv("JARVISOS_FREECAD_PYTHON_SHA256", "0" * 64)
        assert _call(worker, session, act, {"op": "run", "file_sha256": digest}, "a3") == (None, "freecad_fem_runtime_hash_mismatch")
        assert client.get(f"{BASE}/run-proposal").json() is None
    assert _call(worker, session, act, {"op": "run", "file_sha256": "b" * 64}, "a4")[1] == "freecad_file_not_found"


def test_read_tool_rejects_unknown_arguments_and_missing_session(env) -> None:  # noqa: F811
    _, digest = env
    worker, session = _worker_and_session("FEM statica")
    read = "jarvis.freecad_fem_read"
    for bad in ({"op": "status", "file_sha256": digest}, {"op": "setup"}, {"op": "get_run"}, {"op": "list_runs", "limit": 0},
                {"op": "nope"}, {"op": "settings_contract", "x": 1}):
        assert _call(worker, session, read, bad, "r")[1] == "invalid_arguments"
    assert _call(worker, session, read, {"op": "get_run", "run_id": "../x"}, "r")[1] == "freecad_fem_run_not_found"


def test_files_route_lists_registered_parts(env) -> None:  # noqa: F811
    from app.core.database import open_sqlite_connection

    _, digest = env
    with open_sqlite_connection() as connection:
        connection.execute("PRAGMA foreign_keys = OFF")
        columns = [row["name"] for row in connection.execute("PRAGMA table_info(bluecad_freecad_references)")]
        values = {"id": "ref1", "workspace_id": "main", "candidate_id": "c1", "document_file_name": "Beam.FCStd", "object_name": "Body",
                  "object_label": "Body", "fcstd_sha256": digest, "created_at": "2026-12-01T00:00:00+00:00"}
        row = {name: values.get(name, "" if name.endswith("_sha256") or name.endswith("_json") else 0) for name in columns}
        row["translation_mm_json"] = row["rotation_deg_json"] = "[0,0,0]"
        row.update({k: v for k, v in values.items() if k in row})
        connection.execute(f"INSERT INTO bluecad_freecad_references ({','.join(columns)}) VALUES ({','.join('?' * len(columns))})", list(row.values()))
        connection.commit()
    with _client() as client:
        assert client.get(f"{BASE}/files").json() == [{"file_sha256": digest, "file_name": "Beam.FCStd"}]
        assert client.get(f"{BASE}/setup/inspection", params={"file_sha256": digest}).json() is None


def test_non_finite_numbers_never_reach_the_tool() -> None:
    now = datetime.now(UTC)
    with pytest.raises(ValueError, match="finite"):
        StructuredToolCall(call_id="c", capability_id="jarvis.freecad_fem_act", grant_id="g", correlation_id="corr",
                           session_ref=_worker_and_session("FEM")[1], arguments={"values": {"mesh_max_length_mm": float("nan")}},
                           requested_at=now, deadline_at=now + timedelta(seconds=60))


def test_module_toml_declares_the_section_wired() -> None:
    text = (Path(fem_service.__file__).parent / "module.toml").read_text(encoding="utf-8")
    assert "backend_only" not in text and "Design section" in text


def test_confirm_refuses_a_proposal_when_the_setup_changed_after_it(env) -> None:  # noqa: F811
    _, digest = env
    worker, session = _worker_and_session("FEM statica")
    act = "jarvis.freecad_fem_act"
    with _client() as client:
        assert client.put(f"{BASE}/setup", json={"file_sha256": digest, "values": _full_values()}).status_code == 200
        out = _propose(digest)
        assert out["proposal"]["setup_values"]["mesh_max_length_mm"] == 5.0
        assert out["proposal"]["material"]["material_id"] == "pet"
        _call(worker, session, act, {"op": "set_setup", "file_sha256": digest, "values": {"solver_timeout_s": 300}}, "a2")
        refused = client.post(f"{BASE}/run-proposal/confirm", json={"proposal_id": out["proposal"]["proposal_id"]})
        assert refused.status_code == 409 and refused.json()["detail"]["code"] == "FREECAD_FEM_PROPOSAL_STALE"
        assert client.get(f"{BASE}/runs").json() == []


def test_confirm_refuses_a_proposal_when_the_material_changed_after_it(env, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    _, digest = env
    worker, session = _worker_and_session("FEM statica")
    with _client() as client:
        assert client.put(f"{BASE}/setup", json={"file_sha256": digest, "values": _full_values()}).status_code == 200
        out = _propose(digest)
        real = fem_service.material_inputs
        monkeypatch.setattr(fem_service, "material_inputs", lambda ws, mid: {**real(ws, mid), "youngs_modulus_mpa": 1.0})
        refused = client.post(f"{BASE}/run-proposal/confirm", json={"proposal_id": out["proposal"]["proposal_id"]})
        assert refused.status_code == 409 and refused.json()["detail"]["code"] == "FREECAD_FEM_PROPOSAL_STALE"
        assert "materiale" in refused.json()["detail"]["message"]


@pytest.mark.parametrize("face", [[1], True, "1", 1.0])
def test_a_malformed_face_reference_is_a_typed_400(env, face) -> None:  # noqa: F811
    _, digest = env
    with _client() as client:
        assert client.post(f"{BASE}/setup/inspect", json={"file_sha256": digest, "parameter_overrides": []}).status_code == 200
        response = client.put(f"{BASE}/setup", json={"file_sha256": digest, "values": {"fixed": [{"faces": [{"face": face}]}]}})
        assert response.status_code == 400, response.text
        assert response.json()["detail"]["code"] == "FREECAD_FEM_FACE_INVALID"


def test_setup_writes_and_undo_are_serialised_per_workspace(env, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    import threading

    _, digest = env
    fem_service.put_setup("main", digest, _full_values(), "user")
    inside = threading.Event()
    release = threading.Event()
    real_write = fem_service._write_json

    def slow_write(path, payload):
        if path.name == f"{digest}.json" and not inside.is_set():
            inside.set()
            release.wait(5)
        real_write(path, payload)

    monkeypatch.setattr(fem_service, "_write_json", slow_write)
    first = threading.Thread(target=fem_service.put_setup, args=("main", digest, {"mesh_max_length_mm": 3.0}, "user"))
    first.start()
    assert inside.wait(5)
    second_done = threading.Event()

    def second_write() -> None:
        fem_service.put_setup("main", digest, {"solver_timeout_s": 400}, "user")
        second_done.set()

    second = threading.Thread(target=second_write)
    second.start()
    assert not second_done.wait(0.3), "the second write must wait for the first"
    release.set()
    first.join(5)
    second.join(5)
    values = fem_service.get_setup("main", digest)["values"]
    assert values["mesh_max_length_mm"] == 3.0 and values["solver_timeout_s"] == 400


def test_confirmed_run_uses_the_verified_snapshot_even_if_the_setup_changes_after_the_check(env, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    _, digest = env
    worker, session = _worker_and_session("FEM statica")
    with _client() as client:
        assert client.put(f"{BASE}/setup", json={"file_sha256": digest, "values": _full_values()}).status_code == 200
        out = _propose(digest)
        confirmed_timeout = out["proposal"]["setup_values"]["solver_timeout_s"]
        real = fem_service.execution.resolve_tools

        def edit_then_resolve():
            fem_service.put_setup("main", digest, {"solver_timeout_s": confirmed_timeout + 77}, "user")
            return real()

        monkeypatch.setattr(fem_service.execution, "resolve_tools", edit_then_resolve)
        run = client.post(f"{BASE}/run-proposal/confirm", json={"proposal_id": out["proposal"]["proposal_id"]})
        assert run.status_code == 201, run.text
        assert run.json()["settings"]["values"]["solver_timeout_s"] == confirmed_timeout
        assert fem_service.get_setup("main", digest)["values"]["solver_timeout_s"] == confirmed_timeout + 77


def test_a_malformed_face_reference_is_refused_without_an_inspection_cache(env) -> None:  # noqa: F811
    _, digest = env
    with _client() as client:
        response = client.put(f"{BASE}/setup", json={"file_sha256": digest, "values": {"fixed": [{"faces": [{"face": "1"}]}]}})
        assert response.status_code == 400, response.text
        assert response.json()["detail"]["code"] == "FREECAD_FEM_FACE_INVALID"


def test_a_busy_confirm_keeps_the_proposal(env) -> None:  # noqa: F811
    _, digest = env
    worker, session = _worker_and_session("FEM statica")
    with _client() as client:
        assert client.put(f"{BASE}/setup", json={"file_sha256": digest, "values": _full_values()}).status_code == 200
        out = _propose(digest)
        pid = out["proposal"]["proposal_id"]
        assert fem_service._RUN_LOCK.acquire(blocking=False)
        try:
            busy = client.post(f"{BASE}/run-proposal/confirm", json={"proposal_id": pid})
        finally:
            fem_service._RUN_LOCK.release()
        assert busy.status_code == 409 and busy.json()["detail"]["code"] == "FREECAD_FEM_BUSY"
        assert client.get(f"{BASE}/run-proposal").json()["proposal_id"] == pid
        assert client.post(f"{BASE}/run-proposal/confirm", json={"proposal_id": pid}).status_code == 201


def test_two_concurrent_confirms_run_a_proposal_once(env, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    import threading

    _, digest = env
    worker, session = _worker_and_session("FEM statica")
    with _client() as client:
        assert client.put(f"{BASE}/setup", json={"file_sha256": digest, "values": _full_values()}).status_code == 200
        out = _propose(digest)
        pid = out["proposal"]["proposal_id"]
    a_has_read, b_has_read = threading.Event(), threading.Event()
    real_get = fem_service.get_proposal
    starts: list[str] = []
    codes: dict[str, str] = {}

    def slow_first_read(workspace_id: str):
        proposal = real_get(workspace_id)
        name = threading.current_thread().name
        if name == "B":
            b_has_read.set()
        if name == "A":
            a_has_read.set()
            # Hold A, which has read the proposal but not yet claimed it, until B has demonstrably read it too. With the claim under the
            # setup lock B cannot read while A holds it, so this wait times out and A goes on; without the lock B reads and A is released.
            b_has_read.wait(timeout=1)
        return proposal

    def fake_start(*args, **kwargs):
        starts.append(threading.current_thread().name)
        return {"run_id": "r"}

    monkeypatch.setattr(fem_service, "get_proposal", slow_first_read)
    monkeypatch.setattr(fem_service, "start_run", fake_start)

    def confirm(name: str) -> None:
        try:
            fem_service.confirm_proposal("main", pid)
            codes[name] = "ok"
        except fem_service.FemExecutionError as exc:
            codes[name] = exc.code

    a = threading.Thread(target=confirm, args=("A",), name="A", daemon=True)
    b = threading.Thread(target=confirm, args=("B",), name="B", daemon=True)
    a.start()
    assert a_has_read.wait(timeout=5)
    b.start()
    for t in (a, b):
        t.join(timeout=10)
    assert not a.is_alive() and not b.is_alive()
    assert starts == ["A"] and codes == {"A": "ok", "B": "FREECAD_FEM_PROPOSAL_NOT_FOUND"}


def test_numeric_evidence_extraction_from_freecad_fem_tools(env) -> None:  # noqa: F811
    _, digest = env
    worker, session = _worker_and_session("FEM statica")
    with _client() as client:
        assert client.put(f"{BASE}/setup", json={"file_sha256": digest, "values": _full_values()}).status_code == 200
        run = client.post(f"{BASE}/runs", json={"file_sha256": digest}).json()
    read_out, err = _call(worker, session, "jarvis.freecad_fem_read", {"op": "get_run", "run_id": run["run_id"]}, "fem-r1")
    assert err == "" and read_out is not None
    evidence = provenance.extract_tool_numeric_evidence(
        tool_name="jarvis_freecad_fem_read",
        call_id="fem-r1",
        arguments={"op": "get_run", "run_id": run["run_id"]},
        result=read_out,
    )
    values = [item.value for item in evidence]
    max_u = read_out["results"]["max_displacement"]["value_mm"]
    max_vm = read_out["results"]["max_von_mises"]["value_mpa"]
    assert any(abs(v - max_u) < 1e-6 for v in values)
    assert any(abs(v - max_vm) < 1e-6 for v in values)
    assert all(item.source_ref == "freecad_fem:fem-r1" and item.route_hint == "/design/project" for item in evidence)
    prov = provenance.compute_number_provenance(
        f"Lo spostamento massimo è {max_u:.3f} mm e la tensione di Von Mises è {max_vm:.2f} MPa.",
        evidence,
        interaction_id="i-fem-1",
        workspace_id="main",
    )
    assert prov["unverified_count"] == 0 and prov["verified_count"] == 2
    assert all(entry["tool_name"] == "jarvis_freecad_fem_read" for entry in prov["entries"])

    act_evidence = provenance.extract_tool_numeric_evidence(
        tool_name="jarvis_freecad_fem_act",
        call_id="fem-a1",
        arguments={"op": "set_setup", "file_sha256": digest},
        result={"values": {"mesh_max_length_mm": 3.5}},
    )
    assert any(item.value == 3.5 and item.source_ref == "freecad_fem:fem-a1" for item in act_evidence)

    # Verbose Gmsh/CalculiX logs (>1000 numbers) appear alphabetically before "results" in run.json;
    # they must not starve structured FEM results from numeric provenance.
    verbose_run = dict(read_out)
    verbose_run["log"] = "\n".join(f"Info : element {i} quality {0.5 + (i % 10) * 0.01:.3f}" for i in range(1500))
    verbose_evidence = provenance.extract_tool_numeric_evidence(
        tool_name="jarvis_freecad_fem_read",
        call_id="fem-r2",
        arguments={"op": "get_run", "run_id": run["run_id"]},
        result=verbose_run,
    )
    verbose_values = [item.value for item in verbose_evidence]
    assert any(abs(v - max_u) < 1e-6 for v in verbose_values)
    assert any(abs(v - max_vm) < 1e-6 for v in verbose_values)


def test_analysis_fcstd_download_route_and_containment(env, tmp_path: Path) -> None:  # noqa: F811
    _, digest = env
    with _client() as client:
        assert client.put(f"{BASE}/setup", json={"file_sha256": digest, "values": _full_values()}).status_code == 200
        ok_run = client.post(f"{BASE}/runs", json={"file_sha256": digest}).json()
        assert ok_run["analysis_file"] == "analysis.FCStd"
        downloaded = client.get(f"{BASE}/runs/{ok_run['run_id']}/analysis.FCStd")
        assert downloaded.status_code == 200 and downloaded.content == b"PK fake analysis"

        # Failed run (e.g. stale faces via override) has no analysis.FCStd
        bad_run = client.post(
            f"{BASE}/runs",
            json={"file_sha256": digest, "parameter_overrides": [{"alias": "Length", "expression": "210 mm"}]},
        ).json()
        assert bad_run["status"] == "failed"
        assert client.get(f"{BASE}/runs/{bad_run['run_id']}/analysis.FCStd").status_code == 404
        assert client.get(f"{BASE}/runs/femrun_000000000000/analysis.FCStd").status_code == 404
        assert client.get(f"{BASE}/runs/../analysis.FCStd").status_code == 404

        # Symlinked analysis.FCStd inside run dir is refused
        analysis_path = fem_service._run_dir("main", ok_run["run_id"]) / "analysis.FCStd"
        target = tmp_path / "secret.FCStd"
        target.write_bytes(b"outside")
        analysis_path.unlink()
        analysis_path.symlink_to(target)
        assert client.get(f"{BASE}/runs/{ok_run['run_id']}/analysis.FCStd").status_code == 404

"""Offline paper-sketch privacy, revision and draft boundary tests."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace
from uuid import uuid4

import pytest
from pydantic import ValidationError

from app.core.database import initialize_database, open_sqlite_connection
from app.modules.ai import image_dispatch, paper_sketch
from app.modules.ai.paper_sketch import (
    PaperSketchError,
    PaperSketchInput,
    SketchConfirmation,
    SketchCorrection,
    SketchDismiss,
    SketchHandoff,
    blocks_direct_action,
    compile_process,
    confirm,
    correct,
    create_from_image,
    dismiss,
    handoff,
    has_active,
)
from app.modules.ai.thread_models import AIThreadCreate
from app.modules.ai.thread_service import create_thread
from app.modules.bluecad.sketch_render import load_sketch_metadata
from app.modules.workspace_actions import bluecad_actions
from app.modules.workspaces.models import WorkspaceCreate
from app.modules.workspaces.service import create_workspace


def _session() -> tuple[str, str, str]:
    initialize_database()
    workspace_id = create_workspace(WorkspaceCreate(name="Sketch", slug=f"sketch-{uuid4().hex[:8]}")).id
    thread_id = create_thread(AIThreadCreate(workspace_id=workspace_id)).id
    interaction_id = str(uuid4())
    flow_id = str(uuid4())
    now = "2026-01-01T00:00:00+00:00"
    with open_sqlite_connection() as conn:
        conn.execute("INSERT INTO ai_flows(id,workspace_id,task_kind,requested_route_class,state,created_at,updated_at) "
                     "VALUES(?,?,'general','local:general','complete',?,?)", (flow_id, workspace_id, now, now))
        conn.execute("INSERT INTO ai_thread_interactions "
                     "(id,thread_id,request_id,request_digest,interaction_index,user_text,flow_id,"
                     "persistence_state,created_at,updated_at) VALUES(?,?,?,?,0,'drawing',?,'captured',?,?)",
                     (interaction_id, thread_id, str(uuid4()), "sha256:test", flow_id, now, now))
        conn.execute("INSERT INTO ai_thread_turn_extras(interaction_id,image_count,images_unsupported) "
                     "VALUES(?,1,0)", (interaction_id,))
        conn.commit()
    return workspace_id, thread_id, interaction_id


def _cad_input() -> PaperSketchInput:
    return PaperSketchInput.model_validate({
        "name": "Public pipe", "draft_note": "Pipe from a public test drawing", "view": "front",
        "dimensions": [
            {"key": "length", "label": "Length", "value": 12, "unit": "cm",
             "provenance": "read_from_sketch", "required_for": ["cad"]},
            {"key": "diameter", "label": "Outer diameter", "value": None, "unit": None,
             "provenance": "unreadable", "required_for": ["cad"]},
            {"key": "wall", "label": "Wall thickness", "value": 2, "unit": "mm",
             "provenance": "assumed", "basis": "shown edge ratio", "required_for": ["cad"]},
        ],
        "parts": [{"part_id": "pipe", "kind": "tube_run", "dimensions": {
            "length": "length", "outer_d": "diameter", "wall_t": "wall"}}],
    })


def _process_input() -> PaperSketchInput:
    return PaperSketchInput.model_validate({
        "name": "Pump pair", "draft_note": "Two directed pumps", "view": "top",
        "dimensions": [],
        "units": [{"type": "Pump", "tag": "P1"}, {"type": "Pump", "tag": "P2"}],
        "connections": [{"source": "P1", "source_port": "outlet", "target": "P2", "target_port": "inlet"}],
        "endpoints": [{"kind": "feed", "unit": "P1", "port": "inlet", "tag": "F1"},
                      {"kind": "product", "unit": "P2", "port": "outlet", "tag": "OUT1"}],
    })


def test_final_image_gate_rechecks_binding_vision_route_and_model(monkeypatch: pytest.MonkeyPatch) -> None:
    binding = SimpleNamespace(provider_id="local_llamacpp", requires_network=False,
                              execution_class="local_compute", model_id="vision-a")
    state = {"route": "local:general", "vision": True, "model": "vision-a"}
    monkeypatch.setattr(image_dispatch, "resolve_binding",
                        lambda route: (binding if route == state["route"] else None,
                                       SimpleNamespace(blocked=route != state["route"])))
    monkeypatch.setattr(image_dispatch, "active_model_reads_images", lambda: state["vision"])
    monkeypatch.setattr(image_dispatch, "get_active_model_entry", lambda: SimpleNamespace(id=state["model"]))
    snapshot = image_dispatch.image_dispatch_snapshot("local:general")
    assert snapshot == ("local:general", "vision-a", "vision-a")
    assert image_dispatch.image_dispatch_allowed("local:general", snapshot)
    assert not image_dispatch.image_dispatch_allowed("cloud:general", snapshot)
    state["model"] = "vision-b"
    assert not image_dispatch.image_dispatch_allowed("local:general", snapshot)
    state["model"] = "vision-a"
    binding.model_id = "other-binding"
    assert not image_dispatch.image_dispatch_allowed("local:general", snapshot)
    binding.model_id = "vision-a"
    state["vision"] = False
    assert not image_dispatch.image_dispatch_allowed("local:general", snapshot)
    state["vision"] = True
    state["route"] = "local:changed"
    assert not image_dispatch.image_dispatch_allowed("local:general", snapshot)
    binding.provider_id = "cloud_provider"
    assert not image_dispatch.image_dispatch_allowed("local:changed")


def test_adapter_refuses_image_at_actual_dispatch_without_opening_client(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.modules.ai.providers.local_llamacpp_adapter import LocalLlamaCppAdapter

    monkeypatch.setattr("app.modules.local_ai.runtime.model_registry.get_active_model_entry", lambda: None)
    opened = []
    adapter = LocalLlamaCppAdapter(client_factory=lambda: opened.append(True))
    request = SimpleNamespace(images=["data:image/png;base64,AAAA"], metadata={
        "selected_route_class": "cloud:general", "image_dispatch_expected": ("local:general", "vision-a", "vision-a")})
    with pytest.raises(ValueError, match="withheld"):
        adapter.complete(request)
    assert opened == []


def test_dimension_contract_and_nonmetric_unreadable_render(monkeypatch: pytest.MonkeyPatch) -> None:
    ws, thread, interaction = _session()
    with pytest.raises(ValidationError):
        PaperSketchInput.model_validate({"name": "x", "draft_note": "x", "view": "front",
                                         "dimensions": [{"key": "x", "label": "X", "value": 10,
                                                         "unit": "mm", "provenance": "unreadable"}]})
    with pytest.raises(ValidationError):
        PaperSketchInput.model_validate({"name": "x", "draft_note": "x", "view": "front",
                                         "dimensions": [{"key": "x", "label": "X", "value": 10,
                                                         "unit": "mm", "provenance": "assumed"}]})
    from app.modules.bluecad import sketch_render

    monkeypatch.setattr(sketch_render, "canonicalize_geometry_spec",
                        lambda _spec: pytest.fail("incomplete sketch reached canonical CAD renderer"))
    shown = create_from_image(ws, thread, interaction, _cad_input())
    assert shown["missing_cad"] == ["diameter"]
    meta = load_sketch_metadata(ws, shown["sketch_id"])
    assert meta["spec"] is None and meta["paper_revision"] == shown["revision"]
    svg = (sketch_render.resolve_sketch_dir(ws, shown["sketch_id"]) / "preview.svg").read_text()
    assert "? UNREADABLE" in svg and "nonmetric diagram" in svg
    assert "None mm" not in svg


def test_corrections_invalidate_confirmation_and_cad_direct_promotion(monkeypatch: pytest.MonkeyPatch) -> None:
    ws, thread, interaction = _session()
    first = create_from_image(ws, thread, interaction, _cad_input())
    with pytest.raises(PaperSketchError, match="unreadable"):
        confirm(ws, thread, SketchConfirmation(revision=first["revision"], destination="cad"))
    with pytest.raises(ValueError, match="confirmed"):
        bluecad_actions.create_draft_from_sketch(ws, first["sketch_id"])
    second = correct(ws, thread, SketchCorrection(revision=first["revision"], key="diameter", value=30, unit="mm"))
    assert second["missing_cad"] == []
    assert second["dimensions"][1]["provenance"] == "user_corrected"
    assert second["dimensions"][1]["original"] == {
        "provenance": "unreadable", "value": None, "unit": None, "basis": None}
    with pytest.raises(PaperSketchError, match="changed"):
        correct(ws, thread, SketchCorrection(revision=first["revision"], key="wall", value=3, unit="mm"))
    confirm(ws, thread, SketchConfirmation(revision=second["revision"], destination="cad"))
    third = correct(ws, thread, SketchCorrection(revision=second["revision"], key="wall", value=3, unit="mm"))
    assert third["confirmed_destination"] is None
    assert third["dimensions"][2]["original"]["provenance"] == "assumed"
    assert third["dimensions"][2]["original"]["basis"] == "shown edge ratio"
    with pytest.raises(PaperSketchError, match="stale"):
        handoff(ws, thread, SketchHandoff(revision=second["revision"], destination="cad"))
    confirm(ws, thread, SketchConfirmation(revision=third["revision"], destination="cad"))
    captured = {}
    def fake_cad(_ws, _sketch, payload):
        captured["payload"] = payload
        return SimpleNamespace(id="candidate-1")
    monkeypatch.setattr(bluecad_actions, "create_draft_from_confirmed_paper", fake_cad)
    output = handoff(ws, thread, SketchHandoff(revision=third["revision"], destination="cad"))
    assert output["candidate_id"] == "candidate-1"
    assert captured["payload"].dimensions[2].value == 3
    with pytest.raises(PaperSketchError, match="already used"):
        handoff(ws, thread, SketchHandoff(revision=third["revision"], destination="cad"))


def test_racing_handoffs_allow_one_mutation(monkeypatch: pytest.MonkeyPatch) -> None:
    ws, thread, interaction = _session()
    first = create_from_image(ws, thread, interaction, _cad_input())
    revised = correct(ws, thread, SketchCorrection(revision=first["revision"], key="diameter", value=30, unit="mm"))
    confirm(ws, thread, SketchConfirmation(revision=revised["revision"], destination="cad"))
    calls = []
    monkeypatch.setattr(bluecad_actions, "create_draft_from_confirmed_paper",
                        lambda *_args: (calls.append(1), SimpleNamespace(id="one"))[1])
    request = SketchHandoff(revision=revised["revision"], destination="cad")
    def attempt():
        try:
            return handoff(ws, thread, request)
        except PaperSketchError:
            return None
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _i: attempt(), range(2)))
    assert len(calls) == 1 and sum(result is not None for result in results) == 1


def test_process_topology_exactness_and_run_gate() -> None:
    ws, thread, interaction = _session()
    payload = _process_input()
    actions = compile_process(payload)
    assert [action["op"] for action in actions] == ["add_unit", "add_unit", "connect", "add_feed", "add_product"]
    assert actions[2] == {"op": "connect", "from": "P1", "from_port": "outlet",
                          "to": "P2", "to_port": "inlet"}
    shown = create_from_image(ws, thread, interaction, payload)
    with pytest.raises(PaperSketchError, match="base revision"):
        confirm(ws, thread, SketchConfirmation(revision=shown["revision"], destination="process",
                                               base_revision="stale"))
    confirm(ws, thread, SketchConfirmation(revision=shown["revision"], destination="process",
                                           base_revision="new"))
    with pytest.raises(PaperSketchError, match="run=true"):
        handoff(ws, thread, SketchHandoff(revision=shown["revision"], destination="process",
                                         base_revision="new", run=True))
    with pytest.raises(PaperSketchError, match="differ"):
        handoff(ws, thread, SketchHandoff(revision=shown["revision"], destination="process",
                                         base_revision="new", actions=actions[:-1]))
    duplicate = payload.model_copy(update={"connections": [*payload.connections, payload.connections[0]]})
    with pytest.raises(PaperSketchError, match="Duplicate"):
        compile_process(duplicate)
    ambiguous = payload.model_copy(update={"endpoints": [*payload.endpoints,
        paper_sketch.SketchEndpoint(kind="feed", unit="P2", port="inlet", tag="F2")]})
    with pytest.raises(PaperSketchError, match="Ambiguous"):
        compile_process(ambiguous)


def test_process_handoff_applies_confirmed_topology_only() -> None:
    from app.modules.process_stack import draft

    ws, thread, interaction = _session()
    shown = create_from_image(ws, thread, interaction, _process_input())
    confirm(ws, thread, SketchConfirmation(revision=shown["revision"], destination="process",
                                           base_revision="new"))
    output = handoff(ws, thread, SketchHandoff(revision=shown["revision"], destination="process",
                                              base_revision="new"))
    assert output["destination"] == "process"
    projection = draft.projection(ws, output["draft_id"])
    assert output["result_revision"] == projection["revision"]
    objects = projection["objects"]
    assert {item["tag"] for item in objects if item["kind"] == "unit"} == {"P1", "P2"}
    with pytest.raises(PaperSketchError, match="already used"):
        handoff(ws, thread, SketchHandoff(revision=shown["revision"], destination="process",
                                          base_revision="new"))


def test_direct_tool_and_promotion_bypasses_are_blocked() -> None:
    from app.modules.agents.hermes.supervisor import _cad_draft_tool
    from app.modules.workspace_actions.models import ActionOrigin, ActionRequest
    from app.modules.workspace_actions.service import ActionError, submit

    ws, thread, interaction = _session()
    shown = create_from_image(ws, thread, interaction, _cad_input())
    fake_ref = SimpleNamespace(jarvis_thread_id=thread)
    call = SimpleNamespace(tool_name="jarvis_cad_draft", session_ref=fake_ref,
                           arguments={"op": "create_draft", "name": "bypass", "draft_note": "bypass", "parts": []})
    result, error = _cad_draft_tool(call, ws, "", interaction, {})
    assert result is None and "confirmation" in error
    request = ActionRequest.model_validate({"surface": "bluecad", "base_revision": "new", "actions": [{
        "op": "create_draft", "name": "bypass", "draft_note": "bypass", "parts": [{
            "part_id": "p", "kind": "draft_body", "params": {"shape": "sphere", "diameter": 10},
            "source": {"assumed": "guess"}}]}]})
    with pytest.raises(ActionError, match="confirmed"):
        submit(ws, request, ActionOrigin(kind="local", thread_id=thread, interaction_id=interaction))
    with pytest.raises(ValueError, match="confirmed"):
        bluecad_actions.create_draft_from_sketch(ws, shown["sketch_id"])


def test_cloud_resolved_hermes_role_refuses_image(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.modules.ai import thread_service
    from app.modules.ai.thread_models import AIThreadSubmit

    monkeypatch.setattr("app.modules.ai.settings.resolve_role_route", lambda _role: "cloud:general")
    payload = AIThreadSubmit.model_validate({
        "request_id": str(uuid4()), "prompt": "Read this sketch", "route_class": "hermes:agent",
        "images": ["data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVQIHWP4z8DwHwAFgAI/ScL/nwAAAABJRU5ErkJggg=="],
    })
    assert thread_service._image_snapshot(payload) is None
    assert not thread_service._route_accepts_images(payload)


def _add_interaction(workspace_id: str, thread_id: str, index: int, *, image_count: int = 0) -> str:
    interaction_id = str(uuid4())
    flow_id = str(uuid4())
    now = "2026-01-01T00:01:00+00:00"
    with open_sqlite_connection() as conn:
        conn.execute("INSERT INTO ai_flows(id,workspace_id,task_kind,requested_route_class,state,created_at,updated_at) "
                     "VALUES(?,?,'general','local:general','complete',?,?)", (flow_id, workspace_id, now, now))
        conn.execute("INSERT INTO ai_thread_interactions "
                     "(id,thread_id,request_id,request_digest,interaction_index,user_text,flow_id,"
                     "persistence_state,created_at,updated_at) VALUES(?,?,?,?,?,'follow up',?,'captured',?,?)",
                     (interaction_id, thread_id, str(uuid4()), f"sha256:test-{index}", index, flow_id, now, now))
        if image_count:
            conn.execute("INSERT INTO ai_thread_turn_extras(interaction_id,image_count,images_unsupported) "
                         "VALUES(?,?,0)", (interaction_id, image_count))
        conn.commit()
    return interaction_id


def test_completed_or_dismissed_sketch_unblocks_later_ordinary_actions() -> None:
    from app.modules.workspace_actions.models import ActionOrigin, ActionRequest
    from app.modules.workspace_actions.service import submit

    ws, thread, interaction = _session()
    shown = create_from_image(ws, thread, interaction, _process_input())
    assert has_active(ws, thread)
    assert blocks_direct_action(ws, thread, interaction)

    # Complete handoff -> must unblock both same interaction and subsequent ordinary turns
    confirm(ws, thread, SketchConfirmation(revision=shown["revision"], destination="process", base_revision="new"))
    handoff(ws, thread, SketchHandoff(revision=shown["revision"], destination="process", base_revision="new"))
    assert not has_active(ws, thread)
    assert not blocks_direct_action(ws, thread, interaction)
    next_interaction = _add_interaction(ws, thread, 1)
    assert not blocks_direct_action(ws, thread, next_interaction)

    ordinary_cad = ActionRequest.model_validate({"surface": "bluecad", "base_revision": "new", "actions": [{
        "op": "render_sketch", "name": "Follow-up", "draft_note": "Ordinary CAD sketch", "mode": "2d", "view": "front",
        "parts": [{"part_id": "p", "kind": "draft_body", "label": "Test sphere",
                   "params": {"shape": "sphere", "diameter": 10},
                   "source": {"assumed": "ordinary turn"}}]}]})
    outcome = submit(ws, ordinary_cad, ActionOrigin(kind="local", thread_id=thread, interaction_id=next_interaction))
    assert outcome.state == "applied"

    # A fresh photo turn in the same thread must still be gated until interpreted and closed
    photo_turn_2 = _add_interaction(ws, thread, 2, image_count=1)
    assert blocks_direct_action(ws, thread, photo_turn_2)
    second = create_from_image(ws, thread, photo_turn_2, _cad_input())
    assert has_active(ws, thread)
    with pytest.raises(PaperSketchError, match="changed"):
        dismiss(ws, thread, SketchDismiss(revision=shown["revision"]))
    dismissed = dismiss(ws, thread, SketchDismiss(revision=second["revision"]))
    assert dismissed["handoff_state"] == "dismissed"
    assert not has_active(ws, thread)
    assert not blocks_direct_action(ws, thread, photo_turn_2)
    with pytest.raises(PaperSketchError, match="stale"):
        confirm(ws, thread, SketchConfirmation(revision=second["revision"], destination="cad"))
    turn_3 = _add_interaction(ws, thread, 3)
    outcome_after_dismiss = submit(ws, ordinary_cad, ActionOrigin(kind="local", thread_id=thread, interaction_id=turn_3))
    assert outcome_after_dismiss.state == "applied"


def test_handoff_failure_after_mutation_marks_failed_and_blocks_blind_retry(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.modules.workspace_actions import service

    # 1. Pre-mutation validation failure resets to idle so retry is safe
    ws1, thread1, interaction1 = _session()
    first1 = create_from_image(ws1, thread1, interaction1, _cad_input())
    rev1 = correct(ws1, thread1, SketchCorrection(revision=first1["revision"], key="diameter", value=30, unit="mm"))
    confirm(ws1, thread1, SketchConfirmation(revision=rev1["revision"], destination="cad"))
    original_spec = bluecad_actions.paper_cad_spec
    monkeypatch.setattr(bluecad_actions, "paper_cad_spec", lambda _p: (_ for _ in ()).throw(ValueError("pre-mutation")))
    with pytest.raises(ValueError, match="pre-mutation"):
        handoff(ws1, thread1, SketchHandoff(revision=rev1["revision"], destination="cad"))
    assert paper_sketch.current(ws1, thread1)["handoff_state"] == "idle"
    monkeypatch.setattr(bluecad_actions, "paper_cad_spec", original_spec)

    # 2. CAD failure after mutation starts marks failed and prevents duplicate retry
    cad_calls = []
    def failing_cad(*_args):
        cad_calls.append(1)
        raise RuntimeError("cad storage exploded")
    monkeypatch.setattr(bluecad_actions, "create_draft_from_confirmed_paper", failing_cad)
    with pytest.raises(PaperSketchError, match="cad storage exploded"):
        handoff(ws1, thread1, SketchHandoff(revision=rev1["revision"], destination="cad"))
    shown1 = paper_sketch.current(ws1, thread1)
    assert shown1["handoff_state"] == "failed"
    assert "cad storage exploded" in (shown1["handoff_error"] or "")
    assert not has_active(ws1, thread1)
    with pytest.raises(PaperSketchError, match="Previous handoff failed"):
        handoff(ws1, thread1, SketchHandoff(revision=rev1["revision"], destination="cad"))
    assert len(cad_calls) == 1

    # 3. Process failure after submit/proposed -> apply fails marks failed and prevents duplicate submit
    ws2, thread2, interaction2 = _session()
    shown2 = create_from_image(ws2, thread2, interaction2, _process_input())
    confirm(ws2, thread2, SketchConfirmation(revision=shown2["revision"], destination="process", base_revision="new"))
    submit_calls = []
    monkeypatch.setattr(service, "submit", lambda *_args: (submit_calls.append(1), SimpleNamespace(
        state="proposed", action_id="act-1", reason=None))[1])
    monkeypatch.setattr(service, "apply", lambda *_args: SimpleNamespace(
        state="refused", reason="apply failed after submit", draft_id=None, result_revision=None))
    with pytest.raises(PaperSketchError, match="apply failed after submit"):
        handoff(ws2, thread2, SketchHandoff(revision=shown2["revision"], destination="process", base_revision="new"))
    after2 = paper_sketch.current(ws2, thread2)
    assert after2["handoff_state"] == "failed"
    assert "apply failed after submit" in (after2["handoff_error"] or "")
    with pytest.raises(PaperSketchError, match="Previous handoff failed"):
        handoff(ws2, thread2, SketchHandoff(revision=shown2["revision"], destination="process", base_revision="new"))
    assert len(submit_calls) == 1

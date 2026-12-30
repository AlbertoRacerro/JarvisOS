"""Spec 464 Slice 2 acceptance tests: chat write authority, transactional apply, and undo gaps."""
from __future__ import annotations

import sqlite3
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import ModuleType, SimpleNamespace
from typing import Any
from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient

from app.core.bootstrap import initialize_storage
from app.core.database import open_sqlite_connection
from app.main import app
from app.modules.agents.hermes import supervisor as supervisor_module
from app.modules.agents.hermes.roles import ROLE_IDS, get_role_instructions
from app.modules.agents.hermes.supervisor import LIGHT_ROLE_LINE, HermesSupervisor, dispatch_tool, infer_envelope
from app.modules.agents.hermes.worker_shim import (
    CHAT_WRITE_AUTHORITY,
    FINAL_TOOL_RESULT_RULES,
    PC_WRITE_AUTHORITY,
    PRESENTATION_INSTRUCTIONS,
    Worker,
)
from app.modules.ai.agent_contracts import AgentSessionRef, CapabilityGrantRef, CapabilityScope, StructuredToolCall
from app.modules.ai.context_builder import THREAD_AUTHORITY_INSTRUCTIONS, assemble_prompt
from app.modules.ai.thread_models import AIThreadCreate, AIThreadSubmit
from app.modules.ai.thread_service import create_thread, submit_interaction
from app.modules.bluecad.cfd_pipe.reduced_model import model_version_id, obsolescence
from app.modules.bluecad.ledger import get_candidate
from app.modules.engineering.guided_flow import evaluate_step
from app.modules.flowsheet import service as flowsheet_service
from app.modules.modeling import model_dossier, model_dossier_search
from app.modules.modeling import service as modeling_service
from app.modules.process_stack import draft
from app.modules.runner import models as runner_models
from app.modules.runner import service as runner_service
from app.modules.runner.safety import RunnerSafetyError
from app.modules.studio import service as studio_service
from app.modules.workspace_actions import service as workspace_actions_service
from app.modules.workspace_actions.models import ActionOrigin, ActionOutcome, ActionRequest, SurfaceRef
from app.modules.workspace_actions.service import ActionError, apply, get, surface_brief, undo
from app.modules.workspace_actions.service import _submit as submit  # before the local chat applies it by itself
from app.modules.workspaces import design_components, kpi_preferences
from tests.test_216_process_pin_from_design import _setup as _setup_216


def _isolate(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, name: str = "data-464") -> None:
    monkeypatch.setenv("JARVISOS_DATA_ROOT", str(tmp_path / name))
    from app.core.config import get_settings

    get_settings.cache_clear()
    initialize_storage(seed_default=True)


def _assert_no_legacy_forbidden_phrases(text: str) -> None:
    lower = text.lower()
    assert "cannot execute solvers" not in lower
    assert "cannot mutate files" not in lower
    assert "cannot change project state." not in lower
    assert "performs those actions through" not in lower


# ---------------------------------------------------------------------------
# A1: One authority constant across all non-light routes; light byte-identical
# ---------------------------------------------------------------------------


def test_a1_authority_constant_word_caps_and_all_prompt_routes(monkeypatch: pytest.MonkeyPatch) -> None:
    assert len(CHAT_WRITE_AUTHORITY.split()) <= 70
    assert len(FINAL_TOOL_RESULT_RULES.split()) <= 60

    # 1. Non-Hermes thread prompt
    assembled = assemble_prompt(
        [{"source": "jarvis:system-envelope", "content": "Capabilities envelope"}],
        user_prompt="Check the reactor pressure.",
    )
    assert CHAT_WRITE_AUTHORITY in THREAD_AUTHORITY_INSTRUCTIONS
    assert CHAT_WRITE_AUTHORITY in assembled
    _assert_no_legacy_forbidden_phrases(assembled)

    # 2. Hermes _build_agent (default & named role) + run_turn (with and without sheldon)
    captured: list[dict[str, Any]] = []

    class FakeAgent:
        def __init__(self, **kwargs: Any) -> None:
            captured.append(kwargs)
            self.ephemeral_system_prompt = kwargs["ephemeral_system_prompt"]
            self.tools = [{"function": {"name": "mcp__jarvis__jarvis_context_preview"}}]

        def run_conversation(self, **_kwargs: Any) -> dict[str, Any]:
            return {"messages": [], "turn_exit_reason": "text_response", "final_response": "ok", "completed": True}

    monkeypatch.setitem(sys.modules, "run_agent", SimpleNamespace(AIAgent=FakeAgent))
    monkeypatch.setitem(sys.modules, "hermes_state_registry", SimpleNamespace(acquire=lambda: object()))
    tools_mod = ModuleType("tools")
    discovery_mod = ModuleType("tools.mcp_tool_discovery")
    discovery_mod.register_mcp_servers = MagicMock(
        return_value=["mcp__jarvis__jarvis_context_preview", "mcp__jarvis__jarvis_retrieval_query"]
    )
    monkeypatch.setitem(sys.modules, "tools", tools_mod)
    monkeypatch.setitem(sys.modules, "tools.mcp_tool_discovery", discovery_mod)

    for role_id in (None, *ROLE_IDS):
        captured.clear()
        worker = Worker.__new__(Worker)
        worker.token = "t"
        worker.base_url = "http://127.0.0.1:1/v1"
        worker.session = {"hermes_session_id": f"h-{role_id}"} if role_id is None else {
            "hermes_session_id": f"h-{role_id}", "profile_id": role_id
        }
        worker.session_db = object()
        worker.tool_names = []
        worker.turn_lock = __import__("threading").Lock()
        worker.send = lambda _frame: None
        worker.event = lambda _kind, _req: None
        worker.history = []
        worker.agent = worker._build_agent()

        build_prompt = captured[-1]["ephemeral_system_prompt"]
        assert build_prompt.endswith(f"{CHAT_WRITE_AUTHORITY}\n\n{FINAL_TOOL_RESULT_RULES}")
        _assert_no_legacy_forbidden_phrases(build_prompt)

        for sheldon in (False, True):
            worker.run_turn(f"req-{role_id}-{sheldon}", "Question", sheldon_mode=sheldon)
            turn_prompt = worker.agent.ephemeral_system_prompt
            assert turn_prompt.endswith(f"{CHAT_WRITE_AUTHORITY}\n\n{FINAL_TOOL_RESULT_RULES}")
            _assert_no_legacy_forbidden_phrases(turn_prompt)

    # 3. HermesSupervisor local compact_system_prompt (default init, non-light turn, light turn)
    db = sqlite3.connect(":memory:")
    db.execute(
        "CREATE TABLE ai_jobs (input_tokens INTEGER, output_tokens INTEGER, latency_ms INTEGER, "
        "status TEXT, model_id TEXT, created_at TEXT, route_reason_json TEXT)"
    )
    monkeypatch.setattr(supervisor_module, "open_sqlite_connection", lambda: db)
    monkeypatch.setattr("app.modules.local_ai.runtime.model_registry.get_active_model_entry", lambda: None)
    try:
        sup = HermesSupervisor("unused", route_for_role=lambda _role: "local:fake")
        assert sup.compact_system_prompt.endswith(f"{CHAT_WRITE_AUTHORITY}\n\n{FINAL_TOOL_RESULT_RULES}")
        assert PRESENTATION_INSTRUCTIONS in sup.compact_system_prompt
        _assert_no_legacy_forbidden_phrases(sup.compact_system_prompt)

        sup.session = AgentSessionRef(
            jarvis_thread_id="t-464",
            hermes_session_id="h-464",
            profile_id="isaac",
            workspace_id="default",
            generation=1,
            upstream_revision=supervisor_module.UPSTREAM_REVISION,
        )
        monkeypatch.setattr(sup, "_alive", lambda: True)
        monkeypatch.setattr(sup, "_send", lambda _frame: None)
        monkeypatch.setattr(sup, "_await", lambda _req, **_kw: {"status": "failed"})

        sup.turn("Calculate pressure drop")
        assert sup.compact_system_prompt.startswith(f"{get_role_instructions('isaac')}\n\n")
        assert sup.compact_system_prompt.endswith(f"{CHAT_WRITE_AUTHORITY}\n\n{FINAL_TOOL_RESULT_RULES}")
        _assert_no_legacy_forbidden_phrases(sup.compact_system_prompt)

        # Compact prompt stays well within local character budget
        frame = {
            "id": "r1",
            "session_ref": sup.session.model_dump(mode="json"),
            "messages": [
                {"role": "system", "content": sup.compact_system_prompt},
                {"role": "user", "content": "What is the result?"},
            ],
            "tools": [],
            "allowed_tools": [],
        }
        assert len(infer_envelope(frame, route_class="local:llamacpp").prompt) < 6500

        # With the shell on offer, the rule that forbids writing files is not said beside it
        shell = ["mcp__jarvis__jarvis_shell"]
        sup.turn("Fix the script", allowed_tools=shell)  # named, but without permission
        assert CHAT_WRITE_AUTHORITY in sup.compact_system_prompt
        monkeypatch.setattr(sup, "live_grants", {"g": SimpleNamespace(
            capability_id="jarvis.shell_exec", revoked_at=None, expires_at=datetime.now(UTC) + timedelta(hours=1), model_copy=lambda update: sup.live_grants["g"])})
        sup.turn("Fix the script", allowed_tools=shell)
        assert sup.compact_system_prompt.endswith(f"{PC_WRITE_AUTHORITY}\n\n{FINAL_TOOL_RESULT_RULES}")
        assert CHAT_WRITE_AUTHORITY not in sup.compact_system_prompt
        sup.live_grants.clear()

        # Light turn remains byte-identical to LIGHT_ROLE_LINE and omits CHAT_WRITE_AUTHORITY
        sup.turn("Hi", light=True)
        assert sup.compact_system_prompt == LIGHT_ROLE_LINE
        assert CHAT_WRITE_AUTHORITY not in sup.compact_system_prompt
        assert FINAL_TOOL_RESULT_RULES not in sup.compact_system_prompt
    finally:
        db.close()


# ---------------------------------------------------------------------------
# A2: Study template undo, obsolescence restoration, stale check, atomicity
# ---------------------------------------------------------------------------


_TPL_INPUTS: dict[str, Any] = {
    "regime": "turbulent_rans",
    "inlet": {"mean_velocity_m_s": 0.2175},
    "turbulence_model": "kOmegaSST",
    "wall_treatment": "low_re_resolved",
    "mesh_level": 1,
}


def _tpl_request(ctx: dict[str, Any], **overrides: Any) -> ActionRequest:
    return ActionRequest.model_validate(
        {
            "surface": "process",
            "draft_id": ctx["draft_id"],
            "base_revision": draft.projection(ctx["project_id"], ctx["draft_id"])["revision"],
            "actions": [{"op": "set_cfd_study_template", "unit": "pbr", **{**_TPL_INPUTS, **overrides}}],
        }
    )


def _tpl_row(component_id: str, regime: str = "turbulent_rans") -> sqlite3.Row | None:
    with open_sqlite_connection() as conn:
        return conn.execute(
            "SELECT * FROM design_component_study_templates WHERE component_id = ? AND regime = ?",
            (component_id, regime),
        ).fetchone()


def test_a2_study_template_undo_with_and_without_prior_contract_and_obsolescence(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _isolate(monkeypatch, tmp_path, "tpl-464")
    with TestClient(app) as client:
        ctx = _setup_216(client, "tpl-464")
        project = ctx["project_id"]
        component = ctx["component_id"]
        origin = ActionOrigin(kind="local", thread_id="th-tpl", interaction_id="i-1")

        # 1. Without prior contract: apply -> undo removes row and bumps revision
        prop1 = submit(project, _tpl_request(ctx), origin)
        assert prop1.state == "proposed"
        app1 = apply(project, prop1.action_id)
        assert app1.state == "applied" and app1.undo_available is True
        assert _tpl_row(component) is not None
        # Snapshot never leaks on outcome or HTTP response
        assert "undo_snapshot_json" not in app1.model_dump()
        assert "undo_snapshot_json" not in client.get(f"/workspaces/{project}/actions/{app1.action_id}").json()

        undone1 = undo(project, app1.action_id)
        assert undone1.state == "undone" and undone1.undo_available is False
        assert _tpl_row(component) is None
        with open_sqlite_connection() as conn:
            events = conn.execute(
                "SELECT event_type FROM events WHERE target_id = ? ORDER BY rowid", (component,)
            ).fetchall()
        assert "DesignComponentStudyTemplateRestored" in [r["event_type"] for r in events]

        # 2. With prior contract + attached reduced model:
        #    save prior contract -> attach reduced model current against it -> agent applies new template
        #    -> reduced model goes obsolete -> undo restores prior contract byte-for-byte & reduced model is current again
        prop2 = submit(project, _tpl_request(ctx), origin.model_copy(update={"interaction_id": "i-2"}))
        apply(project, prop2.action_id)
        prior_row = _tpl_row(component)
        assert prior_row is not None

        with open_sqlite_connection() as conn:
            domain, _why = design_components._current_fluid_domain(conn, project, component)
            assert domain is not None
            geom_digest = domain.geometry_digest
            conn.execute(
                """INSERT INTO model_specs
                   (id, workspace_id, title, engineering_question, status, maturity_status, schema_version, created_at, updated_at)
                   VALUES ('ms-rm', ?, 'RM', 'Q', 'published', 'published', 1, 't', 't')""",
                (project,),
            )
            conn.execute(
                """INSERT INTO artifacts
                   (id, workspace_id, filename, stored_path, artifact_type, mime_type, sha256, status, created_at)
                   VALUES ('art-rm', ?, 'rm.py', '/tmp/rm.py', 'python_script', 'text/x-python', 'sha', 'registered', 't')""",
                (project,),
            )
            conn.execute(
                """INSERT INTO model_versions
                   (id, workspace_id, model_spec_id, version_label, implementation_artifact_id,
                    implementation_kind, status, created_at)
                   VALUES ('mv-rm', ?, 'ms-rm', 'v1', 'art-rm', 'studio_calc_v1', 'published', 't')""",
                (project,),
            )
            conn.execute(
                """INSERT INTO design_component_models
                   (component_id, model_version_id, node, category, source_sha256, contract_sha256, attached_at)
                   VALUES (?, 'mv-rm', 'hydraulics', 'calculation', 's', 'c', 't')""",
                (component,),
            )
            conn.commit()

        from app.modules.bluecad.cfd_pipe.reduced_model import ReducedModel, Segment, Tolerances, Uncertainty, Validity

        rm = ReducedModel(
            model_id="rm-1",
            geometry_digest=geom_digest,
            segments=(
                Segment(
                    regime="turbulent_rans",
                    a=0.1,
                    b=0.8,
                    reference="blasius",
                    validity=Validity(
                        reynolds_min=3000.0,
                        reynolds_max=50000.0,
                        diameter_m=0.044,
                        density_kg_m3=998.2,
                        dynamic_viscosity_pa_s=0.001,
                        regime="turbulent_rans",
                        turbulence_model="kOmegaSST",
                        wall_treatment="low_re_resolved",
                    ),
                    uncertainty=Uncertainty(discretization=0.01, fit=0.01, correlation=0.01, combined=0.02),
                    study_template_digest=prior_row["template_digest"],
                    points=(),
                ),
            ),
            tolerances=Tolerances(laminar=0.05, turbulent_rans=0.05),
            provenance={"run_ids": ("r1",)},
            version_id="pending",
        )
        rm = rm.model_copy(update={"version_id": model_version_id(rm)})
        assert obsolescence(rm, geometry_digest=geom_digest, study_templates={"turbulent_rans": prior_row["template_digest"]}) == ()

        prop3 = submit(
            project,
            _tpl_request(ctx, turbulence_model="kEpsilon", wall_treatment="wall_function"),
            origin.model_copy(update={"interaction_id": "i-3"}),
        )
        assert prop3.state == "proposed", prop3.reason
        app3 = apply(project, prop3.action_id)
        assert app3.state == "applied"
        after_apply_row = _tpl_row(component)
        assert after_apply_row is not None and after_apply_row["template_digest"] != prior_row["template_digest"]
        assert len(obsolescence(
            rm, geometry_digest=geom_digest, study_templates={"turbulent_rans": after_apply_row["template_digest"]}
        )) > 0

        undone3 = undo(project, app3.action_id)
        assert undone3.state == "undone"
        restored_row = _tpl_row(component)
        assert restored_row is not None
        assert restored_row["contract_json"] == prior_row["contract_json"]
        assert restored_row["template_digest"] == prior_row["template_digest"]
        assert obsolescence(
            rm, geometry_digest=geom_digest, study_templates={"turbulent_rans": restored_row["template_digest"]}
        ) == ()

        # 3. Stale check: manual component edit between apply and undo gives 409 stale, changes nothing, and is final
        prop4 = submit(project, _tpl_request(ctx, mesh_level=0), origin.model_copy(update={"interaction_id": "i-4"}))
        app4 = apply(project, prop4.action_id)
        before_stale_digest = _tpl_row(component)["template_digest"]
        rev4 = int(app4.result_revision)
        resp = client.put(
            f"{ctx['base']}/{component}",
            json={"name": "Edited", "expected_revision": rev4, "expected_active_version_id": project},
        )
        assert resp.status_code == 200
        with pytest.raises(ActionError) as exc_info:
            undo(project, app4.action_id)
        assert exc_info.value.code == "stale"
        stored4 = workspace_actions_service.get(project, app4.action_id)
        assert stored4.state == "applied" and stored4.undo_available is False and stored4.reason_code == "stale"
        retry4 = client.post(f"/workspaces/{project}/actions/{app4.action_id}/undo")
        assert retry4.status_code == 409
        assert retry4.json()["detail"]["code"] == "undo_unavailable"
        assert _tpl_row(component)["template_digest"] == before_stale_digest

        # 4. Transaction rollback: failure inside apply leaves no owner change and no snapshot
        prop5 = submit(project, _tpl_request(ctx, mesh_level=1), origin.model_copy(update={"interaction_id": "i-5"}))
        before_row = _tpl_row(component)
        before_comp_rev = next(i for i in client.get(ctx["base"]).json() if i["id"] == component)["revision"]

        def boom(*_args: Any, **_kwargs: Any) -> None:
            raise sqlite3.OperationalError("simulated failure")

        monkeypatch.setattr(workspace_actions_service, "_save_outcome", boom)
        with pytest.raises(sqlite3.OperationalError, match="simulated failure"):
            apply(project, prop5.action_id)
        monkeypatch.undo()

        assert _tpl_row(component)["contract_json"] == before_row["contract_json"]
        assert next(i for i in client.get(ctx["base"]).json() if i["id"] == component)["revision"] == before_comp_rev
        with open_sqlite_connection() as conn:
            wa_row = conn.execute(
                "SELECT state, undo_snapshot_json FROM workspace_actions WHERE id = ?", (prop5.action_id,)
            ).fetchone()
        assert wa_row["state"] == "proposed" and wa_row["undo_snapshot_json"] is None


# ---------------------------------------------------------------------------
# A2: Studio create & update undo, stale, transaction rollback, archived semantics
# ---------------------------------------------------------------------------


_STUDIO_INPUT = {"name": "dp", "label": "Delta P", "unit": "Pa", "description": "Pressure drop", "min": 0.0}
_STUDIO_OUTPUT = {"name": "dp_bar", "label": "Delta P bar", "unit": "bar", "description": "Pressure drop bar"}
_STUDIO_SRC = "def main(inputs):\n    return {'dp_bar': inputs['dp'] / 1e5}\n"
_STUDIO_SRC_2 = "def main(inputs):\n    return {'dp_bar': inputs['dp'] * 1e-5}\n"


def _studio_req(
    *,
    mode: str = "create",
    base_revision: str = "new",
    draft_id: str | None = None,
    name: str = "Pressure Model",
    question: str = "What is the pressure drop?",
    source: str = _STUDIO_SRC,
    assumptions: str = "Incompressible",
) -> ActionRequest:
    return ActionRequest.model_validate(
        {
            "surface": "studio",
            "base_revision": base_revision,
            "draft_id": draft_id,
            "actions": [
                {
                    "op": "studio_draft",
                    "mode": mode,
                    "category": "calculation",
                    "name": name,
                    "engineering_question": question,
                    "contract": {"inputs": [_STUDIO_INPUT], "outputs": [_STUDIO_OUTPUT]},
                    "source": source,
                    "assumptions": assumptions,
                }
            ],
        }
    )


def test_a2_studio_update_undo_stale_and_atomicity(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _isolate(monkeypatch, tmp_path, "studio-upd-464")
    with TestClient(app) as client:
        origin = ActionOrigin(kind="local", thread_id="th-st", interaction_id="i-1")
        created = apply("main", submit("main", _studio_req(), origin).action_id)
        model_id = created.draft_id
        assert model_id is not None

        # Seed a test report on the draft to verify test_report_json is restored byte-for-byte
        with open_sqlite_connection() as conn:
            conn.execute(
                "UPDATE studio_drafts SET test_report_json = ? WHERE model_spec_id = ?",
                ('{"passed":true,"cases":1}', model_id),
            )
            conn.commit()
            before_draft = dict(conn.execute("SELECT * FROM studio_drafts WHERE model_spec_id = ?", (model_id,)).fetchone())
            before_spec = dict(conn.execute("SELECT * FROM model_specs WHERE id = ?", (model_id,)).fetchone())
        before_rev = studio_service.proposal_revision(studio_service.get("main", model_id))

        # Apply an update changing source, title, question, assumptions (which nulls test_report_json)
        prop_upd = submit(
            "main",
            _studio_req(
                mode="update",
                base_revision=before_rev,
                draft_id=model_id,
                name="Pressure Model v2",
                question="Updated question?",
                source=_STUDIO_SRC_2,
                assumptions="Updated assumptions",
            ),
            origin.model_copy(update={"interaction_id": "i-2"}),
        )
        applied_upd = apply("main", prop_upd.action_id)
        assert applied_upd.state == "applied" and applied_upd.undo_available is True

        # Undo restores all draft columns, spec title, question, updated_at, and proposal_revision byte-for-byte
        undone = undo("main", applied_upd.action_id)
        assert undone.state == "undone" and undone.undo_available is False
        with open_sqlite_connection() as conn:
            after_draft = dict(conn.execute("SELECT * FROM studio_drafts WHERE model_spec_id = ?", (model_id,)).fetchone())
            after_spec = dict(conn.execute("SELECT * FROM model_specs WHERE id = ?", (model_id,)).fetchone())
        for col in ("contract_json", "source", "source_sha256", "contract_sha256", "assumption_notes", "test_report_json", "updated_at"):
            assert after_draft[col] == before_draft[col], col
        for col in ("title", "engineering_question", "updated_at"):
            assert after_spec[col] == before_spec[col], col
        assert studio_service.proposal_revision(studio_service.get("main", model_id)) == before_rev

        # Stale check: manual edit between apply and undo -> 409 stale, nothing changed
        prop_upd2 = submit(
            "main",
            _studio_req(mode="update", base_revision=before_rev, draft_id=model_id, source=_STUDIO_SRC_2),
            origin.model_copy(update={"interaction_id": "i-3"}),
        )
        app_upd2 = apply("main", prop_upd2.action_id)
        from app.modules.studio.models import StudioUpdate

        studio_service.update("main", model_id, StudioUpdate(source=_STUDIO_SRC_2 + "# manual\n"))
        with pytest.raises(ActionError) as exc_info:
            undo("main", app_upd2.action_id)
        assert exc_info.value.code == "stale"
        stored_upd2 = workspace_actions_service.get("main", app_upd2.action_id)
        assert stored_upd2.state == "applied" and stored_upd2.undo_available is False and stored_upd2.reason_code == "stale"
        retry_upd2 = client.post(f"/workspaces/main/actions/{app_upd2.action_id}/undo")
        assert retry_upd2.status_code == 409
        assert retry_upd2.json()["detail"]["code"] == "undo_unavailable"
        assert "# manual" in studio_service.get("main", model_id)["source"]

        # Transaction rollback on apply failure
        rev_now = studio_service.proposal_revision(studio_service.get("main", model_id))
        prop_upd3 = submit(
            "main",
            _studio_req(mode="update", base_revision=rev_now, draft_id=model_id, name="Should Rollback"),
            origin.model_copy(update={"interaction_id": "i-4"}),
        )
        monkeypatch.setattr(
            workspace_actions_service,
            "_save_outcome",
            lambda *_a, **_kw: (_ for _ in ()).throw(sqlite3.OperationalError("boom")),
        )
        with pytest.raises(sqlite3.OperationalError, match="boom"):
            apply("main", prop_upd3.action_id)
        monkeypatch.undo()
        assert studio_service.get("main", model_id)["name"] != "Should Rollback"
        with open_sqlite_connection() as conn:
            row = conn.execute(
                "SELECT state, undo_snapshot_json FROM workspace_actions WHERE id = ?", (prop_upd3.action_id,)
            ).fetchone()
        assert row["state"] == "proposed" and row["undo_snapshot_json"] is None


def test_a2_studio_create_undo_archives_and_all_archived_callers_behave(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _isolate(monkeypatch, tmp_path, "studio-arc-464")
    with TestClient(app) as client:
        origin = ActionOrigin(kind="local", thread_id="th-arc", interaction_id="i-1")

        # Rollback check on create apply failure
        prop_fail = submit("main", _studio_req(name="FailCreate"), origin)
        monkeypatch.setattr(
            workspace_actions_service,
            "_save_outcome",
            lambda *_a, **_kw: (_ for _ in ()).throw(sqlite3.OperationalError("create boom")),
        )
        with pytest.raises(sqlite3.OperationalError, match="create boom"):
            apply("main", prop_fail.action_id)
        monkeypatch.undo()
        assert studio_service.list_models("main", include_archived=True) == []
        with open_sqlite_connection() as conn:
            row = conn.execute(
                "SELECT state, undo_snapshot_json FROM workspace_actions WHERE id = ?", (prop_fail.action_id,)
            ).fetchone()
        assert row["state"] == "proposed" and row["undo_snapshot_json"] is None

        # Create + create runner artifacts before undo to test runner refusal after archive
        prop1 = submit("main", _studio_req(name="ArchiveMe"), origin.model_copy(update={"interaction_id": "i-2"}))
        app1 = apply("main", prop1.action_id)
        model_id = app1.draft_id
        assert model_id is not None and app1.undo_available is True

        impl = runner_service.create_model_implementation(
            "main",
            runner_models.ModelImplementationCreate(
                model_spec_id=model_id,
                version_label="v1",
                implementation_kind="calc_v0",
                script_text="def main(inputs):\n    return {'y': 1.0}\n",
            ),
        )

        # Stale check: cannot archive if draft was published or modified
        from app.modules.studio.models import StudioUpdate

        prop_stale = submit("main", _studio_req(name="StaleArchive"), origin.model_copy(update={"interaction_id": "i-3"}))
        app_stale = apply("main", prop_stale.action_id)
        studio_service.update("main", app_stale.draft_id, StudioUpdate(assumptions="Changed"))
        with pytest.raises(ActionError) as exc_info:
            undo("main", app_stale.action_id)
        assert exc_info.value.code == "stale"
        stored_stale = workspace_actions_service.get("main", app_stale.action_id)
        assert stored_stale.state == "applied" and stored_stale.undo_available is False and stored_stale.reason_code == "stale"
        retry_stale = client.post(f"/workspaces/main/actions/{app_stale.action_id}/undo")
        assert retry_stale.status_code == 409
        assert retry_stale.json()["detail"]["code"] == "undo_unavailable"

        # Undo ArchiveMe cleanly
        undone = undo("main", app1.action_id)
        assert undone.state == "undone" and undone.undo_available is False
        spec = modeling_service.get_model_spec(model_id)
        assert spec is not None and spec.status == "archived"

        # Lists omit archived by default; include_archived=True includes it
        assert all(m["id"] != model_id for m in studio_service.list_models("main"))
        assert any(m["id"] == model_id for m in studio_service.list_models("main", include_archived=True))
        assert all(m["id"] != model_id for m in client.get("/workspaces/main/studio/models").json())
        assert all(m.id != model_id for m in modeling_service.list_model_specs("main"))
        assert any(m.id == model_id for m in modeling_service.list_model_specs("main", include_archived=True))
        assert all(m["id"] != model_id for m in client.get("/workspaces/main/model-specs").json())
        assert any(m["id"] == model_id for m in client.get("/workspaces/main/model-specs?include_archived=true").json())
        assert all(item.model_spec_id != model_id for item in model_dossier_search.search_model_dossier_index("main", "ArchiveMe"))

        with open_sqlite_connection() as conn:
            ws_rows = flowsheet_service._load_workspace_rows(conn, "main")
            assert all(r["id"] != model_id for r in ws_rows["model_spec"])
            # By-id lookup on flowsheet still resolves archived spec
            assert flowsheet_service._select_node_row(conn, "main", "model_spec", model_id) is not None

        # guided_flow ignores archived specs (ArchiveMe is archived; StaleArchive is still active draft so check fresh workspace)
        other_ws = client.post("/workspaces", json={"name": "Guided", "slug": "guided-464"}).json()["id"]
        p_g = submit("main" if False else other_ws, _studio_req(name="OnlyArchived"), origin.model_copy(update={"interaction_id": "i-g"}))
        a_g = apply(other_ws, p_g.action_id)
        undo(other_ws, a_g.action_id)
        with open_sqlite_connection() as conn:
            status_val, missing = evaluate_step(conn, other_ws, "model")
        assert status_val == "not_started" and missing == []

        # Runner refuses new implementation and new run of archived spec
        with pytest.raises(RunnerSafetyError) as r_err1:
            runner_service.create_model_implementation(
                "main",
                runner_models.ModelImplementationCreate(
                    model_spec_id=model_id,
                    version_label="v2",
                    implementation_kind="calc_v0",
                    script_text="def main(inputs):\n    return {'y': 2.0}\n",
                ),
            )
        assert r_err1.value.code == "runner_model_spec_archived"
        with pytest.raises(RunnerSafetyError) as r_err2:
            runner_service.create_runner_job(
                "main", runner_models.RunnerJobCreate(model_version_id=impl.id, run_label="run-archived", input_set={})
            )
        assert r_err2.value.code == "runner_model_spec_archived"

        # By-id lookups keep resolving archived specs
        assert studio_service.get("main", model_id)["status"] == "archived"
        assert modeling_service.get_model_spec(model_id) is not None
        assert model_dossier.get_model_dossier("main", impl.id) is not None
        assert flowsheet_service.get_flowsheet_node("main", f"model_spec:{model_id}").id == model_id
        assert all(n.id != model_id for n in flowsheet_service.get_flowsheet_graph("main").nodes if n.kind == "model_spec")

        # demonstrator.py name dedupe passes include_archived=True so archived specs are not recreated
        from app.modules.studio import demonstrator

        demo_ws = client.post(
            "/workspaces",
            json={"name": demonstrator.WORKSPACE_NAME, "slug": demonstrator.SLUG},
        ).json()["id"]
        for name in (demonstrator.PIPE_NAME, demonstrator.SPOOL_NAME, demonstrator.SETTLER_NAME, demonstrator.PROCEDURE_NAME):
            p_d = submit(demo_ws, _studio_req(name=name), origin.model_copy(update={"interaction_id": f"d-{name}"}))
            a_d = apply(demo_ws, p_d.action_id)
            undo(demo_ws, a_d.action_id)
        monkeypatch.setattr(demonstrator, "status", lambda: {"available": True, "reason": None})
        monkeypatch.setattr(demonstrator, "_publish", lambda *_a, **_kw: (_ for _ in ()).throw(AssertionError("should not publish")))
        demo_res = demonstrator.ensure_example()
        assert demo_res["added"] == []


# ---------------------------------------------------------------------------
# A2: First KPI save undo -> clear, empty head semantics, save after clear
# ---------------------------------------------------------------------------


def test_a2_first_kpi_save_undo_clears_and_subsequent_save_succeeds(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _isolate(monkeypatch, tmp_path, "kpi-464")
    with TestClient(app):
        project = "main"
        thread = create_thread(AIThreadCreate(workspace_id=project, title="KPI 464"))
        turn1 = submit_interaction(
            workspace_id=project, thread_id=thread.id, payload=AIThreadSubmit(request_id="r1", prompt="set kpi")
        ).interaction
        origin = ActionOrigin(kind="local", thread_id=thread.id, interaction_id=turn1.id)

        assert kpi_preferences.current(project) is None
        assert surface_brief(project, SurfaceRef(route_id="design-versions")).base_revision == "none"

        req1 = ActionRequest.model_validate(
            {
                "surface": "versions",
                "base_revision": "none",
                "actions": [{"op": "set_kpi_preferences", "objectives": [{"kpi": "cost index", "sense": "minimize", "weight": 1.0}]}],
            }
        )
        applied1 = submit(project, req1, origin)
        assert applied1.state == "applied" and applied1.undo_available is True and applied1.result_revision == "1"
        assert kpi_preferences.current(project).revision == 1

        undone1 = undo(project, applied1.action_id)
        assert undone1.state == "undone" and undone1.undo_available is False and undone1.result_revision == "2"
        assert kpi_preferences.current(project) is None
        hist = kpi_preferences.history(project)
        assert hist[0].revision == 2 and hist[0].change_summary == "cleared" and hist[0].objectives == []

        # Restore refuses a cleared revision as target
        with pytest.raises(kpi_preferences.InvalidKpiPreferencesError, match="cleared"):
            kpi_preferences.restore(project, 2)

        # Save after clear treats empty head as base "none" and succeeds
        assert surface_brief(project, SurfaceRef(route_id="design-versions")).base_revision == "none"
        turn2 = submit_interaction(
            workspace_id=project, thread_id=thread.id, payload=AIThreadSubmit(request_id="r2", prompt="set kpi again")
        ).interaction
        applied2 = submit(project, req1, ActionOrigin(kind="local", thread_id=thread.id, interaction_id=turn2.id))
        assert applied2.state == "applied" and applied2.undo_available is True and applied2.result_revision == "3"
        assert kpi_preferences.current(project).revision == 3


# ---------------------------------------------------------------------------
# A2 Enumeration: every owner-mutating applied path has undo_available=True
# ---------------------------------------------------------------------------


def test_a2_enumeration_no_applied_owner_mutation_has_undo_available_false(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _isolate(monkeypatch, tmp_path, "enum-464")
    with TestClient(app) as client:
        ctx = _setup_216(client, "enum-464")
        project = ctx["project_id"]
        draft_id = ctx["draft_id"]
        recorded: list[tuple[str, ActionOutcome]] = []

        # 1. Process immediate (move)
        rev = draft.projection(project, draft_id)["revision"]
        out_move = submit(
            project,
            ActionRequest.model_validate({
                "surface": "process", "base_revision": rev, "draft_id": draft_id,
                "actions": [{"op": "move", "target": "pbr", "dx": 10, "dy": 0}],
            }),
            ActionOrigin(kind="local", thread_id="t", interaction_id="i-move"),
        )
        recorded.append(("process_move", out_move))

        # 2. Process confirm (add_unit -> apply)
        rev = draft.projection(project, draft_id)["revision"]
        prop_add = submit(
            project,
            ActionRequest.model_validate({
                "surface": "process", "base_revision": rev, "draft_id": draft_id,
                "actions": [{"op": "add_unit", "type": "Pump", "tag": "P_enum"}],
            }),
            ActionOrigin(kind="relay", thread_id="t", relay_run_id="i-add"),
        )
        recorded.append(("process_add_unit", apply(project, prop_add.action_id)))

        # 3. Study template (confirm -> apply)
        prop_tpl = submit(project, _tpl_request(ctx), ActionOrigin(kind="local", thread_id="t", interaction_id="i-tpl"))
        recorded.append(("study_template", apply(project, prop_tpl.action_id)))

        # 4. BLUECAD immediate & relay confirm -> apply
        bc_ws = client.post("/workspaces", json={"name": "BC", "slug": "bc-enum-464"}).json()["id"]
        tpl_resp = client.post(
            f"/workspaces/{bc_ws}/bluecad/candidates/from-template",
            json={"template": "tube", "params": {"outer_d_mm": 50, "wall_t_mm": 3, "length_mm": 1000}},
        )
        assert tpl_resp.status_code == 201, tpl_resp.text
        cand_id = tpl_resp.json()["id"]
        out_bc = submit(
            bc_ws,
            ActionRequest.model_validate({
                "surface": "bluecad", "base_revision": cand_id,
                "actions": [{"op": "move_part", "part": get_candidate(bc_ws, cand_id).id and "template_tube", "dx": 5}],
            }),
            ActionOrigin(kind="local", thread_id="t", interaction_id="i-bc"),
        )
        recorded.append(("bluecad_immediate", out_bc))
        prop_bc = submit(
            bc_ws,
            ActionRequest.model_validate({
                "surface": "bluecad", "base_revision": cand_id,
                "actions": [{"op": "move_part", "part": "template_tube", "dy": 5}],
            }),
            ActionOrigin(kind="relay", thread_id="t", relay_run_id="r-bc"),
        )
        recorded.append(("bluecad_confirm", apply(bc_ws, prop_bc.action_id)))

        # 5. Studio create & update
        app_sc = apply(
            project,
            submit(project, _studio_req(name="EnumStudio"), ActionOrigin(kind="local", thread_id="t", interaction_id="i-sc")).action_id,
        )
        recorded.append(("studio_create", app_sc))
        s_rev = studio_service.proposal_revision(studio_service.get(project, app_sc.draft_id))
        app_su = apply(
            project,
            submit(
                project,
                _studio_req(mode="update", base_revision=s_rev, draft_id=app_sc.draft_id, source=_STUDIO_SRC_2),
                ActionOrigin(kind="local", thread_id="t", interaction_id="i-su"),
            ).action_id,
        )
        recorded.append(("studio_update", app_su))

        # 6. Versions first save & subsequent save (local & relay)
        kpi1 = submit(
            project,
            ActionRequest.model_validate({
                "surface": "versions", "base_revision": "none",
                "actions": [{"op": "set_kpi_preferences", "objectives": [{"kpi": "cost index", "sense": "minimize", "weight": 1.0}]}],
            }),
            ActionOrigin(kind="local", thread_id="t", interaction_id="i-k1"),
        )
        recorded.append(("kpi_first_save", kpi1))
        kpi2 = apply(
            project,
            submit(
                project,
                ActionRequest.model_validate({
                    "surface": "versions", "base_revision": "1",
                    "actions": [{"op": "set_kpi_preferences", "objectives": [{"kpi": "cost index", "sense": "minimize", "weight": 2.0}]}],
                }),
                ActionOrigin(kind="relay", thread_id="t", relay_run_id="r-k2"),
            ).action_id,
        )
        recorded.append(("kpi_second_save", kpi2))

        for name, outcome in recorded:
            assert outcome.state == "applied", f"{name} failed: {outcome.reason}"
            assert outcome.undo_available is True, f"{name} stored applied with undo_available=False"
            assert get(outcome.workspace_id, outcome.action_id).undo_available is True

        # No-op KPI save (same digest) is the one valid applied path with undo_available=False
        kpi_noop = submit(
            project,
            ActionRequest.model_validate({
                "surface": "versions", "base_revision": "2",
                "actions": [{"op": "set_kpi_preferences", "objectives": [{"kpi": "cost index", "sense": "minimize", "weight": 2.0}]}],
            }),
            ActionOrigin(kind="local", thread_id="t", interaction_id="i-k-noop"),
        )
        assert kpi_noop.state == "applied" and kpi_noop.undo_available is False


# ---------------------------------------------------------------------------
# A3: _workspace_action_tool returns state and undo_available
# ---------------------------------------------------------------------------


def test_a3_workspace_action_tool_returns_state_and_undo_available(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _isolate(monkeypatch, tmp_path, "tool-464")
    with TestClient(app):
        session = AgentSessionRef(
            jarvis_thread_id="th-464",
            hermes_session_id="hm-464",
            profile_id="isaac",
            workspace_id="main",
            generation=1,
            upstream_revision=supervisor_module.UPSTREAM_REVISION,
        )
        now = datetime.now(UTC)

        # Immediate applied path (Versions first KPI save)
        kpi_grant = CapabilityGrantRef(
            grant_id="g-ver",
            capability_id="jarvis.versions_act",
            issuer="jarvis_policy",
            scope=CapabilityScope(workspace_id="main", jarvis_thread_id="th-464"),
            constraints={"surface": "versions", "route_id": "design-versions", "base_revision": "none"},
            issued_at=now,
            expires_at=now + timedelta(minutes=2),
        )
        res = dispatch_tool(
            StructuredToolCall(
                call_id="c1",
                capability_id="jarvis.versions_act",
                grant_id="g-ver",
                correlation_id="c1",
                session_ref=session,
                arguments={
                    "base_revision": "none",
                    "actions": [{"op": "set_kpi_preferences", "objectives": [{"kpi": "cost index", "sense": "minimize", "weight": 1.0}]}],
                },
                requested_at=now,
                deadline_at=now + timedelta(minutes=1),
            ),
            live_grants={"g-ver": kpi_grant},
            interaction_id="turn-464-a",
        )
        assert res.status == "succeeded"
        assert res.result is not None
        assert res.result["state"] == "applied"
        assert res.result["undo_available"] is True

        # Duplicate replay in same interaction also includes state and undo_available
        dup = dispatch_tool(
            StructuredToolCall(
                call_id="c2",
                capability_id="jarvis.versions_act",
                grant_id="g-ver",
                correlation_id="c2",
                session_ref=session,
                arguments={
                    "base_revision": "none",
                    "actions": [{"op": "set_kpi_preferences", "objectives": [{"kpi": "cost index", "sense": "minimize", "weight": 1.0}]}],
                },
                requested_at=now,
                deadline_at=now + timedelta(minutes=1),
            ),
            live_grants={"g-ver": kpi_grant},
            interaction_id="turn-464-a",
        )
        assert dup.status == "succeeded"
        assert dup.result is not None
        assert dup.result["duplicate"] is True
        assert dup.result["state"] == "applied"
        assert dup.result["undo_available"] is True

        # Proposed path (Studio create)
        studio_grant = CapabilityGrantRef(
            grant_id="g-st",
            capability_id="jarvis.studio_act",
            issuer="jarvis_policy",
            scope=CapabilityScope(workspace_id="main", jarvis_thread_id="th-464"),
            constraints={"surface": "studio", "route_id": "design-studio", "base_revision": "new"},
            issued_at=now,
            expires_at=now + timedelta(minutes=2),
        )
        res_st = dispatch_tool(
            StructuredToolCall(
                call_id="c3",
                capability_id="jarvis.studio_act",
                grant_id="g-st",
                correlation_id="c3",
                session_ref=session,
                arguments=_studio_req().model_dump(mode="json", exclude={"surface", "draft_id"}),
                requested_at=now,
                deadline_at=now + timedelta(minutes=1),
            ),
            live_grants={"g-st": studio_grant},
            interaction_id="turn-464-b",
        )
        assert res_st.status == "succeeded"
        assert res_st.result is not None
        assert res_st.result["state"] == "applied"  # the chat asks for no click
        assert res_st.result["undo_available"] is True

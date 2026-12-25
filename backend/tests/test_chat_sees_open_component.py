"""The chat beside the Design page is told which component is open and what its latest flow run measured."""

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.main import app
from app.modules.bluecad.cfd_pipe import case_runs
from app.modules.workspace_actions.models import SurfaceRef
from app.modules.workspace_actions.service import surface_brief
from tests.test_464_chat_authority import _isolate

RUN = {
    "run_id": "a" * 32, "state": "finished", "finished_at": "2026-12-25T08:50:35Z", "residual_converged": True,
    "measurement": {"status": "measured", "pressure_gradient_pa_m": 86.523, "reynolds": 27495.3, "cells": 89496,
                    "wall_shear_pa": 0.995, "comparison": {"signed_error_vs_colebrook": -0.0759}},
}


def test_open_component_and_its_result_reach_the_chat(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _isolate(monkeypatch, tmp_path, "open-component")
    monkeypatch.setattr(case_runs, "list_runs", lambda workspace, component, limit=20: [RUN])
    with TestClient(app) as client:
        project = "main"
        made = client.post(f"/workspaces/{project}/design-versions/{project}/components", json={
            "name": "Smooth tube", "expected_active_version_id": project})
        assert made.status_code < 300, made.text
        brief = surface_brief(project, SurfaceRef(route_id="design-versions", component_id=made.json()["id"], stage="cfd"))
        assert brief.summary == "Smooth tube · Fluido"
        for shown in ("86.52 Pa/m", "-7.6% vs Colebrook smooth", "89496 cells", "section Fluido"):
            assert shown in brief.text
        other = surface_brief(project, SurfaceRef(route_id="design-versions", component_id="not-here", stage="cfd"))
        assert "On screen now" not in other.text
        variant = surface_brief(project, SurfaceRef(route_id="design-versions", stage="variant-plant"))
        assert "cannot read or change it yet" in variant.text
        monkeypatch.setattr(case_runs, "list_runs", lambda workspace, component, limit=20: [{**RUN, "measurement": {"status": "measured"}}])
        damaged = surface_brief(project, SurfaceRef(route_id="design-versions", component_id=made.json()["id"], stage="cfd"))
        assert "result unreadable" in damaged.text


def test_the_read_tool_sees_the_same_component_as_the_page() -> None:
    from types import SimpleNamespace

    from app.modules.agents.hermes.supervisor import _surface_ref_from_constraints
    from app.modules.ai.thread_service import _surface_grant_constraints

    ref = SurfaceRef(route_id="design-versions", component_id="c1", stage="cfd")
    brief = SimpleNamespace(surface="versions", route_id="design-versions", base_revision="none", draft_id=None, candidate_id=None)
    assert _surface_ref_from_constraints(_surface_grant_constraints(ref, brief)) == ref


def test_laminar_run_is_compared_with_the_exact_solution() -> None:
    from app.modules.workspace_actions.open_component import _run_line

    line = _run_line({**RUN, "measurement": {**RUN["measurement"], "comparison": {"hagen_poiseuille_pa_m": 80.0}}}, None)
    assert "+8.2% vs Hagen-Poiseuille (80 Pa/m)" in line


def test_unfinished_run_says_so() -> None:
    from app.modules.workspace_actions.open_component import _run_line

    assert "no measured result" in _run_line({"run_id": "b", "state": "failed", "queued_at": "x"}, None)

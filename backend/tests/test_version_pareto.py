"""Spec 398 — VERSION-PARETO-1: Pareto front and weighted ranking across Design versions."""
from __future__ import annotations

import hashlib
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from app.core.database import get_database_path, initialize_database, open_sqlite_connection
from app.core.paths import build_paths
from app.main import app
from app.modules.agents.hermes.knowledge_read_tool import dispatch_knowledge_read_tool
from app.modules.ai.agent_contracts import AgentSessionRef, StructuredToolCall
from app.modules.economics.models import CapexItem, EconomicsModelInput
from app.modules.economics.service import save_workspace_economics
from app.modules.workspaces.version_pareto import rank_versions

MIN_COST = {"kpi": "cost", "sense": "minimize", "weight": 1}
MAX_YIELD = {"kpi": "yield", "sense": "maximize", "weight": 1}


def _v(vid: str, **kpis: tuple[float | None, str | None]) -> dict[str, Any]:
    return {"id": vid, "label": vid, "kpis": {k: {"value": v, "unit": u} for k, (v, u) in kpis.items()}}


def _abc() -> list[dict[str, Any]]:
    return [
        _v("A", cost=(10.0, "EUR"), **{"yield": (9.0, "g")}),
        _v("B", cost=(12.0, "EUR"), **{"yield": (7.0, "g")}),
        _v("C", cost=(8.0, "EUR"), **{"yield": (5.0, "g")}),
    ]


# ---- criteria 1-4: pure ranking ------------------------------------------------------------------------


def test_front_and_dominance_evidence() -> None:
    out = rank_versions(_abc(), [MIN_COST, MAX_YIELD])
    assert out["status"] == "ok"
    assert set(out["front"]) == {"A", "C"}
    b = next(r for r in out["ranking"] if r["id"] == "B")
    assert b["on_front"] is False
    assert [d["id"] for d in b["dominated_by"]] == ["A"]
    assert b["beaten_by"]["id"] == "A"
    diffs = {d["kpi"]: d for d in b["beaten_by"]["differences"]}
    assert diffs["cost"]["difference"] == -2.0
    assert diffs["yield"]["difference"] == 2.0
    assert out["weights_source"] == {"kind": "request"}
    assert out["message"].startswith("2 of 3 versions are on the front: A, C. Best by the weights in this request:")


def test_senses_are_honoured() -> None:
    flipped = rank_versions(_abc(), [MIN_COST, {**MAX_YIELD, "sense": "minimize"}])
    # Minimising both: C beats everything on cost and yield, so only C is on the front.
    assert flipped["front"] == ["C"]
    maxed = rank_versions(_abc(), [{**MIN_COST, "sense": "maximize"}, MAX_YIELD])
    assert set(maxed["front"]) == {"A", "B"}


def test_weights_reorder_front_but_never_lift_dominated_over_front() -> None:
    cost_heavy = rank_versions(_abc(), [{**MIN_COST, "weight": 10}, MAX_YIELD])
    yield_heavy = rank_versions(_abc(), [MIN_COST, {**MAX_YIELD, "weight": 10}])
    assert [r["id"] for r in cost_heavy["ranking"]][:2] == ["C", "A"]
    assert [r["id"] for r in yield_heavy["ranking"]][:2] == ["A", "C"]
    for out in (cost_heavy, yield_heavy):
        flags = [r["on_front"] for r in out["ranking"]]
        assert flags == sorted(flags, reverse=True)
        assert out["ranking"][-1]["id"] == "B"


def test_constant_kpi_scores_half_and_output_is_deterministic() -> None:
    versions = [_v("A", cost=(1.0, "EUR")), _v("B", cost=(1.0, "EUR"))]
    out = rank_versions(versions, [MIN_COST])
    assert [r["score"] for r in out["ranking"]] == [0.5, 0.5]
    assert out["front"] == ["A", "B"]
    assert rank_versions(versions, [MIN_COST]) == out


def test_incomplete_versions_are_listed_not_dropped() -> None:
    versions = [*_abc(), _v("D", cost=(1.0, "EUR")), _v("E", cost=(1.0, "USD"), **{"yield": (1.0, "g")})]
    out = rank_versions(versions, [MIN_COST, MAX_YIELD])
    assert {row["id"]: row["missing"] for row in out["incomplete"]} == {
        "D": [{"kpi": "yield", "reason": "missing"}],
        "E": [{"kpi": "cost", "reason": "unit_mismatch", "unit": "USD", "expected_unit": "EUR"}],
    }
    assert {r["id"] for r in out["ranking"]} == {"A", "B", "C"}
    assert "2 versions lack a KPI" in out["message"]


def test_unspecified_and_empty_unit_are_one_unit() -> None:
    versions = [_v("A", cost=(1.0, "")), _v("B", cost=(2.0, "unspecified")), _v("C", cost=(3.0, None))]
    assert rank_versions(versions, [MIN_COST])["incomplete"] == []


def test_refusals() -> None:
    def code(versions: list, objectives: list) -> str:
        out = rank_versions(versions, objectives)
        assert out["status"] == "refused" and out["reason"]
        return out["code"]

    assert code(_abc(), []) == "no_objectives"
    assert code(_abc(), [MIN_COST] * 9) == "too_many_objectives"
    assert code(_abc(), [{**MIN_COST, "sense": "best"}]) == "unknown_sense"
    assert code(_abc(), [{**MIN_COST, "weight": -1}]) == "invalid_weight"
    assert code(_abc(), [{**MIN_COST, "weight": 0}]) == "zero_weights"
    assert code(_abc()[:1], [MIN_COST]) == "too_few_comparable_versions"
    assert code([_v("A", cost=(1.0, "EUR")), _v("B", cost=(None, None))], [MIN_COST]) == "too_few_comparable_versions"


# ---- criteria 5-7: route and Hermes view ---------------------------------------------------------------


def _insert_result(workspace_id: str, name: str, value: str, unit: str) -> None:
    now = datetime.now(UTC).isoformat()
    run_id, batch_id = str(uuid4()), str(uuid4())
    with open_sqlite_connection() as conn:
        conn.execute("INSERT INTO simulation_runs (id, workspace_id, run_label, status, created_at) "
                     "VALUES (?, ?, 'Run', 'completed', ?)", (run_id, workspace_id, now))
        conn.execute("INSERT INTO simulation_result_batches (id, workspace_id, run_id, source_payload_digest, "
                     "extractor_version, created_at) VALUES (?, ?, ?, 'dig', 'ext', ?)",
                     (batch_id, workspace_id, run_id, now))
        conn.execute("INSERT INTO simulation_result_values (id, batch_id, output_name, source_payload_digest, "
                     "extractor_id, extractor_version, quantity, value_text, unit, conditions_json, status, "
                     "created_at) VALUES (?, ?, ?, 'dig', 'ext', '1', 'q', ?, ?, '{}', 'passed', ?)",
                     (str(uuid4()), batch_id, name, value, unit, now))
        conn.commit()


@pytest.fixture
def env():
    initialize_database()
    with TestClient(app) as client:
        project = client.post("/workspaces", json={"name": "Foundry", "slug": "foundry"}).json()["id"]
        path = f"/workspaces/{project}/design-versions"
        active = project
        versions = client.get(path).json()["versions"]
        for label in ("Variant B", "Variant C"):
            created = client.post(path, json={"label": label, "expected_active_version_id": active, "mode": "empty"})
            assert created.status_code == 201, created.text
            versions = created.json()["versions"]
        by_label = {v["label"]: v for v in versions}
        first = versions[0]
        rows = {"A": first, "B": by_label["Variant B"], "C": by_label["Variant C"]}
        data = {"A": (10, 9), "B": (12, 7), "C": (8, 5)}
        for key, (cost, yld) in data.items():
            ws = rows[key]["data_workspace_id"]
            _insert_result(ws, "Cost Index", str(cost), "EUR")
            _insert_result(ws, "Yield", str(yld), "g")
        yield {"client": client, "project": project, "rows": rows, "url": f"{path}/pareto"}


OBJECTIVES = [{"kpi": "cost index", "sense": "minimize", "weight": 1},
              {"kpi": "yield", "sense": "maximize", "weight": 1}]


def _snapshot() -> tuple[str, list[str]]:
    db = get_database_path()
    digest = hashlib.sha256(db.read_bytes())
    wal = db.with_name(db.name + "-wal")
    if wal.exists():
        digest.update(wal.read_bytes())
    root = build_paths().data_root
    # SQLite creates empty -wal/-shm sidecars whenever any connection opens a WAL database; they are not data.
    listing = sorted(str(p.relative_to(root)) for p in root.rglob("*") if not p.name.endswith(("-wal", "-shm")))
    return digest.hexdigest(), listing


def test_route_returns_front_and_available_kpis(env) -> None:
    resp = env["client"].post(env["url"], json={"version_ids": None, "objectives": OBJECTIVES})
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert len(body["front"]) == 2
    labels = {r["id"]: r["label"] for r in body["ranking"]}
    front = {labels[i] for i in body["front"]}
    other = {r["label"] for r in body["ranking"]} - front
    assert other == {"Variant B"}
    assert {k["name"]: k["unit"] for k in body["available_kpis"]} == {"cost index": "EUR", "yield": "g"}
    assert "path" not in resp.text.lower()


def test_empty_objectives_refuse_with_available_kpis(env) -> None:
    resp = env["client"].post(env["url"], json={"version_ids": None, "objectives": []})
    assert resp.status_code == 422
    detail = resp.json()["detail"]
    assert detail["code"] == "no_objectives"
    assert [k["name"] for k in detail["available_kpis"]] == ["cost index", "yield"]
    one = env["client"].post(env["url"], json={
        "version_ids": [env["rows"]["A"]["id"]], "objectives": OBJECTIVES})
    assert one.status_code == 422 and one.json()["detail"]["code"] == "too_few_comparable_versions"


def test_get_lists_available_kpis_without_refusal(env) -> None:
    before = _snapshot()
    resp = env["client"].get(env["url"])
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert set(body) == {"available_kpis", "cost_complete", "version_count"}
    assert [k["name"] for k in body["available_kpis"]] == ["cost index", "yield"]
    assert body["version_count"] == 3
    assert _snapshot() == before
    assert env["client"].get("/workspaces/nope/design-versions/pareto").status_code == 404


def test_strict_body_rejects_extra_fields(env) -> None:
    resp = env["client"].post(env["url"], json={"objectives": OBJECTIVES, "write": True})
    assert resp.status_code == 422


def test_annualized_cost_kpi_with_completeness(env) -> None:
    for key, cost in (("A", 100.0), ("B", 200.0), ("C", 50.0)):
        ws = env["rows"][key]["data_workspace_id"]
        items = [CapexItem(id="cx", name="Tank", unit_cost=cost, lifetime_years=10.0)]
        if key == "B":
            items.append(CapexItem(id="cy", name="Pump"))  # no unit cost -> incomplete
        save_workspace_economics(ws, EconomicsModelInput(capex_items=items))
    resp = env["client"].post(env["url"], json={"version_ids": None, "objectives": [
        {"kpi": "annualized_cost", "sense": "minimize", "weight": 1}, OBJECTIVES[1]]})
    assert resp.status_code == 200, resp.text
    body = resp.json()
    kpis = {k["name"]: k for k in body["available_kpis"]}
    assert kpis["annualized_cost"]["unit"] == "EUR/yr"
    assert body["cost_complete"] == {env["rows"]["A"]["id"]: True, env["rows"]["B"]["id"]: False,
                                     env["rows"]["C"]["id"]: True}
    assert body["units"]["annualized_cost"] == "EUR/yr"


def test_route_is_read_only_and_scopes_versions(env) -> None:
    other = env["client"].post("/workspaces", json={"name": "Other", "slug": "other"}).json()["id"]
    before = _snapshot()
    ok = env["client"].post(env["url"], json={"version_ids": None, "objectives": OBJECTIVES})
    assert ok.status_code == 200
    foreign = env["client"].post(env["url"], json={
        "version_ids": [other], "objectives": OBJECTIVES})
    assert foreign.status_code == 404
    unknown = env["client"].post("/workspaces/nope/design-versions/pareto", json={"objectives": OBJECTIVES})
    assert unknown.status_code == 404
    assert _snapshot() == before
    again = env["client"].post(env["url"], json={"version_ids": None, "objectives": OBJECTIVES})
    assert again.text == ok.text


def _call(arguments: dict[str, Any], workspace_id: str) -> StructuredToolCall:
    now = datetime.now(UTC)
    session = AgentSessionRef(jarvis_thread_id="t", hermes_session_id="h", profile_id="isaac",
                              workspace_id=workspace_id, generation=1, upstream_revision="r")
    return StructuredToolCall(call_id=str(uuid4()), capability_id="jarvis.knowledge_read", grant_id="g",
                              correlation_id="c", session_ref=session, arguments=arguments,
                              requested_at=now, deadline_at=now + timedelta(seconds=60))


def test_hermes_view_matches_route(env) -> None:
    route = env["client"].post(env["url"], json={"version_ids": None, "objectives": OBJECTIVES}).json()
    result, err = dispatch_knowledge_read_tool(
        _call({"view": "version_pareto", "workspace_id": env["project"], "objectives": OBJECTIVES},
              env["project"]), env["project"], "tool_error")
    assert result is not None, err
    assert result["view"] == "version_pareto"
    for key in ("front", "ranking", "message", "incomplete", "available_kpis"):
        assert result[key] == route[key]
    bad, code = dispatch_knowledge_read_tool(
        _call({"view": "version_pareto", "workspace_id": env["project"], "objectives": [{"kpi": "x"}]},
              env["project"]), env["project"], "tool_error")
    assert bad is None and code == "invalid_arguments"
    missing, code = dispatch_knowledge_read_tool(
        _call({"view": "version_pareto", "workspace_id": env["project"], "objectives": OBJECTIVES,
               "version_ids": ["nope"]}, env["project"]), env["project"], "tool_error")
    assert missing is None and code == "not_found"

"""Tests for design governance: HOLD list, freeze & change impact, and deterministic validation level."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from app.core.bootstrap import initialize_storage
from app.core.config import get_settings
from app.main import app
from app.modules.workspaces import design_requirements as req_module


@pytest.fixture
def client(tmp_path, monkeypatch) -> TestClient:
    monkeypatch.setenv("JARVISOS_DATA_ROOT", str(tmp_path / "data"))
    get_settings.cache_clear()
    initialize_storage(seed_default=True)
    return TestClient(app)


@pytest.fixture
def design(client: TestClient, monkeypatch) -> dict[str, object]:
    workspace = client.get("/workspaces").json()[0]["id"]
    versions = client.get(f"/workspaces/{workspace}/design-versions").json()
    version = versions["active_version_id"] if isinstance(versions, dict) else versions[0]["id"]
    numbers: list[req_module.DesignNumber] = []
    monkeypatch.setattr(req_module, "collect_numbers", lambda *_: (numbers, []))
    base = f"/workspaces/{workspace}/design-versions/{version}"
    return {
        "workspace": workspace,
        "version": version,
        "gov_url": f"{base}/governance",
        "req_url": f"{base}/requirements",
        "numbers": numbers,
    }


def test_404_on_unknown_project_or_version(client: TestClient) -> None:
    assert client.get("/workspaces/missing-proj/design-versions/missing-ver/governance").status_code == 404
    workspace = client.get("/workspaces").json()[0]["id"]
    assert client.get(f"/workspaces/{workspace}/design-versions/missing-ver/governance").status_code == 404
    assert client.post(
        f"/workspaces/{workspace}/design-versions/missing-ver/governance/holds",
        json={"title": "Check seal", "category": "geometry"},
    ).status_code == 404
    assert client.post(f"/workspaces/{workspace}/design-versions/missing-ver/governance/freeze").status_code == 404


def test_hold_crud_and_persistence(client: TestClient, design: dict[str, object]) -> None:
    gov_url = str(design["gov_url"])
    initial = client.get(gov_url).json()
    assert initial["holds"] == []

    created = client.post(
        f"{gov_url}/holds",
        json={"title": "Conferma spessore flangia", "category": "geometry", "owner": "Marco", "impact": "Tenuta"},
    )
    assert created.status_code == 201
    holds = created.json()["holds"]
    assert len(holds) == 1
    hold_id = holds[0]["id"]
    assert holds[0]["status"] == "open"
    assert holds[0]["owner"] == "Marco"
    assert holds[0]["resolved_at"] is None

    resolved = client.patch(
        f"{gov_url}/holds/{hold_id}",
        json={"status": "resolved", "resolution_note": "Verificato su disegno"},
    )
    assert resolved.status_code == 200
    h = resolved.json()["holds"][0]
    assert h["status"] == "resolved"
    assert h["resolution_note"] == "Verificato su disegno"
    assert h["resolved_at"] is not None

    # Persisted across GET
    fetched = client.get(gov_url).json()
    assert fetched["holds"][0]["status"] == "resolved"

    reopened = client.patch(f"{gov_url}/holds/{hold_id}", json={"status": "open"})
    assert reopened.status_code == 200
    assert reopened.json()["holds"][0]["status"] == "open"
    assert reopened.json()["holds"][0]["resolved_at"] is None

    deleted = client.delete(f"{gov_url}/holds/{hold_id}")
    assert deleted.status_code == 200
    assert deleted.json()["holds"] == []
    assert client.delete(f"{gov_url}/holds/{hold_id}").status_code == 404


def test_auto_holds_from_requirements(client: TestClient, design: dict[str, object]) -> None:
    gov_url = str(design["gov_url"])
    req_url = str(design["req_url"])
    numbers: list[req_module.DesignNumber] = design["numbers"]  # type: ignore[assignment]

    numbers.append(
        req_module.DesignNumber(key="process/unit/P-1/power", source="process", where="P-1", label="Potenza", value=0.8, unit="kW")
    )
    client.post(req_url, json={"key": "process/unit/P-1/power", "operator": "<=", "limit": 1.0, "unit": "kW", "margin_percent": 10})
    assert client.get(gov_url).json()["auto_holds"] == []

    # Violated requirement -> violated auto_hold
    numbers[0] = numbers[0].model_copy(update={"value": 1.4})
    auto_holds = client.get(gov_url).json()["auto_holds"]
    assert len(auto_holds) == 1
    assert auto_holds[0]["severity"] == "violated"

    # Stale met requirement -> stale auto_hold
    numbers[0] = numbers[0].model_copy(update={"value": 0.7, "stale": True})
    auto_holds = client.get(gov_url).json()["auto_holds"]
    assert len(auto_holds) == 1
    assert auto_holds[0]["severity"] == "stale"

    # Missing result -> missing auto_hold
    numbers.clear()
    auto_holds = client.get(gov_url).json()["auto_holds"]
    assert len(auto_holds) == 1
    assert auto_holds[0]["severity"] == "missing"


def test_freeze_change_impact_and_unfreeze_history(client: TestClient, design: dict[str, object]) -> None:
    gov_url = str(design["gov_url"])
    req_url = str(design["req_url"])
    numbers: list[req_module.DesignNumber] = design["numbers"]  # type: ignore[assignment]

    numbers.append(
        req_module.DesignNumber(key="flow/Tubo/pressure_drop", source="flow", where="Tubo", label="Perdita di carico", value=100.0, unit="Pa")
    )
    client.post(req_url, json={"key": "flow/Tubo/pressure_drop", "operator": "<=", "limit": 150.0, "unit": "Pa", "margin_percent": 10})

    frozen = client.post(f"{gov_url}/freeze", json={"label": "Baseline A", "note": "Pre-prototipo"})
    assert frozen.status_code == 201
    body = frozen.json()
    assert body["freeze"]["label"] == "Baseline A"
    assert body["change_impact"]["impact_summary"] == "clean"
    assert len(body["freeze_history"]) == 1
    assert body["freeze_history"][0]["event"] == "frozen"

    # Floating noise below 1e-9 stays clean
    numbers[0] = numbers[0].model_copy(update={"value": 100.0 + 1e-11})
    assert client.get(gov_url).json()["change_impact"]["impact_summary"] == "clean"

    # Real change (125 Pa, +25%) but requirement still met -> changed
    numbers[0] = numbers[0].model_copy(update={"value": 125.0})
    impact = client.get(gov_url).json()["change_impact"]
    assert impact["impact_summary"] == "changed"
    assert len(impact["changed_numbers"]) == 1
    assert impact["changed_numbers"][0]["status"] == "changed"
    assert impact["changed_numbers"][0]["rel_delta"] == pytest.approx(0.25)

    # Requirement regression (200 Pa -> violated) -> regressed
    numbers[0] = numbers[0].model_copy(update={"value": 200.0})
    impact = client.get(gov_url).json()["change_impact"]
    assert impact["impact_summary"] == "regressed"
    assert len(impact["requirement_regressions"]) == 1
    assert impact["requirement_regressions"][0]["frozen_verdict"] == "met"
    assert impact["requirement_regressions"][0]["current_verdict"] == "violated"

    # Unfreeze preserves history
    unfrozen = client.delete(f"{gov_url}/freeze")
    assert unfrozen.status_code == 200
    ubody = unfrozen.json()
    assert ubody["freeze"] is None
    assert ubody["change_impact"] is None
    assert [e["event"] for e in ubody["freeze_history"]] == ["frozen", "unfrozen"]


def test_validation_level_progression(client: TestClient, design: dict[str, object]) -> None:
    gov_url = str(design["gov_url"])
    req_url = str(design["req_url"])
    numbers: list[req_module.DesignNumber] = design["numbers"]  # type: ignore[assignment]

    # L0_concept: no numbers
    assert client.get(gov_url).json()["validation_level"]["level"] == "L0_concept"

    # L1_screening: process number only
    numbers.append(
        req_module.DesignNumber(key="process/unit/P-1/power", source="process", where="P-1", label="Potenza", value=1.0, unit="kW")
    )
    assert client.get(gov_url).json()["validation_level"]["level"] == "L1_screening"

    # L2_field_checked: add fresh flow number, no violated reqs
    numbers.append(
        req_module.DesignNumber(key="flow/Tubo/pressure_drop", source="flow", where="Tubo", label="Perdita di carico", value=80.0, unit="Pa")
    )
    assert client.get(gov_url).json()["validation_level"]["level"] == "L2_field_checked"

    # Add open HOLD and freeze -> still L2 until HOLD is resolved
    hold = client.post(f"{gov_url}/holds", json={"title": "Verifica guarnizione", "category": "material"}).json()["holds"][0]
    client.post(f"{gov_url}/freeze", json={"label": "RC1"})
    lvl = client.get(gov_url).json()["validation_level"]
    assert lvl["level"] == "L2_field_checked"
    assert any("HOLD" in b for b in lvl["blockers"])

    # Resolve HOLD -> L3_frozen_clean
    client.patch(f"{gov_url}/holds/{hold['id']}", json={"status": "resolved", "resolution_note": "OK"})
    lvl = client.get(gov_url).json()["validation_level"]
    assert lvl["level"] == "L3_frozen_clean"
    assert lvl["blockers"] == []

    # Violating a requirement drops back to L1_screening
    client.post(req_url, json={"key": "flow/Tubo/pressure_drop", "operator": "<=", "limit": 50.0, "unit": "Pa", "margin_percent": 0})
    assert client.get(gov_url).json()["validation_level"]["level"] == "L1_screening"


def test_corrupt_store_does_not_wipe_on_write_and_blocks_l3(client: TestClient, design: dict[str, object]) -> None:
    from app.modules.workspaces.design_governance import _governance_file

    gov_url = str(design["gov_url"])
    workspace = str(design["workspace"])
    numbers: list[req_module.DesignNumber] = design["numbers"]  # type: ignore[assignment]
    numbers.append(
        req_module.DesignNumber(key="flow/Tubo/pressure_drop", source="flow", where="Tubo", label="Perdita di carico", value=80.0, unit="Pa")
    )

    path = _governance_file(workspace)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("{corrupt json", encoding="utf-8")

    # GET reports unreadable without crashing
    body = client.get(gov_url).json()
    assert "governance" in body["unreadable"]
    assert body["validation_level"]["level"] == "L2_field_checked"

    # Writes fail closed instead of silently overwriting corrupt file
    assert client.post(f"{gov_url}/holds", json={"title": "Test", "category": "geometry"}).status_code == 500
    assert path.read_text(encoding="utf-8") == "{corrupt json"


def test_deleted_met_requirement_after_freeze_marks_regression(client: TestClient, design: dict[str, object]) -> None:
    gov_url = str(design["gov_url"])
    req_url = str(design["req_url"])
    numbers: list[req_module.DesignNumber] = design["numbers"]  # type: ignore[assignment]

    numbers.append(
        req_module.DesignNumber(key="flow/Tubo/pressure_drop", source="flow", where="Tubo", label="Perdita di carico", value=80.0, unit="Pa")
    )
    created_req = client.post(
        req_url, json={"key": "flow/Tubo/pressure_drop", "operator": "<=", "limit": 150.0, "unit": "Pa", "margin_percent": 10}
    ).json()
    req_id = created_req["requirements"][0]["id"]

    client.post(f"{gov_url}/freeze", json={"label": "Baseline"})
    assert client.get(gov_url).json()["validation_level"]["level"] == "L3_frozen_clean"

    # Deactivating a requirement that was met at freeze time must mark a regression and drop L3 -> L2
    assert client.put(f"{req_url}/{req_id}/active/false").status_code == 200
    after = client.get(gov_url).json()
    assert after["change_impact"]["impact_summary"] == "regressed"
    assert after["change_impact"]["requirement_regressions"][0]["current_verdict"] == "removed"
    assert after["validation_level"]["level"] == "L2_field_checked"


def test_patch_hold_ignores_explicit_nulls_and_schema_corruption_fails_closed(
    client: TestClient, design: dict[str, object]
) -> None:
    from app.modules.workspaces.design_governance import _governance_file

    gov_url = str(design["gov_url"])
    workspace = str(design["workspace"])

    created = client.post(f"{gov_url}/holds", json={"title": "Giunto", "category": "geometry"}).json()
    hold_id = created["holds"][0]["id"]

    # Explicit null fields in PATCH must not corrupt non-nullable fields on disk
    patched = client.patch(
        f"{gov_url}/holds/{hold_id}",
        json={"title": None, "status": None, "owner": None, "impact": None},
    )
    assert patched.status_code == 200
    assert patched.json()["holds"][0]["title"] == "Giunto"
    assert patched.json()["holds"][0]["status"] == "open"
    assert client.get(gov_url).status_code == 200

    # Valid JSON dict with invalid schema types must report unreadable without 500 on GET, and fail closed on write
    path = _governance_file(workspace)
    path.write_text('{"holds": 123, "freezes": {}}', encoding="utf-8")
    body = client.get(gov_url)
    assert body.status_code == 200
    assert "governance" in body.json()["unreadable"]
    assert client.post(f"{gov_url}/holds", json={"title": "Altro", "category": "geometry"}).status_code == 500
    assert path.read_text(encoding="utf-8") == '{"holds": 123, "freezes": {}}'

"""A requirement is set on a calculated number and read again after every calculation."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from app.core.bootstrap import initialize_storage
from app.core.config import get_settings
from app.main import app
from app.modules.workspaces import design_requirements as subject


@pytest.fixture
def client(tmp_path, monkeypatch) -> TestClient:
    monkeypatch.setenv("JARVISOS_DATA_ROOT", str(tmp_path / "data"))
    get_settings.cache_clear()
    initialize_storage(seed_default=True)
    return TestClient(app)


@pytest.fixture
def design(client: TestClient, monkeypatch) -> tuple[str, list[subject.DesignNumber]]:
    workspace = client.get("/workspaces").json()[0]["id"]
    versions = client.get(f"/workspaces/{workspace}/design-versions").json()
    version = versions["active_version_id"] if isinstance(versions, dict) else versions[0]["id"]
    numbers = [subject.DesignNumber(key="process/unit/P-1/power", source="process", where="P-1", label="Potenza", value=0.8, unit="kW")]
    monkeypatch.setattr(subject, "collect_numbers", lambda *_: (numbers, []))
    return f"/workspaces/{workspace}/design-versions/{version}/requirements", numbers


WISH = {"key": "process/unit/P-1/power", "operator": "<=", "limit": 1000, "unit": "W", "margin_percent": 10, "reason": "taglia del motore"}


@pytest.mark.parametrize(("value", "operator", "limit", "margin", "verdict"), [
    (0.8, "<=", 1.0, 10, "met"), (0.95, "<=", 1.0, 10, "at_limit"), (1.01, "<=", 1.0, 10, "violated"),
    (0.9, "<=", 1.0, 10, "met"), (5, ">=", 4, 0, "met"), (4.1, ">=", 4, 10, "at_limit"), (3, ">=", 4, 0, "violated"),
    (0, "<=", 0, 20, "met"), (1, "<=", 0, 0, "violated"), (-5, "<=", -4, 10, "met"),
])
def test_verdict(value: float, operator: str, limit: float, margin: float, verdict: str) -> None:
    assert subject.judge(value, operator, limit, margin)[0] == verdict


def test_set_from_a_result_then_follow_the_next_calculations(client: TestClient, design) -> None:
    url, numbers = design
    assert client.get(url).json()["requirements"] == []
    row = client.post(url, json=WISH).json()["requirements"][0]
    assert (row["verdict"], row["value"], row["set_from"]["value"]) == ("met", pytest.approx(800), 0.8)
    for value, verdict in ((0.95, "at_limit"), (1.2, "violated")):
        numbers[0] = numbers[0].model_copy(update={"value": value, "stale": True})
        row = client.get(url).json()["requirements"][0]
        assert (row["verdict"], row["stale"]) == (verdict, True)
    numbers.clear()
    row = client.get(url).json()["requirements"][0]
    assert (row["verdict"], row["value"], row["label"], row["where"]) == ("no_result", None, "Potenza", "P-1")


def test_change_remove_and_bring_back(client: TestClient, design) -> None:
    url, _ = design
    row = client.post(url, json=WISH).json()["requirements"][0]
    assert client.put(f"{url}/{row['id']}", json={**WISH, "limit": 0.7, "unit": "kW"}).json()["requirements"][0]["verdict"] == "violated"
    assert client.put(f"{url}/{row['id']}/active/false").json()["requirements"] == []
    assert client.put(f"{url}/{row['id']}/active/true").json()["requirements"][0]["limit"] == 0.7


def test_a_requirement_needs_a_calculated_number_and_a_unit_that_fits(client: TestClient, design) -> None:
    url, _ = design
    assert client.post(url, json={**WISH, "key": "process/unit/P-9/power"}).status_code == 409
    assert client.post(url, json={**WISH, "unit": "bar"}).status_code == 422
    assert client.get(url.rsplit("/", 2)[0] + "/missing/requirements").status_code == 404
    assert client.get(url).json()["requirements"] == []


def test_a_source_that_cannot_be_read_is_named(client: TestClient, monkeypatch) -> None:
    def broken(_workspace_id: str) -> list[subject.DesignNumber]:
        raise ValueError("damaged")

    monkeypatch.setattr(subject, "_process_numbers", broken)
    workspace = client.get("/workspaces").json()[0]["id"]
    versions = client.get(f"/workspaces/{workspace}/design-versions").json()
    version = versions["active_version_id"] if isinstance(versions, dict) else versions[0]["id"]
    assert client.get(f"/workspaces/{workspace}/design-versions/{version}/requirements").json()["unreadable"] == ["Impianto"]


def test_the_chat_starts_from_the_requirements(client: TestClient, design) -> None:
    from app.core.database import open_sqlite_connection

    url, numbers = design
    workspace = url.split("/")[2]
    with open_sqlite_connection(read_only=True) as connection:
        assert "none yet" in subject.describe(connection, workspace)
    client.post(url, json=WISH)
    numbers[0] = numbers[0].model_copy(update={"value": 1.2, "stale": True})
    from app.modules.workspace_actions.models import SurfaceRef
    from app.modules.workspace_actions.service import surface_brief

    text = surface_brief(workspace, SurfaceRef(route_id="design-versions")).text
    assert "P-1 · Potenza <= 1000 W, margin 10%: VIOLATED; now 1200 W, room -20% of the limit; result older than the design" in text
    assert "why: taglia del motore" in text and "to calculate again: P-1 (process)" in text


def test_an_existing_database_gains_the_new_columns(client: TestClient, design) -> None:
    from app.core.database import initialize_database, open_sqlite_connection

    url, _ = design
    with open_sqlite_connection() as connection:
        for column in ("margin_percent", "origin_json"):
            connection.execute(f"ALTER TABLE requirements DROP COLUMN {column}")
        connection.commit()
    assert initialize_database().schema_current.migration_id >= "0049_requirements_on_results"
    assert client.post(url, json=WISH).json()["requirements"][0]["margin_percent"] == 10


def test_a_difference_of_temperature_is_not_a_temperature() -> None:
    assert subject._converted(10, "degC", "K", difference=True) == pytest.approx(10)
    assert subject._converted(10, "degC", "K") == pytest.approx(283.15)


def test_a_damaged_analysis_is_named_and_the_chat_still_opens(client: TestClient, monkeypatch) -> None:
    from app.modules.bluecad.freecad_fem.execution import FemExecutionError
    from app.modules.workspace_actions import service
    from app.modules.workspace_actions.models import SurfaceRef

    def gone(_workspace_id: str) -> list[dict]:
        raise FemExecutionError("FREECAD_FEM_RUN_NOT_FOUND", "Analisi non trovata.", 404)

    monkeypatch.setattr(subject.fem_service, "list_runs", gone)
    workspace = client.get("/workspaces").json()[0]["id"]
    version = client.get(f"/workspaces/{workspace}/design-versions").json()["active_version_id"]
    assert client.get(f"/workspaces/{workspace}/design-versions/{version}/requirements").json()["unreadable"] == ["Strutture"]
    monkeypatch.setattr(subject, "collect_numbers", lambda *_: 1 / 0)
    text = service.surface_brief(workspace, SurfaceRef(route_id="design-versions")).text
    assert "could not be read" in text and text.endswith("without secrets or paths.")


def test_an_analysis_is_old_once_its_setup_changes(monkeypatch) -> None:
    run = {"run_id": "r", "status": "completed", "verdict": "pass", "object_name": "Staffa", "file_sha256": "f",
           "created_at": "2026-01-02", "finished_at": "2026-01-02", "results": {"max_von_mises": {"value_mpa": 80}}}
    monkeypatch.setattr(subject.fem_service, "list_runs", lambda _: [run])
    monkeypatch.setattr(subject.fem_service, "get_run", lambda *_: run)
    for changed, stale in (("2026-01-01", False), ("2026-01-03", True), (None, False)):
        monkeypatch.setattr(subject.fem_service, "get_setup", lambda *_, value=changed: {"updated_at": value})
        assert [item.stale for item in subject._structure_numbers("w")] == [stale]


def test_full_requirements_brief_reaches_the_chat_without_line_truncation(client: TestClient, design, monkeypatch) -> None:
    from app.modules.workspace_actions.models import SurfaceRef
    from app.modules.workspace_actions.service import surface_brief

    url, _ = design
    workspace = url.split("/")[2]
    long_block = "\n".join(f"- P-{index:02d} · Potenza <= 1000 W, margin 10%: MET" for index in range(120))
    monkeypatch.setattr(subject, "describe", lambda *_: long_block)
    text = surface_brief(workspace, SurfaceRef(route_id="design-versions")).text
    assert long_block in text
    assert text.endswith("without secrets or paths.")

"""Offline tests for Spec 482 — WEATHER-FETCH-1."""

from __future__ import annotations

import json
import math
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import parse_qs, urlsplit

import pytest
from fastapi.testclient import TestClient

from app.core.database import initialize_database, open_sqlite_connection
from app.main import app
from app.modules.agents.hermes.supervisor import (
    HERMES_TOOL_ALLOWLIST,
    _environment_fetch_tool,
)
from app.modules.agents.hermes.tool_disclosure import TOOL_AREAS
from app.modules.ai.agent_contracts import AgentSessionRef, StructuredToolCall
from app.modules.ai.jarvis_context import PRODUCTION_CAPABILITY_REGISTRY
from app.modules.environment import profiles, weather_fetch
from app.modules.workspace_actions import service as actions_service
from app.modules.workspace_actions.models import ActionOrigin, ActionRequest, FetchEnvironmentProfile
from app.modules.workspaces.models import WorkspaceCreate
from app.modules.workspaces.service import create_workspace


def _workspace() -> str:
    initialize_database()
    return create_workspace(WorkspaceCreate(name="Weather Fetch", slug="weather-fetch-test")).id


def _site(wid: str, *, lat: float = 43.2965, lon: float = 5.3698) -> dict[str, Any]:
    return profiles.put_site(
        wid,
        {
            "name": "Marseille Coast",
            "latitude": lat,
            "longitude": lon,
            "elevation_m": 12.0,
            "timezone": "Europe/Paris",
            "water_body": "Mediterranean Sea",
        },
        0,
    )


def test_grid_rounding_all_sources_and_wavewatch_bounds() -> None:
    pv = weather_fetch.round_to_source_grid("pvgis_hourly", 43.2965, 5.3698)
    assert pv == {
        "rounded_lat": 43.3,
        "rounded_lon": 5.35,
        "grid_step_lat_deg": 0.05,
        "grid_step_lon_deg": 0.05,
        "cell_id": "43.30,5.35",
    }

    np = weather_fetch.round_to_source_grid("nasa_power_hourly", 43.2965, -105.1786)
    assert np == {
        "rounded_lat": 43.5,
        "rounded_lon": -105.0,
        "grid_step_lat_deg": 0.5,
        "grid_step_lon_deg": 0.625,
        "cell_id": "43.500,-105.000",
    }

    oi = weather_fetch.round_to_source_grid("noaa_oisst", 43.2965, -5.3698)
    assert oi == {
        "rounded_lat": 43.375,
        "rounded_lon": -5.375,
        "grid_step_lat_deg": 0.25,
        "grid_step_lon_deg": 0.25,
        "cell_id": "43.375,-5.375",
    }

    ww = weather_fetch.round_to_source_grid("wavewatch3", 36.74, -5.36)
    assert ww == {
        "rounded_lat": 36.5,
        "rounded_lon": 354.5,
        "grid_step_lat_deg": 0.5,
        "grid_step_lon_deg": 0.5,
        "cell_id": "36.50,354.50",
    }

    with pytest.raises(weather_fetch.WeatherFetchError, match="WaveWatch III latitude"):
        weather_fetch.round_to_source_grid("wavewatch3", 80.0, 10.0)


def test_pvgis_hourly_fetch_parse_and_provenance() -> None:
    wid = _workspace()
    _site(wid, lat=43.2965, lon=5.3698)
    captured_urls: list[str] = []

    fixture = {
        "outputs": {
            "hourly": [
                # Outside requested slice (May 31)
                {"time": "20230531:2310", "Gb(i)": 0.0, "Gd(i)": 0.0, "Gr(i)": 0.0, "H_sun": 0.0, "T2m": 15.0, "WS10m": 2.0},
                # Nighttime Gb=0 -> dni=0.0
                {"time": "20230601:0010", "Gb(i)": 0.0, "Gd(i)": 0.0, "Gr(i)": 0.0, "H_sun": 0.0, "T2m": 18.0, "WS10m": 3.0},
                # Low sun 0 < H_sun < 2.0 with Gb > 0 -> dni=None
                {"time": "20230601:0110", "Gb(i)": 10.0, "Gd(i)": 20.0, "Gr(i)": 1.0, "H_sun": 1.5, "T2m": 19.0, "WS10m": 3.5},
                # High sun H_sun=30 -> dni = Gb / sin(30deg) = 2 * Gb
                {"time": "20230601:0210", "Gb(i)": 250.0, "Gd(i)": 100.0, "Gr(i)": 10.0, "H_sun": 30.0, "T2m": 20.0, "WS10m": 4.2},
            ]
        }
    }

    def fake_fetcher(url: str) -> bytes:
        captured_urls.append(url)
        return json.dumps(fixture).encode("utf-8")

    created = weather_fetch.fetch_weather_profile(
        wid,
        source="pvgis_hourly",
        start_date="2023-06-01",
        end_date="2023-06-01",
        fetcher=fake_fetcher,
    )
    assert len(captured_urls) == 1
    qs = parse_qs(urlsplit(captured_urls[0]).query)
    assert qs["lat"] == ["43.30"]
    assert qs["lon"] == ["5.35"]
    assert qs["angle"] == ["0"]
    assert qs["components"] == ["1"]
    assert qs["outputformat"] == ["json"]
    assert qs["startyear"] == ["2023"]
    assert qs["endyear"] == ["2023"]

    assert created["resolution_minutes"] == 60
    assert created["timestamps"] == [
        "2023-06-01T00:10:00Z",
        "2023-06-01T01:10:00Z",
        "2023-06-01T02:10:00Z",
    ]
    assert created["channels"]["ghi"] == [0.0, 31.0, 360.0]
    assert created["channels"]["dhi"] == [0.0, 20.0, 100.0]
    assert created["channels"]["dni"][0] == 0.0
    assert created["channels"]["dni"][1] is None
    assert math.isclose(created["channels"]["dni"][2], 500.0, rel_tol=1e-9)
    assert [round(x, 2) for x in created["channels"]["air_temperature"]] == [291.15, 292.15, 293.15]
    assert created["channels"]["wind_speed"] == [3.0, 3.5, 4.2]

    prov = created["provenance"]
    assert prov["kind"] == "fetch"
    assert prov["source"] == "pvgis_hourly"
    assert prov["irradiance_time_offset"] == ":10"
    assert prov["grid_cell"]["cell_id"] == "43.30,5.35"
    assert prov["requested_coordinates"] == {"latitude": 43.2965, "longitude": 5.3698}
    assert prov["date_range"] == {"start_date": "2023-06-01", "end_date": "2023-06-01"}
    assert len(prov["raw_sha256"]) == 64
    assert prov["missing_values_count"] == 1


def test_nasa_power_hourly_fetch_and_sentinels() -> None:
    wid = _workspace()
    captured_urls: list[str] = []
    fixture = {
        "properties": {
            "parameter": {
                "ALLSKY_SFC_SW_DWN": {"2023060100": 0.0, "2023060101": -999},
                "ALLSKY_SFC_SW_DNI": {"2023060100": 0.0, "2023060101": 400.0},
                "ALLSKY_SFC_SW_DIFF": {"2023060100": 0.0, "2023060101": 80.0},
                "T2M": {"2023060100": 20.0, "2023060101": -999},
                "WS10M": {"2023060100": 5.0, "2023060101": 6.0},
                "CLOUD_AMT": {"2023060100": 25.0, "2023060101": 50.0},
            }
        }
    }

    def fake_fetcher(url: str) -> bytes:
        captured_urls.append(url)
        return json.dumps(fixture).encode("utf-8")

    created = weather_fetch.fetch_weather_profile(
        wid,
        source="nasa_power_hourly",
        start_date="2023-06-01",
        end_date="2023-06-01",
        latitude=43.2965,
        longitude=5.3698,
        fetcher=fake_fetcher,
    )
    qs = parse_qs(urlsplit(captured_urls[0]).query)
    assert qs["community"] == ["RE"]
    assert qs["format"] == ["JSON"]
    assert qs["time-standard"] == ["UTC"]
    assert qs["latitude"] == ["43.500"]
    assert qs["longitude"] == ["5.625"]

    assert created["channels"]["ghi"] == [0.0, None]
    assert created["channels"]["air_temperature"] == [293.15, None]
    assert created["channels"]["cloud_cover"] == [0.25, 0.5]
    assert created["provenance"]["missing_values_count"] == 2


def test_noaa_oisst_fetch_and_land_cell_rejection() -> None:
    wid = _workspace()
    captured_urls: list[str] = []
    csv_ok = (
        b"time,zlev,latitude,longitude,sst\n"
        b"UTC,m,degrees_north,degrees_east,degree_C\n"
        b"2023-06-01T12:00:00Z,0.0,43.375,5.375,21.5\n"
        b"2023-06-02T12:00:00Z,0.0,43.375,5.375,22.0\n"
    )

    def fake_ok(url: str) -> bytes:
        captured_urls.append(url)
        return csv_ok

    created = weather_fetch.fetch_weather_profile(
        wid,
        source="noaa_oisst",
        start_date="2023-06-01",
        end_date="2023-06-02",
        latitude=43.2965,
        longitude=5.3698,
        fetcher=fake_ok,
    )
    assert "[(0.0)][(43.375)][(5.375)]" in captured_urls[0]
    assert created["resolution_minutes"] == 1440
    assert [round(x, 2) for x in created["channels"]["sea_temperature"]] == [294.65, 295.15]

    csv_land = (
        b"time,zlev,latitude,longitude,sst\n"
        b"UTC,m,degrees_north,degrees_east,degree_C\n"
        b"2023-06-01T12:00:00Z,0.0,43.375,5.375,NaN\n"
    )
    with pytest.raises(weather_fetch.WeatherFetchError, match="NaN"):
        weather_fetch.fetch_weather_profile(
            wid,
            source="noaa_oisst",
            start_date="2023-06-01",
            end_date="2023-06-01",
            latitude=43.2965,
            longitude=5.3698,
            fetcher=lambda _u: csv_land,
        )


def test_wavewatch3_fetch_and_validation() -> None:
    wid = _workspace()
    captured_urls: list[str] = []
    csv_ok = (
        b"time,depth,latitude,longitude,Thgt,Tper\n"
        b"UTC,m,degrees_north,degrees_east,m,s\n"
        b"2023-06-01T00:00:00Z,0.0,36.50,354.50,1.2,7.5\n"
        b"2023-06-01T01:00:00Z,0.0,36.50,354.50,1.4,8.0\n"
    )

    created = weather_fetch.fetch_weather_profile(
        wid,
        source="wavewatch3",
        start_date="2023-06-01",
        end_date="2023-06-01",
        latitude=36.74,
        longitude=-5.36,
        fetcher=lambda u: captured_urls.append(u) or csv_ok,
    )
    assert "[(0.0)][(36.50)][(354.50)]" in captured_urls[0]
    assert created["resolution_minutes"] == 60
    assert created["channels"]["wave_height"] == [1.2, 1.4]
    assert created["channels"]["wave_period"] == [7.5, 8.0]


def test_rejections_open_meteo_span_missing_coords_and_oversized() -> None:
    wid = _workspace()

    with pytest.raises(weather_fetch.WeatherFetchError, match="Open-Meteo"):
        weather_fetch.fetch_weather_profile(
            wid, source="open_meteo", start_date="2023-06-01", end_date="2023-06-02",
            latitude=43.0, longitude=5.0, fetcher=lambda _u: b"{}",
        )

    with pytest.raises(weather_fetch.WeatherFetchError, match="Unsupported weather source"):
        weather_fetch.fetch_weather_profile(
            wid, source="unknown_src", start_date="2023-06-01", end_date="2023-06-02",
            latitude=43.0, longitude=5.0, fetcher=lambda _u: b"{}",
        )

    with pytest.raises(weather_fetch.WeatherFetchError, match="two years"):
        weather_fetch.fetch_weather_profile(
            wid, source="pvgis_hourly", start_date="2020-01-01", end_date="2023-01-01",
            latitude=43.0, longitude=5.0, fetcher=lambda _u: b"{}",
        )

    with pytest.raises(weather_fetch.WeatherFetchError, match="Coordinates are required"):
        weather_fetch.fetch_weather_profile(
            wid, source="pvgis_hourly", start_date="2023-06-01", end_date="2023-06-02",
            fetcher=lambda _u: b"{}",
        )

    with pytest.raises(weather_fetch.WeatherFetchError, match="20 MiB"):
        weather_fetch.fetch_weather_profile(
            wid, source="pvgis_hourly", start_date="2023-06-01", end_date="2023-06-02",
            latitude=43.0, longitude=5.0,
            fetcher=lambda _u: b"x" * (weather_fetch.MAX_FETCH_BYTES + 1),
        )


def test_routes_fetch_sources_and_fetch(monkeypatch: pytest.MonkeyPatch) -> None:
    wid = _workspace()
    _site(wid)
    client = TestClient(app)

    sources_resp = client.get(f"/workspaces/{wid}/environment/fetch-sources")
    assert sources_resp.status_code == 200
    ids = [item["id"] for item in sources_resp.json()]
    assert ids == ["pvgis_hourly", "nasa_power_hourly", "noaa_oisst", "wavewatch3"]

    fixture = {
        "outputs": {
            "hourly": [
                {"time": "20230601:0000", "Gb(i)": 0.0, "Gd(i)": 0.0, "Gr(i)": 0.0, "H_sun": 0.0, "T2m": 20.0, "WS10m": 2.0}
            ]
        }
    }
    monkeypatch.setattr(weather_fetch, "_http_fetch", lambda url, fetcher=None: json.dumps(fixture).encode("utf-8"))

    fetch_resp = client.post(
        f"/workspaces/{wid}/environment/fetch",
        json={"source": "pvgis_hourly", "start_date": "2023-06-01", "end_date": "2023-06-01"},
    )
    assert fetch_resp.status_code == 200
    body = fetch_resp.json()
    assert body["provenance"]["kind"] == "fetch"
    assert body["provenance"]["source"] == "pvgis_hourly"


def test_jarvis_environment_fetch_tool_and_undo(monkeypatch: pytest.MonkeyPatch) -> None:
    wid = _workspace()
    _site(wid)

    caps = {c.capability_id: c for c in PRODUCTION_CAPABILITY_REGISTRY.for_route("ai-threads")}
    assert "jarvis.environment_fetch" in caps
    assert caps["jarvis.environment_fetch"].action_class == "PROPOSE"
    assert "mcp__jarvis__jarvis_environment_fetch" in HERMES_TOOL_ALLOWLIST
    assert "jarvis_environment_fetch" in TOOL_AREAS["process"]["tools"]

    fixture = {
        "outputs": {
            "hourly": [
                {"time": "20230601:0000", "Gb(i)": 0.0, "Gd(i)": 0.0, "Gr(i)": 0.0, "H_sun": 0.0, "T2m": 20.0, "WS10m": 2.0}
            ]
        }
    }
    now = datetime.now(UTC)
    call = StructuredToolCall(
        call_id="call-env-1",
        capability_id="jarvis.environment_fetch",
        grant_id="grant-env-1",
        arguments={"source": "pvgis_hourly", "start_date": "2023-06-01", "end_date": "2023-06-01"},
        correlation_id="corr-env-1",
        requested_at=now,
        deadline_at=now + timedelta(seconds=30),
        session_ref=AgentSessionRef(
            jarvis_thread_id="thread-env-1",
            hermes_session_id="hermes-env-1",
            profile_id="isaac",
            workspace_id=wid,
            generation=1,
            upstream_revision="rev-1",
        ),
    )
    result, err = _environment_fetch_tool(
        call, wid, "", interaction_id="int-env-1",
        fetcher=lambda _u: json.dumps(fixture).encode("utf-8"),
    )
    assert err == ""
    assert result is not None
    assert result["state"] == "applied"
    assert result["applied"] is True
    assert result["undo_available"] is True
    digest = result["digest"]
    assert digest.startswith("sha256:")
    assert result["provenance"]["kind"] == "fetch"

    # Verify profile and artifact exist, then undo removes both.
    assert len(profiles.list_profiles(wid)) == 1
    undone = actions_service.undo(wid, result["action_id"])
    assert undone.state == "undone"
    assert undone.undo_available is False
    assert profiles.list_profiles(wid) == []
    with open_sqlite_connection() as db:
        rows = db.execute(
            "SELECT id FROM artifacts WHERE workspace_id=? AND artifact_type='environment_profile'", (wid,)
        ).fetchall()
    assert rows == []

    # Relay origin proposes without applying until explicit apply.
    monkeypatch.setattr(weather_fetch, "_http_fetch", lambda url, fetcher=None: json.dumps(fixture).encode("utf-8"))
    relay_req = ActionRequest(
        surface="environment",
        base_revision="fetch",
        actions=[FetchEnvironmentProfile(op="environment.fetch_profile", source="pvgis_hourly", start_date="2023-06-01", end_date="2023-06-01")],
    )
    proposed = actions_service.submit(
        wid, relay_req, ActionOrigin(kind="relay", thread_id="t-1", relay_run_id="r-1")
    )
    assert proposed.state == "proposed"
    assert profiles.list_profiles(wid) == []
    applied = actions_service.apply(wid, proposed.action_id)
    assert applied.state == "applied"
    assert len(profiles.list_profiles(wid)) == 1


def test_environment_undo_refuses_when_referenced_by_derived_or_dynamic() -> None:
    wid = _workspace()
    _site(wid)
    fixture = {
        "outputs": {
            "hourly": [
                {"time": "20230601:0000", "Gb(i)": 100.0, "Gd(i)": 50.0, "Gr(i)": 0.0, "H_sun": 30.0, "T2m": 20.0, "WS10m": 2.0}
            ]
        }
    }
    now = datetime.now(UTC)
    call = StructuredToolCall(
        call_id="call-env-ref",
        capability_id="jarvis.environment_fetch",
        grant_id="grant-env-ref",
        arguments={"source": "pvgis_hourly", "start_date": "2023-06-01", "end_date": "2023-06-01"},
        correlation_id="corr-env-ref",
        requested_at=now,
        deadline_at=now + timedelta(seconds=30),
        session_ref=AgentSessionRef(
            jarvis_thread_id="thread-env-ref",
            hermes_session_id="hermes-env-ref",
            profile_id="isaac",
            workspace_id=wid,
            generation=1,
            upstream_revision="rev-1",
        ),
    )
    result, err = _environment_fetch_tool(
        call, wid, "", interaction_id="int-env-ref",
        fetcher=lambda _u: json.dumps(fixture).encode("utf-8"),
    )
    assert err == "" and result is not None
    digest = result["digest"]

    # Derive PAR profile referencing the fetched profile: undo must refuse and keep profile intact.
    derived = profiles.derive_par(wid, digest, 2.0)
    with pytest.raises(actions_service.ActionError) as exc_info:
        actions_service.undo(wid, result["action_id"])
    assert exc_info.value.status_code == 409
    assert exc_info.value.code == "undo_failed"
    assert any(p["digest"] == digest for p in profiles.list_profiles(wid))

    # Remove the derived profile, then bind the profile to a real saved Process draft scenario: undo must still refuse.
    profiles.delete_profile(wid, derived["digest"])
    from app.core.paths import build_paths
    from app.modules.process_stack import draft as process_draft
    from app.modules.process_stack.draft_models import AddUnit, DeleteScenario, SetScenario

    draft_state = process_draft.create_draft(wid, "Weather Ref Draft")
    draft_state = process_draft.patch(
        wid,
        draft_state["draft_id"],
        draft_state["revision"],
        [
            AddUnit(op="add_unit", id="pbr", type="PhotobioreactorT1", tag="PBR1", x=0.0, y=0.0),
            SetScenario(
                op="set_scenario",
                id="s1",
                value={
                    "units": ["PBR1"],
                    "profiles": [{"profile_id": digest, "digest": digest}],
                    "start_utc": "2023-06-01T00:00:00Z",
                    "end_utc": "2023-06-01T01:00:00Z",
                    "output_cadence_s": 3600,
                    "temperature_source": "unit_mean",
                },
            ),
        ],
    )
    with pytest.raises(actions_service.ActionError) as exc_info_draft:
        actions_service.undo(wid, result["action_id"])
    assert exc_info_draft.value.status_code == 409
    assert exc_info_draft.value.code == "undo_failed"
    assert any(p["digest"] == digest for p in profiles.list_profiles(wid))

    # Remove the draft scenario reference, then add a dynamic run referencing the digest: undo must still refuse.
    process_draft.patch(
        wid,
        draft_state["draft_id"],
        draft_state["revision"],
        [DeleteScenario(op="delete_scenario", id="s1")],
    )
    job_dir = build_paths().data_root / "process_dynamic" / wid / "run-ref-1"
    job_dir.mkdir(parents=True, exist_ok=True)
    (job_dir / "job.json").write_text(json.dumps({"identity": {"profile_refs": [{"digest": digest}]}}), encoding="utf-8")
    with pytest.raises(actions_service.ActionError) as exc_info2:
        actions_service.undo(wid, result["action_id"])
    assert exc_info2.value.status_code == 409
    assert exc_info2.value.code == "undo_failed"
    assert any(p["digest"] == digest for p in profiles.list_profiles(wid))


def test_environment_secret_refusal_redacts_stored_request() -> None:
    wid = _workspace()
    _site(wid)
    secret = "sk-ant-api03-SECRETTOKEN1234567890ABCDEF"
    req = ActionRequest(
        surface="environment",
        base_revision="fetch",
        rationale=f"use key {secret}",
        actions=[
            FetchEnvironmentProfile(
                op="environment.fetch_profile",
                source="pvgis_hourly",
                start_date="2023-06-01",
                end_date="2023-06-01",
                name=f"profile-{secret}",
            )
        ],
    )
    outcome = actions_service.submit(
        wid, req, ActionOrigin(kind="local", thread_id="t-sec", interaction_id="int-sec", model="local-agent")
    )
    assert outcome.state == "refused"
    assert outcome.reason_code == "secret_detected"
    with open_sqlite_connection() as db:
        row = db.execute("SELECT request_json FROM workspace_actions WHERE id=?", (outcome.action_id,)).fetchone()
    assert row is not None
    assert secret not in str(row["request_json"])


def test_surface_grants_mint_environment_fetch_on_process_only() -> None:
    from types import SimpleNamespace

    from app.modules.ai.thread_service import _install_surface_grants
    from app.modules.workspace_actions.models import SurfaceBrief, SurfaceRef

    wid = _workspace()
    w_none = SimpleNamespace(live_grants={}, step_deadline_seconds=240, turn_cap=10)
    brief_none = SurfaceBrief(surface="none", route_id="none", workspace_id=wid, base_revision="r1",
                              draft_id=None, summary="s", selected=[], text="t", digest="sha256:" + "0" * 64)
    _install_surface_grants(w_none, wid, "t-1", SurfaceRef(route_id="none"), brief_none)
    assert {g.capability_id for g in w_none.live_grants.values()} == {
        "jarvis.calc_run", "jarvis.records_read", "jarvis.records_act", "jarvis.bluecad_draft",
        "jarvis.freecad_params_read", "jarvis.freecad_params_act",
        "jarvis.materials_read", "jarvis.materials_act",
    }

    w_proc = SimpleNamespace(live_grants={}, step_deadline_seconds=240, turn_cap=10)
    brief_proc = SurfaceBrief(surface="process", route_id="design-process", workspace_id=wid, base_revision="r1",
                              draft_id="d-1", summary="s", selected=[], text="t", digest="sha256:" + "0" * 64)
    text = _install_surface_grants(w_proc, wid, "t-2", SurfaceRef(route_id="design-process"), brief_proc)
    assert "jarvis.environment_fetch" in {g.capability_id for g in w_proc.live_grants.values()}
    assert "mcp__jarvis__jarvis_environment_fetch" in text

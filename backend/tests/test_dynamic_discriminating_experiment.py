from __future__ import annotations

import hashlib
from typing import Any

import numpy as np

from app.core.paths import build_paths
from app.modules.process_stack.discriminating_experiment import rank
from tests import test_process_dynamic_jobs as jobs

api = jobs.api
START_EPOCH = 1_700_000_000.0
HOUR = 3600.0


def _run(label: str, t: list[float], **channels: list[float]) -> dict[str, Any]:
    return {"label": label, "t_s": np.asarray(t), **{name: np.asarray(values) for name, values in channels.items()}}


def test_step_channel_is_the_best_single_measurement() -> None:
    runs = [
        _run("A", [0, 1, 2], X=[0, 0, 0], equal=[1, 1, 1]),
        _run("B", [0, 1, 2], X=[0, 5, 5], equal=[1, 1, 1]),
    ]
    runs[0].update(start_epoch=START_EPOCH, utc_offset_hours=2)
    result = rank(runs, {"X": {"abs": 1, "rel": 0}, "equal": {"abs": 1, "rel": 0}}, 0)
    assert result["status"] == "ok"
    assert result["candidates"][0]["channel"] == "X"
    assert result["candidates"][0]["t_s"] >= 1
    assert result["candidates"][0]["score"] == 5
    expected_clock = ((START_EPOCH + 1) / 3600 + 2) % 24
    assert np.isclose(result["candidates"][0]["clock_h"], expected_clock)
    assert result["verdict"] == "clear"
    assert next(item for item in result["candidates"] if item["channel"] == "equal")["score"] == 0


def test_different_pairs_can_be_separated_but_no_single_point_separates_all() -> None:
    runs = [
        _run("A", [0, 1], X=[0, 0], Y=[0, 0]),
        _run("B", [0, 1], X=[5, 5], Y=[0, 0]),
        _run("C", [0, 1], X=[5, 5], Y=[5, 5]),
    ]
    result = rank(runs, {"X": {"abs": 1, "rel": 0}, "Y": {"abs": 1, "rel": 0}}, 0)
    assert result["status"] == "ok"
    assert result["candidates"][0]["score"] < 2
    assert result["verdict"] == "not separable by one measurement"
    assert "B" in result["message"] and "C" in result["message"]
    pairs = {(item["run_a"], item["run_b"]): item for item in result["pairs"]}
    assert pairs[("A", "B")]["channel"] == "X" and pairs[("A", "B")]["separable"]
    assert pairs[("B", "C")]["channel"] == "Y" and pairs[("B", "C")]["separable"]


def test_repeat_verdict_boundaries() -> None:
    runs_15 = [_run("A", [0, 1], X=[0, 0]), _run("B", [0, 1], X=[1.5, 1.5])]
    result_15 = rank(runs_15, {"X": {"abs": 1, "rel": 0}}, 0)
    assert result_15["verdict"] == "not separable by one measurement"
    assert result_15["repeats_needed"] == 4
    runs_25 = [_run("A", [0, 1], X=[0, 0]), _run("B", [0, 1], X=[2.5, 2.5])]
    result_25 = rank(runs_25, {"X": {"abs": 1, "rel": 0}}, 0)
    assert result_25["verdict"] == "marginal"
    assert result_25["repeats_needed"] == 2


def test_intersection_uses_common_span_and_common_channels_only() -> None:
    runs = [
        _run("A", [0, 1, 2, 3], X=[0, 0, 1, 2], A_only=[1, 1, 1, 1]),
        _run("B", [1, 2, 3, 4], X=[2, 2, 3, 4], B_only=[1, 1, 1, 1]),
    ]
    result = rank(runs, {"X": {"abs": 1, "rel": 0}}, 0)
    assert result["status"] == "ok"
    assert [candidate["channel"] for candidate in result["candidates"]] == ["X"]
    assert all(1 <= candidate["t_s"] <= 3 for candidate in result["candidates"])


def test_absolute_relative_and_default_noise_are_combined_and_marked() -> None:
    runs = [
        _run("A", [0, 1], configured=[10, 10], assumed=[100, 100]),
        _run("B", [0, 1], configured=[12, 12], assumed=[110, 110]),
    ]
    result = rank(runs, {"configured": {"abs": 2, "rel": 0.1}}, 0.1)
    configured = next(item for item in result["candidates"] if item["channel"] == "configured")
    assumed = next(item for item in result["candidates"] if item["channel"] == "assumed")
    assert np.isclose(configured["sigma"], np.sqrt(2**2 + (0.1 * 11) ** 2))
    assert not configured["noise_assumed"]
    assert assumed["sigma"] == 0.1 * 105
    assert assumed["noise_assumed"]


def _prepare_run(api: Any, scenario: str, times: np.ndarray, values: np.ndarray, status: str = "succeeded") -> str:
    client, engine, _, draft_id, base = api
    original = engine.prepare

    def prepare(workspace_id: str, requested_draft: str, scenario_id: str) -> Any:
        snapshot = original(workspace_id, requested_draft, scenario_id)
        snapshot.payload["start_epoch"] = START_EPOCH
        parameter_digest = "parameter-a" if scenario_id == "first" else "parameter-b"
        snapshot.payload["units"] = [{
            "tag": "PBR",
            "model": {"card": {"digest": "card-shared"}, "set": {"digest": parameter_digest}},
        }]
        return snapshot

    engine.prepare = prepare
    result = engine.EngineResult(status, rows=len(times))
    result.series = {"t_s": times, "X": values}
    result.manifest = {"fidelity": "T1", "channels": {"t_s": "s", "X": "kg/m3"}}
    engine.result = result
    response, job_id = jobs._start(api, scenario)
    assert response.status_code == 202
    jobs._wait(client, base, draft_id, job_id, status)
    return job_id


def _route(api: Any) -> str:
    _, _, _, draft_id, base = api
    return f"{base}/{draft_id}/dynamic/hypotheses/discriminate"


def _file_hashes(workspace_id: str, job_id: str) -> dict[str, str]:
    root = build_paths().data_root / "process_dynamic" / workspace_id / job_id
    return {
        str(path.relative_to(root)): hashlib.sha256(path.read_bytes()).hexdigest()
        for path in sorted(root.rglob("*")) if path.is_file()
    }


def test_route_is_read_only_and_reports_parameter_set_differences(api: Any) -> None:
    client, _, workspace_id, _, _ = api
    times = np.arange(4, dtype=np.float64) * HOUR
    first = _prepare_run(api, "first", times, np.zeros(4))
    second = _prepare_run(api, "second", times, np.ones(4))
    before = {job_id: _file_hashes(workspace_id, job_id) for job_id in (first, second)}
    response = client.post(_route(api), json={"runs": [{"job_id": first}, {"job_id": second}], "noise": {"X": {"abs": 1, "rel": 0}}})
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["runs"][0]["label"] == f"first · {first[:8]}"
    assert body["runs"][1]["scenario_id"] == "second"
    assert body["runs"][0]["differing_units"] == []
    assert body["runs"][1]["differing_units"] == ["PBR"]
    assert body["units"] == {"X": "kg/m3"}
    assert body["ranking"]["status"] == "ok"
    assert "process_dynamic" not in response.text
    assert {job_id: _file_hashes(workspace_id, job_id) for job_id in (first, second)} == before


def test_route_refuses_bad_run_counts_duplicates_unknown_and_wrong_draft(api: Any) -> None:
    client, _, _, draft_id, base = api
    endpoint = _route(api)
    assert client.post(endpoint, json={"runs": [{"job_id": "one"}]}).status_code == 422
    assert client.post(endpoint, json={"runs": [{"job_id": str(index)} for index in range(7)]}).status_code == 404
    assert client.post(endpoint, json={"runs": [{"job_id": "same"}, {"job_id": "same"}]}).status_code == 422
    unknown = client.post(endpoint, json={"runs": [{"job_id": "unknown-a"}, {"job_id": "unknown-b"}]})
    assert unknown.status_code == 404
    run_id = _prepare_run(api, "first", np.array([0, 1, 2], dtype=float), np.array([0, 0, 0], dtype=float))
    wrong_draft = client.post(f"{base}/wrong-draft/dynamic/hypotheses/discriminate",
                              json={"runs": [{"job_id": run_id}, {"job_id": "unknown"}]})
    assert wrong_draft.status_code == 404
    assert draft_id in endpoint


def test_route_refuses_unfinished_runs_and_disjoint_time_spans(api: Any) -> None:
    client, _, _, _, _ = api
    unfinished = _prepare_run(api, "unfinished", np.array([0, 1, 2], dtype=float),
                              np.array([0, 1, 2], dtype=float), status="failed")
    completed = _prepare_run(api, "first", np.array([0, 1, 2], dtype=float),
                             np.array([0, 1, 2], dtype=float))
    response = client.post(_route(api), json={"runs": [{"job_id": unfinished}, {"job_id": completed}]})
    assert response.status_code == 409
    assert response.json()["detail"]["code"] == "RUN_NOT_SUCCEEDED"

    left = _prepare_run(api, "left", np.array([0, 1, 2], dtype=float), np.array([0, 0, 0], dtype=float))
    right = _prepare_run(api, "right", np.array([3, 4, 5], dtype=float), np.array([1, 1, 1], dtype=float))
    refused = client.post(_route(api), json={"runs": [{"job_id": left}, {"job_id": right}]})
    assert refused.status_code == 422
    assert refused.json()["detail"]["code"] == "NO_COMMON_SPAN"


def test_route_accepts_and_considers_all_seven_valid_runs(api: Any) -> None:
    client, _, _, _, _ = api
    times = np.array([0.0, 1.0, 2.0], dtype=float)
    scenarios = ["first", *[f"alt-{index}" for index in range(1, 7)]]
    job_ids = [
        _prepare_run(api, name, times, np.array([0.0, float(index * 4), float(index * 4)], dtype=float))
        for index, name in enumerate(scenarios)
    ]
    response = client.post(
        _route(api),
        json={"runs": [{"job_id": job_id} for job_id in job_ids], "noise": {"X": {"abs": 1, "rel": 0}}},
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert [row["job_id"] for row in body["runs"]] == job_ids
    assert [row["differing_units"] for row in body["runs"]] == [[], *[["PBR"] for _ in range(6)]]
    ranking = body["ranking"]
    assert ranking["status"] == "ok"
    assert ranking["verdict"] == "clear"
    assert ranking["repeats_needed"] is None
    assert len(ranking["candidates"]) == 1
    top = ranking["candidates"][0]
    assert top["channel"] == "X"
    assert top["t_s"] == 1.0
    assert top["sigma"] == 1.0
    assert top["score"] == 4.0
    assert [row["job_id"] for row in top["values"]] == job_ids
    assert [row["value"] for row in top["values"]] == [float(index * 4) for index in range(7)]
    assert len(top["pairs"]) == 21
    assert len(ranking["pairs"]) == 21
    labels = [row["label"] for row in body["runs"]]
    expected_pairs = {
        (labels[left], labels[right]): float((right - left) * 4)
        for left in range(7) for right in range(left + 1, 7)
    }
    assert {(row["run_a"], row["run_b"]): row["separation"] for row in top["pairs"]} == expected_pairs
    assert {(row["run_a"], row["run_b"]): (row["channel"], row["t_s"], row["separation"], row["separable"])
            for row in ranking["pairs"]} == {pair: ("X", 1.0, sep, True) for pair, sep in expected_pairs.items()}
    minutes = int(round(top["clock_h"] * 60)) % 1440
    clock = f"{minutes // 60:02d}:{minutes % 60:02d}"
    assert ranking["message"] == (
        f"Measure X at about {top['elapsed_h']:.3g} h (clock {clock}): "
        "the hypotheses differ there by at least 4σ"
    )


def test_rank_refusals_are_plain_and_exception_free() -> None:
    assert rank([_run("only", [0, 1], X=[0, 1])], {}, 0)["status"] == "refused"
    assert rank([_run("A", [0, 1], X=[0, 0]), _run("B", [3, 4], X=[1, 1])], {}, 0)["code"] == "NO_COMMON_SPAN"
    assert rank([_run("A", [0, 1], X=[0, 0]), _run("B", [0, 1], Y=[1, 1])], {}, 0)["code"] == "NO_COMMON_CHANNEL"
    assert rank([_run("A", [0, 1], X=[0, 0]), _run("B", [0, 1], X=[0, 0])], {}, 0)["code"] == "NO_CANDIDATES"
    assert rank([{"t_s": ["invalid"]}, _run("B", [0, 1], X=[1, 1])], {}, 0)["status"] == "refused"


def test_absolute_only_noise_is_not_mixed_with_the_default() -> None:
    runs = [_run("A", [0, 1], X=[100, 100]), _run("B", [0, 1], X=[104, 104])]
    candidate = rank(runs, {"X": {"abs": 2}}, 0.5)["candidates"][0]
    assert candidate["sigma"] == 2 and candidate["score"] == 2 and not candidate["noise_assumed"]


def test_long_runs_rank_quickly_and_pick_the_earliest_maximum() -> None:
    t = np.arange(20_000, dtype=np.float64) * 60
    runs = [_run("A", t, **{f"c{i}": np.zeros_like(t) for i in range(40)}),
            _run("B", t, **{f"c{i}": np.ones_like(t) * i for i in range(40)})]
    result = rank(runs, {f"c{i}": {"abs": 1} for i in range(40)}, 0)
    assert result["candidates"][0]["channel"] == "c39" and result["candidates"][0]["t_s"] == 0

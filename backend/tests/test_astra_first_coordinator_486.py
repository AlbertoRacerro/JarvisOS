"""Offline evidence for spec 486: roadmap missions start on Codex with the newest Astra model."""
from __future__ import annotations

import json
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from test_account_model_resolution_360 import models
from test_relay_continuity import (
    CODEX_SUCCESS,
    SUCCESS,
    T0,
    Env,
    _write_mission,
    mission_def,
    rc,
    reading,
    run_mission,
    start_mission,
)

ROOMY = timedelta(days=5)


def profiled(env: Env) -> Env:
    """The shared fake reads limits without a profile; the specialist path passes one."""
    plain = env.relay.limits
    env.relay.limits = lambda coordinator_profile="standard": plain()
    return env


def specialist(definition: dict[str, Any]) -> dict[str, Any]:
    return {**definition, "coordinator_profile": "specialist"}


def completed(root: Path, mid: str, agent: str) -> None:
    previous = mission_def("previous cycle", mid=mid, submitted=T0)
    _write_mission(root, previous)
    state = rc.default_state()
    state.update({"phase": "idle", "agent": agent,
                  "mission": {"id": mid, "next": 1, "total": 1, "done": [{"task": 0, "outcome": "verified"}],
                              "completed_at": rc.iso(T0)}})
    rc.mission_store(root, mid).save(state, T0)


def serve_next(tmp_path: Path, env: Env, definition: dict[str, Any]) -> dict[str, Any]:
    root = tmp_path / "control"
    completed(root, "m-20261018T080001Z-aabbc1", "claude")
    _write_mission(root, definition)

    def factory(store: Any, _m: Any) -> rc.Supervisor:
        return rc.Supervisor(store, env.host, env.limits, sender=env.sender)

    outcome = rc.serve_step(root, factory, conflicts=lambda: [], now=lambda: T0 + timedelta(seconds=1))
    assert outcome == f"ran:{definition['id']}:idle"
    return rc.mission_store(root, definition["id"]).load()


def test_roadmap_mission_starts_on_codex_specialist_after_a_claude_cycle(tmp_path: Path) -> None:
    env = profiled(Env(tmp_path, [("codex", CODEX_SUCCESS)]))
    env.relay.readings = {"claude": reading("claude", 5, T0 + ROOMY, T0), "codex": reading("codex", 5, T0 + ROOMY, T0)}
    definition = specialist(mission_def("cycle", mid="m-20261018T080002Z-aabbc2", submitted=T0 + timedelta(seconds=1)))
    state = serve_next(tmp_path, env, definition)
    assert state["agent"] == "codex"
    assert [(launch["agent"], launch.get("coordinator_profile")) for launch in env.relay.launches] == [
        ("codex", "specialist")]
    assert not any("switched coordinator" in text for _, text in env.ledger)


def test_first_roadmap_mission_without_history_starts_on_codex(tmp_path: Path) -> None:
    env = profiled(Env(tmp_path, [("codex", CODEX_SUCCESS)]))
    env.relay.readings = {"claude": reading("claude", 5, T0 + ROOMY, T0), "codex": reading("codex", 5, T0 + ROOMY, T0)}
    root = tmp_path / "control"
    definition = specialist(mission_def("cycle", mid="m-20261018T080002Z-aabbc2", submitted=T0))
    _write_mission(root, definition)

    def factory(store: Any, _m: Any) -> rc.Supervisor:
        return rc.Supervisor(store, env.host, env.limits, sender=env.sender)

    assert rc.serve_step(root, factory, conflicts=lambda: [], now=lambda: T0) == f"ran:{definition['id']}:idle"
    assert [launch["agent"] for launch in env.relay.launches] == ["codex"]


def test_standard_mission_keeps_spec_269_stickiness(tmp_path: Path) -> None:
    env = Env(tmp_path, [("claude", SUCCESS, "propose_done")])
    env.relay.readings = {"claude": reading("claude", 5, T0 + ROOMY, T0), "codex": reading("codex", 5, T0 + ROOMY, T0)}
    definition = mission_def("cycle", mid="m-20261018T080002Z-aabbc2", submitted=T0 + timedelta(seconds=1))
    state = serve_next(tmp_path, env, definition)
    assert state["agent"] == "claude"
    assert [launch["agent"] for launch in env.relay.launches] == ["claude"]


@pytest.mark.parametrize(("cooldown", "codex_used", "reason"), [
    ({"catalog": "catalog_no_match"}, 5, "no_astra_in_catalog"),
    ({"catalog": "catalog_unreadable"}, 5, "catalog_unavailable"),
    ({}, 5, "cooldown"),
    (None, 99, "low_room"),
])
def test_specialist_fallback_names_its_reason(tmp_path: Path, cooldown: dict[str, str] | None, codex_used: float,
                                              reason: str) -> None:
    env = profiled(Env(tmp_path, readings={"claude": reading("claude", 5, T0 + ROOMY, T0),
                                           "codex": reading("codex", codex_used, T0 + ROOMY, T0)}))
    sup = env.supervisor()
    sup.mission = specialist(mission_def("cycle"))
    if cooldown is not None:
        sup.state["cooldowns"]["codex"] = {"until": rc.iso(T0 + timedelta(hours=1)), "source": "estimate",
                                          "reason": "quota", "since": rc.iso(T0), **cooldown}
    assert sup._choose("codex") == "claude"
    decisions = [text for kind, text in env.ledger if kind == "decision"]
    assert decisions and decisions[-1].startswith("relay-continuity: switched coordinator codex -> claude")
    assert decisions[-1].endswith(f"({reason}).")


def test_specialist_mission_prefers_codex_over_roomier_claude_while_codex_has_room(tmp_path: Path) -> None:
    env = profiled(Env(tmp_path, readings={"claude": reading("claude", 1, T0 + ROOMY, T0),
                                           "codex": reading("codex", 40, T0 + ROOMY, T0)}))
    sup = env.supervisor()
    sup.mission = specialist(mission_def("cycle"))
    assert sup._choose("codex") == "codex"
    sup.mission = mission_def("cycle")
    assert sup._choose("claude") == "claude"


def test_roadmap_only_allows_codex_and_neon_even_during_spend_down(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("JARVISOS_ROADMAP_COORDINATORS", "codex,neon")
    env = profiled(Env(tmp_path))
    env.relay.argon_limits = lambda agent: {"windows": [
        {"id": "gemini-weekly", "used_percent": 30, "resets_at": rc.iso(T0 + timedelta(hours=6))}
    ]}
    sup = env.supervisor()
    sup.mission = specialist(mission_def("cycle", checks={0: {"kind": "coordinator_cycle"}}))
    sup.state["mission"] = {"id": sup.mission["id"], "next": 0, "total": 1, "done": []}
    sup.state["cooldowns"] = {"codex": {"reason": "quota", "until": rc.iso(T0 + ROOMY)}}
    assert not sup.available("hydrogen")
    assert sup._choose("hydrogen") == "neon"
    sup.state["cooldowns"]["neon"] = {"reason": "quota", "until": rc.iso(T0 + ROOMY)}
    assert sup._choose("neon") is None


def test_operator_policy_covers_standard_missions_and_all_retries(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("JARVISOS_COORDINATORS", "claude,codex,neon")
    env = profiled(Env(tmp_path))
    env.relay.argon_limits = lambda agent: {"windows": [
        {"id": "gemini-weekly", "used_percent": 30, "resets_at": rc.iso(T0 + timedelta(hours=6))}
    ]}
    sup = env.supervisor()
    sup.mission = mission_def("standard")
    assert sup._coordinator_profile() == "specialist"
    assert not any(sup.available(a) for a in ("hydrogen", "argon", "agy_opus"))
    for agent, expected in (("codex", "neon"), ("neon", "claude"), ("claude", None)):
        sup.state["cooldowns"][agent] = {"reason": "quota", "until": rc.iso(T0 + ROOMY)}
        assert sup._choose("hydrogen") == expected


def test_pinned_astra_never_uses_another_version(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("JARVISOS_COORDINATOR_CODEX_MODEL", "gpt-6.3-astra")
    adapter, spawned = _adapter(tmp_path, monkeypatch, frozenset({"gpt-6.3-astra", "gpt-6.4-astra"}))
    adapter.start("codex", None, "task", 1, coordinator_profile="specialist")
    assert spawned[-1][-2:] == ["--model", "gpt-6.3-astra"]
    monkeypatch.setattr(models, "catalog", lambda *a, **kw: frozenset({"gpt-6.4-astra"}))
    with pytest.raises(rc.CatalogRefused, match="model_not_authorized"):
        adapter.start("codex", None, "task", 1, coordinator_profile="specialist")


def test_catalog_refusal_at_launch_falls_back_and_records_the_catalog_reason(tmp_path: Path) -> None:
    env = profiled(Env(tmp_path, [("claude", SUCCESS, "propose_done")]))
    env.relay.readings = {"claude": reading("claude", 5, T0 + ROOMY, T0)}
    fake_start = env.relay.start

    def start(agent: str, *args: Any, **kwargs: Any) -> Any:
        if agent == "codex":
            raise rc.CatalogRefused("catalog_no_match")
        return fake_start(agent, *args, **kwargs)

    env.relay.start = start
    definition = specialist(mission_def("cycle"))
    start_mission(env, definition)
    state = env.store.load()
    state["agent"] = "codex"
    env.store.save(state, env.clock.now())
    result, _sup = run_mission(env, definition)
    assert result == "idle"
    assert [launch["agent"] for launch in env.relay.launches] == ["claude"]
    saved = env.store.load()
    assert saved["cooldowns"]["codex"]["catalog"] == "catalog_no_match"
    assert any(text.endswith("(no_astra_in_catalog).") for kind, text in env.ledger if kind == "decision")


class _Proc:
    pid = 123
    returncode = 0

    def poll(self) -> int:
        return 0

    def wait(self, timeout: float | None = None) -> int:
        return 0


def _adapter(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, catalog: frozenset[str]) -> tuple[Any, list[Any]]:
    monkeypatch.delenv("JARVISOS_ACCOUNT_MODEL_RESOLUTION", raising=False)
    monkeypatch.setattr(models, "catalog", lambda *a, **kw: catalog)
    monkeypatch.setattr(rc.RelayAdapter.start.__globals__["shutil"], "which", lambda name: f"/fake/{name}")
    spawned: list[Any] = []

    def popen(args: Any, **kwargs: Any) -> _Proc:
        spawned.append(args)
        kwargs["stdout"].write(json.dumps({"session_id": "test-session"}))
        return _Proc()

    monkeypatch.setattr(rc.RelayAdapter.start.__globals__["subprocess"], "Popen", popen)
    return rc.RelayAdapter(tmp_path / "repo"), spawned


def test_specialist_codex_resolves_newest_astra_without_the_global_flag(tmp_path: Path,
                                                                         monkeypatch: pytest.MonkeyPatch) -> None:
    adapter, spawned = _adapter(tmp_path, monkeypatch, frozenset({"gpt-6.2-sol", "gpt-6-astra", "gpt-6.3-astra"}))
    adapter.start("codex", None, "task", 1, coordinator_profile="specialist")
    assert spawned[-1][-2:] == ["--model", "gpt-6.3-astra"]
    adapter.start("claude", None, "task", 1, coordinator_profile="specialist")
    assert spawned[-1][-2:] == ["--model", "claude-opus-5-6"]  # stated model, not an account catalog lookup
    adapter.start("codex", None, "task", 1)
    assert "--model" not in spawned[-1]


def test_specialist_codex_without_astra_never_launches_another_family(tmp_path: Path,
                                                                     monkeypatch: pytest.MonkeyPatch) -> None:
    adapter, spawned = _adapter(tmp_path, monkeypatch, frozenset({"gpt-6.2-sol"}))
    with pytest.raises(rc.CatalogRefused, match="catalog_no_match"):
        adapter.start("codex", None, "task", 1, coordinator_profile="specialist")
    assert spawned == []

    class LimitsResult:
        stdout = json.dumps({"agents": [{"agent_key": "codex", "status": "ok"},
                                        {"agent_key": "claude", "status": "ok"}]})

    monkeypatch.setattr(rc.RelayAdapter.start.__globals__["subprocess"], "run", lambda *a, **kw: LimitsResult())
    assert set(adapter.limits(coordinator_profile="specialist")) == {"claude"}
    assert set(adapter.limits()) == {"codex", "claude"}

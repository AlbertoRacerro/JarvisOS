"""Worker router: difficulty x risk x capability selection over quota pools (offline, readers mocked)."""
from __future__ import annotations

import importlib.util
import json
import math
import shlex
import subprocess
import sys
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "worker_routing.py"
SPEC = importlib.util.spec_from_file_location("worker_routing_under_test", SCRIPT)
assert SPEC and SPEC.loader
wr = importlib.util.module_from_spec(SPEC)
sys.modules["worker_routing_under_test"] = wr
SPEC.loader.exec_module(wr)


@pytest.fixture(autouse=True)
def _fresh_agy_reading() -> Any:
    wr._agy_doc.update(at=None, reading=None)
    yield
    wr._agy_doc.update(at=None, reading=None)


def pool(name: str, five_hour: float, weekly: float | None = None) -> Any:
    windows = {"5h": five_hour, "weekly": five_hour if weekly is None else weekly}
    return wr.Pool(name, windows, min(windows.values()))


def pools(codex: Any = None, gemini: Any = None, claude: Any = None, copilot: Any = None, argon: Any = None,
          agy3p: Any = None) -> dict[str, Any]:
    return {"codex": codex or pool("codex", 0.95), "gemini": gemini or pool("gemini", 0.99),
            "claude": claude or pool("claude", 0.60), "copilot": copilot or wr.unreadable("copilot", "no_reading"),
            "argon": argon or wr.unreadable("argon", "no_reading"), "agy3p": agy3p or wr.unreadable("agy3p", "no_reading")}


def test_tier_is_the_maximum_of_difficulty_and_risk() -> None:
    assert wr.tier("low", "low") == 1
    assert wr.tier("high", "low") == 3
    assert wr.tier("low", "high") == 3
    assert wr.tier("medium", "low") == 2
    assert wr.tier("medium", "medium") == 2


def test_models_table_is_declarative_with_effort_tiers() -> None:
    assert [m.key for m in wr.MODELS] == ["luna", "helium-low", "copilot-auto", "haiku",
                                          "helium-medium", "argon-medium",
                                          "terra", "sonnet", "helium-high",
                                          "argon-high", "agy-sonnet", "agy-opus", "sol"]
    assert {m.kind for m in wr.MODELS} == {"codex", "agy", "copilot", "claude"}
    by_key = {m.key: m for m in wr.MODELS}
    assert (by_key["haiku"].model, by_key["haiku"].pool, by_key["haiku"].capability) == ("claude-haiku-5-5", "claude", 1)
    assert (by_key["sonnet"].model, by_key["sonnet"].pool, by_key["sonnet"].capability) == ("claude-sonnet-5-6", "claude", 3)
    assert wr.RESERVES == {"claude": 0.03, "codex": 0.05, "copilot": 0.05, "gemini": 0.05, "argon": 0.05, "agy3p": 0.05}
    assert all(1 <= m.capability <= 3 for m in wr.MODELS)
    # spec 255 / 420: no brand bias; Hydrogen and Argon at high effort take tier 3; dead flash rows removed
    assert {m.key: (m.pool, m.capability) for m in wr.MODELS if m.kind == "agy"} == {
        "helium-low": ("gemini", 1),
        "helium-medium": ("gemini", 2),
        "helium-high": ("gemini", 3),
        "argon-medium": ("argon", 2), "argon-high": ("argon", 3), "agy-sonnet": ("agy3p", 3), "agy-opus": ("agy3p", 3)}
    assert {wr.family(m) for m in wr.MODELS if m.pool == "agy3p"} == {"claude"}


def test_cheapest_adequate_model_wins_by_smallest_surplus() -> None:
    assert wr.decide("medium", "low", pools())["worker"] == "helium-medium"  # effort by task: medium, not high
    assert wr.decide("high", "low", pools())["worker"] == "helium-high"
    low = wr.decide("low", "low", pools())
    assert low["worker"] == "helium-low"  # equal surplus: the gemini family first
    assert [a["worker"] for a in low["alternatives"]] == ["luna", "haiku",
                                                          "helium-medium", "terra",
                                                          "helium-high", "sol", "sonnet"]
    no_gemini = pools(gemini=pool("gemini", 0.0))
    assert wr.decide("medium", "low", no_gemini)["worker"] == "terra"  # terra (cap 2) beats sol (cap 3)
    assert wr.decide("high", "low", no_gemini)["worker"] == "sol"


def test_pool_priority_then_headroom_then_table_order_break_a_capability_tie() -> None:
    # gemini, codex, claude: the pool priority outranks headroom
    assert wr.decide("low", "low", pools(gemini=pool("gemini", 0.15)))["worker"] == "helium-low"
    assert wr.decide("low", "low", pools(gemini=pool("gemini", 0.04)))["worker"] == "luna"
    # other pools: quota that would expire unused first, then most headroom, then table order
    models = (wr.Model("a", "codex", "x", "p1", 1), wr.Model("b", "codex", "y", "p2", 1),
              wr.Model("c", "codex", "z", "p2", 1))
    ranked, _ = wr.rank(1, {"p1": pool("p1", 0.5), "p2": pool("p2", 0.9)}, models)
    assert [e["worker"] for e in ranked] == ["b", "c", "a"]


def test_live_eligible_source_precedes_better_ranked_snapshot() -> None:
    models = (wr.Model("snapshot", "codex", "old", "codex", 1),
              wr.Model("live", "agy", "current", "gemini", 2))
    readings = {"codex": wr.Pool("codex", {"5h": 0.9}, 0.9, source="snapshot"),
                "gemini": pool("gemini", 0.5)}
    ranked, _ = wr.rank(1, readings, models=models)
    assert [(entry["worker"], entry["source"]) for entry in ranked] == [
        ("live", "live"), ("snapshot", "snapshot")]
    decision = wr.decide("low", "low", pools(
        gemini=wr.Pool("gemini", {"5h": 0.9}, 0.9, source="snapshot"),
        codex=pool("codex", 0.5)))
    assert decision["status"] == "ok" and decision["source"] == "live"
    assert decision["worker"] in {"luna", "haiku"}


def test_pool_free_fraction_is_the_minimum_over_its_windows() -> None:
    decision = wr.decide("low", "low", pools(gemini=pool("gemini", 1.0, 0.30)))
    assert decision["worker"] == "helium-low" and "luna" in [a["worker"] for a in decision["alternatives"]]
    assert wr.rank(1, pools(gemini=pool("gemini", 1.0, 0.30)))[0][0]["free"] == pytest.approx(0.30)  # the weekly window
    assert wr.decide("low", "low", pools(gemini=pool("gemini", 1.0, 0.04)))["worker"] == "luna"  # weekly under reserve


def test_pool_below_the_reserve_is_skipped() -> None:
    near = wr.decide("low", "low", pools(gemini=pool("gemini", 1.0, 0.0499)))
    assert near["worker"] == "luna"
    assert {"worker": "helium-low", "skipped": "below_reserve"}.items() <= next(s for s in near["skipped"] if s["worker"] == "helium-low").items()
    assert wr.decide("low", "low", pools(gemini=pool("gemini", 0.05)))["worker"] == "helium-low"  # exactly 5% is allowed


def test_unreadable_or_disabled_pool_fails_closed_for_that_pool_only() -> None:
    state = pools(gemini=wr.unreadable("gemini", "timeout"))
    low = wr.decide("low", "low", state)
    assert low["worker"] == "luna" and "helium-low" not in [a["worker"] for a in low["alternatives"]]
    assert next(s for s in low["skipped"] if s["worker"] == "helium-low")["skipped"] == "timeout"
    codex_down = pools(codex=wr.unreadable("codex", "no_reading"), gemini=wr.unreadable("gemini", "timeout"))
    assert wr.decide("medium", "low", codex_down)["worker"] == "sonnet"  # the claude pool still serves tier 2
    codex_down["claude"] = wr.unreadable("claude", "stale")
    assert wr.decide("medium", "low", codex_down)["status"] == "no_worker"
    missing = wr.decide("low", "low", {"codex": pool("codex", 0.9)})  # a pool with no reading at all
    assert missing["worker"] == "luna"


def test_no_worker_when_nothing_qualifies() -> None:
    decision = wr.decide("high", "medium", pools(codex=pool("codex", 0.04), gemini=pool("gemini", 0.04),
                                                 claude=pool("claude", 0.0)))
    assert decision["status"] == "no_worker" and decision["reason"] == "no_worker"
    assert [s["worker"] for s in decision["skipped"]] == ["sonnet", "helium-high", "argon-high", "agy-sonnet", "agy-opus", "sol"]
    assert "worker" not in decision


def test_hydrogen_ranks_first_and_skipped_below_reserve() -> None:
    for req_tier, hydro_key in [
        (1, "helium-low"),
        (2, "helium-medium"),
        (3, "helium-high"),
    ]:
        ranked, _ = wr.rank(req_tier, pools())
        workers = [e["worker"] for e in ranked]
        assert workers[0] == hydro_key

    below = pools(gemini=pool("gemini", 0.04))
    for req_tier, hydro_key in [
        (1, "helium-low"),
        (2, "helium-medium"),
        (3, "helium-high"),
    ]:
        ranked, skipped = wr.rank(req_tier, below)
        assert hydro_key not in [e["worker"] for e in ranked]
        hydro_skip = next(s for s in skipped if s["worker"] == hydro_key)
        assert hydro_skip["skipped"] == "below_reserve"


def test_review_requirement_follows_risk() -> None:
    assert wr.decide("low", "high", pools())["review"] == "coordinator_full_diff_review"
    assert wr.decide("low", "medium", pools())["review"] == "coordinator_spot_check"
    assert wr.decide("high", "low", pools())["review"] == "tests_only"


def test_launch_commands() -> None:
    assert wr.bare_command(next(m for m in wr.MODELS if m.key == "terra")) == 'codex exec --model gpt-6.1-terra --cd "$WORKTREE" - < "$TASK_FILE"'
    assert wr.bare_command(next(m for m in wr.MODELS if m.key == "helium-low")) == (
        'python3 scripts/agy_worker.py run --task-file "$TASK_FILE" --worktree "$WORKTREE" --model helium-low')
    claude = wr.bare_command(next(m for m in wr.MODELS if m.key == "sonnet"))
    assert claude == ('cd "$WORKTREE" && CLAUDE_CODE_EFFORT_LEVEL=high claude -p --model claude-sonnet-5-6 --permission-mode acceptEdits '
                      '--permission-prompts none --output-format json < "$TASK_FILE"')
    assert "bypassPermissions" not in claude and "dangerously" not in claude
    for model in wr.MODELS:
        command = wr.launch_command(model)
        assert command.startswith('python3 scripts/relay_jobs.py start --label "$LABEL" --authority "$AUTHORITY" --spec "$SPEC" '
                                  '--wall-hours "${WALL_HOURS:-1}" --cwd "$WORKTREE" --input "$TASK_FILE" '
                                  f'--worker {model.key} -- bash -c ')
        assert wr.bare_command(model) in command


def test_launch_command_shell_round_trip(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(wr, "bare_command", lambda model: 'printf "%s\\n" "$WORKTREE" "$TASK_FILE"')
    command = wr.launch_command(wr.MODELS[0])
    # The stub stands in for relay_jobs.py start: it records the wrapper arguments and runs what follows "--".
    script = ("python3() { while [ \"$1\" != -- ]; do printf 'arg %s\\n' \"$1\"; shift; done; shift; \"$@\"; }\n"
              "export WORKTREE='/tmp/work tree' TASK_FILE='/tmp/task file' LABEL='test job' AUTHORITY=spec SPEC=243\n"
              + command)
    result = subprocess.run(["bash", "-c", script], capture_output=True, text=True, check=True)
    lines = result.stdout.splitlines()
    assert lines[-2:] == ["/tmp/work tree", "/tmp/task file"]
    args = [line[4:] for line in lines if line.startswith("arg ")]
    assert args[args.index("--input") + 1] == "/tmp/task file" and args[args.index("--wall-hours") + 1] == "1"
    assert args[args.index("--label") + 1] == "test job" and args[args.index("--cwd") + 1] == "/tmp/work tree"
    assert args[args.index("--worker") + 1] == wr.MODELS[0].key


def test_worker_admission_requires_valid_live_quota_and_exact_command() -> None:
    model = wr.MODELS[0]
    argv = ["bash", "-c", wr.bare_command(model)]
    good = {model.pool: pool(model.pool, 0.5)}
    assert wr.admitted_worker_command(model.key, None, argv, good)
    assert not wr.admitted_worker_command(model.key, None, ["bash", "-c", "true"], good)
    assert not wr.admitted_worker_command("unknown", None, argv, good)
    assert not wr.admitted_worker_command(model.key, None, argv, {})
    assert not wr.admitted_worker_command(model.key, None, argv, {model.pool: pool(model.pool, 0.01)})
    assert not wr.admitted_worker_command(model.key, None, argv,
                                          {model.pool: wr.Pool(model.pool, {"5h": float("nan")}, float("nan"))})
    assert not wr.admitted_worker_command(model.key, None, argv,
                                          {model.pool: wr.Pool(model.pool, {"5h": 0.5}, 0.5, source="snapshot")})
    assert wr.admitted_worker_command(model.key, None, argv, good, 8)
    assert wr.admitted_worker_command(model.key, None, argv, good, 9)  # 9 running + this one: the whole 50%
    assert not wr.admitted_worker_command(model.key, None, argv, good, 10)
    assert not wr.admitted_worker_command(model.key, None, argv, good, -1)


def test_free_pool_with_a_daily_allowance_is_admitted(monkeypatch: pytest.MonkeyPatch) -> None:
    # Real case of 2026-12-31: free Helium at 18 of 20 requests was picked but could never start.
    model = wr.Model("temp-helium", "opencode", "gemini-helium", "temp-helium", 2)
    run_argv = ["bash", "-c", wr.bare_command(model)]
    review_argv = ["bash", "-c", wr._opencode_review_command(model)]
    now = datetime.now(UTC)

    def admitted(remaining: int, active: int, *, limit: int = 20, per_job: int = 6,
                 free: float | None = None, windows: dict[str, float] | None = None,
                 worker: wr.Model = model, argv: list[str] | None = None) -> bool:
        monkeypatch.setattr(wr, "allowance", lambda name, _now: (remaining, limit, per_job))
        share = remaining / limit if free is None else free
        state = {worker.pool: wr.Pool(worker.pool, {"free": 1.0} if windows is None else windows,
                                      share, None, "live", {})}
        cmd = ["bash", "-c", wr.bare_command(worker)] if argv is None else argv
        return wr.admitted_worker_command(worker.key, None, cmd, state, active, model=worker)

    # Fresh daily-allowance pool (remaining == limit, so pool.free == min(windows)): allowance still caps concurrency.
    assert admitted(20, 0, per_job=10) and admitted(20, 1, per_job=10)
    assert not admitted(20, 2, per_job=10) and not admitted(20, 3, per_job=10)
    assert admitted(20, 2, per_job=6) and not admitted(20, 3, per_job=6)

    # Run needs a full per_job after reserving per_job per running worker; review needs 1 request.
    assert admitted(18, 0) and admitted(18, 2) and not admitted(18, 3)
    assert not admitted(1, 0) and not admitted(1, 1) and not admitted(0, 0)
    assert admitted(1, 0, argv=review_argv) and not admitted(1, 1, argv=review_argv)
    assert not admitted(0, 0, argv=review_argv)
    assert not admitted(13, 2) and admitted(13, 2, argv=review_argv)

    # rank and admission share the same daily-allowance rule for run vs review (including exhausted review).
    for remaining, kind, expected_eligible in ((1, "fix", False), (1, "review", True), (0, "review", False)):
        monkeypatch.setattr(wr, "allowance", lambda name, _now, rem=remaining: (rem, 20, 6))
        state = {model.pool: wr.Pool(model.pool, {"free": 1.0}, remaining / 20, None, "live", {})}
        eligible, _ = wr.rank(2, state, models=(model,), now=now, kind=kind, outcomes=[])
        assert bool(eligible) is expected_eligible
        cmd = review_argv if kind == "review" else run_argv
        assert wr.admitted_worker_command(model.key, None, cmd, state, 0, model=model) is expected_eligible

    # Inconsistent or damaged readings fail closed in both rank and admission.
    assert not admitted(18, 0, free=0.0) and not admitted(18, 0, free=0.01)
    assert not admitted(0, 0, free=1.0)
    assert not admitted(18, 0, windows={"5h": 1.0}) and not admitted(18, 0, windows={"free": 0.5})
    assert not admitted(18, 0, free=0.0, argv=review_argv)
    monkeypatch.setattr(wr, "allowance", lambda name, _now: (18, 20, 6))
    mismatch_state = {model.pool: wr.Pool(model.pool, {"free": 1.0}, 0.0, None, "live", {})}
    assert not wr.rank(2, mismatch_state, models=(model,), now=now, kind="fix", outcomes=[])[0]
    for bad in ((5, 0, 1), (25, 20, 6), (-1, 20, 6), (5, 20, 0), (True, 20, 6)):
        monkeypatch.setattr(wr, "allowance", lambda name, _now, val=bad: val)
        good_shape = {model.pool: wr.Pool(model.pool, {"free": 1.0}, 1.0, None, "live", {})}
        assert not wr.admitted_worker_command(model.key, None, run_argv, good_shape, model=model)
        assert not wr.rank(2, good_shape, models=(model,), now=now, kind="fix", outcomes=[])[0]

    # Only temp-* opencode pools may use the daily-allowance path.
    assert not admitted(18, 0, worker=wr.Model("temp-sub", "codex", "gpt-6-luna", "temp-helium", 1))
    custom = wr.Model("custom-paid", "opencode", "some-paid", "custom-paid", 2)
    assert not admitted(18, 0, worker=custom)
    assert not wr.is_worker_command(custom.key, None, ["bash", "-c", wr._opencode_review_command(custom)], model=custom)
    assert wr.is_worker_command(model.key, None, review_argv, model=model)
    assert not wr.is_worker_command(model.key, "override", review_argv, model=model)

    # No-allowance free pool: run stays admitted when pool.free == 1.0; mismatched free and review fail closed.
    monkeypatch.setattr(wr, "allowance", lambda name, _now: None)
    free_open = {model.pool: wr.Pool(model.pool, {"free": 1.0}, 1.0, None, "live", {})}
    unexplained = {model.pool: wr.Pool(model.pool, {"free": 1.0}, 0.9, None, "live", {})}
    assert wr.admitted_worker_command(model.key, None, run_argv, free_open, model=model)
    assert not wr.admitted_worker_command(model.key, None, review_argv, free_open, model=model)
    assert not wr.admitted_worker_command(model.key, None, run_argv, unexplained, model=model)


@pytest.mark.parametrize("label,hours", [
    ("5h", 1), ("5h", 100), ("weekly", 20), ("weekly", 100), ("argon-weekly", 20), ("argon-weekly", 100),
    ("monthly", 11), ("session", 1), ("prepaid-monthly", 1), ("paid-weekly", 1), ("overage_monthly", 1),
])
def test_a_pool_that_can_be_picked_can_also_start(label: str, hours: int) -> None:
    model = next(m for m in wr.MODELS if m.pool == "gemini")
    argv = ["bash", "-c", wr.bare_command(model)]
    for free in (0.0, 0.00035753334, 0.01, 0.033, 0.05, 0.06, 0.0999, 0.1, 0.2, 1.0):
        state = wr.Pool("gemini", {label: free}, free, None, "live",
                        {label: datetime.now(UTC) + timedelta(hours=hours)})
        assert wr.admitted_worker_command(model.key, None, argv, {"gemini": state}) is not wr.below_reserve(state)
    leftover = wr.Pool("gemini", {label: 0.033}, 0.033, None, "live",
                       {label: datetime.now(UTC) + timedelta(hours=hours)})
    assert wr.below_reserve(leftover) is not (label in ("weekly", "argon-weekly", "monthly") and hours < 24)


def test_naive_reset_datetime_fails_closed() -> None:
    model = next(m for m in wr.MODELS if m.pool == "gemini")
    argv = ["bash", "-c", wr.bare_command(model)]
    naive_pool = wr.Pool("gemini", {"weekly": 0.01}, 0.01, None, "live", {"weekly": datetime.now()})
    assert wr.below_reserve(naive_pool) is True
    assert wr.admitted_worker_command(model.key, None, argv, {"gemini": naive_pool}) is False


def test_worker_admission_checks_live_catalog_overrides(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("JARVISOS_CODEX_BIN", "/bin/true")
    monkeypatch.setattr(wr, "resolve_worker_catalog", lambda model: model.model + "-trusted")
    for kind in ("claude", "agy", "codex"):
        model = next(m for m in wr.MODELS if m.kind == kind)
        good = {model.pool: pool(model.pool, 0.5)}
        for exact, expected in ((model.model + "-trusted", True), (model.model + "-forged", False)):
            argv = ["bash", "-c", wr.bare_command(model, exact)]
            assert wr.admitted_worker_command(model.key, exact, argv, good) is expected
    model = next(m for m in wr.MODELS if m.kind == "copilot")
    exact = "unexpected-model"
    assert not wr.admitted_worker_command(model.key, exact,
                                          ["bash", "-c", wr.bare_command(model, exact)],
                                          {model.pool: pool(model.pool, 0.5)})
    monkeypatch.setattr(wr, "resolve_worker_catalog", lambda model: (_ for _ in ()).throw(OSError("offline")))
    claude = next(m for m in wr.MODELS if m.kind == "claude")
    assert not wr.admitted_worker_command(claude.key, "claimed",
                                          ["bash", "-c", wr.bare_command(claude, "claimed")],
                                          {claude.pool: pool(claude.pool, 0.5)})


@pytest.mark.parametrize("kind", ["copilot", "opencode"])
def test_catalog_pick_for_unversioned_worker_is_admittable(monkeypatch: pytest.MonkeyPatch, kind: str) -> None:
    model = (next(m for m in wr.MODELS if m.kind == "copilot") if kind == "copilot" else
             wr.Model("temp-zen", "opencode", "zen-free", "temp-zen", 1))
    monkeypatch.setattr(wr, "all_models", lambda outcomes=None: (model,))
    monkeypatch.setattr(wr, "rank", lambda *args, **kwargs: ([{
        "worker": model.key, "pool": model.pool, "model": model.model, "source": "live", "free": 0.5,
    }], []))
    monkeypatch.setattr(wr, "resolve_worker_catalog", lambda candidate: "incompatible-override")
    decision = wr.decide("low", "low", {model.pool: pool(model.pool, 0.5)}, model_resolver=lambda m: "override")
    assert decision["status"] == "ok"
    assert decision["model"] == model.model
    assert "--resolved-model" not in decision["command"]
    launch = shlex.split(decision["command"])
    argv = launch[launch.index("--") + 1:]
    assert wr.admitted_worker_command(model.key, None, argv,
                                      {model.pool: pool(model.pool, 0.5)}, model=model)
    assert not wr.admitted_worker_command(model.key, "override", ["bash", "-c", wr.bare_command(model)],
                                          {model.pool: pool(model.pool, 0.5)}, model=model)


def test_live_pool_parser_shape_passes_worker_admission() -> None:
    model = next(m for m in wr.MODELS if m.kind == "claude")
    now = datetime.now(UTC)
    parsed = wr.parse_claude({"status": "ok", "as_of": now.isoformat(),
                              "windows": [{"id": "session", "used_percent": 20},
                                          {"id": "weekly", "used_percent": 30}]}, now=now)
    assert parsed.windows == {"5h": 0.8, "weekly": 0.7}
    assert wr.admitted_worker_command(model.key, None, ["bash", "-c", wr.bare_command(model)],
                                      {"claude": parsed})


def test_gemini_parse_requires_both_enabled_buckets() -> None:
    good = {"command": {"data": {"groups": [{"buckets": [
        {"id": "gemini-weekly", "remaining_fraction": 0.98}, {"id": "gemini-5h", "remaining_fraction": 1}]},
        {"buckets": [{"id": "3p-weekly", "remaining_fraction": 0}]}]}}}
    parsed = wr.parse_gemini(good)
    assert parsed.free == pytest.approx(0.98) and parsed.windows == {"5h": 1.0, "weekly": pytest.approx(0.98)}
    only_weekly = {"buckets": [{"id": "gemini-weekly", "remaining_fraction": 0.9}]}
    assert wr.parse_gemini(only_weekly).free is None
    disabled = {"buckets": [{"id": "gemini-weekly", "remaining_fraction": 0.9},
                            {"id": "gemini-5h", "remaining_fraction": 1, "disabled": True}]}
    assert wr.parse_gemini(disabled) == wr.Pool("gemini", {}, None, "5h_disabled")
    bad = {"buckets": [{"id": "gemini-weekly", "remaining_fraction": 1.5}, {"id": "gemini-5h", "remaining_fraction": 1}]}
    assert wr.parse_gemini(bad).reason == "invalid_reading"
    assert wr.parse_gemini(None).free is None


def test_codex_parse_uses_primary_as_5h_and_secondary_as_weekly() -> None:
    parsed = wr.parse_codex({"primary": {"usedPercent": 10}, "secondary": {"usedPercent": 40}})
    assert parsed.windows == {"5h": pytest.approx(0.9), "weekly": pytest.approx(0.6)} and parsed.free == pytest.approx(0.6)
    assert wr.parse_codex({"primary": {"usedPercent": 5}}).free == pytest.approx(0.95)
    for broken in (None, {}, {"primary": {"usedPercent": "x"}}, {"primary": {"usedPercent": 120}},
                   {"primary": {"usedPercent": 1}, "secondary": "bad"}):
        assert wr.parse_codex(broken).free is None


def test_summary_line_formatting() -> None:
    line = wr.summary_line(pools(codex=pool("codex", 1.0, 0.95), gemini=pool("gemini", 1.0, 0.99)))
    assert line.startswith("worker quota: codex 95% free (5h 100%) · gemini 99% free (5h 100%) · copilot unavailable "
                           "(no_reading) · claude 60% free (5h 60%) · argon unavailable (no_reading) · agy3p unavailable "
                           "(no_reading) — effort by task tier, gemini first, then quota expiring unused; tiers: luna t1, ")
    assert "helium-high t3, argon-high t3, agy-sonnet t3, agy-opus t3, sol t3" in line
    degraded = wr.summary_line(pools(codex=pool("codex", 0.04), gemini=wr.unreadable("gemini", "timeout")))
    assert "codex 4% free (5h 4%) [below reserve]" in degraded and "gemini unavailable (timeout)" in degraded
    assert "\n" not in line


def test_read_pools_survives_a_raising_and_a_hanging_reader() -> None:
    def broken() -> Any:
        raise RuntimeError("boom")

    def hanging() -> Any:
        time.sleep(30)

    started = time.monotonic()
    result = wr.read_pools({"codex": broken, "gemini": hanging}, timeout=0.3)
    assert time.monotonic() - started < 5
    assert result["codex"].reason == "reader_error" and result["gemini"].reason == "timeout"
    assert all(p.free is None for p in result.values())


def test_cached_summary_caches_and_never_raises() -> None:
    calls: list[int] = []
    now = {"t": 1000.0}

    def read() -> Any:
        calls.append(1)
        return pools()

    wr._cache.update(at=None, line=None, ttl=0.0)
    first = wr.cached_summary(clock=lambda: now["t"], read=read)
    now["t"] += 600
    assert wr.cached_summary(clock=lambda: now["t"], read=read) == first and len(calls) == 1
    now["t"] += 400  # past 15 minutes
    wr.cached_summary(clock=lambda: now["t"], read=read)
    assert len(calls) == 2

    def explode() -> Any:
        raise OSError("no agy")

    wr._cache.update(at=None, line=None, ttl=0.0)
    assert wr.cached_summary(clock=lambda: now["t"], read=explode) == "worker quota: unreadable"
    now["t"] += 61  # a failed reading is retried after a minute, not 15
    assert wr.cached_summary(clock=lambda: now["t"], read=read).startswith("worker quota: codex")
    wr._cache.update(at=None, line=None, ttl=0.0)


def test_cli_pick_prints_and_exits(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
                                   tmp_path: Path) -> None:
    monkeypatch.setattr(wr, "read_pools", lambda: pools(gemini=pool("gemini", 0.0)))
    nothing = ["--quota-file", str(tmp_path / "none.json")]
    assert wr.main(["pick", "--difficulty", "medium", "--risk", "low", *nothing]) == 0
    out = capsys.readouterr().out
    assert "worker: terra" in out and "review: tests_only" in out and "alternatives: sol" in out and "sonnet (claude 60% free)" in out
    assert "note:" not in out
    assert wr.main(["pick", "--difficulty", "low", "--risk", "high", "--json", *nothing]) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["worker"] == "sol" and data["source"] == "live" and data["required_tier"] == 3 and data["review"] == "coordinator_full_diff_review"


def test_cli_pick_exits_three_when_no_worker(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
                                             tmp_path: Path) -> None:
    monkeypatch.setattr(wr, "read_pools", lambda: {"codex": wr.unreadable("codex", "timeout"), "gemini": pool("gemini", 0.0)})
    nothing = ["--quota-file", str(tmp_path / "none.json")]
    assert wr.main(["pick", "--difficulty", "high", "--risk", "high", *nothing]) == wr.NO_WORKER_EXIT == 3
    assert "no_worker" in capsys.readouterr().out
    assert wr.main(["pick", "--difficulty", "high", "--risk", "high", "--json", *nothing]) == 3
    assert json.loads(capsys.readouterr().out)["reason"] == "no_worker"


def test_cli_rejects_unknown_levels_and_summary_never_fails(monkeypatch: pytest.MonkeyPatch,
                                                            capsys: pytest.CaptureFixture[str], tmp_path: Path) -> None:
    with pytest.raises(SystemExit) as exit_info:
        wr.main(["pick", "--difficulty", "extreme", "--risk", "low"])
    assert exit_info.value.code == 2
    capsys.readouterr()
    wr._cache.update(at=None, line=None, ttl=0.0)
    monkeypatch.setattr(wr, "read_pools", lambda: pools())
    assert wr.main(["summary", "--quota-file", str(tmp_path / "none.json")]) == 0
    assert capsys.readouterr().out.startswith("worker quota: codex 95% free")
    wr._cache.update(at=None, line=None, ttl=0.0)


# ---------------------------------------------------------------------------
# Supervisor snapshot (the sandbox fallback)

NOW = datetime(2026, 11, 2, 12, 0, tzinfo=UTC)


def snapshot_file(path: Path, *, age_s: float = 60, codex: tuple[float, float] = (1.0, 0.80), schema: str = wr.SNAPSHOT_SCHEMA) -> Path:
    at = wr._iso(NOW - timedelta(seconds=age_s))
    path.write_text(json.dumps({"schema": schema, "as_of": at, "pools": {
        "codex": {"as_of": at, "windows": {"5h": codex[0], "weekly": codex[1]}}}}))
    return path


def test_snapshot_is_written_on_a_successful_reading_only(tmp_path: Path) -> None:
    target = tmp_path / ".agent-relay" / "worker-quota.json"
    wr._cache.update(at=None, line=None, ttl=0.0)
    wr.cached_summary(read=lambda: pools(codex=pool("codex", 1.0, 0.95)), snapshot_file=target)
    data = json.loads(target.read_text())
    assert data["schema"] == wr.SNAPSHOT_SCHEMA and wr._parse_ts(data["as_of"]) is not None
    assert data["pools"]["codex"]["windows"] == {"5h": 1.0, "weekly": 0.95}
    assert set(data["pools"]) == {"codex", "gemini", "claude"} and wr._parse_ts(data["pools"]["gemini"]["as_of"]) is not None
    assert not [p for p in target.parent.iterdir() if p != target]  # atomic: no temp file left behind

    before = target.read_text()
    wr._cache.update(at=None, line=None, ttl=0.0)
    wr.cached_summary(read=lambda: {n: wr.unreadable(n, "timeout") for n in ("codex", "gemini")}, snapshot_file=target)
    assert target.read_text() == before  # an all-unreadable reading never touches the last good snapshot

    def explode() -> Any:
        raise OSError("no agy")

    wr._cache.update(at=None, line=None, ttl=0.0)
    assert wr.cached_summary(read=explode, snapshot_file=target) == "worker quota: unreadable"
    assert target.read_text() == before
    fresh = tmp_path / "never.json"
    wr._cache.update(at=None, line=None, ttl=0.0)
    wr.cached_summary(read=explode, snapshot_file=fresh)
    assert not fresh.exists()
    wr._cache.update(at=None, line=None, ttl=0.0)


def test_partial_reading_keeps_the_other_pools_older_entry(tmp_path: Path) -> None:
    target = snapshot_file(tmp_path / "q.json", age_s=600)
    assert wr.write_snapshot(target, {"codex": wr.unreadable("codex", "timeout"), "gemini": pool("gemini", 0.9)}, NOW)
    data = json.loads(target.read_text())
    assert data["pools"]["gemini"]["as_of"] == wr._iso(NOW)
    assert data["pools"]["codex"]["as_of"] == wr._iso(NOW - timedelta(seconds=600))  # not refreshed by a failure
    assert not wr.write_snapshot(target, {"codex": wr.Pool("codex", {"5h": 1.0}, 1.0, None, "snapshot")}, NOW)  # never re-snapshot a snapshot


def test_fresh_snapshot_is_the_fallback_for_an_unreadable_pool(tmp_path: Path) -> None:
    live = {"codex": wr.unreadable("codex", "timeout"), "gemini": pool("gemini", 0.0)}
    resolved = wr.apply_snapshot(live, wr.load_snapshot([snapshot_file(tmp_path / "q.json", age_s=1799)]), NOW)
    assert resolved["codex"].source == "snapshot" and resolved["codex"].free == pytest.approx(0.80)
    assert resolved["gemini"].source == "live"
    decision = wr.decide("medium", "low", resolved)
    assert decision["worker"] == "terra" and decision["source"] == "snapshot"
    assert "[snapshot]" in wr.summary_line(resolved)


def test_stale_missing_or_malformed_snapshot_is_ignored(tmp_path: Path) -> None:
    live = {"codex": wr.unreadable("codex", "timeout"), "gemini": pool("gemini", 0.0)}
    for case in (snapshot_file(tmp_path / "old.json", age_s=1801), snapshot_file(tmp_path / "future.json", age_s=-3600),
                 snapshot_file(tmp_path / "schema.json", schema="other.v9"), tmp_path / "missing.json"):
        assert wr.apply_snapshot(live, wr.load_snapshot([case]), NOW)["codex"].free is None
    (tmp_path / "junk.json").write_text("{not json")
    (tmp_path / "bad.json").write_text(json.dumps({"schema": wr.SNAPSHOT_SCHEMA, "pools": {
        "codex": {"as_of": wr._iso(NOW), "windows": {"5h": 7}}}}))
    assert wr.load_snapshot([tmp_path / "junk.json", tmp_path / "bad.json"]) == {}
    assert wr.decide("medium", "low", wr.apply_snapshot(live, {}, NOW))["status"] == "no_worker"  # fail-closed as before


def test_live_reading_wins_over_the_snapshot_and_disabled_never_falls_back(tmp_path: Path) -> None:
    snap = wr.load_snapshot([snapshot_file(tmp_path / "q.json", codex=(1.0, 1.0))])
    live = {"codex": pool("codex", 0.4), "gemini": pool("gemini", 0.99)}
    resolved = wr.apply_snapshot(live, snap, NOW)
    assert resolved["codex"].free == pytest.approx(0.4) and resolved["codex"].source == "live"
    disabled = {"codex": wr.Pool("codex", {}, None, "5h_disabled"), "gemini": pool("gemini", 0.99)}
    assert wr.apply_snapshot(disabled, snap, NOW)["codex"].free is None


def test_resolve_pools_reads_live_first_and_cli_marks_the_snapshot_source(
        monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path) -> None:
    fresh = wr._iso(datetime.now(UTC))
    quota = tmp_path / "q.json"
    quota.write_text(json.dumps({"schema": wr.SNAPSHOT_SCHEMA, "as_of": fresh, "pools": {
        "codex": {"as_of": fresh, "windows": {"5h": 1.0, "weekly": 0.7}}}}))
    monkeypatch.setattr(wr, "read_pools", lambda: {"codex": wr.unreadable("codex", "timeout"), "gemini": pool("gemini", 0.0)})
    assert wr.main(["pick", "--difficulty", "medium", "--risk", "low", "--json", "--quota-file", str(quota)]) == 3
    data = json.loads(capsys.readouterr().out)
    assert data["worker"] == "terra" and data["source"] == "snapshot"
    assert data["status"] == "snapshot_only" and data["command"] is None
    assert {a["worker"]: a["source"] for a in data["alternatives"]} == {"sol": "snapshot"}
    assert wr.main(["pick", "--difficulty", "medium", "--risk", "low", "--quota-file", str(quota)]) == 3
    rendered = capsys.readouterr().out
    assert "diagnostic only" in rendered and "launch:" not in rendered
    monkeypatch.setattr(wr, "read_pools", lambda: pools(codex=pool("codex", 0.5)))  # live now readable: it wins
    assert wr.main(["pick", "--difficulty", "medium", "--risk", "low", "--json", "--quota-file", str(quota)]) == 0
    assert json.loads(capsys.readouterr().out)["source"] == "live"
    wr._cache.update(at=None, line=None, ttl=0.0)


# ---------------------------------------------------------------------------
# Claude Code workers (haiku, sonnet) on the coordinator's own pool

LOW_CODEX_GEMINI = {"codex": pool("codex", 0.04), "gemini": pool("gemini", 0.04)}


def test_gemini_first_then_quota_expiring_unused_at_equal_surplus() -> None:
    low = wr.decide("low", "low", pools(claude=pool("claude", 1.0), gemini=pool("gemini", 0.2)))
    assert low["worker"] == "helium-low"  # the gemini family first, whatever the headroom elsewhere
    # no fixed claude-last order: with equal (unknown) resets, more free room ranks first
    assert [a["worker"] for a in low["alternatives"]][:2] == ["haiku", "luna"]
    now = datetime.now(UTC)
    soon = wr.Pool("claude", {"5h": 0.9, "weekly": 0.4}, 0.4, resets={"weekly": now + timedelta(hours=6)})
    later = wr.Pool("codex", {"5h": 0.9, "weekly": 0.7}, 0.7, resets={"weekly": now + timedelta(days=6)})
    high = wr.decide("high", "low", pools(claude=soon, codex=later, gemini=pool("gemini", 0.0)))
    assert [high["worker"], high["alternatives"][0]["worker"]] == ["sonnet", "sol"]  # 40% in 6 h beats 70% in 6 d
    assert high["claude_pool_low"] is False


def test_claude_worker_is_chosen_when_the_cheaper_pools_are_below_reserve() -> None:
    low = wr.decide("low", "low", pools(claude=pool("claude", 0.8), **LOW_CODEX_GEMINI))
    assert low["worker"] == "haiku" and low["pool"] == "claude" and low["claude_pool_low"] is False
    medium = wr.decide("medium", "low", pools(claude=pool("claude", 0.8), **LOW_CODEX_GEMINI))
    assert medium["worker"] == "sonnet" and 'cd "$WORKTREE" && CLAUDE_CODE_EFFORT_LEVEL=high claude -p --model claude-sonnet-5-6' in medium["command"]
    assert wr.decide("high", "low", pools(claude=pool("claude", 0.8), **LOW_CODEX_GEMINI))["worker"] == "sonnet"  # tier 3 since Sonnet 5.6


def test_claude_pool_is_not_skipped_at_forty_percent_but_carries_a_low_pool_note(capsys: pytest.CaptureFixture[str]) -> None:
    state = pools(claude=pool("claude", 0.35), **LOW_CODEX_GEMINI)
    decision = wr.decide("medium", "low", state)
    assert decision["worker"] == "sonnet" and decision["claude_pool_low"] is True
    assert decision["note"].startswith("claude_pool_low — keep worker task small")
    assert "prefer waiting for a cheaper pool reset if the task is not urgent" in decision["note"]
    assert "note: claude_pool_low" in wr.render(decision)
    assert wr.decide("medium", "low", pools(claude=pool("claude", 0.40), **LOW_CODEX_GEMINI))["claude_pool_low"] is False
    # the note rides on the chosen Claude worker only
    assert wr.decide("medium", "low", pools(claude=pool("claude", 0.35), gemini=pool("gemini", 0.9)))["claude_pool_low"] is False


def test_claude_pool_is_skipped_below_three_percent() -> None:
    state = pools(claude=pool("claude", 0.029), **LOW_CODEX_GEMINI)
    decision = wr.decide("low", "low", state)
    assert decision["status"] == "no_worker"
    assert {s["worker"]: s["skipped"] for s in decision["skipped"]}["haiku"] == "below_reserve"
    assert wr.decide("low", "low", pools(claude=pool("claude", 0.03), **LOW_CODEX_GEMINI))["worker"] == "haiku"
    assert "claude 3% free" in wr.summary_line(pools(claude=pool("claude", 0.03)))
    assert "[below reserve]" in wr.summary_line(pools(claude=pool("claude", 0.02)))
    assert "[below reserve]" not in wr.summary_line(pools(claude=pool("claude", 0.30)))  # 30% is above the claude reserve


def entry(as_of: Any, **extra: Any) -> dict[str, Any]:
    return {"agent_key": "claude", "status": "ok", "as_of": as_of, "windows": [
        {"id": "session", "used_percent": 20.0}, {"id": "weekly", "used_percent": 45.0}], **extra}


def test_claude_reading_must_be_fresh_and_ok_or_the_pool_is_unreadable() -> None:
    fresh = wr.parse_claude(entry(wr._iso(NOW - timedelta(minutes=14))), NOW)
    assert fresh.windows == {"5h": pytest.approx(0.8), "weekly": pytest.approx(0.55)} and fresh.free == pytest.approx(0.55)
    assert wr.parse_claude(entry("2026-11-02T11:59:30.250Z"), NOW).free is not None  # ms and Z are accepted
    assert wr.parse_claude(entry("2026-11-02T12:00:00+00:00"), NOW).free is not None
    stale = wr.parse_claude(entry(wr._iso(NOW - timedelta(minutes=16))), NOW)
    assert stale.free is None and stale.reason == "stale"
    assert wr.parse_claude(entry(wr._iso(NOW + timedelta(minutes=16))), NOW).reason == "stale"
    expired = wr.parse_claude({"agent_key": "claude", "status": "unavailable", "windows": [], "as_of": None,
                               "reason": "Claude Code session expired. Sign in with `claude`."}, NOW)
    assert expired.free is None and expired.reason == "unavailable"
    for broken in (None, "x", entry(None), entry("not a time"), {**entry(wr._iso(NOW)), "windows": []},
                   {**entry(wr._iso(NOW)), "windows": [{"id": "session", "used_percent": "20"}]},
                   {**entry(wr._iso(NOW)), "windows": [{"id": "session", "used_percent": 101}]}):
        assert wr.parse_claude(broken, NOW).free is None


def test_stale_claude_reading_fails_closed_in_the_decision() -> None:
    stale = wr.parse_claude(entry(wr._iso(NOW - timedelta(hours=1))), NOW)
    decision = wr.decide("medium", "low", pools(claude=stale, **LOW_CODEX_GEMINI))
    assert decision["status"] == "no_worker"
    assert {s["worker"]: s["skipped"] for s in decision["skipped"]}["sonnet"] == "stale"


def test_read_claude_uses_the_relay_limits_source(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    stamp = wr._iso(datetime.now(UTC))
    document = {"command": "limits", "agents": [{"agent_key": "codex", "status": "ok", "windows": []},
                                                 entry(stamp)]}
    fake = tmp_path / "agent-relay"
    fake.write_text("#!/bin/sh\n[ \"$1 $2\" = '--json limits' ] || exit 9\ncat <<'EOF'\n"
                    + json.dumps(document) + "\nEOF\n")
    fake.chmod(0o755)
    monkeypatch.setenv("JARVISOS_AGENT_RELAY_BIN", str(fake))
    reading = wr.read_claude()
    assert reading.free == pytest.approx(0.55) and reading.source == "live"
    fake.write_text("#!/bin/sh\necho '{\"agents\": []}'\n")
    assert wr.read_claude().free is None
    monkeypatch.setenv("JARVISOS_AGENT_RELAY_BIN", str(tmp_path / "missing"))
    assert wr.read_claude().free is None


def test_read_gemini_reads_quota_and_waits_longer_than_other_readers(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    document = {"status": "SUCCESS", "command": {"data": {"groups": [{"buckets": [
        {"id": "gemini-weekly", "remaining_fraction": 0.98}, {"id": "gemini-5h", "remaining_fraction": 1}]},
        {"buckets": [{"id": "3p-weekly", "remaining_fraction": 0}]}]}}}
    fake = tmp_path / "agy"
    fake.write_text("#!/bin/sh\n[ \"$1 $2 $3 $4\" = '-p /quota --output-format json' ] || exit 9\ncat <<'EOF'\n"
                    + json.dumps(document) + "\nEOF\n")
    fake.chmod(0o755)
    monkeypatch.setenv("JARVISOS_AGY_BIN", str(fake))
    reading = wr.read_gemini()
    assert reading.free == pytest.approx(0.98) and reading.windows == {"5h": 1.0, "weekly": 0.98}
    assert reading.source == "live"

    fake.write_text("#!/bin/sh\nsleep 0.5\ncat <<'EOF'\n" + json.dumps(document) + "\nEOF\n")
    fake.chmod(0o755)
    monkeypatch.setattr(wr, "READ_TIMEOUT", 0.2)
    monkeypatch.setattr(wr, "AGY_READ_TIMEOUT", 3)
    assert wr.read_gemini().free == pytest.approx(0.98)


@pytest.mark.parametrize("sleep_after_auth", [False, True])
def test_read_gemini_reports_auth_required(monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
                                           sleep_after_auth: bool) -> None:
    fake = tmp_path / "agy"
    suffix = "sleep 2\n" if sleep_after_auth else "exit 1\n"
    fake.write_text("#!/bin/sh\necho 'Authentication required. Please visit the URL to log in:'\n" + suffix)
    fake.chmod(0o755)
    monkeypatch.setenv("JARVISOS_AGY_BIN", str(fake))
    if sleep_after_auth:
        monkeypatch.setattr(wr, "AGY_READ_TIMEOUT", 0.3)
    assert wr.read_gemini().reason == "auth_required"


def test_total_timeout_covers_agy_reader() -> None:
    assert wr.TOTAL_TIMEOUT > wr.AGY_READ_TIMEOUT


def test_read_gemini_reuses_prepare_login_and_reports_conflict(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    target = tmp_path / ".local/share/jarvisos-sandbox/state/agy-home"
    target.mkdir(parents=True)
    document = {"status": "SUCCESS", "command": {"data": {"groups": [{"buckets": [
        {"id": "gemini-weekly", "remaining_fraction": 0.98}, {"id": "gemini-5h", "remaining_fraction": 1}]}]}}}
    fake = tmp_path / "agy"
    fake.write_text("#!/bin/sh\ncat <<'EOF'\n" + json.dumps(document) + "\nEOF\n")
    fake.chmod(0o755)
    monkeypatch.setenv("JARVISOS_AGY_BIN", str(fake))

    monkeypatch.setattr(wr.relay_argon, "sandbox", lambda: True)
    reading = wr.read_gemini()
    assert (tmp_path / ".gemini").is_symlink()
    assert (tmp_path / ".gemini").resolve() == target.resolve()
    assert reading.free == pytest.approx(0.98) and reading.windows == {"5h": 1.0, "weekly": 0.98}

    (tmp_path / ".gemini").unlink()
    (tmp_path / ".gemini").mkdir()
    assert wr.read_gemini().reason == "login_path_conflict"

    monkeypatch.setattr(wr.relay_argon, "sandbox", lambda: False)
    assert wr.read_gemini().free == pytest.approx(0.98)


def test_copilot_parse_entitlement_and_overage_boundaries() -> None:
    def reading(**premium: Any) -> dict[str, Any]:
        return {"cli_enabled": True, "quota_snapshots": {"premium_interactions": premium}}

    assert wr.parse_copilot(None).reason == "no_reading"
    assert wr.parse_copilot({"cli_enabled": False}).reason == "cli_disabled"
    assert wr.parse_copilot({"cli_enabled": True}).reason == "bucket_missing"
    assert wr.parse_copilot(reading(has_quota=False, entitlement=0)).reason == "no_entitlement"
    assert wr.parse_copilot(reading(has_quota=False, entitlement=100)).free == 0
    assert wr.parse_copilot(reading(unlimited=True)).free == 1
    assert wr.parse_copilot(reading(has_quota=True, percent_remaining=75)).windows == {"monthly": 0.75}
    assert wr.parse_copilot(reading(has_quota=True, percent_remaining=0, overage_permitted=True)).free == 0
    assert wr.parse_copilot(reading(has_quota=True, percent_remaining=50, remaining=0,
                                    overage_permitted=True)).free == 0
    for bad in (True, -1, 101, "50", float("nan")):
        assert wr.parse_copilot(reading(has_quota=True, percent_remaining=bad)).reason == "invalid_reading"


def test_copilot_routing_priority_and_fourth_column() -> None:
    available = pools(copilot=wr.Pool("copilot", {"monthly": 0.8}, 0.8))
    assert wr.decide("low", "low", available)["worker"] == "helium-low"
    available["gemini"] = wr.Pool("gemini", {"5h": 0.04, "weekly": 0.04}, 0.04)
    available["codex"] = wr.Pool("codex", {"5h": 0.6, "weekly": 0.6}, 0.6)
    assert wr.decide("low", "low", available)["worker"] == "copilot-auto"  # most free room among unknown resets
    assert wr.decide("medium", "low", available)["worker"] == "terra"
    assert wr.bare_command(next(m for m in wr.MODELS if m.key == "copilot-auto")) == (
        'python3 scripts/copilot_worker.py run --task-file "$TASK_FILE" '
        '--worktree "$WORKTREE" --model copilot-auto')
    assert "copilot 80% free" in wr.summary_line(available)
    available["copilot"] = wr.Pool("copilot", {"monthly": 0.04}, 0.04)
    assert wr.decide("medium", "low", available)["worker"] == "terra"


def test_copilot_monthly_reset_from_entitlement_or_next_month() -> None:
    premium = {"has_quota": True, "percent_remaining": 70}
    real = {"cli_enabled": True, "quota_reset_date": "2026-12-01", "quota_reset_date_utc": "2026-12-01T00:00:00.000Z",
            "quota_snapshots": {"premium_interactions": premium}}
    now = datetime(2026, 11, 16, 12, 0, tzinfo=UTC)
    assert wr.parse_copilot(real, now).resets["monthly"] == datetime(2026, 12, 1, tzinfo=UTC)
    for bad in (None, "not a date"):
        missing = {**real, "quota_reset_date_utc": bad}
        assert wr.parse_copilot(missing, now).resets["monthly"] == datetime(2026, 12, 1, tzinfo=UTC)
    december = datetime(2026, 12, 31, 23, 0, tzinfo=UTC)
    assert wr.parse_copilot({**real, "quota_reset_date_utc": None}, december).resets["monthly"] == datetime(
        2027, 1, 1, tzinfo=UTC)


def test_monthly_pool_behind_pace_wins_among_qualifying_workers() -> None:
    now = datetime(2026, 11, 16, 12, 0, tzinfo=UTC)  # 15.5 of 30 days elapsed

    def copilot(free: float) -> Any:
        reading = {"cli_enabled": True, "quota_reset_date_utc": "2026-12-01T00:00:00.000Z",
                   "quota_snapshots": {"premium_interactions": {"has_quota": True, "percent_remaining": free * 100}}}
        return wr.parse_copilot(reading, now)

    behind = pools(copilot=copilot(0.70))
    eligible, _ = wr.rank(1, behind, now=now)
    assert eligible[0]["worker"] == "copilot-auto"
    assert eligible[0]["pacing"] == "behind_pace"
    decision = wr.decide("low", "low", behind, now=now)
    assert decision["worker"] == "copilot-auto" and decision["pacing"] == "behind_pace"
    assert "pacing:" in wr.render(decision)

    ahead = pools(copilot=copilot(0.30))
    eligible, _ = wr.rank(1, ahead, now=now)
    assert eligible[0]["worker"] == "helium-low"
    assert all("pacing" not in e for e in eligible)
    assert "pacing" not in wr.decide("low", "low", ahead, now=now)

    eligible, _ = wr.rank(2, behind, now=now)  # no Copilot model qualifies at tier 2
    assert "copilot-auto" not in [e["worker"] for e in eligible]
    assert eligible[0]["worker"] == wr.rank(2, ahead, now=now)[0][0]["worker"]
    assert "pacing" not in eligible[0]


def test_read_copilot_uses_dedicated_token_and_fails_closed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    script = tmp_path / "gh"
    script.write_text("#!/usr/bin/env python3\nimport json, os\n"
                      "assert os.environ.get('GH_TOKEN') == 'dedicated'\n"
                      "print(json.dumps({'cli_enabled': True, 'quota_snapshots': {'premium_interactions': "
                      "{'has_quota': True, 'percent_remaining': 80}}}))\n")
    script.chmod(0o755)
    monkeypatch.setenv("JARVISOS_GH_BIN", str(script))
    monkeypatch.setenv("JARVISOS_COPILOT_GH_TOKEN", "dedicated")
    monkeypatch.setenv("GH_TOKEN", "coordinator")
    copilot = tmp_path / "copilot"
    copilot.write_text("#!/bin/sh\nexit 0\n")
    copilot.chmod(0o755)
    monkeypatch.setenv("JARVISOS_COPILOT_BIN", str(copilot))
    assert wr.read_copilot().free == 0.8
    monkeypatch.delenv("JARVISOS_COPILOT_BIN")
    monkeypatch.setattr(wr, "_host_which", lambda name: None)
    assert wr.read_copilot().reason == "copilot_missing"
    at = datetime.now(UTC)
    live = {"copilot": wr.unreadable("copilot", "copilot_missing")}
    assert wr.apply_snapshot(live, {"copilot": (at, {"monthly": 1.0})}, at)["copilot"].free is None


def test_read_copilot_requires_worker_auth_even_with_coordinator_gh(tmp_path: Path,
                                                                    monkeypatch: pytest.MonkeyPatch) -> None:
    script = tmp_path / "gh"
    script.write_text("#!/usr/bin/env python3\nimport json\n"
                      "print(json.dumps({'cli_enabled': True, 'quota_snapshots': {'premium_interactions': "
                      "{'has_quota': True, 'percent_remaining': 80}}}))\n")
    script.chmod(0o755)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("JARVISOS_GH_BIN", str(script))
    monkeypatch.setenv("GH_TOKEN", "coordinator")
    monkeypatch.delenv("JARVISOS_COPILOT_GH_TOKEN", raising=False)
    monkeypatch.delenv("COPILOT_GITHUB_TOKEN", raising=False)
    assert wr.read_copilot().reason == "auth_missing"


def test_read_claude_cached_and_stale_refresh(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("JARVISOS_AGENT_RELAY_BIN", "relay")
    now = datetime.now(UTC)
    calls: list[list[str]] = []
    documents = [{"agents": [entry(wr._iso(now))]}]
    def run(args: list[str], **_kwargs: Any) -> Any:
        calls.append(args)
        return subprocess.CompletedProcess(args, 0, json.dumps(documents[min(len(calls) - 1, len(documents) - 1)]), "")
    monkeypatch.setattr(wr.subprocess, "run", run)
    assert wr.read_claude().free is not None and len(calls) == 1
    calls.clear()
    documents[:] = [{"agents": [entry(wr._iso(now - timedelta(hours=1)))]}, {"agents": [entry(wr._iso(now))]}]
    assert wr.read_claude().free is not None and calls[1][-1] == "--refresh"
    calls.clear()
    documents[1] = {"agents": []}
    assert wr.read_claude().free is None and len(calls) == 2


# ---------------------------------------------------------------------------
# Spec 255: every agy pool, use it or lose it, review by another family

AGY_DOC = {"status": "SUCCESS", "command": {"data": {"groups": [{"buckets": [
    {"id": "gemini-5h", "remaining_fraction": 0.9}, {"id": "gemini-weekly", "remaining_fraction": 0.8},
    {"id": "gemini-argon-wtu-weekly", "remaining_fraction": 0.0, "reset_time": "2030-01-01T00:00:00Z"},
    {"id": "3p-5h", "remaining_fraction": 0.7}, {"id": "3p-weekly", "remaining_fraction": 0.5}]}]}}}


def test_one_agy_reading_feeds_gemini_argon_and_3p_pools(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[int] = []
    monkeypatch.setattr(wr, "read_agy_document", lambda: calls.append(1) or AGY_DOC)
    result = wr.read_pools({name: wr.READERS[name] for name in ("gemini", "argon", "agy3p")})
    assert len(calls) == 1
    assert result["gemini"].free == pytest.approx(0.8)
    assert result["argon"].windows["argon-weekly"] == 0.0
    assert result["argon"].resets["argon-weekly"] == datetime(2030, 1, 1, tzinfo=UTC)
    assert result["agy3p"].free == pytest.approx(0.5)
    monkeypatch.setattr(wr, "read_agy_document", lambda: "auth_required")
    assert wr.read_pools({"argon": wr.READERS["argon"]})["argon"].reason == "auth_required"


def test_claude_codex_and_argon_out_still_route_every_tier() -> None:
    out = wr.Pool("argon", {"5h": 0.9, "weekly": 0.8, "argon-weekly": 0.0}, 0.0)
    state = pools(claude=pool("claude", 0.0), codex=pool("codex", 0.0), argon=out)
    assert wr.decide("low", "low", state)["worker"] == "helium-low"
    assert wr.decide("medium", "medium", state)["worker"] == "helium-medium"
    assert wr.decide("medium", "high", state)["worker"] == "helium-high"
    only_3p = {**state, "gemini": pool("gemini", 0.0), "agy3p": pool("agy3p", 0.6)}
    assert wr.decide("medium", "high", only_3p)["worker"] in ("agy-sonnet", "agy-opus")
    only_argon = {**state, "gemini": pool("gemini", 0.6), "argon": pool("argon", 0.6)}
    high = wr.decide("high", "high", only_argon)
    assert high["worker"] == "helium-high" and [a["worker"] for a in high["alternatives"]][:1] == ["argon-high"]
    assert "--model argon-high" in wr.bare_command(next(m for m in wr.MODELS if m.key == "argon-high"))


def test_window_resetting_within_a_day_may_be_spent_down() -> None:
    now = datetime(2030, 1, 1, tzinfo=UTC)
    soon = wr.Pool("codex", {"5h": 0.9, "weekly": 0.02}, 0.02, resets={"weekly": now + timedelta(hours=20)})
    far = wr.Pool("codex", {"5h": 0.9, "weekly": 0.04}, 0.04, resets={"weekly": now + timedelta(days=5)})
    empty = wr.Pool("codex", {"5h": 0.9, "weekly": 0.0}, 0.0, resets={"weekly": now + timedelta(hours=2)})
    assert not wr.below_reserve(soon, now) and wr.below_reserve(far, now) and wr.below_reserve(empty, now)
    assert wr.expiry_score(soon, now) > wr.expiry_score(far, now)


def test_review_of_prefers_another_family_but_never_blocks() -> None:
    state = pools(agy3p=pool("agy3p", 0.6))
    assert wr.decide("medium", "high", state)["worker"] == "helium-high"
    review = wr.decide("medium", "high", state, review_of="gemini")
    assert review["status"] == "ok" and wr.family(next(m for m in wr.MODELS if m.key == review["worker"])) != "gemini"
    gemini_only = pools(codex=pool("codex", 0.0), claude=pool("claude", 0.0), argon=pool("argon", 0.6))
    fallback = wr.decide("medium", "high", gemini_only, review_of="gemini")
    assert fallback["status"] == "ok" and fallback["worker"] in ("helium-high", "argon-high")
    assert wr.build_parser().parse_args(["pick", "--difficulty", "low", "--risk", "low", "--review-of", "claude"]).review_of == "claude"


# ---------------------------------------------------------------------------
# Spec 256: worker outcomes, escalation, measured adequacy and report


def test_spec_256_criterion_1_record_validation_and_append(tmp_path: Path) -> None:
    rf = tmp_path / "worker-outcomes.jsonl"
    entry = wr.record(task="255-review", kind="review", worker="helium-medium", tier=2,
                      ci_first_pass="pass", findings="0,1,0,0", rework_rounds=1,
                      escalated=False, salvage="salvaged", failure="none", coordinator_tokens=120,
                      record_file=rf)
    assert rf.is_file()
    lines = [json.loads(line) for line in rf.read_text(encoding="utf-8").strip().splitlines()]
    assert len(lines) == 1 and lines[0] == entry
    assert lines[0]["task"] == "255-review"
    assert lines[0]["kind"] == "review"
    assert lines[0]["worker"] == "helium-medium"
    assert lines[0]["model"] == "gemini-helium-medium"
    assert lines[0]["tier"] == 2
    assert lines[0]["ci_first_pass"] == "pass"
    assert lines[0]["findings"] == {"P0": 0, "P1": 1, "P2": 0, "P3": 0}
    assert lines[0]["rework_rounds"] == 1
    assert lines[0]["escalated"] is False
    assert lines[0]["salvage"] == "salvaged"
    assert lines[0]["failure"] == "none"
    assert lines[0]["coordinator_tokens"] == 120

    assert wr.main(["record", "--task", "256-fix", "--kind", "fix", "--worker", "terra",
                    "--record-file", str(rf)]) == 0
    lines = [json.loads(line) for line in rf.read_text(encoding="utf-8").strip().splitlines()]
    assert len(lines) == 2
    assert lines[1]["worker"] == "terra"
    assert lines[1]["model"] == "gpt-6.1-terra"

    with pytest.raises(ValueError):
        wr.record(task="t1", kind="magic", worker="helium-low", record_file=rf)
    assert wr.main(["record", "--task", "t1", "--kind", "magic", "--worker", "helium-low", "--record-file", str(rf)]) != 0

    with pytest.raises(ValueError):
        wr.record(task="t1", kind="docs", worker="helium-low", failure="quantum", record_file=rf)
    assert wr.main(["record", "--task", "t1", "--kind", "docs", "--worker", "helium-low", "--failure", "quantum", "--record-file", str(rf)]) != 0

    with pytest.raises(ValueError):
        wr.record(task="t1", kind="docs", worker="helium-low", salvage="maybe", record_file=rf)
    assert wr.main(["record", "--task", "t1", "--kind", "docs", "--worker", "helium-low", "--salvage", "maybe", "--record-file", str(rf)]) != 0

    with pytest.raises(ValueError):
        wr.record(task="t1", kind="docs", worker="helium-low", salvage="restarted", reason=None, record_file=rf)
    with pytest.raises(ValueError):
        wr.record(task="t1", kind="docs", worker="helium-low", salvage="restarted", reason="   ", record_file=rf)
    assert wr.main(["record", "--task", "t1", "--kind", "docs", "--worker", "helium-low", "--salvage", "restarted", "--record-file", str(rf)]) != 0

    res = wr.record(task="t1", kind="docs", worker="helium-low", salvage="restarted", reason="wrong approach", record_file=rf)
    assert res["salvage"] == "restarted" and res["reason"] == "wrong approach"

    with pytest.raises(ValueError):
        wr.record(task="t1", kind="docs", worker="unknown-bot", record_file=rf)
    assert wr.main(["record", "--task", "t1", "--kind", "docs", "--worker", "unknown-bot", "--record-file", str(rf)]) != 0


def test_spec_256_criterion_2_model_failure_escalates_away_from_gemini(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    rf = tmp_path / "worker-outcomes.jsonl"
    wr.record(task="task-A", kind="feature", worker="helium-high", failure="model", record_file=rf)

    outcomes = wr.load_records(rf)
    decision = wr.decide("high", "high", pools(), task="task-A", outcomes=outcomes)
    assert decision["status"] == "ok"
    assert wr.family(next(m for m in wr.MODELS if m.key == decision["worker"])) != "gemini"
    for entry in [decision, *decision["alternatives"]]:
        assert wr.family(next(m for m in wr.MODELS if m.key == entry["worker"])) != "gemini"
    assert next(s for s in decision["skipped"] if s["worker"] == "helium-high")["skipped"] == "escalated_from_family"

    gemini_only = pools(codex=pool("codex", 0.0), claude=pool("claude", 0.0), copilot=pool("copilot", 0.0))
    wait_decision = wr.decide("high", "high", gemini_only, task="task-A", outcomes=outcomes)
    assert wait_decision["status"] == "no_worker"
    assert wait_decision["reason"] == "wait_for_escalation_pool"

    monkeypatch.setattr(wr, "read_pools", lambda: gemini_only)
    nothing = ["--quota-file", str(tmp_path / "none.json"), "--record-file", str(rf)]
    assert wr.main(["pick", "--difficulty", "high", "--risk", "high", "--task", "task-A", "--json", *nothing]) == wr.NO_WORKER_EXIT
    cli_data = json.loads(capsys.readouterr().out)
    assert cli_data["status"] == "no_worker" and cli_data["reason"] == "wait_for_escalation_pool"

    assert wr.main(["pick", "--difficulty", "high", "--risk", "high", "--task", "task-A", *nothing]) == wr.NO_WORKER_EXIT
    out_text = capsys.readouterr().out
    assert "no_worker (wait_for_escalation_pool)" in out_text


def test_spec_256_criterion_3_harness_failure_leaves_pick_unchanged(tmp_path: Path) -> None:
    rf = tmp_path / "worker-outcomes.jsonl"
    wr.record(task="task-B", kind="feature", worker="helium-high", failure="harness", record_file=rf)

    outcomes = wr.load_records(rf)
    baseline = wr.decide("high", "high", pools())
    with_task = wr.decide("high", "high", pools(), task="task-B", outcomes=outcomes)
    assert baseline["worker"] == with_task["worker"]
    assert [a["worker"] for a in baseline["alternatives"]] == [a["worker"] for a in with_task["alternatives"]]
    assert [s["worker"] for s in baseline["skipped"]] == [s["worker"] for s in with_task["skipped"]]


def test_spec_256_criterion_4_measured_inadequate_at_five_records(tmp_path: Path) -> None:
    rf = tmp_path / "worker-outcomes.jsonl"
    for i in range(3):
        wr.record(task=f"terra-{i}", kind="feature", worker="terra", ci_first_pass="pass",
                  findings="0,0,0,0", rework_rounds=0, record_file=rf)

    for i in range(2):
        wr.record(task=f"hydro-pass-{i}", kind="feature", worker="helium-medium", ci_first_pass="pass",
                  findings="0,1,0,0", rework_rounds=2, record_file=rf)
    for i in range(2):
        wr.record(task=f"hydro-fail-{i}", kind="feature", worker="helium-medium", ci_first_pass="fail",
                  findings="0,1,0,0", rework_rounds=2, record_file=rf)

    outcomes_4 = wr.load_records(rf)
    decision_4 = wr.decide("medium", "low", pools(), kind="feature", outcomes=outcomes_4)
    assert decision_4["worker"] == "helium-medium"
    assert not any(s["worker"] == "helium-medium" for s in decision_4["skipped"])

    wr.record(task="hydro-fail-3", kind="feature", worker="helium-medium", ci_first_pass="fail",
              findings="0,1,0,0", rework_rounds=2, record_file=rf)

    outcomes_5 = wr.load_records(rf)
    decision_5 = wr.decide("medium", "low", pools(), kind="feature", outcomes=outcomes_5)
    assert decision_5["worker"] == "terra"
    skipped_hm = next(s for s in decision_5["skipped"] if s["worker"] == "helium-medium")
    assert skipped_hm["skipped"] == "measured_inadequate"


def test_spec_256_criterion_5_report_in_italian(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    rf = tmp_path / "worker-outcomes.jsonl"
    now = datetime(2026, 11, 9, 12, 0, tzinfo=UTC)

    wr.record(task="t1", kind="feature", worker="helium-medium", ci_first_pass="pass",
              findings="0,0,0,0", rework_rounds=0, escalated=False, coordinator_tokens=150,
              record_file=rf, now=now - timedelta(days=1))
    wr.record(task="t2", kind="fix", worker="helium-high", ci_first_pass="fail",
              findings="0,1,0,0", rework_rounds=2, escalated=True, coordinator_tokens=300,
              record_file=rf, now=now - timedelta(days=2))
    wr.record(task="t3", kind="tests", worker="terra", ci_first_pass="pass",
              findings="0,0,0,0", rework_rounds=1, escalated=False,
              record_file=rf, now=now - timedelta(days=3))

    text = wr.report(days=7, record_file=rf, now=now)
    assert "gemini-helium-medium" in text
    assert "gemini-helium-high" in text
    assert "gpt-6.1-terra" in text
    assert "compiti" in text
    assert "prima prova" in text
    assert "rilievi" in text
    assert "rilavorazioni" in text
    assert "escalation" in text
    assert "Risparmio netto: 1 compiti Claude e GPT evitati (1 compiti Gemini non escalati), meno 150 token coordinatore registrati." in text

    orig_report = wr.report
    monkeypatch.setattr(wr, "report", lambda *args, **kwargs: orig_report(*args, **{**kwargs, "now": now}))
    assert wr.main(["report", "--days", "7", "--record-file", str(rf)]) == 0
    cli_out = capsys.readouterr().out
    assert "Risparmio netto:" in cli_out
    assert "token coordinatore" in cli_out


def test_spec_256_review_records_without_a_first_pass_never_judge_a_model(tmp_path: Path) -> None:
    rf = tmp_path / "worker-outcomes.jsonl"
    for i in range(6):
        wr.record(task=f"r{i}", kind="review", worker="helium-high", rework_rounds=3, record_file=rf)
        wr.record(task=f"t{i}", kind="review", worker="terra", rework_rounds=0, record_file=rf)
    decision = wr.decide("medium", "high", pools(), kind="review", outcomes=wr.load_records(rf))
    assert decision["worker"] == "helium-high"  # n/a first pass: no evidence for or against
    wr.record(task="broken", kind="review", worker="helium-high", record_file=rf)
    with rf.open("a", encoding="utf-8") as handle:
        handle.write('{"model": "x", "at": "2099-01-01T00:00:00Z", "rework_rounds": "lots"}\nnot json\n')
    assert "Risparmio netto" in wr.report(record_file=rf, now=datetime(2099, 1, 2, tzinfo=UTC))


def test_spec_256_report_has_no_first_pass_rate_without_judged_records(tmp_path: Path) -> None:
    rf = tmp_path / "worker-outcomes.jsonl"
    wr.record(task="r1", kind="review", worker="helium-high", rework_rounds=2, record_file=rf)
    text = wr.report(record_file=rf)
    assert "prima prova n/d" in text and "rilavorazioni 2," in text


# --- Spec 272 (WORKER-COST-1): measured spend per accepted task -----------------------


def test_record_with_evidence_and_spend_calculation(tmp_path: Path) -> None:
    dir_a = tmp_path / "run_a"
    dir_a.mkdir()
    (dir_a / "result.json").write_text(json.dumps({
        "usage": {"total_tokens": 500, "input_tokens": 400, "output_tokens": 100},
        "quota": [{"id": "gemini-weekly", "remaining_fraction": 0.80}],
        "quota_after": [{"id": "gemini-weekly", "remaining_fraction": 0.78}],
        "overlap": False,
    }))

    dir_b = tmp_path / "run_b"
    dir_b.mkdir()
    (dir_b / "result.json").write_text(json.dumps({
        "usage": {"total_tokens": 300, "input_tokens": 200, "output_tokens": 100},
        "quota": [{"id": "gemini-weekly", "remaining_fraction": 0.78}],
        "quota_after": [{"id": "gemini-weekly", "remaining_fraction": 0.75}],
        "overlap": False,
    }))

    rf = tmp_path / "worker-outcomes.jsonl"
    entry = wr.record(task="t1", kind="feature", worker="helium-medium", evidence=[dir_a, dir_b], record_file=rf)
    assert "spend" in entry
    assert entry["spend"] == {
        "runs": 2,
        "tokens": 800,
        "quota": pytest.approx(0.05),
        "quota_runs": 2,
        "overlap_runs": 0,
    }


def test_record_with_overlapped_run_adds_tokens_but_no_quota(tmp_path: Path) -> None:
    dir_a = tmp_path / "run_a"
    dir_a.mkdir()
    (dir_a / "result.json").write_text(json.dumps({
        "usage": {"total_tokens": 500},
        "quota": [{"id": "gemini-weekly", "remaining_fraction": 0.80}],
        "quota_after": [{"id": "gemini-weekly", "remaining_fraction": 0.78}],
        "overlap": False,
    }))

    dir_b = tmp_path / "run_b"
    dir_b.mkdir()
    (dir_b / "result.json").write_text(json.dumps({
        "usage": {"total_tokens": 300},
        "quota": [{"id": "gemini-weekly", "remaining_fraction": 0.78}],
        "quota_after": [{"id": "gemini-weekly", "remaining_fraction": 0.75}],
        "overlap": True,
    }))

    rf = tmp_path / "worker-outcomes.jsonl"
    entry = wr.record(task="t2", kind="feature", worker="helium-medium", evidence=[dir_a, dir_b], record_file=rf)
    assert entry["spend"] == {
        "runs": 2,
        "tokens": 800,
        "clean_tokens": 500,
        "quota": pytest.approx(0.02),
        "quota_runs": 1,
        "overlap_runs": 1,
    }


def test_record_missing_or_unreadable_result_refused(tmp_path: Path) -> None:
    rf = tmp_path / "worker-outcomes.jsonl"
    missing = tmp_path / "missing_dir"

    with pytest.raises(ValueError, match="missing or unreadable"):
        wr.record(task="t3", kind="feature", worker="helium-medium", evidence=[missing], record_file=rf)
    assert not rf.exists()

    ret = wr.main(["record", "--task", "t3", "--kind", "feature", "--worker", "helium-medium",
                   "--evidence", str(missing), "--record-file", str(rf)])
    assert ret == 2
    assert not rf.exists()


def test_measured_ordering_cheaper_same_pool_candidate_ranks_first() -> None:
    same_pool_models = (
        wr.Model("peer-medium", "agy", "gemini-peer-medium", "gemini", 2),
        wr.Model("helium-medium", "agy", "gemini-helium-medium", "gemini", 2),
        wr.Model("terra", "codex", "gpt-6.1-terra", "codex", 2),
    )
    records_peer_5 = [
        {"task": f"p{i}", "kind": "feature", "worker": "peer-medium", "model": "gemini-peer-medium",
         "failure": "none", "spend": {"runs": 1, "tokens": 1000, "quota": 0.03, "quota_runs": 1, "overlap_runs": 0}}
        for i in range(5)
    ]
    records_hydrogen_5 = [
        {"task": f"h{i}", "kind": "feature", "worker": "helium-medium", "model": "gemini-helium-medium",
         "failure": "none", "spend": {"runs": 1, "tokens": 1000, "quota": 0.015, "quota_runs": 1, "overlap_runs": 0}}
        for i in range(5)
    ]

    # With 5 records for both: helium-medium is cheaper and measured -> ranked first (with or without explicit kind)
    ranked, _ = wr.rank(2, pools(), models=same_pool_models, kind="feature", outcomes=records_peer_5 + records_hydrogen_5)
    assert ranked[0]["worker"] == "helium-medium"
    assert ranked[0]["measured_cost"] == pytest.approx(0.015)
    assert ranked[0]["record_count"] == 5
    assert ranked[1]["worker"] == "peer-medium"
    assert ranked[1]["measured_cost"] == pytest.approx(0.03)
    assert ranked[1]["record_count"] == 5

    ranked_no_kind, _ = wr.rank(2, pools(), models=same_pool_models, kind=None, outcomes=records_peer_5 + records_hydrogen_5)
    assert ranked_no_kind[0]["worker"] == "helium-medium"
    assert ranked_no_kind[1]["worker"] == "peer-medium"

    # With 4 records for hydrogen: unmeasured -> table order (peer-medium first)
    ranked_4, _ = wr.rank(2, pools(), models=same_pool_models, kind="feature", outcomes=records_peer_5 + records_hydrogen_5[:4])
    assert ranked_4[0]["worker"] == "peer-medium"
    assert ranked_4[1]["worker"] == "helium-medium"

    # With 4 records for peer: unmeasured -> table order (peer-medium first)
    ranked_peer_4, _ = wr.rank(2, pools(), models=same_pool_models, kind="feature", outcomes=records_peer_5[:4] + records_hydrogen_5)
    assert ranked_peer_4[0]["worker"] == "peer-medium"
    assert ranked_peer_4[1]["worker"] == "helium-medium"


def test_model_with_three_accepted_and_three_model_failures_has_infinite_median() -> None:
    same_pool_models = (
        wr.Model("peer-medium", "agy", "gemini-peer-medium", "gemini", 2),
        wr.Model("helium-medium", "agy", "gemini-helium-medium", "gemini", 2),
    )
    records = [
        {"task": f"h{i}", "kind": "feature", "worker": "helium-medium", "model": "gemini-helium-medium",
         "failure": "none", "spend": {"runs": 1, "tokens": 500, "quota": 0.01, "quota_runs": 1, "overlap_runs": 0}}
        for i in range(3)
    ] + [
        {"task": f"hf{i}", "kind": "feature", "worker": "helium-medium", "model": "gemini-helium-medium",
         "failure": "model", "spend": {"runs": 1, "tokens": 500, "quota": 0.01, "quota_runs": 1, "overlap_runs": 0}}
        for i in range(3)
    ] + [
        {"task": f"p{i}", "kind": "feature", "worker": "peer-medium", "model": "gemini-peer-medium",
         "failure": "none", "spend": {"runs": 1, "tokens": 1000, "quota": 0.05, "quota_runs": 1, "overlap_runs": 0}}
        for i in range(5)
    ]

    h_cost, h_count = wr.candidate_measured_cost(
        next(m for m in wr.MODELS if m.key == "helium-medium"), "feature", records
    )
    assert h_count == 6
    assert h_cost == math.inf

    ranked, _ = wr.rank(2, pools(), models=same_pool_models, kind="feature", outcomes=records)
    # Measured peer-medium with finite median ranks BEFORE infinite-median helium-medium
    workers = [r["worker"] for r in ranked]
    assert workers.index("peer-medium") < workers.index("helium-medium")


def test_candidates_in_different_pools_never_reordered_by_measured_cost() -> None:
    # terra is codex pool, helium-medium is gemini pool
    records_terra = [
        {"task": f"t{i}", "kind": "feature", "worker": "terra", "model": "gpt-6.1-terra",
         "failure": "none", "spend": {"runs": 1, "tokens": 1000, "quota": 0.001, "quota_runs": 1, "overlap_runs": 0}}
        for i in range(5)
    ]
    records_hydro = [
        {"task": f"h{i}", "kind": "feature", "worker": "helium-medium", "model": "gemini-helium-medium",
         "failure": "none", "spend": {"runs": 1, "tokens": 1000, "quota": 0.05, "quota_runs": 1, "overlap_runs": 0}}
        for i in range(5)
    ]
    ranked, _ = wr.rank(2, pools(), kind="feature", outcomes=records_terra + records_hydro)
    workers = [r["worker"] for r in ranked]
    # gemini pool candidate still comes before codex pool candidate despite higher measured cost
    assert workers.index("helium-medium") < workers.index("terra")


def test_measured_candidate_never_jumps_review_of_split() -> None:
    # review_of="gemini": gemini candidates have same=1, codex terra has same=0
    records_hydro = [
        {"task": f"h{i}", "kind": "review", "worker": "helium-medium", "model": "gemini-helium-medium",
         "failure": "none", "spend": {"runs": 1, "tokens": 1000, "quota": 0.001, "quota_runs": 1, "overlap_runs": 0}}
        for i in range(5)
    ]
    ranked, _ = wr.rank(2, pools(), review_of="gemini", kind="review", outcomes=records_hydro)
    # terra (different family than gemini) comes before helium-medium despite hydrogen being measured cheaper
    workers = [r["worker"] for r in ranked]
    assert workers.index("terra") < workers.index("helium-medium")


def test_model_cost_deleted() -> None:
    from dataclasses import fields
    model_field_names = [f.name for f in fields(wr.Model)]
    assert "cost" not in model_field_names

    ranked, _ = wr.rank(1, pools())
    for entry in ranked:
        assert "cost" not in entry
        assert "measured_cost" in entry
        assert "record_count" in entry

    decision = wr.decide("low", "low", pools())
    assert "measured_cost" in decision
    assert "record_count" in decision


def test_render_shows_measured_cost_and_record_count() -> None:
    records = [
        {"task": f"h{i}", "kind": "feature", "worker": "helium-medium", "model": "gemini-helium-medium",
         "failure": "none", "spend": {"runs": 1, "tokens": 1000, "quota": 0.015, "quota_runs": 1, "overlap_runs": 0}}
        for i in range(5)
    ]
    decision = wr.decide("medium", "low", pools(), kind="feature", outcomes=records)
    text = wr.render(decision)
    assert "worker: helium-medium (gemini-helium-medium, pool gemini, cost 0.015, 5 records)" in text
    assert "terra (codex 95% free, cost unmeasured, 0 records)" in text


def test_duplicate_evidence_paths_refused(tmp_path: Path) -> None:
    dir_a = tmp_path / "run_a"
    dir_a.mkdir()
    (dir_a / "result.json").write_text(json.dumps({
        "usage": {"total_tokens": 500},
        "quota": [{"id": "gemini-weekly", "remaining_fraction": 0.80}],
        "quota_after": [{"id": "gemini-weekly", "remaining_fraction": 0.78}],
        "overlap": False,
    }))
    rf = tmp_path / "worker-outcomes.jsonl"

    # Passing same dir twice
    with pytest.raises(ValueError, match="duplicate evidence path"):
        wr.record(task="t_dup", kind="feature", worker="helium-medium", evidence=[dir_a, dir_a], record_file=rf)
    assert not rf.exists()

    # Passing dir and its result.json
    with pytest.raises(ValueError, match="duplicate evidence path"):
        wr.record(task="t_dup2", kind="feature", worker="helium-medium", evidence=[dir_a, dir_a / "result.json"], record_file=rf)
    assert not rf.exists()

    # CLI rejection with code 2
    ret = wr.main(["record", "--task", "t_dup3", "--kind", "feature", "--worker", "helium-medium",
                   "--evidence", str(dir_a), "--evidence", str(dir_a), "--record-file", str(rf)])
    assert ret == 2
    assert not rf.exists()


def test_harness_failure_excluded_from_candidate_measured_cost() -> None:
    model = next(m for m in wr.MODELS if m.key == "helium-medium")
    records = [
        {"task": f"f{i}", "kind": "feature", "worker": "helium-medium", "model": "gemini-helium-medium",
         "failure": "none", "spend": {"runs": 1, "tokens": 1000, "quota": 0.02, "quota_runs": 1, "overlap_runs": 0}}
        for i in range(4)
    ] + [
        {"task": "harn_fail", "kind": "feature", "worker": "helium-medium", "model": "gemini-helium-medium",
         "failure": "harness", "spend": {"runs": 1, "tokens": 99999, "quota": 0.50, "quota_runs": 1, "overlap_runs": 0}}
    ]
    # 4 normal + 1 harness failure: harness failure is excluded, so count is 4 (< 5 -> unmeasured)
    cost, count = wr.candidate_measured_cost(model, "feature", records)
    assert count == 4
    assert cost is None

    # Add 5th normal record: measured cost computed from 5 normal records, harness record excluded
    records.append(
        {"task": "f4", "kind": "feature", "worker": "helium-medium", "model": "gemini-helium-medium",
         "failure": "none", "spend": {"runs": 1, "tokens": 1000, "quota": 0.02, "quota_runs": 1, "overlap_runs": 0}}
    )
    cost, count = wr.candidate_measured_cost(model, "feature", records)
    assert count == 5
    assert cost == pytest.approx(0.02)


def test_cli_record_multiple_evidence(tmp_path: Path) -> None:
    dir_a = tmp_path / "run_a"
    dir_a.mkdir()
    (dir_a / "result.json").write_text(json.dumps({
        "usage": {"total_tokens": 400},
        "quota": [{"id": "gemini-weekly", "remaining_fraction": 0.85}],
        "quota_after": [{"id": "gemini-weekly", "remaining_fraction": 0.82}],
        "overlap": False,
    }))
    dir_b = tmp_path / "run_b"
    dir_b.mkdir()
    (dir_b / "result.json").write_text(json.dumps({
        "usage": {"total_tokens": 600},
        "quota": [{"id": "gemini-weekly", "remaining_fraction": 0.82}],
        "quota_after": [{"id": "gemini-weekly", "remaining_fraction": 0.80}],
        "overlap": False,
    }))
    rf = tmp_path / "worker-outcomes.jsonl"
    ret = wr.main(["record", "--task", "t-multi", "--kind", "feature", "--worker", "helium-medium",
                   "--evidence", str(dir_a), "--evidence", str(dir_b), "--record-file", str(rf)])
    assert ret == 0
    records = wr.load_records(rf)
    assert len(records) == 1
    assert records[0]["spend"] == {
        "runs": 2,
        "tokens": 1000,
        "quota": pytest.approx(0.05),
        "quota_runs": 2,
        "overlap_runs": 0,
    }


def test_escalated_records_yield_infinite_cost() -> None:
    model = next(m for m in wr.MODELS if m.key == "helium-medium")
    records = [
        {"task": f"f{i}", "kind": "feature", "worker": "helium-medium", "model": "gemini-helium-medium",
         "failure": "none", "escalated": False,
         "spend": {"runs": 1, "tokens": 1000, "quota": 0.02, "quota_runs": 1, "overlap_runs": 0}}
        for i in range(2)
    ] + [
        {"task": f"esc{i}", "kind": "feature", "worker": "helium-medium", "model": "gemini-helium-medium",
         "failure": "none", "escalated": True,
         "spend": {"runs": 1, "tokens": 1000, "quota": 0.02, "quota_runs": 1, "overlap_runs": 0}}
        for i in range(3)
    ]
    # 2 cheap + 3 escalated -> costs = [0.02, 0.02, inf, inf, inf] -> median is inf
    cost, count = wr.candidate_measured_cost(model, "feature", records)
    assert count == 5
    assert cost == math.inf


def test_quota_reset_boundary_does_not_increment_quota_runs(tmp_path: Path) -> None:
    # Quota reset: remaining_fraction increases or delta < 0 (fa > fb)
    dir_reset = tmp_path / "run_reset"
    dir_reset.mkdir()
    (dir_reset / "result.json").write_text(json.dumps({
        "usage": {"total_tokens": 1000},
        "quota": [{"id": "gemini-weekly", "remaining_fraction": 0.05}],
        "quota_after": [{"id": "gemini-weekly", "remaining_fraction": 1.0}],
        "overlap": False,
    }))
    rf = tmp_path / "worker-outcomes.jsonl"
    entry = wr.record(task="t_reset", kind="feature", worker="helium-medium",
                      evidence=[dir_reset], record_file=rf)
    assert entry["spend"]["runs"] == 1
    assert entry["spend"]["quota"] == 0.0
    assert entry["spend"]["quota_runs"] == 0  # NOT 1!
    assert wr._is_clean_spend(entry["spend"]) is False

    # In candidate_measured_cost without any clean run to provide a ratio, this record has no cost
    model = next(m for m in wr.MODELS if m.key == "helium-medium")
    cost, count = wr.candidate_measured_cost(model, "feature", [entry])
    assert count == 0
    assert cost is None


def test_non_clean_run_with_zero_tokens_not_costed_zero() -> None:
    model = next(m for m in wr.MODELS if m.key == "helium-medium")
    clean_record = {
        "task": "c1", "kind": "feature", "worker": "helium-medium", "model": "gemini-helium-medium",
        "failure": "none",
        "spend": {"runs": 1, "tokens": 1000, "quota": 0.05, "quota_runs": 1, "overlap_runs": 0},
    }
    # Non-clean run with 0 tokens (e.g. usage missing/null)
    non_clean_zero_tokens = {
        "task": "nc1", "kind": "feature", "worker": "helium-medium", "model": "gemini-helium-medium",
        "failure": "none",
        "spend": {"runs": 1, "tokens": 0, "quota": 0.0, "quota_runs": 0, "overlap_runs": 1},
    }
    cost, count = wr.candidate_measured_cost(model, "feature", [clean_record, non_clean_zero_tokens])
    # The zero-token non-clean record must NOT append 0.0 to costs; only the clean record is costed
    assert count == 1
    assert cost is None  # count < 5


def test_mixed_clean_and_overlapped_record_contributes_clean_ratio(tmp_path: Path) -> None:
    dir_clean = tmp_path / "run_clean"
    dir_clean.mkdir()
    (dir_clean / "result.json").write_text(json.dumps({
        "usage": {"total_tokens": 500},
        "quota": [{"id": "gemini-weekly", "remaining_fraction": 0.80}],
        "quota_after": [{"id": "gemini-weekly", "remaining_fraction": 0.78}],
        "overlap": False,
    }))
    dir_ov = tmp_path / "run_ov"
    dir_ov.mkdir()
    (dir_ov / "result.json").write_text(json.dumps({
        "usage": {"total_tokens": 300},
        "quota": [{"id": "gemini-weekly", "remaining_fraction": 0.78}],
        "quota_after": [{"id": "gemini-weekly", "remaining_fraction": 0.75}],
        "overlap": True,
    }))
    rf = tmp_path / "worker-outcomes.jsonl"
    mixed = wr.record(task="t_mixed", kind="feature", worker="helium-medium",
                      evidence=[dir_clean, dir_ov], record_file=rf)
    # Only the mixed record provides a clean run (0.02 quota / 500 clean_tokens = 0.00004 ratio).
    # Its total tokens (800) * 0.00004 = 0.032 cost.
    # Add 4 overlapped-only records of 500 tokens each -> cost = 500 * 0.00004 = 0.02 each.
    ov_records = [
        {"task": f"ov{i}", "kind": "feature", "worker": "helium-medium", "model": "gemini-helium-medium",
         "failure": "none", "spend": {"runs": 1, "tokens": 500, "quota": 0.0, "quota_runs": 0, "overlap_runs": 1}}
        for i in range(4)
    ]
    model = next(m for m in wr.MODELS if m.key == "helium-medium")
    cost, count = wr.candidate_measured_cost(model, "feature", [mixed, *ov_records])
    assert count == 5
    assert cost == pytest.approx(0.02)


def test_non_agy_workers_keep_order_and_ignore_spend() -> None:
    # Codex/Claude/Copilot workers do not write agy evidence; their ordering is unchanged even if spend is present.
    records = [
        {"task": f"t{i}", "kind": "feature", "worker": "terra", "model": "gpt-6.1-terra",
         "failure": "none", "spend": {"runs": 1, "tokens": 1000, "quota": 0.05, "quota_runs": 1, "overlap_runs": 0}}
        for i in range(5)
    ] + [
        {"task": f"s{i}", "kind": "feature", "worker": "sol", "model": "gpt-6-sol",
         "failure": "none", "spend": {"runs": 1, "tokens": 1000, "quota": 0.001, "quota_runs": 1, "overlap_runs": 0}}
        for i in range(5)
    ]
    terra = next(m for m in wr.MODELS if m.key == "terra")
    cost, count = wr.candidate_measured_cost(terra, "feature", records)
    assert cost is None
    assert count == 0
    ranked, _ = wr.rank(2, pools(), kind="feature", outcomes=records)
    workers = [r["worker"] for r in ranked]
    assert workers.index("terra") < workers.index("sol")


def test_clean_harness_failure_record_contributes_to_quota_per_token_ratio() -> None:
    # A harness-failure record is not itself costed in c_records, but its clean run contributes to the model's
    # quota-per-token ratio across all records with spend.
    harness_clean = {
        "task": "h_clean", "kind": "feature", "worker": "helium-medium", "model": "gemini-helium-medium",
        "failure": "harness",
        "spend": {"runs": 1, "tokens": 1000, "quota": 0.05, "quota_runs": 1, "overlap_runs": 0},
    }
    overlapped_records = [
        {"task": f"ov{i}", "kind": "feature", "worker": "helium-medium", "model": "gemini-helium-medium",
         "failure": "none", "spend": {"runs": 1, "tokens": 600, "quota": 0.0, "quota_runs": 0, "overlap_runs": 1}}
        for i in range(5)
    ]
    model = next(m for m in wr.MODELS if m.key == "helium-medium")
    cost, count = wr.candidate_measured_cost(model, "feature", [harness_clean, *overlapped_records])
    assert count == 5
    assert cost == pytest.approx(600 * (0.05 / 1000))


def test_pick_json_with_infinite_measured_cost_is_strict_rfc8259_json(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    rf = tmp_path / "worker-outcomes.jsonl"
    entries = [
        {"task": f"f{i}", "kind": "feature", "worker": "helium-medium", "model": "gemini-helium-medium",
         "failure": "none", "spend": {"runs": 1, "tokens": 1000, "quota": 0.01, "quota_runs": 1, "overlap_runs": 0}}
        for i in range(2)
    ] + [
        {"task": f"fm{i}", "kind": "feature", "worker": "helium-medium", "model": "gemini-helium-medium",
         "failure": "model", "spend": {"runs": 1, "tokens": 1000, "quota": 0.01, "quota_runs": 1, "overlap_runs": 0}}
        for i in range(3)
    ]
    rf.write_text("\n".join(json.dumps(e) for e in entries) + "\n", encoding="utf-8")
    monkeypatch.setattr(wr, "resolve_pools", lambda qf: pools())
    assert wr.main(["pick", "--difficulty", "medium", "--risk", "low", "--kind", "feature",
                    "--record-file", str(rf), "--json"]) == 0
    out = capsys.readouterr().out
    # Strict JSON parser (rejecting NaN / Infinity) must parse without error
    parsed = json.loads(out, parse_constant=lambda c: (_ for _ in ()).throw(ValueError(f"non-standard constant: {c}")))
    assert parsed["worker"] == "helium-medium"
    assert parsed["measured_cost"] == "inf"


def test_record_ignores_non_finite_or_out_of_range_quota_fractions(tmp_path: Path) -> None:
    dir_bad = tmp_path / "run_bad"
    dir_bad.mkdir()
    (dir_bad / "result.json").write_text(
        '{"usage": {"total_tokens": 500}, "quota": [{"id": "gemini-weekly", "remaining_fraction": 0.8}], '
        '"quota_after": [{"id": "gemini-weekly", "remaining_fraction": -Infinity}], "overlap": false}\n',
        encoding="utf-8",
    )
    rf = tmp_path / "worker-outcomes.jsonl"
    entry = wr.record(task="t_bad_q", kind="feature", worker="helium-medium", evidence=[dir_bad], record_file=rf)
    assert entry["spend"] == {"runs": 1, "tokens": 500, "quota": 0.0, "quota_runs": 0, "overlap_runs": 0}
    raw_line = rf.read_text(encoding="utf-8").strip()
    json.loads(raw_line, parse_constant=lambda c: (_ for _ in ()).throw(ValueError(f"non-standard constant: {c}")))


def test_zen_probe_uses_standalone_cli_with_shared_config_and_timeout(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    now = datetime(2026, 12, 5, 9, 0, tzinfo=UTC)
    entry = {"free_list": "opencode_zen"}
    calls: list[dict[str, Any]] = []

    def fake_run(argv: list[str], **kwargs: Any) -> Any:
        config_path = Path(kwargs["env"]["XDG_CONFIG_HOME"]) / "opencode" / "opencode.json"
        calls.append({"argv": argv, "kwargs": kwargs, "config": json.loads(config_path.read_text(encoding="utf-8"))})
        answer = {"type": "text", "part": {"type": "text", "text": "OK"}}
        return subprocess.CompletedProcess(argv, 0, stdout=json.dumps(answer) + "\n", stderr="")

    package = tmp_path / "@opencode" / "cli"
    binary = package / "bin" / "opencode.exe"
    binary.parent.mkdir(parents=True)
    binary.write_text("fake", encoding="utf-8")
    (package / "package.json").write_text('{"name":"@opencode/cli"}', encoding="utf-8")
    monkeypatch.setattr(wr.opencode_worker, "opencode_binary", lambda: str(binary))
    monkeypatch.setattr(wr.opencode_worker.shutil, "which", lambda name: "/usr/bin/bwrap" if name == "bwrap" else None)
    monkeypatch.setattr(wr.subprocess, "run", fake_run)

    def no_http(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("Zen probes must not call the HTTP API")

    result = wr.probe_pool_model(entry, "deepseek-v4.1-flash-free", now, opener=no_http, timeout=120)

    assert result == {"status": "ok", "code": 200, "answered": True, "at": "2026-12-05T09:00:00Z"}
    assert len(calls) == 1
    call = calls[0]
    argv = call["argv"]
    assert argv[0] == "/usr/bin/bwrap"
    assert argv[argv.index("--") + 1:] == [str(binary), "run", "--standalone", "--model",
                                           "opencode/deepseek-v4.1-flash-free", "--agent", "jarvis_probe",
                                           "--format", "json",
                                           "Reply with OK."]
    mounts = list(zip(argv, argv[1:], argv[2:], strict=False))
    assert ("--tmpfs", "/") in list(zip(argv, argv[1:], strict=False))
    assert ("--ro-bind", "/", "/") not in mounts
    assert ("--ro-bind", str(package), str(package)) in mounts
    scratch = call["kwargs"]["cwd"]
    assert ("--bind", str(scratch), str(scratch)) in mounts
    assert not any(str(Path.home()) in item for item in argv if item != str(package))
    assert call["kwargs"]["timeout"] == wr.PROBE_TIMEOUT
    assert call["kwargs"]["cwd"] == Path(call["kwargs"]["env"]["XDG_CONFIG_HOME"]).parent
    assert call["config"]["provider"] == {
        "opencode": {"models": {"deepseek-v4.1-flash-free": {"name": "deepseek-v4.1-flash-free"}}}
    }
    assert call["config"]["permissions"] == [
        {"action": "*", "resource": "*", "effect": "deny"}]
    assert call["config"]["agents"]["jarvis_probe"]["permissions"] == [
        {"action": "read", "resource": "*", "effect": "allow"}]


def test_zen_probe_prober_hook_and_empty_cli_output(monkeypatch: pytest.MonkeyPatch) -> None:
    now = datetime(2026, 12, 5, 9, 0, tzinfo=UTC)
    entry = {"free_list": "opencode_zen"}
    calls: list[tuple[Any, ...]] = []

    def fake_prober(*args: Any) -> dict[str, Any]:
        calls.append(args)
        return {"status": "ok", "answered": True, "code": 200}

    result = wr.probe_pool_model(entry, "zen-free", now, prober=fake_prober)
    assert result == {"status": "ok", "code": 200, "answered": True, "at": "2026-12-05T09:00:00Z"}
    assert len(calls) == 1

    monkeypatch.setattr(wr.opencode_worker, "opencode_binary", lambda: "fake-opencode")
    monkeypatch.setattr(wr.opencode_worker, "probe_sandbox_argv", lambda binary, scratch: ["bwrap", "--"])
    monkeypatch.setattr(
        wr.subprocess, "run",
        lambda argv, **kwargs: subprocess.CompletedProcess(argv, 0, stdout="   ", stderr=""),
    )
    empty = wr.probe_pool_model(entry, "zen-free", now)
    assert empty == {"status": "error", "code": None, "answered": False, "at": "2026-12-05T09:00:00Z"}


def test_zen_probe_requires_json_answer_not_status_text(monkeypatch: pytest.MonkeyPatch) -> None:
    now = datetime(2026, 12, 5, 9, 0, tzinfo=UTC)
    monkeypatch.setattr(wr.opencode_worker, "opencode_binary", lambda: "fake-opencode")
    monkeypatch.setattr(wr.opencode_worker, "probe_sandbox_argv", lambda binary, scratch: ["bwrap", "--"])
    outputs = [
        "OpenCode is ready\n",
        json.dumps({"type": "step_finish", "part": {"type": "step-finish", "reason": "stop"}}),
        json.dumps({"type": "text", "part": {"type": "text", "text": "OK"}}),
    ]
    for output, expected in zip(outputs, (False, False, True), strict=True):
        monkeypatch.setattr(wr.subprocess, "run", lambda argv, output=output, **kwargs: subprocess.CompletedProcess(
            argv, 0, stdout=output, stderr=""))
        result = wr.probe_pool_model({"free_list": "opencode_zen"}, "zen-free", now)
        assert result["answered"] is expected
        assert result["code"] == (200 if expected else None)


def test_zen_probe_fails_closed_without_sandbox(monkeypatch: pytest.MonkeyPatch) -> None:
    now = datetime(2026, 12, 5, 9, 0, tzinfo=UTC)
    monkeypatch.setattr(wr.opencode_worker, "opencode_binary", lambda: "fake-opencode")
    monkeypatch.setattr(wr.opencode_worker, "probe_sandbox_argv", lambda binary, scratch: (_ for _ in ()).throw(
        wr.opencode_worker.Refused("sandbox_missing")))
    monkeypatch.setattr(wr.subprocess, "run", lambda *args, **kwargs: pytest.fail("must not launch OpenCode"))
    result = wr.probe_pool_model({"free_list": "opencode_zen"}, "zen-free", now)
    assert result == {"status": "error", "code": None, "answered": False, "at": "2026-12-05T09:00:00Z"}


# --- Spec 306 (COORDINATOR-TOKENS-1): coordinator tokens reported per pool ---


def test_spec_306_load_coordinator_turns(tmp_path: Path) -> None:
    now = datetime(2026, 11, 18, 12, 0, tzinfo=UTC)
    cd = tmp_path / "continuity"
    cd.mkdir()
    repo = tmp_path / "repo"
    repo.mkdir()

    # 1. Root attempts.jsonl with inline usage (Claude turn)
    root_attempts = cd / "attempts.jsonl"
    root_lines = [
        # Settle with full inline usage
        json.dumps({
            "event": "settle",
            "at": "2026-11-18T10:00:00Z",
            "agent": "claude",
            "session": "sess-claude-1",
            "nonce": "rc-20261118T100000Z-c111",
            "outcome": "success",
            "usage": {
                "input_tokens": 100,
                "output_tokens": 50,
                "cache_tokens": 850,
                "total_tokens": 1000,
            },
            "coordinator_tokens": 1000,
        }),
        # Unrelated event (not settle) -> ignored
        json.dumps({"event": "hold", "at": "2026-11-18T10:05:00Z"}),
        # Duplicate settle with same (nonce, session) -> deduplicated
        json.dumps({
            "event": "settle",
            "at": "2026-11-18T10:00:00Z",
            "agent": "claude",
            "session": "sess-claude-1",
            "nonce": "rc-20261118T100000Z-c111",
            "usage": {"total_tokens": 1000},
        }),
        # Old turn (> 7 days) -> skipped
        json.dumps({
            "event": "settle",
            "at": "2026-11-01T10:00:00Z",
            "agent": "claude",
            "session": "sess-old",
            "nonce": "rc-20261101T100000Z-old1",
            "usage": {"total_tokens": 500},
        }),
    ]
    root_attempts.write_text("\n".join(root_lines) + "\n", encoding="utf-8")

    # 2. Mission 1 with inline coordinator_tokens (Codex turn)
    m1 = cd / "missions" / "m-20261118-001"
    m1.mkdir(parents=True)
    m1_attempts = m1 / "attempts.jsonl"
    m1_lines = [
        json.dumps({
            "event": "settle",
            "at": "2026-11-18T09:00:00Z",
            "agent": "codex",
            "session": "sess-codex-1",
            "nonce": "rc-20261118T090000Z-cd11",
            "outcome": "success",
            "coordinator_tokens": 1500,
        }),
    ]
    m1_attempts.write_text("\n".join(m1_lines) + "\n", encoding="utf-8")

    # 3. Mission 2 without inline usage, no coordinator_tokens, timestamp encoded in nonce,
    # fallback to repo's session turn output.jsonl (Argon turn)
    m2 = cd / "missions" / "m-20261118-002"
    m2.mkdir(parents=True)
    m2_attempts = m2 / "attempts.jsonl"
    m2_lines = [
        json.dumps({
            "event": "settle",
            "agent": "argon",
            "session": "sess-argon-1",
            "nonce": "rc-20261118T080000Z-ar11",
            "outcome": "success",
        }),
        # Broken JSON line that should not raise
        "not valid json at all",
    ]
    m2_attempts.write_text("\n".join(m2_lines) + "\n", encoding="utf-8")

    # Create the session turn in repo
    turn_dir = repo / ".agent-relay" / "sessions" / "sess-argon-1" / "turns" / "turn-001"
    turn_dir.mkdir(parents=True)
    (turn_dir / "state.json").write_text(json.dumps({"agent_key": "argon", "status": "propose_done"}), encoding="utf-8")
    argon_ev = [
        {"event": "init", "conversation_id": "c1", "init": {"model": "gemini-2.5-pro"}},
        {
            "event": "result",
            "result": {
                "conversation_id": "c1",
                "status": "SUCCESS",
                "response": "ok",
                "usage": {
                    "input_tokens": 400,
                    "output_tokens": 100,
                    "cache_read_tokens": 1500,
                    "total_tokens": 500,
                },
            },
        },
    ]
    (turn_dir / "output.jsonl").write_text("".join(json.dumps(e) + "\n" for e in argon_ev), encoding="utf-8")
    (turn_dir / "native-result.json").write_text(
        json.dumps({"schema": "argon-coordinator.v1", "agent": "argon", "launched": True, "exit_code": 0, "quota": [], "reason": None, "model": "gemini-2.5-pro"}),
        encoding="utf-8",
    )

    turns = wr.load_coordinator_turns(control_dir=cd, repo=repo, days=7, now=now)
    assert len(turns) == 3

    by_session = {t["session"]: t for t in turns}

    # Claude turn
    t_claude = by_session["sess-claude-1"]
    assert t_claude["agent"] == "claude"
    assert t_claude["pool"] == "claude"
    assert t_claude["tokens"] == 1000
    assert t_claude["usage"] == {"input_tokens": 100, "output_tokens": 50, "cache_tokens": 850, "total_tokens": 1000}

    # Codex turn
    t_codex = by_session["sess-codex-1"]
    assert t_codex["agent"] == "codex"
    assert t_codex["pool"] == "codex"
    assert t_codex["tokens"] == 1500
    assert t_codex["usage"]["total_tokens"] == 1500

    # Argon turn (backfilled from turn-001 output)
    t_argon = by_session["sess-argon-1"]
    assert t_argon["agent"] == "argon"
    assert t_argon["pool"] == "argon"
    assert t_argon["tokens"] == 500
    assert t_argon["usage"] == {"input_tokens": 400, "output_tokens": 100, "cache_tokens": 1500, "total_tokens": 500}


def test_spec_306_report_with_coordinator_turns_and_worker_outcomes(tmp_path: Path) -> None:
    now = datetime(2026, 11, 18, 12, 0, tzinfo=UTC)
    rf = tmp_path / "worker-outcomes.jsonl"
    cd = tmp_path / "continuity"
    cd.mkdir()
    repo = tmp_path / "repo"
    repo.mkdir()

    # Worker outcome records:
    # - flash-high (gemini): 1 task, 1000 tokens spend, not escalated
    # - haiku (claude): 1 task, 500 tokens spend
    # - terra (codex): 1 task, 800 tokens spend
    rf.write_text("\n".join([
        json.dumps({
            "at": "2026-11-18T10:00:00Z",
            "task": "w1",
            "kind": "feature",
            "worker": "flash-high",
            "model": "gemini-3.8-flash-high",
            "ci_first_pass": "pass",
            "findings": {"P0": 0, "P1": 0, "P2": 0, "P3": 0},
            "rework_rounds": 0,
            "escalated": False,
            "spend": {"runs": 1, "tokens": 1000},
        }),
        json.dumps({
            "at": "2026-11-18T10:05:00Z",
            "task": "w2",
            "kind": "docs",
            "worker": "haiku",
            "model": "claude-haiku-5-5",
            "ci_first_pass": "pass",
            "findings": {"P0": 0, "P1": 0, "P2": 0, "P3": 0},
            "rework_rounds": 0,
            "escalated": False,
            "spend": {"runs": 1, "tokens": 500},
        }),
        json.dumps({
            "at": "2026-11-18T10:10:00Z",
            "task": "w3",
            "kind": "tests",
            "worker": "terra",
            "model": "gpt-6.1-terra",
            "ci_first_pass": "pass",
            "findings": {"P0": 0, "P1": 0, "P2": 0, "P3": 0},
            "rework_rounds": 0,
            "escalated": False,
            "spend": {"runs": 1, "tokens": 800},
        }),
    ]) + "\n", encoding="utf-8")

    # Coordinator turns:
    # - claude: 1 turn, 2000 tokens (worker: 500 tokens -> total: 2500 -> 2000/2500 = 80%)
    # - gemini (hydrogen coordinator): 1 turn, 500 tokens (worker: 1000 tokens -> total: 1500 -> 500/1500 = 33%)
    # - argon: 1 turn, 300 tokens (worker: 0 -> 100%)
    # - codex: 0 coordinator turns (worker: 800 tokens -> 0%)
    root_attempts = cd / "attempts.jsonl"
    root_lines = [
        json.dumps({
            "event": "settle",
            "at": "2026-11-18T10:00:00Z",
            "agent": "claude",
            "session": "s-c",
            "nonce": "rc-20261118T100000Z-c1",
            "coordinator_tokens": 2000,
        }),
        json.dumps({
            "event": "settle",
            "at": "2026-11-18T10:05:00Z",
            "agent": "hydrogen",
            "session": "s-h",
            "nonce": "rc-20261118T100500Z-h1",
            "coordinator_tokens": 500,
        }),
        json.dumps({
            "event": "settle",
            "at": "2026-11-18T10:10:00Z",
            "agent": "argon",
            "session": "s-a",
            "nonce": "rc-20261118T101000Z-a1",
            "coordinator_tokens": 300,
        }),
    ]
    root_attempts.write_text("\n".join(root_lines) + "\n", encoding="utf-8")

    text = wr.report(days=7, record_file=rf, control_dir=cd, repo=repo, now=now)

    # Worker lines present
    assert "gemini-3.8-flash-high" in text
    assert "claude-haiku-5-5" in text
    assert "gpt-6.1-terra" in text

    # Pool lines present before Risparmio netto
    assert "- Pool claude: coordinatore 1 turni (2000 token, 80%), worker 1 compiti (500 token)" in text
    assert "- Pool codex: coordinatore 0 turni (0 token, 0%), worker 1 compiti (800 token)" in text
    assert "- Pool argon: coordinatore 1 turni (300 token, 100%), worker 0 compiti (0 token)" in text
    assert "- Pool gemini: coordinatore 1 turni (500 token, 33%), worker 1 compiti (1000 token)" in text

    # Net savings: total coord tokens = 2000 + 500 + 300 = 2800
    assert "Risparmio netto: 1 compiti Claude e GPT evitati (1 compiti Gemini non escalati), meno 2800 token coordinatore registrati." in text


def test_spec_306_report_empty_workers_with_coordinator_turns(tmp_path: Path) -> None:
    now = datetime(2026, 11, 18, 12, 0, tzinfo=UTC)
    rf = tmp_path / "worker-outcomes.jsonl"  # empty
    cd = tmp_path / "continuity"
    cd.mkdir()
    (cd / "attempts.jsonl").write_text(
        json.dumps({
            "event": "settle",
            "at": "2026-11-18T10:00:00Z",
            "agent": "claude",
            "session": "s-c",
            "nonce": "rc-20261118T100000Z-c1",
            "coordinator_tokens": 1200,
        }) + "\n",
        encoding="utf-8",
    )

    text = wr.report(days=7, record_file=rf, control_dir=cd, now=now)
    assert "Nessun esito registrato" not in text
    assert "- Pool claude: coordinatore 1 turni (1200 token, 100%), worker 0 compiti (0 token)" in text
    assert "Risparmio netto: 0 compiti Claude e GPT evitati (0 compiti Gemini non escalati), meno 1200 token coordinatore registrati." in text


def test_spec_306_malformed_journal_records_and_no_double_counting(tmp_path: Path) -> None:
    now = datetime(2026, 11, 18, 12, 0, tzinfo=UTC)
    rf = tmp_path / "worker-outcomes.jsonl"
    cd = tmp_path / "continuity"
    cd.mkdir()
    repo = tmp_path / "repo"
    repo.mkdir()

    # Worker outcome has legacy coordinator_tokens=999
    rf.write_text(
        json.dumps({
            "at": "2026-11-18T10:00:00Z",
            "task": "w1",
            "kind": "feature",
            "worker": "flash-high",
            "model": "gemini-3.8-flash-high",
            "ci_first_pass": "pass",
            "findings": {"P0": 0, "P1": 0, "P2": 0, "P3": 0},
            "rework_rounds": 0,
            "escalated": False,
            "coordinator_tokens": 999,
            "spend": {"runs": 1, "tokens": 1000},
        }) + "\n",
        encoding="utf-8",
    )

    # Journal with unhashable list types, path traversal session, and multi-turn session directory
    (cd / "attempts.jsonl").write_text("\n".join([
        json.dumps({
            "event": "settle",
            "at": "2026-11-18T10:00:00Z",
            "agent": ["bad", "list"],
            "session": ["also", "list"],
            "nonce": ["nonce", "list"],
        }),
        json.dumps({
            "event": "settle",
            "at": "2026-11-18T10:01:00Z",
            "agent": "claude",
            "session": "../escape",
            "nonce": "rc-20261118T100100Z-esc1",
        }),
        json.dumps({
            "event": "settle",
            "at": "2026-11-18T10:02:00Z",
            "agent": "codex",
            "session": "sess-multi",
            "nonce": "rc-20261118T100200Z-mul1",
        }),
    ]) + "\n", encoding="utf-8")

    # sess-multi has turn-001 (100 tokens) and turn-002 (250 tokens); backfill must use only last turn (turn-002)
    for t_name, tok in (("turn-001", 100), ("turn-002", 250)):
        td = repo / ".agent-relay" / "sessions" / "sess-multi" / "turns" / t_name
        td.mkdir(parents=True)
        (td / "state.json").write_text(json.dumps({"agent_key": "codex", "status": "propose_done"}), encoding="utf-8")
        (td / "output.jsonl").write_text(
            json.dumps({
                "type": "turn.completed",
                "usage": {"input_tokens": tok, "cached_input_tokens": 0, "output_tokens": 0},
            }) + "\n",
            encoding="utf-8",
        )

    turns = wr.load_coordinator_turns(control_dir=cd, repo=repo, days=7, now=now)
    by_sess = {t["session"]: t for t in turns}
    assert by_sess["sess-multi"]["tokens"] == 250
    assert by_sess["../escape"]["tokens"] == 0

    # Because coord_turns is non-empty (250 tokens), legacy record coordinator_tokens (999) is NOT added
    text = wr.report(days=7, record_file=rf, control_dir=cd, repo=repo, now=now)
    assert "meno 250 token coordinatore registrati." in text


def test_spec_307_copilot_effective_capability() -> None:
    # Baseline
    assert wr.copilot_effective_capability(None) == 1
    assert wr.copilot_effective_capability([]) == 1

    # Only harness failure
    assert wr.copilot_effective_capability([
        {"worker": "copilot-auto", "tier": 1, "failure": "harness", "ci_first_pass": "pass"}
    ]) == 1

    # Non-copilot worker records
    assert wr.copilot_effective_capability([
        {"worker": "flash", "tier": 2, "failure": "none", "ci_first_pass": "pass"}
    ]) == 1

    # 1 clean tier-1 record -> trial tier 2
    clean_t1 = {"worker": "copilot-auto", "model": "auto", "tier": 1, "failure": "none",
                "escalated": False, "ci_first_pass": "pass", "rework_rounds": 0}
    assert wr.copilot_effective_capability([clean_t1]) == 2

    # 1 clean tier-1 record with n/a first pass and 0 rework -> trial tier 2
    clean_t1_na = {"worker": "copilot-auto", "model": "auto", "tier": 1, "failure": "none",
                   "escalated": False, "ci_first_pass": "n/a", "rework_rounds": 0}
    assert wr.copilot_effective_capability([clean_t1_na]) == 2

    # 1 unclean tier-1 record -> tier 1
    fail_t1 = {"worker": "copilot-auto", "model": "auto", "tier": 1, "failure": "model",
               "escalated": False, "ci_first_pass": "fail", "rework_rounds": 0}
    assert wr.copilot_effective_capability([fail_t1]) == 1

    # 1 tier-2 trial record (even if failed) -> tier 2 allowed for trial
    trial_t2 = {"worker": "copilot-auto", "model": "auto", "tier": 2, "failure": "model",
                "escalated": False, "ci_first_pass": "fail", "rework_rounds": 1}
    assert wr.copilot_effective_capability([trial_t2]) == 2

    # 2 tier-2 records: both failed -> demoted to 1
    assert wr.copilot_effective_capability([trial_t2, trial_t2]) == 1

    # 2 tier-2 records: 1 clean with rework 0, 1 failed -> clean rate 50%, zero rework >= 1 -> tier 2
    clean_t2 = {"worker": "copilot-auto", "model": "auto", "tier": 2, "failure": "none",
                "escalated": False, "ci_first_pass": "pass", "rework_rounds": 0}
    assert wr.copilot_effective_capability([clean_t2, trial_t2]) == 2

    # 2 tier-2 records: 2 clean but both had rework=1 -> zero_rework is 0 -> demoted to 1
    clean_t2_rework = {"worker": "copilot-auto", "model": "auto", "tier": 2, "failure": "none",
                       "escalated": False, "ci_first_pass": "pass", "rework_rounds": 1}
    assert wr.copilot_effective_capability([clean_t2_rework, clean_t2_rework]) == 1

    # 3 tier-2 records, clean with rework 0, but actual_model is flash -> tier 2
    flash_t2 = {**clean_t2, "actual_model": "mai-code-2-flash"}
    assert wr.copilot_effective_capability([flash_t2, flash_t2, flash_t2]) == 2

    # 3 tier-2 records, clean with rework 0, actual_model is non-flash/mini/haiku -> promoted to 3
    sonnet_t2 = {**clean_t2, "actual_model": "claude-3.5-sonnet"}
    assert wr.copilot_effective_capability([flash_t2, flash_t2, sonnet_t2]) == 3

    # Gemini pro model ('gemini' contains substring 'mini' as part of 'gemini', must NOT be misclassified as 'mini')
    gemini_pro_t2 = {**clean_t2, "actual_model": "gemini-2.5-pro"}
    assert wr.copilot_effective_capability([flash_t2, flash_t2, gemini_pro_t2]) == 3

    # P2-3: 3 clean flash records + 1 non-clean strong-model record (rework=1) -> must NOT promote to 3
    sonnet_t2_rework = {**sonnet_t2, "rework_rounds": 1}
    assert wr.copilot_effective_capability([flash_t2, flash_t2, flash_t2, sonnet_t2_rework]) == 2

    # 3 tier-2 records, clean with rework 0, but one escalated -> not promoted to 3
    esc_t2 = {**sonnet_t2, "escalated": True}
    assert wr.copilot_effective_capability([sonnet_t2, sonnet_t2, esc_t2]) == 2


def test_spec_307_rank_dynamic_copilot_capability() -> None:
    ps = pools(copilot=pool("copilot", 0.99))
    now = wr.datetime.now(wr.UTC)

    # Without outcomes: required tier 2 excludes copilot-auto
    el_base, sk_base = wr.rank(2, ps, now=now, outcomes=None)
    assert not any(e["worker"] == "copilot-auto" for e in el_base)

    # With outcomes promoting to tier 2: required tier 2 includes copilot-auto
    outcomes_t2 = [{"worker": "copilot-auto", "model": "auto", "tier": 1, "failure": "none",
                    "escalated": False, "ci_first_pass": "pass", "rework_rounds": 0}]
    el_t2, sk_t2 = wr.rank(2, ps, now=now, outcomes=outcomes_t2)
    cop_entry = next(e for e in el_t2 if e["worker"] == "copilot-auto")
    assert cop_entry["capability"] == 2

    # Required tier 3 excludes copilot-auto at tier 2
    el_t3, sk_t3 = wr.rank(3, ps, now=now, outcomes=outcomes_t2)
    assert not any(e["worker"] == "copilot-auto" for e in el_t3)

    # With outcomes promoting to tier 3: required tier 3 includes copilot-auto
    sonnet_t2 = {"worker": "copilot-auto", "model": "auto", "tier": 2, "failure": "none",
                 "escalated": False, "ci_first_pass": "pass", "rework_rounds": 0, "actual_model": "claude-3.5-sonnet"}
    outcomes_t3 = [sonnet_t2, sonnet_t2, sonnet_t2]
    el_t3_promoted, _ = wr.rank(3, ps, now=now, outcomes=outcomes_t3)
    cop_entry_t3 = next(e for e in el_t3_promoted if e["worker"] == "copilot-auto")
    assert cop_entry_t3["capability"] == 3


def test_spec_307_record_actual_model_from_evidence(tmp_path: Path) -> None:
    rf = tmp_path / "records.jsonl"
    ev1 = tmp_path / "ev1"
    ev1.mkdir()
    (ev1 / "result.json").write_text(json.dumps({
        "actual_model": "mai-code-2-flash",
        "usage": {"total_tokens": 120},
    }), encoding="utf-8")

    ev2 = tmp_path / "ev2"
    ev2.mkdir()
    (ev2 / "result.json").write_text(json.dumps({
        "actual_model": "claude-sonnet-3.5",
        "usage": {"total_tokens": 200},
    }), encoding="utf-8")

    ev3 = tmp_path / "ev3"
    ev3.mkdir()
    (ev3 / "result.json").write_text(json.dumps({
        "actual_model": "mai-code-2-flash",
        "usage": {"total_tokens": 150},
    }), encoding="utf-8")

    # Record single evidence (tier omitted -> defaults to baseline 1 on empty record file)
    entry1 = wr.record("task-1", "feature", "copilot-auto", ci_first_pass="pass", evidence=ev1, record_file=rf)
    assert entry1.get("actual_model") == "mai-code-2-flash"
    assert entry1["tier"] == 1

    # Record multiple evidence with distinct actual models (tier omitted -> defaults to effective capability 2!)
    entry2 = wr.record("task-2", "feature", "copilot-auto", ci_first_pass="pass", evidence=[ev1, ev2, ev3], record_file=rf)
    assert entry2.get("actual_model") == "mai-code-2-flash,claude-sonnet-3.5"
    assert entry2["tier"] == 2

    lines = [json.loads(line) for line in rf.read_text(encoding="utf-8").splitlines()]
    assert len(lines) == 2
    assert lines[0]["actual_model"] == "mai-code-2-flash"
    assert lines[1]["actual_model"] == "mai-code-2-flash,claude-sonnet-3.5"


def test_spec_307_report_modelli_display_and_copilot_spend(tmp_path: Path) -> None:
    now = wr.datetime(2026, 11, 18, 12, 0, 0, tzinfo=wr.UTC)
    rf = tmp_path / "records.jsonl"

    records = [
        {
            "at": "2026-11-18T10:00:00Z",
            "task": "task-1",
            "kind": "feature",
            "worker": "copilot-auto",
            "model": "auto",
            "tier": 2,
            "ci_first_pass": "pass",
            "rework_rounds": 0,
            "escalated": False,
            "actual_model": "mai-code-2-flash",
            "spend": {"runs": 1, "tokens": 500},
        },
        {
            "at": "2026-11-18T11:00:00Z",
            "task": "task-2",
            "kind": "feature",
            "worker": "copilot-auto",
            "model": "auto",
            "tier": 2,
            "ci_first_pass": "pass",
            "rework_rounds": 0,
            "escalated": False,
            "actual_model": "mai-code-2-flash",
            "spend": {"runs": 1, "tokens": 700},
        },
    ]
    rf.write_text("\n".join(json.dumps(r) for r in records) + "\n", encoding="utf-8")

    coord_turns = [{"pool": "copilot", "session": "s1", "tokens": 0}]
    rep = wr.report(days=7, record_file=rf, now=now, coordinator_turns=coord_turns)
    assert "- auto (copilot-auto, modelli: mai-code-2-flash×2): 2 compiti" in rep
    assert "- Pool copilot: coordinatore 1 turni (0 token, 0%), worker 2 compiti (1200 token)" in rep

    # Test with distinct models
    records[1]["actual_model"] = "claude-3.5-sonnet"
    rf.write_text("\n".join(json.dumps(r) for r in records) + "\n", encoding="utf-8")
    rep2 = wr.report(days=7, record_file=rf, now=now, coordinator_turns=coord_turns)
    assert "- auto (copilot-auto, modelli: mai-code-2-flash, claude-3.5-sonnet): 2 compiti" in rep2


def _temp_file(tmp_path: Path, pools: list[object], scores: dict[str, int] | None = None) -> Path:
    target = tmp_path / "temp-pools.json"
    target.write_text(json.dumps({
        "index": {"name": "public intelligence index", "url": "https://example.invalid/index"},
        "reference": "luna", "scores": {"luna": 28, "sol": 40} if scores is None else scores,
        "coding_reference": "luna", "coding_scores": {"luna": 35, "sol": 45},
        "read_at": "2026-11-20", "pools": pools,
    }), encoding="utf-8")
    return target


def _pool(name: str, key: Path, score: int | None = 43, coding_score: int | None = 45, **extra: object) -> dict[str, object]:
    entry: dict[str, object] = {"name": name, "provider": "free", "base_url": "https://example.invalid/v1",
                                "model": f"{name}:free", "key_file": str(key), "free_list": "openai_models",
                                "rate_limits": "free", "data_policy": "public",
                                "live_status": "ok", "live_ok_at": "2026-11-20T10:00:00Z", **extra}
    if score is not None:
        entry["index_score"] = score
    if coding_score is not None:
        entry["coding_index"] = coding_score
    return entry


def _fresh_lists(tmp_path: Path, ids: list[str], now: datetime, source: str = "https://example.invalid/v1") -> None:
    now_str = now.strftime("%Y-%m-%dT%H:%M:%SZ")
    pricing = {i: {"prompt": 0, "completion": 0} for i in ids}
    probes = {i: {"status": "ok", "code": 200, "answered": True, "at": now_str} for i in ids}
    (tmp_path / "temp-pool-lists.json").write_text(json.dumps({
        "sources": {source: {"ids": ids, "pricing": pricing, "read_at": now_str}},
        "probes": probes,
    }), encoding="utf-8")


def _refuse(*_args: object) -> object:
    raise OSError("no network in tests")


def test_temporary_pool_admitted_by_index_score_at_its_tier(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    key = tmp_path / "pool.key"
    key.write_text("secret", encoding="utf-8")
    target = _temp_file(tmp_path, [_pool("high", key, 43), _pool("mid", key, 30), _pool("low", key, 20),
                                   _pool("none", key, None)])
    monkeypatch.setenv("TEMP_POOLS_FILE", str(target))
    now = datetime(2026, 11, 20, 10, 0, tzinfo=UTC)
    _fresh_lists(tmp_path, ["high:free", "mid:free", "low:free", "none:free"], now)
    entries = wr.load_temp_pools()
    pools = {f"temp-{e['name']}": wr.temp_pool_read(e, now, opener=_refuse) for e in entries}
    models = wr.temp_models([])
    assert {m.key: m.capability for m in models} == {"temp-high": 3, "temp-mid": 1, "temp-low": 0, "temp-none": 0}
    assert pools["temp-high"].free == 1.0 and pools["temp-mid"].free == 1.0
    ranked, skipped = wr.rank(3, pools, models=models, now=now)
    assert [e["worker"] for e in ranked] == ["temp-high"]
    assert {s["worker"]: s["skipped"] for s in skipped} == {"temp-low": "below_index", "temp-none": "unindexed"}
    assert [e["worker"] for e in wr.rank(2, pools, models=models, now=now)[0]] == ["temp-high"]
    assert [e["worker"] for e in wr.rank(1, pools, models=models, now=now)[0]] == ["temp-mid", "temp-high"]
    line = wr.summary_line(pools, [])
    assert "temp-high 100% free (listed, index 43)" in line and "temp-low unavailable (below_index)" in line


def test_temporary_pool_tier_moves_with_outcomes_not_smoke_runs(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    key = tmp_path / "pool.key"
    key.write_text("secret", encoding="utf-8")
    monkeypatch.setenv("TEMP_POOLS_FILE", str(_temp_file(tmp_path, [_pool("high", key, 43)])))
    smoke = [{"worker": "temp-high", "task": f"tempsmoke-{n}", "tier": 2, "ci_first_pass": "fail",
              "failure": "model"} for n in ("a", "b", "c")]
    assert wr.temp_models(smoke)[0].capability == 3
    failing = [{"worker": "temp-high", "task": f"t{n}", "tier": 2, "ci_first_pass": "fail", "failure": "model"}
               for n in range(3)]
    assert wr.temp_models(failing)[0].capability == 1
    harness = [{**r, "failure": "harness"} for r in failing]
    assert wr.temp_models(harness)[0].capability == 3


def test_temporary_pool_liveness_follows_the_free_list(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    key = tmp_path / "pool.key"
    key.write_text("secret", encoding="utf-8")
    target = _temp_file(tmp_path, [_pool("a", key)])
    monkeypatch.setenv("TEMP_POOLS_FILE", str(target))
    now = datetime(2026, 11, 20, 10, 0, tzinfo=UTC)
    entries = wr.load_temp_pools()
    assert [e["name"] for e in entries] == ["a"] and "expires_at" not in entries[0]  # no hand-written expiry
    _fresh_lists(tmp_path, ["other:free"], now)
    assert wr.temp_pool_read(entries[0], now, opener=_refuse).reason == "not_listed"
    _fresh_lists(tmp_path, ["a:free"], now - timedelta(days=2))  # list and proof both stale (a proof lasts 24 h)
    assert wr.temp_pool_read(entries[0], now, opener=_refuse).reason == "list_unreadable"
    seen: list[tuple[str, dict[str, str]]] = []

    def opener(url: str, headers: dict[str, str], timeout: float) -> object:
        seen.append((url, headers))
        if url.endswith("/models"):
            return {"data": [{"id": "a:free", "pricing": {"prompt": 0, "completion": 0}}, {"id": "a"}, {"id": "paid-model"}]}
        return {"choices": [{"message": {"content": "OK"}}]}

    assert wr.temp_pool_read(entries[0], now, opener=opener).free == 1.0
    assert seen == [
        ("https://example.invalid/v1/models", {"Authorization": "Bearer secret"}),
        ("https://example.invalid/v1/chat/completions", {
            "Content-Type": "application/json",
            "Accept": "application/json",
            "User-Agent": "jarvisos-worker-routing/1",
            "Authorization": "Bearer secret",
        }),
    ]
    cache = json.loads((tmp_path / "temp-pool-lists.json").read_text(encoding="utf-8"))
    assert cache["sources"]["https://example.invalid/v1"]["ids"] == ["a:free"]
    assert cache["probes"]["a:free"]["status"] == "ok"
    assert cache["probes"]["a:free"]["code"] == 200
    assert cache["probes"]["a:free"]["answered"] is True
    assert "secret" not in (tmp_path / "temp-pool-lists.json").read_text(encoding="utf-8")
    assert wr.temp_pool_read(entries[0], now + timedelta(minutes=29), opener=_refuse).free == 1.0  # cached (list TTL is now 30 min)
    key.unlink()
    assert wr.temp_pool_read(entries[0], now, opener=_refuse).reason == "no_key"


def test_fetch_free_ids_reads_zen_cost_prices_and_fails_closed() -> None:
    entry = {"free_list": "opencode_zen"}
    document = {"data": [
        {"id": "zero-free", "cost": {"text": {
            "input": {"price": 0, "cache": {"read": 0}}, "output": {"price": 0},
        }}},
        {"id": "paid-free", "cost": {"text": {
            "input": {"price": 0}, "output": {"price": 0.001},
        }}},
        {"id": "unknown-free"},
        {"id": "partial-free", "cost": {"text": {"input": {"price": 0}, "output": {}}}},
        {"id": "boolean-free", "cost": {"text": {
            "input": {"price": True}, "output": {"price": 0},
        }}},
        {"id": "nonnumeric-free", "cost": {"text": {
            "input": {"price": "unknown"}, "output": {"price": 0},
        }}},
        {"id": "pricing-free", "pricing": {"prompt": 0, "completion": 0}},
    ]}

    def opener(url: str, headers: dict[str, str], timeout: float) -> object:
        assert url == wr.ZEN_MODELS_URL and headers == {}
        return document

    ids = wr.fetch_free_ids(entry, opener=opener)
    assert ids == ["pricing-free", "zero-free"]
    assert ids.pricing == {
        "zero-free": {"prompt": 0, "completion": 0},
        "paid-free": {"prompt": 0, "completion": 0.001},
        "partial-free": {"prompt": 0, "completion": None},
        "boolean-free": {"prompt": True, "completion": 0},
        "nonnumeric-free": {"prompt": "unknown", "completion": 0},
        "pricing-free": {"prompt": 0, "completion": 0},
    }


def test_temporary_pool_malformed_and_zen_entries(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    key = tmp_path / "pool.key"
    key.write_text("secret", encoding="utf-8")
    zen = {"name": "zen", "provider": "OpenCode Zen", "model": "some-model-free", "free_list": "opencode_zen",
           "index_score": 33, "coding_index": 38, "rate_limits": "", "data_policy": "",
           "live_status": "ok", "live_ok_at": "2026-11-20T10:00:00Z"}
    target = _temp_file(tmp_path, [
        _pool("broken", key, base_url="http://plain.invalid/v1"),
        zen,
        "not an object",
        _pool("zen", key),
        _pool("nolist", key, free_list="somewhere"),
    ])
    monkeypatch.setenv("TEMP_POOLS_FILE", str(target))
    entries = wr.load_temp_pools()
    # bad entries get synthetic names; a duplicate name never shadows the first usable entry
    assert [e["name"] for e in entries] == ["invalid#0", "zen", "invalid#2", "invalid#3", "invalid#4"]
    assert entries[1]["key_file"] is None and entries[1]["base_url"] is None
    now = datetime(2026, 11, 20, 10, 0, tzinfo=UTC)
    seen: list[str] = []

    def opener(url: str, headers: dict[str, str], timeout: float) -> object:
        seen.append(url)
        if url.endswith("/models"):
            assert headers == {}
            return {"data": [{"id": "some-model-free", "pricing": {"prompt": 0, "completion": 0}}, {"id": "some-model"}]}
        raise AssertionError("Zen probes go through the OpenCode CLI, not the HTTP API")

    monkeypatch.setattr(wr.opencode_worker, "opencode_binary", lambda: "fake-opencode")
    monkeypatch.setattr(wr.opencode_worker, "probe_sandbox_argv", lambda binary, scratch: ["bwrap", "--"])
    monkeypatch.setattr(wr.subprocess, "run",
                        lambda argv, **kwargs: subprocess.CompletedProcess(
                            argv, 0, stdout=json.dumps({"type": "text", "part": {"type": "text", "text": "OK"}}),
                            stderr=""))
    pools = {f"temp-{e['name']}": wr.temp_pool_read(e, now, opener=opener) for e in entries}
    assert pools["temp-zen"].free == 1.0 and seen == [wr.ZEN_MODELS_URL]
    _, skipped = wr.rank(1, pools, models=wr.temp_models([]), now=now)
    assert {s["worker"]: s["skipped"] for s in skipped} == {
        "temp-invalid#0": "invalid", "temp-invalid#2": "invalid", "temp-invalid#3": "invalid",
        "temp-invalid#4": "invalid"}
    assert "temp-invalid#0 unavailable (invalid)" in wr.summary_line(pools, [])


def test_temporary_pool_bridge_suspect_skips_until_cleared(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    key = tmp_path / "pool.key"
    key.write_text("secret", encoding="utf-8")
    monkeypatch.setenv("TEMP_POOLS_FILE", str(_temp_file(tmp_path, [_pool("a", key)])))
    now = datetime(2026, 11, 20, 10, 0, tzinfo=UTC)
    _fresh_lists(tmp_path, ["a:free"], now)
    entry = wr.load_temp_pools()[0]
    wr.set_bridge_state("temp-a", "suspect", now)
    assert wr.temp_pool_read(entry, now, opener=_refuse).reason == "bridge_suspect"
    assert wr.temp_models([])[0].capability == 3  # the bridge state never sets a tier
    wr.set_bridge_state("temp-a", "ok", now)
    assert wr.temp_pool_read(entry, now, opener=_refuse).free == 1.0
    assert not hasattr(wr, "qualify_temp_pool")


def test_free_list_read_refuses_plain_http_and_redirects() -> None:
    with pytest.raises(ValueError):
        wr._http_get_json("http://example.invalid/models", {"Authorization": "Bearer k"}, 1.0)
    request = wr.urllib.request.Request("https://example.invalid/models", headers={"Authorization": "Bearer k"})
    with pytest.raises(wr.urllib.error.HTTPError):
        wr._NoRedirect().redirect_request(request, None, 302, "Found", {}, "https://elsewhere.invalid/")


def test_nonzero_source_price_disqualifies_pool_even_if_pool_claims_price_zero(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    key = tmp_path / "pool.key"
    key.write_text("secret", encoding="utf-8")
    target = _temp_file(tmp_path, [_pool("a", key, pricing={"prompt": 0, "completion": 0})])
    monkeypatch.setenv("TEMP_POOLS_FILE", str(target))
    now = datetime(2026, 11, 20, 10, 0, tzinfo=UTC)
    now_str = now.strftime("%Y-%m-%dT%H:%M:%SZ")
    lists_file = tmp_path / "temp-pool-lists.json"
    lists_file.write_text(json.dumps({
        "sources": {
            "https://example.invalid/v1": {
                "ids": ["a:free"],
                "read_at": now_str,
                "pricing": {"a:free": {"prompt": 0.002, "completion": 0.002}},
            }
        },
        "probes": {"a:free": {"status": "ok", "code": 200, "answered": True, "at": now_str}},
    }), encoding="utf-8")
    entry = wr.load_temp_pools()[0]
    res = wr.temp_pool_read(entry, now, opener=_refuse)
    assert res.free is None
    assert res.reason == "nonzero_price"


def test_active_throttled_exhausted_alone_do_not_satisfy_live_response_proof(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    key = tmp_path / "pool.key"
    key.write_text("secret", encoding="utf-8")
    target = _temp_file(tmp_path, [
        _pool("active_pool", key, live_status="active", live_ok_at="2026-11-20T10:00:00Z"),
        _pool("throttled_pool", key, live_status="throttled", live_ok_at="2026-11-20T10:00:00Z"),
        _pool("exhausted_pool", key, live_status="exhausted", live_ok_at="2026-11-20T10:00:00Z"),
    ])
    monkeypatch.setenv("TEMP_POOLS_FILE", str(target))
    now = datetime(2026, 11, 20, 10, 0, tzinfo=UTC)
    now_str = now.strftime("%Y-%m-%dT%H:%M:%SZ")
    lists_file = tmp_path / "temp-pool-lists.json"
    lists_file.write_text(json.dumps({
        "sources": {
            "https://example.invalid/v1": {
                "ids": ["active_pool:free", "throttled_pool:free", "exhausted_pool:free"],
                "read_at": now_str,
                "pricing": {
                    "active_pool:free": {"prompt": 0, "completion": 0},
                    "throttled_pool:free": {"prompt": 0, "completion": 0},
                    "exhausted_pool:free": {"prompt": 0, "completion": 0},
                },
            }
        },
        "probes": {
            "active_pool:free": {"status": "active", "at": now_str},
            "throttled_pool:free": {"status": "throttled", "at": now_str},
            "exhausted_pool:free": {"status": "exhausted", "at": now_str},
        },
    }), encoding="utf-8")
    entries = wr.load_temp_pools()
    for e in entries:
        res = wr.temp_pool_read(e, now, opener=_refuse)
        assert res.free is None
        assert res.reason == "missing_proof"


def test_temp_pool_rejected_live_never_restored_from_snapshot_and_not_persisted(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    key = tmp_path / "pool.key"
    key.write_text("secret", encoding="utf-8")
    target = _temp_file(tmp_path, [_pool("zen", key, 43)])
    monkeypatch.setenv("TEMP_POOLS_FILE", str(target))
    now = datetime.now(UTC)
    now_str = wr._iso(now)

    # 1. temp pool rejected live (probe 404)
    (tmp_path / "temp-pool-lists.json").write_text(json.dumps({
        "sources": {
            "https://example.invalid/v1": {
                "ids": ["zen:free"],
                "pricing": {"zen:free": {"prompt": 0, "completion": 0}},
                "read_at": now_str,
            }
        },
        "probes": {
            "zen:free": {"status": "error", "code": 404, "answered": False, "at": now_str},
        },
    }), encoding="utf-8")

    quota = tmp_path / "quota.json"
    quota.write_text(json.dumps({
        "schema": wr.SNAPSHOT_SCHEMA,
        "as_of": now_str,
        "pools": {
            "codex": {"as_of": now_str, "windows": {"5h": 1.0, "weekly": 0.8}},
            "temp-zen": {"as_of": now_str, "windows": {"main": 1.0}},
        },
    }), encoding="utf-8")

    # apply_snapshot: temp pool rejected live with fresh snapshot entry stays unreadable
    # normal subscription pool (codex) still falls back to fresh snapshot
    live = {
        "temp-zen": wr.unreadable("temp-zen", "probe_404"),
        "codex": wr.unreadable("codex", "timeout"),
        "gemini": pool("gemini", 0.0),
    }
    snap = wr.load_snapshot([quota])
    resolved = wr.apply_snapshot(live, snap, now)
    assert resolved["temp-zen"].free is None
    assert resolved["temp-zen"].reason == "probe_404"
    assert resolved["codex"].source == "snapshot"
    assert resolved["codex"].free == pytest.approx(0.8)

    # resolve_pools: rejected live pool stays unreadable, codex falls back to snapshot
    entries = wr.load_temp_pools()
    assert len(entries) == 1
    monkeypatch.setattr(wr, "read_pools", lambda: {
        "temp-zen": wr.temp_pool_read(entries[0], now, opener=_refuse),
        "codex": wr.unreadable("codex", "timeout"),
        "gemini": pool("gemini", 0.0),
    })
    resolved_pools = wr.resolve_pools([quota], now=now)
    assert resolved_pools["temp-zen"].free is None
    assert resolved_pools["temp-zen"].reason == "probe_404"
    assert resolved_pools["codex"].source == "snapshot"
    assert resolved_pools["codex"].free == pytest.approx(0.8)

    # cmd_pick: temp pool rejected live is not picked; codex (terra) is chosen via snapshot fallback
    wr._cache.update(at=None, line=None, ttl=0.0)
    assert wr.main(["pick", "--difficulty", "medium", "--risk", "low", "--json", "--quota-file", str(quota)]) == 3
    data = json.loads(capsys.readouterr().out)
    assert data["worker"] == "terra"
    assert data["source"] == "snapshot"
    assert data["status"] == "snapshot_only" and data["command"] is None
    assert not any(a["worker"] == "temp-zen" for a in data.get("alternatives", []))
    assert any(s["worker"] == "temp-zen" and s["skipped"] == "probe_404" for s in data.get("skipped", []))
    wr._cache.update(at=None, line=None, ttl=0.0)

    # write_snapshot: never persists temporary pools even when live
    snap_out = tmp_path / "snap_out.json"
    live_pools = {
        "temp-zen": wr.Pool("temp-zen", {"main": 1.0}, 1.0, None, "live"),
        "codex": wr.Pool("codex", {"5h": 0.8}, 0.8, None, "live"),
    }
    assert wr.write_snapshot(snap_out, live_pools, now)
    persisted = json.loads(snap_out.read_text(encoding="utf-8"))
    assert "temp-zen" not in persisted["pools"]
    assert "codex" in persisted["pools"]

    # write_snapshot with only temp pools live writes nothing and returns False
    snap_only_temp = tmp_path / "only_temp.json"
    assert not wr.write_snapshot(snap_only_temp, {"temp-zen": live_pools["temp-zen"]}, now)
    assert not snap_only_temp.exists()


def test_excluded_pool_stays_out_of_routing_until_its_date(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    file = tmp_path / "worker-exclusions.json"
    file.write_text(json.dumps({"claude": "2027-01-04T00:00:00Z", "codex": "2026-12-01T00:00:00Z", "bad": "x"}),
                    encoding="utf-8")
    monkeypatch.setenv("WORKER_EXCLUSIONS_FILE", str(file))
    now = datetime(2026, 12, 30, 12, 0, tzinfo=UTC)
    assert set(wr.load_exclusions(now)) == {"claude", "bad"}  # an entry that cannot be read keeps its pool excluded
    pools = {"claude": wr.Pool("claude", {"5h": 0.9}, 0.9), "codex": wr.Pool("codex", {"5h": 0.9}, 0.9)}
    out = wr.apply_exclusions(pools, now)
    assert out["claude"].free is None and out["claude"].reason == "excluded_until_2027-01-04"
    assert out["codex"].free == 0.9
    assert wr.apply_exclusions(pools, datetime(2027, 1, 4, tzinfo=UTC))["claude"].free == 0.9


def test_gemini_free_list_is_every_listed_model_at_zero_price(tmp_path: Path) -> None:
    key = tmp_path / "k"
    key.write_text("secret", encoding="utf-8")
    entry = {"free_list": "gemini_free", "base_url": "https://example.invalid/v1beta/openai", "key_file": key}
    seen: list[str] = []

    def opener(url: str, headers: dict[str, str], timeout: float) -> object:
        seen.append(url)
        return {"data": [{"id": "models/gemini-x"}, {"id": "gemini-y"}]}

    ids = wr.fetch_free_ids(entry, opener=opener)
    assert seen == ["https://example.invalid/v1beta/openai/models"]
    assert ids == ["gemini-x", "gemini-y"] and ids.pricing["gemini-x"] == {"prompt": 0, "completion": 0}


def test_exclusions_fail_closed(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    target = tmp_path / "worker-exclusions.json"
    monkeypatch.setenv("WORKER_EXCLUSIONS_FILE", str(target))
    now = datetime(2026, 12, 30, 12, 0, tzinfo=UTC)
    assert wr.load_exclusions(now) == {}  # no file: no exclusions
    target.write_text(json.dumps({"claude": "2027-01-04T00:00:00", "codex": "not a date", "gemini": "2026-12-01T00:00:00Z"}),
                      encoding="utf-8")
    got = wr.load_exclusions(now)
    assert got["claude"] == datetime(2027, 1, 4, tzinfo=UTC)  # no zone: UTC
    assert "codex" in got  # cannot be read: stays excluded
    assert "gemini" not in got  # a date that has passed ends it
    target.write_text("{not json", encoding="utf-8")
    assert set(wr.load_exclusions(now)) == {"claude"}
    target.write_text("[1, 2]", encoding="utf-8")
    assert set(wr.load_exclusions(now)) == {"claude"}

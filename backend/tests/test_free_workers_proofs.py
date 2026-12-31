"""Proofs, exhaustion, the billing canary and the printed command of the free worker pools."""
from __future__ import annotations

import importlib.util
import json
import socket
import subprocess
import sys
import textwrap
import time
import urllib.error
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

SCRIPTS = Path(__file__).resolve().parents[2] / "scripts"
SPEC = importlib.util.spec_from_file_location("worker_routing", SCRIPTS / "worker_routing.py")
assert SPEC and SPEC.loader
wr = importlib.util.module_from_spec(SPEC)
sys.modules.setdefault("worker_routing", wr)
SPEC.loader.exec_module(wr)
NOW = datetime(2026, 12, 30, 12, 0, tzinfo=UTC)


def _pools_file(tmp_path: Path, free_list: str = "openai_models") -> Path:
    key = tmp_path / "key"
    key.write_text("secret", encoding="utf-8")
    target = tmp_path / "temp-pools.json"
    target.write_text(json.dumps({
        "reference": "luna", "scores": {"luna": 24},
        "pools": [{"name": "a", "provider": "Free", "base_url": "https://example.invalid/v1", "model": "a:free",
                   "key_file": str(key), "free_list": free_list, "index_score": 40,
                   "rate_limits": "x", "data_policy": "public"}],
    }), encoding="utf-8")
    return target


def test_pick_command_waits_for_a_slow_proof_and_it_lands(tmp_path: Path) -> None:
    """The real command, in its own process, with a probe that takes seconds: the proof must be on disk after exit."""
    target = _pools_file(tmp_path)
    script = textwrap.dedent(f"""
        import sys, time
        sys.path.insert(0, {str(SCRIPTS)!r})
        import worker_routing as wr
        def listing(url, headers, timeout):
            return {{"data": [{{"id": "a:free", "pricing": {{"prompt": 0, "completion": 0}}}}]}}
        def slow_probe(entry, model_id, now, prober=None, opener=None, timeout=0):
            time.sleep(3)
            return {{"status": "ok", "code": 200, "answered": True, "at": now.strftime("%Y-%m-%dT%H:%M:%SZ")}}
        wr._http_get_json = listing
        wr.probe_pool_model = slow_probe
        wr.READERS = {{}}
        sys.exit(wr.main(["summary"]))
    """)
    started = time.monotonic()
    done = subprocess.run([sys.executable, "-c", script], capture_output=True, text=True, timeout=120,
                          env={"TEMP_POOLS_FILE": str(target), "PATH": "/usr/bin:/bin", "HOME": str(tmp_path),
                                "RELAY_CONTINUITY_DIR": str(tmp_path / "continuity")})
    assert done.returncode == 0, done.stderr
    assert time.monotonic() - started >= 3  # the process stayed for its probe
    lists = json.loads((tmp_path / "temp-pool-lists.json").read_text(encoding="utf-8"))
    assert lists["probes"]["a:free"]["status"] == "ok"


def test_a_recorded_successful_job_is_a_proof_and_a_fresh_proof_is_not_probed_again(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("TEMP_POOLS_FILE", str(_pools_file(tmp_path)))
    entry = wr.load_temp_pools()[0]
    stamp = (NOW - timedelta(hours=5)).strftime("%Y-%m-%dT%H:%M:%SZ")
    monkeypatch.setattr(wr, "load_records", lambda path=None: [
        {"worker": "temp-a", "failure": "none", "ci_first_pass": "pass", "at": stamp}])
    assert wr._needs_probe(entry, "a:free", {}, NOW) is False
    monkeypatch.setattr(wr, "load_records", lambda path=None: [])
    assert wr._needs_probe(entry, "a:free", {}, NOW) is True
    ok = {"probes": {"a:free": {"status": "ok", "code": 200, "answered": True, "at": stamp}}}
    assert wr._needs_probe(entry, "a:free", ok, NOW) is False
    old = {"probes": {"a:free": {"status": "ok", "code": 200, "answered": True,
                                 "at": (NOW - timedelta(hours=25)).strftime("%Y-%m-%dT%H:%M:%SZ")}}}
    assert wr._needs_probe(entry, "a:free", old, NOW) is True
    err = {"probes": {"a:free": {"status": "error", "code": 429, "answered": False,
                                 "at": (NOW - timedelta(minutes=10)).strftime("%Y-%m-%dT%H:%M:%SZ")}}}
    assert wr._needs_probe(entry, "a:free", err, NOW) is False
    err["probes"]["a:free"]["at"] = (NOW - timedelta(minutes=40)).strftime("%Y-%m-%dT%H:%M:%SZ")
    assert wr._needs_probe(entry, "a:free", err, NOW) is True


def test_exhausted_until_a_date_or_until_a_newer_proof(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("TEMP_POOLS_FILE", str(_pools_file(tmp_path)))
    wr.set_bridge_state("temp-a", "exhausted", now=NOW, until=NOW + timedelta(hours=3))
    assert wr.bridge_info("temp-a", NOW + timedelta(hours=1))["state"] == "exhausted"
    assert wr.bridge_info("temp-a", NOW + timedelta(hours=4)) is None
    wr.set_bridge_state("temp-a", "exhausted", now=NOW)  # no reset given
    assert wr.bridge_info("temp-a", NOW + timedelta(days=3))["state"] == "exhausted"


def test_billing_canary_stops_the_gemini_route_for_good(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("TEMP_POOLS_FILE", str(_pools_file(tmp_path, "gemini_free")))
    entry = wr.load_temp_pools()[0]
    sent: list[dict[str, Any]] = []

    def refused(url: str, headers: dict[str, str], payload: dict[str, Any], timeout: float) -> tuple[int, Any]:
        sent.append(payload)
        raise urllib.error.HTTPError(url, 429, "quota", {}, None)  # type: ignore[arg-type]

    monkeypatch.setattr(wr, "_http_post_json", refused)
    wr.check_canary(entry, NOW)
    assert wr.canary_billed(entry) is False
    assert sent[0]["model"] == wr.CANARY_MODELS["gemini_free"] and sent[0]["max_tokens"] == 1

    monkeypatch.setattr(wr, "_http_post_json", lambda *args: (200, {"choices": []}))
    wr.check_canary(entry, NOW + timedelta(minutes=30))
    assert wr.canary_billed(entry) is True
    monkeypatch.setattr(wr, "_http_post_json", refused)  # sticky: a later refusal does not clear it
    wr.check_canary(entry, NOW + timedelta(hours=1))
    assert wr.canary_billed(entry) is True
    pool = wr.temp_pool_read(entry, NOW + timedelta(hours=1), opener=lambda *a: {"data": [{"id": "a:free"}]},
                             prober=lambda *a: {"status": "ok", "code": 200, "answered": True})
    assert pool.free is None and pool.reason == "billing_detected"


def test_the_printed_command_runs_the_installed_script_not_the_task_worktrees(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("TEMP_POOLS_FILE", str(_pools_file(tmp_path)))
    model = wr.Model("temp-a", "opencode", "a:free", "temp-a", 1)
    command = wr.bare_command(model)
    assert f"python3 {SCRIPTS / 'opencode_worker.py'} run --pool a " in command
    assert "scripts/opencode_worker.py" not in command.replace(str(SCRIPTS / "opencode_worker.py"), "")


def test_a_silent_server_is_dropped_by_idle_time(tmp_path: Path) -> None:
    spec = importlib.util.spec_from_file_location("free_model_monitor", SCRIPTS / "free_model_monitor.py")
    assert spec and spec.loader
    monitor = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(monitor)
    server = socket.socket()
    server.bind(("127.0.0.1", 0))
    server.listen(1)  # accepts the connection (kernel backlog) and never answers
    try:
        started = time.monotonic()
        with pytest.raises(OSError):
            monitor._http_get_text(f"http://127.0.0.1:{server.getsockname()[1]}/", {}, 1)
        assert time.monotonic() - started < 10
    finally:
        server.close()
    assert monitor.AA_IDLE_SECONDS > 0


# ---- per-day request allowance, review mode, index tiers ------------------------------------------------------------
GEMINI_DAILY_429 = (
    "You exceeded your current quota, please check your plan and billing details. For more information on this error, "
    "head to: https://aistudio.google.com/docs/rate-limits.\n* Quota exceeded for metric: "
    "generativelanguage.googleapis.com/generate_content_free_tier_requests, limit: 20, model: gemini-helium, "
    "description: Generate content requests per day limit exceeded on Free Tier.\nPlease retry in 10h22m48.063672399s.")


def _load_worker() -> Any:
    spec = importlib.util.spec_from_file_location("opencode_worker_t", SCRIPTS / "opencode_worker.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_the_real_daily_429_is_spent_with_its_reset_and_limit() -> None:
    worker = _load_worker()
    kind, reset = worker.classify_429("", GEMINI_DAILY_429)
    assert kind == "spent" and round(reset) == 37368 and worker.daily_limit("", GEMINI_DAILY_429) == 20


def test_requests_left_come_from_our_own_records_and_agentic_jobs_need_their_real_size(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("TEMP_POOLS_FILE", str(_pools_file(tmp_path, "gemini_free")))
    wr.set_pool_limit("temp-a", 20)
    stamp = lambda hours: (NOW - timedelta(hours=hours)).strftime("%Y-%m-%dT%H:%M:%SZ")  # noqa: E731
    rows = [{"pool": "a", "at": stamp(2), "requests": 9, "status": "succeeded"},
            {"pool": "a", "at": stamp(3), "requests": 7, "status": "succeeded"},
            {"pool": "a", "at": stamp(30), "requests": 5, "status": "succeeded"},  # yesterday: not counted
            {"pool": "other", "at": stamp(1), "requests": 4, "status": "succeeded"}]
    (tmp_path / "free-usage.jsonl").write_text("\n".join(json.dumps(r) for r in rows), encoding="utf-8")
    assert wr.allowance("temp-a", NOW) == (4, 20, 7)  # 20 - 16 left; the median job used 7


def test_gemini_pool_is_never_probed_and_a_review_still_runs_when_an_agentic_job_does_not_fit(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("TEMP_POOLS_FILE", str(_pools_file(tmp_path, "gemini_free")))
    entry = wr.load_temp_pools()[0]
    assert wr._needs_probe(entry, "a:free", {}, NOW) is False
    wr.set_pool_limit("temp-a", 20)
    (tmp_path / "free-usage.jsonl").write_text(json.dumps(
        {"pool": "a", "at": NOW.strftime("%Y-%m-%dT%H:%M:%SZ"), "requests": 15, "status": "succeeded"}), encoding="utf-8")
    pools = {"temp-a": wr.Pool("temp-a", {"free": 1.0}, 0.25, None, "live", {})}
    model = wr.Model("temp-a", "opencode", "a:free", "temp-a", 3)
    agentic, skipped = wr.rank(3, pools, models=(model,), now=NOW, kind="code", outcomes=[])
    assert not agentic and skipped[0]["skipped"].startswith("allowance_low_5_of_15")
    review, _ = wr.rank(3, pools, models=(model,), now=NOW, kind="review", outcomes=[])
    assert [e["worker"] for e in review] == ["temp-a"]


def test_review_mode_makes_one_request_and_saves_the_answer(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("TEMP_POOLS_FILE", str(_pools_file(tmp_path, "gemini_free")))
    worker = _load_worker()
    task = tmp_path / "task.md"
    task.write_text("Review this diff: +x", encoding="utf-8")
    seen: list[dict[str, Any]] = []

    def post(url: str, headers: dict[str, str], payload: dict[str, Any]) -> tuple[int, Any]:
        seen.append(payload)
        return 200, {"choices": [{"message": {"content": "Looks fine; one nit."}}]}

    args = worker.argparse.Namespace(pool="a", task_file=str(task), timeout=None, evidence_dir=str(tmp_path / "ev"))
    path, result = worker.execute_review(args, post=post)
    assert result["status"] == "succeeded" and len(seen) == 1 and "tools" not in seen[0]
    assert (tmp_path / "ev" / "answer.md").read_text(encoding="utf-8").startswith("Looks fine")
    usage = json.loads((tmp_path / "free-usage.jsonl").read_text(encoding="utf-8").splitlines()[-1])
    assert usage["requests"] == 1 and usage["pool"] == "a"


def test_a_free_model_is_tiered_by_its_index_against_the_workers_scores_and_the_hardest_task_gets_the_best(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    scores = {"luna": 16, "haiku": 22, "helium-medium": 40, "sonnet": 54, "sol": 48, "helium-high": 50}
    assert wr.start_tier(55, scores) == 3 and wr.start_tier(40, scores) == 2 and wr.start_tier(24, scores) == 1
    pools = {"temp-weak": wr.Pool("temp-weak", {"free": 1.0}, 1.0, None, "live", {}),
             "temp-strong": wr.Pool("temp-strong", {"free": 1.0}, 1.0, None, "live", {})}
    document = _pools_file(tmp_path)
    data = json.loads(document.read_text(encoding="utf-8"))
    data["pools"] = [{**data["pools"][0], "name": "weak", "model": "w:free", "index_score": 45},
                     {**data["pools"][0], "name": "strong", "model": "s:free", "index_score": 55}]
    data["scores"] = {**scores, "luna": 24}
    document.write_text(json.dumps(data), encoding="utf-8")
    monkeypatch.setenv("TEMP_POOLS_FILE", str(document))
    models = (wr.Model("temp-weak", "opencode", "w:free", "temp-weak", 3),
              wr.Model("temp-strong", "opencode", "s:free", "temp-strong", 3))
    ranked, _ = wr.rank(3, pools, models=models, now=NOW, kind="code", outcomes=[])
    assert [e["worker"] for e in ranked] == ["temp-strong", "temp-weak"]


ZEN_429 = ("Free usage limit reached. Free models work in OpenCode (https://opencode.ai); subscribe to OpenCode Go to keep "
           "going: https://opencode.ai/go?utm_source=gateway&utm_medium=refusal&utm_campaign=free-limit")


def test_zen_refusal_is_spent_with_no_reset_and_spends_every_zen_pool(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Text copied from the real refusal of 2026-12-30 (DeepSeek after 140 steps; Muse refused at its first request)."""
    key = tmp_path / "key"
    key.write_text("x", encoding="utf-8")
    target = tmp_path / "temp-pools.json"
    pool = {"provider": "Zen", "model": "m", "free_list": "opencode_zen", "index_score": 40, "rate_limits": "x",
            "data_policy": "public"}
    target.write_text(json.dumps({"reference": "luna", "scores": {"luna": 24},
                                  "pools": [{**pool, "name": "d"}, {**pool, "name": "m2"}]}), encoding="utf-8")
    monkeypatch.setenv("TEMP_POOLS_FILE", str(target))
    worker = _load_worker()
    assert worker.classify_429(json.dumps({"error": {"type": "provider.quota", "message": ZEN_429}}), "") == ("spent", None)
    worker._mark_exhausted("d", None)
    assert wr.bridge_info("temp-d")["state"] == "exhausted" and wr.bridge_info("temp-m2")["state"] == "exhausted"


def test_a_day_allowance_pool_spent_without_a_reset_comes_back_at_the_next_pacific_midnight(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("TEMP_POOLS_FILE", str(_pools_file(tmp_path, "gemini_free")))
    worker = _load_worker()
    assert worker.next_pacific_midnight(datetime(2026, 12, 30, 22, 0, tzinfo=UTC)) == datetime(2026, 12, 31, 8, 0, tzinfo=UTC)
    assert worker.next_pacific_midnight(datetime(2026, 7, 1, 3, 0, tzinfo=UTC)) == datetime(2026, 7, 1, 7, 0, tzinfo=UTC)  # PDT
    worker._mark_exhausted("a", None)
    info = wr.bridge_info("temp-a", datetime.now(UTC))
    assert info["state"] == "exhausted" and info.get("until")
    assert wr.bridge_info("temp-a", datetime.now(UTC) + timedelta(days=2)) is None  # the reset clears it


def test_review_has_no_time_limit_but_finds_a_dead_peer_by_keepalive_and_refuses_redirects(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("TEMP_POOLS_FILE", str(_pools_file(tmp_path, "gemini_free")))
    worker = _load_worker()
    seen: list[Any] = []

    class Opener:
        def open(self, request: object, timeout: float | None = None) -> object:
            seen.append(timeout)
            raise OSError("dead socket")

    real_opener = wr.keepalive_opener
    monkeypatch.setattr(wr, "keepalive_opener", lambda: Opener())
    monkeypatch.setattr(worker, "_routing", lambda: wr)
    task = tmp_path / "t.md"
    task.write_text("x", encoding="utf-8")
    worker.execute_review(worker.argparse.Namespace(pool="a", task_file=str(task), timeout=None, evidence_dir=str(tmp_path / "ev")))
    assert seen == [None]  # no limit on how long a model may think
    server = socket.socket()
    server.bind(("127.0.0.1", 0))
    server.listen(1)
    try:
        connection = wr._KeepAliveHTTPSConnection("127.0.0.1", server.getsockname()[1])
        monkeypatch.setattr(wr.http.client.HTTPSConnection, "connect",
                            lambda self: setattr(self, "sock", socket.create_connection(server.getsockname())))
        connection.connect()
        assert connection.sock.getsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE) == 1
        assert connection.sock.gettimeout() is None  # and no read limit
    finally:
        server.close()
    handlers = [type(h).__name__ for h in real_opener().handlers]
    assert "_NoRedirect" in handlers and "_KeepAliveHTTPSHandler" in handlers

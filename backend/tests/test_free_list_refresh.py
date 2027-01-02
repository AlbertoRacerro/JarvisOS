"""Offline tests for free-list refresh and panel/router source alignment."""
from __future__ import annotations

import importlib.util
import json
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from app.modules.coding import provider_quota as pq

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "worker_routing.py"
SPEC = importlib.util.spec_from_file_location("worker_routing_free_refresh_test", SCRIPT)
assert SPEC and SPEC.loader
wr = importlib.util.module_from_spec(SPEC)
sys.modules["worker_routing_free_refresh_test"] = wr
SPEC.loader.exec_module(wr)

NOW = datetime(2027, 1, 2, 18, 0, tzinfo=UTC)


def _iso(value: datetime) -> str:
    return value.strftime("%Y-%m-%dT%H:%M:%SZ")


def _write_state(tmp_path: Path, pool: dict[str, Any], source_key: str, model: str,
                 read_at: datetime) -> tuple[Path, Path]:
    pools_path = tmp_path / "temp-pools.json"
    pools_path.write_text(json.dumps({"reference_score": 28, "pools": [pool]}), encoding="utf-8")
    lists_path = tmp_path / "temp-pool-lists.json"
    lists_path.write_text(json.dumps({
        "sources": {
            source_key: {
                "ids": [model],
                "pricing": {model: {"prompt": 0, "completion": 0}},
                "read_at": _iso(read_at),
            }
        },
        "probes": {
            model: {"status": "ok", "code": 200, "answered": True, "at": _iso(NOW)},
        },
    }), encoding="utf-8")
    return pools_path, lists_path


def _isolate(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, pools_path: Path) -> None:
    monkeypatch.setenv("TEMP_POOLS_FILE", str(pools_path))
    monkeypatch.setenv("PREPAID_BALANCES_FILE", str(tmp_path / "missing-prepaid.json"))


def test_gemini_free_panel_and_router_use_the_same_source_key(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    key = tmp_path / "key"
    key.write_text("test-key", encoding="utf-8")
    base = "https://example.invalid/v1beta/openai"
    pool = {
        "name": "gemini-pool", "provider": "Gemini free tier", "model": "gemini-4-carbon",
        "free_list": "gemini_free", "base_url": base, "key_file": str(key),
        "index_score": 40, "rate_limits": "free", "data_policy": "public",
        "pricing": {"prompt": 0, "completion": 0},
    }
    pools_path, _ = _write_state(tmp_path, pool, base, "gemini-4-carbon", NOW)
    _isolate(monkeypatch, tmp_path, pools_path)
    monkeypatch.setattr(wr, "_job_proof", lambda *_args: None)

    models = pq.read_free_models(tmp_path, now=NOW)
    assert [m["id"] for m in models] == ["gemini-pool"]
    assert models[0]["model_id"] == "gemini-4-carbon"

    entry = wr.load_temp_pools(pools_path)[0]
    assert wr.temp_pool_read(entry, now=NOW).free == 1.0


def test_stale_list_refreshes_in_background_and_next_ui_read_recovers(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    pool = {
        "name": "zen-pool", "provider": "OpenCode Zen", "model": "zen-free",
        "free_list": "opencode_zen", "index_score": 40,
        "rate_limits": "free", "data_policy": "public",
    }
    stale = NOW - timedelta(hours=2)
    pools_path, lists_path = _write_state(tmp_path, pool, "opencode_zen", "zen-free", stale)
    _isolate(monkeypatch, tmp_path, pools_path)
    fresh_document = json.loads(lists_path.read_text(encoding="utf-8"))
    fresh_document["sources"]["opencode_zen"]["read_at"] = _iso(NOW)
    calls: list[Path] = []

    def refresh(path: Path) -> None:
        calls.append(path)
        lists_path.write_text(json.dumps(fresh_document), encoding="utf-8")

    monkeypatch.setattr(pq, "_schedule_free_list_refresh", refresh)

    # The first response fails closed on stale evidence; the refresh updates only the cache.
    assert pq.normalize({}, NOW)["free_models"] == []
    assert calls == [pools_path]
    # The next read sees the fresh list and the existing fresh proof, without another refresh.
    assert [m["id"] for m in pq.normalize({}, NOW)["free_models"]] == ["zen-pool"]
    assert calls == [pools_path]


def test_router_refresh_lists_fetches_only_the_source_list(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    pool = {
        "name": "zen-pool", "provider": "OpenCode Zen", "model": "zen-free",
        "free_list": "opencode_zen", "index_score": 40,
        "rate_limits": "free", "data_policy": "public",
    }
    pools_path, lists_path = _write_state(
        tmp_path, pool, "opencode_zen", "zen-free", NOW - timedelta(hours=2)
    )
    _isolate(monkeypatch, tmp_path, pools_path)
    probes_before = json.loads(lists_path.read_text(encoding="utf-8")).get("probes")
    calls: list[str] = []

    def opener(url: str, _headers: dict[str, str], _timeout: float) -> dict[str, Any]:
        calls.append(url)
        return {"data": [{"id": "zen-free", "pricing": {"prompt": 0, "completion": 0}}]}

    result = wr.refresh_free_lists(now=NOW, opener=opener)
    assert result == {"opencode_zen": ["zen-free"]}
    assert calls == [wr.ZEN_MODELS_URL]
    document = json.loads(lists_path.read_text(encoding="utf-8"))
    assert document["sources"]["opencode_zen"]["read_at"] == _iso(NOW)
    assert document.get("probes") == probes_before

    # A fresh cache is reused; no second list request and no model probe.
    assert wr.refresh_free_lists(now=NOW, opener=opener) == result
    assert calls == [wr.ZEN_MODELS_URL]


def test_background_refresh_uses_the_list_only_command_and_cleans_up(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    path = tmp_path / "temp-pools.json"
    resolved = path.resolve()
    seen: dict[str, Any] = {}

    def run(argv: list[str], **kwargs: Any) -> None:
        seen["argv"] = argv
        seen["kwargs"] = kwargs

    monkeypatch.setattr(pq.subprocess, "run", run)
    pq._FREE_REFRESH_PENDING.add(resolved)
    try:
        pq._run_free_list_refresh(path)
        assert resolved not in pq._FREE_REFRESH_PENDING
    finally:
        pq._FREE_REFRESH_PENDING.discard(resolved)

    assert seen["argv"][-1] == "refresh-lists"
    assert seen["kwargs"]["env"]["TEMP_POOLS_FILE"] == str(resolved)
    assert seen["kwargs"]["timeout"] == 60


def test_probe_not_starved_after_probe_false_list_refresh(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    key = tmp_path / "key"
    key.write_text("test-key", encoding="utf-8")
    base = "https://example.invalid/v1"
    pool = {
        "name": "or-pool", "provider": "OpenAI-Compat", "model": "demo-model:free",
        "free_list": "openai_models", "base_url": base, "key_file": str(key),
        "index_score": 40, "rate_limits": "free", "data_policy": "public",
    }
    stale = NOW - timedelta(hours=2)
    pools_path, lists_path = _write_state(tmp_path, pool, base, "demo-model:free", stale)
    doc = json.loads(lists_path.read_text(encoding="utf-8"))
    doc["probes"]["demo-model:free"]["at"] = _iso(NOW - timedelta(hours=30))
    lists_path.write_text(json.dumps(doc), encoding="utf-8")
    _isolate(monkeypatch, tmp_path, pools_path)
    monkeypatch.setattr(wr, "_job_proof", lambda *_args: None)

    def opener(_url: str, _headers: dict[str, str], _timeout: float) -> dict[str, Any]:
        return {"data": [{"id": "demo-model:free", "pricing": {"prompt": 0, "completion": 0}}]}

    probed: list[bool] = []

    def prober(*_args: Any, **_kwargs: Any) -> tuple[int, dict[str, Any]]:
        probed.append(True)
        return 200, {"choices": [{"message": {"content": "ok"}}]}

    assert wr.refresh_free_lists(now=NOW, opener=opener) == {base: ["demo-model:free"]}
    assert probed == []

    entry = wr.load_temp_pools(pools_path)[0]
    assert wr.listed_ids(entry, NOW, prober=prober) == ["demo-model:free"]
    assert probed == [True]


def test_background_refresh_respects_cooldown_and_skips_expired_pools(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    expired_pool = {
        "name": "expired-pool", "provider": "OpenCode Zen", "model": "zen-free",
        "free_list": "opencode_zen", "index_score": 40,
        "expires_at": _iso(NOW - timedelta(hours=1)),
        "rate_limits": "free", "data_policy": "public",
    }
    assert pq._free_lists_stale([expired_pool], {"sources": {}}, NOW) is False

    path = tmp_path / "temp-pools.json"
    resolved = path.resolve()
    starts: list[Path] = []

    class DummyThread:
        def __init__(self, target: Any, args: tuple[Any, ...], **_kwargs: Any) -> None:
            self._args = args

        def start(self) -> None:
            starts.append(self._args[0])
            with pq._FREE_REFRESH_LOCK:
                pq._FREE_REFRESH_PENDING.discard(resolved)

    monkeypatch.setattr(pq.threading, "Thread", DummyThread)
    pq._FREE_REFRESH_LAST_AT.pop(resolved, None)
    pq._FREE_REFRESH_PENDING.discard(resolved)
    try:
        pq._schedule_free_list_refresh(path)
        pq._schedule_free_list_refresh(path)
        assert starts == [resolved]
    finally:
        pq._FREE_REFRESH_LAST_AT.pop(resolved, None)
        pq._FREE_REFRESH_PENDING.discard(resolved)


def test_canary_skipped_when_fresh_and_runs_when_stale(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    key = tmp_path / "key"
    key.write_text("test-key", encoding="utf-8")
    base = "https://example.invalid/v1beta/openai"
    pool = {
        "name": "gemini-pool", "provider": "Gemini free tier", "model": "gemini-4-carbon",
        "free_list": "gemini_free", "base_url": base, "key_file": str(key),
        "index_score": 40, "rate_limits": "free", "data_policy": "public",
        "pricing": {"prompt": 0, "completion": 0},
    }
    pools_path, lists_path = _write_state(tmp_path, pool, base, "gemini-4-carbon", NOW)
    doc = json.loads(lists_path.read_text(encoding="utf-8"))
    doc["canary"] = {"gemini_free": {"state": "free", "model": "gemini-4-neon", "at": _iso(NOW)}}
    lists_path.write_text(json.dumps(doc), encoding="utf-8")
    _isolate(monkeypatch, tmp_path, pools_path)
    posts: list[str] = []

    def fake_post(url: str, *_args: Any, **_kwargs: Any) -> tuple[int, dict[str, Any]]:
        posts.append(url)
        return 404, {}

    monkeypatch.setattr(wr, "_http_post_json", fake_post)
    entry = wr.load_temp_pools(pools_path)[0]
    wr.check_canary(entry, NOW)
    assert posts == []

    doc["canary"]["gemini_free"]["at"] = _iso(NOW - timedelta(hours=2))
    lists_path.write_text(json.dumps(doc), encoding="utf-8")
    wr.check_canary(entry, NOW)
    assert len(posts) == 1

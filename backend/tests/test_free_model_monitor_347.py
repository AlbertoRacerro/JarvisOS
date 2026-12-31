"""Offline evidence for free-only discovery and supervisor isolation."""
from __future__ import annotations

import importlib.util
import json
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "free_model_monitor.py"
SPEC = importlib.util.spec_from_file_location("free_model_monitor", SCRIPT)
assert SPEC and SPEC.loader
monitor = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = monitor
SPEC.loader.exec_module(monitor)
NOW = datetime(2026, 11, 24, 12, tzinfo=UTC)


def fixture(tmp_path: Path) -> tuple[Path, Path]:
    control = tmp_path / "control"
    control.mkdir()
    target = tmp_path / "temp-pools.json"
    router_key = tmp_path / "router-key"
    router_key.write_text("routerkey456", encoding="utf-8")
    target.write_text(json.dumps({
        "index": {"name": "curated"}, "reference": "base", "scores": {"base": 30},
        "read_at": "2026-11-23", "catalog_scores": {"strong:free": 42, "paid:free": 50,
                                                       "low:free": 20, "zen-free": 35,
                                                       "custom:free": 40},
        "watchlist": ["glm-5.4"], "pools": [{"name": "manual", "model": "manual:free",
                                               "free_list": "openrouter_public", "index_score": 44,
                                               "key_file": str(router_key),
                                               "base_url": "https://openrouter.ai/api/v1"}],
    }), encoding="utf-8")
    return control, target


def read(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def test_admission_prices_metadata_and_manual_preservation(tmp_path: Path) -> None:
    control, target = fixture(tmp_path)
    original = read(target)
    key = tmp_path / "key"
    key.write_text("supersecret123", encoding="utf-8")
    (tmp_path / "free-monitor-sources.json").write_text(json.dumps({"sources": [{
        "source_id": "custom", "provider": "Example", "free_list": "openai_models",
        "base_url": "https://example.invalid/v1", "key_file": str(key), "free_suffix": ":free",
        "rate_limits": "limited", "data_policy": "public",
    }]}), encoding="utf-8")
    calls: list[tuple[str, dict[str, str]]] = []

    def opener(url: str, headers: dict[str, str], _timeout: float) -> dict[str, Any]:
        calls.append((url, headers))
        if url == monitor.OPENROUTER:
            return {"data": [{"id": "strong:free", "pricing": {"prompt": "0", "completion": 0}},
                             {"id": "paid:free", "pricing": {"prompt": "0.01", "completion": 0}},
                             {"id": "low:free", "pricing": {"prompt": 0}},
                             {"id": "not-free", "pricing": {"prompt": 0}}]}
        if url == monitor.ZEN:
            return {"data": [{"id": "zen-free"}]}
        assert headers == {"Authorization": "Bearer supersecret123"}
        return {"data": [{"id": "custom:free", "pricing": {"prompt": "0", "completion": "0"}}]}

    result = monitor.check(control_dir=control, now=NOW, opener=opener)
    assert result["checked"]
    document = read(target)
    assert {k: document[k] for k in ("index", "reference", "scores", "read_at", "catalog_scores", "watchlist")} == {
        k: original[k] for k in ("index", "reference", "scores", "read_at", "catalog_scores", "watchlist")}
    assert document["pools"][0]["name"] == "manual"
    autos = {p["model"]: p for p in document["pools"] if p.get("auto_managed")}
    assert set(autos) == {"strong:free", "zen-free", "custom:free"}
    assert all(p["index_score"] >= 30 for p in autos.values())
    assert autos["custom:free"]["key_file"] == str(key)
    assert len(calls) == 3
    for path in (target, tmp_path / "free-model-monitor-state.json"):
        assert "supersecret123" not in path.read_text(encoding="utf-8")


def test_transitions_pruning_cadence_and_no_duplicate_alert(tmp_path: Path) -> None:
    control, target = fixture(tmp_path)
    messages: list[str] = []

    def opener(url: str, _headers: dict[str, str], _timeout: float) -> dict[str, Any]:
        return {"data": [{"id": "strong:free"}, {"id": "glm-5.4:free"}]} if url == monitor.OPENROUTER else {"data": []}

    def notify(_kind, message):
        return messages.append(message)
    monitor.maybe_run_daily(control_dir=control, now=NOW, opener=opener, notify_fn=notify)
    assert messages == ["Nuovo modello gratuito disponibile: glm-5.4:free su OpenRouter.",
                        "Nuovo modello gratuito disponibile: strong:free su OpenRouter."]
    assert len([p for p in read(target)["pools"] if p.get("auto_managed")]) == 1
    monitor.maybe_run_daily(control_dir=control, now=NOW + timedelta(hours=1),
                            opener=lambda *_: pytest.fail("cadence fetched"), notify_fn=notify)
    monitor.maybe_run_daily(control_dir=control, now=NOW + timedelta(hours=1), force=True,
                            opener=opener, notify_fn=notify)
    assert len(messages) == 2
    monitor.maybe_run_daily(control_dir=control, now=NOW + timedelta(days=1), force=True,
                            opener=lambda *_: {"data": []}, notify_fn=notify)
    assert messages[-2:] == ["Il modello gratuito glm-5.4:free su OpenRouter non è più disponibile.",
                            "Il modello gratuito strong:free su OpenRouter non è più disponibile."]
    assert len(read(target)["pools"]) == 1
    monitor.maybe_run_daily(control_dir=control, now=NOW + timedelta(days=2), force=True,
                            opener=lambda *_: {"data": []}, notify_fn=notify)
    assert len(messages) == 4


def test_source_failure_and_exception_isolation(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    control, target = fixture(tmp_path)
    logs: list[str] = []

    def opener(url: str, _headers: dict[str, str], _timeout: float) -> dict[str, Any]:
        if url == monitor.OPENROUTER:
            raise OSError("supersecret123")
        return {"data": [{"id": "zen-free"}]}

    result = monitor.check(control_dir=control, now=NOW, opener=opener, log=logs.append)
    assert result["sources"] == ["opencode_zen"]
    assert "zen-free" in {p["model"] for p in read(target)["pools"]}
    assert all("supersecret123" not in value for value in logs)
    monkeypatch.setattr(monitor, "check", lambda **_kwargs: (_ for _ in ()).throw(RuntimeError("supersecret123")))
    assert monitor.maybe_run_daily(control_dir=control, now=NOW + timedelta(days=2), log=logs.append)["reason"] == "error"
    assert all("supersecret123" not in value for value in logs)


def test_supervisor_hook_does_not_stop_serve(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    relay_script = SCRIPT.with_name("relay_continuity.py")
    spec = importlib.util.spec_from_file_location("relay_continuity", relay_script)
    assert spec and spec.loader
    relay = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = relay
    spec.loader.exec_module(relay)
    road = sys.modules["relay_continuity_roadmap"]
    monkeypatch.setenv("RELAY_CONTINUITY_DIR", str(tmp_path / "control"))
    monkeypatch.setattr(road, "in_sandbox", lambda: True)
    monkeypatch.setattr(road, "become_subreaper", lambda: True)
    monkeypatch.setattr(road, "sandbox_provider_env", lambda _home: {"CLAUDE_CONFIG_DIR": str(tmp_path / "claude")})
    monkeypatch.setattr(road, "link_relay_claude_credentials", lambda *_args: None)
    monkeypatch.setattr(road, "repo_root", lambda: tmp_path)
    monkeypatch.setattr(relay.shutil, "which", lambda _name: "/test/claude")
    monkeypatch.setattr(relay.signal, "signal", lambda *_args: None)
    monkeypatch.setattr(road, "release_sha", lambda: None)
    monkeypatch.setattr(road, "check_and_request_release_update", lambda *_args, **_kwargs: False)
    monkeypatch.setattr(road, "fast_forward_main_checkout", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(road, "_reap_zombies", lambda: None)
    calls: list[str] = []
    monkeypatch.setattr(road, "serve_step", lambda *_args, **_kwargs: calls.append("serve") or "empty")
    monkeypatch.setattr(road, "roadmap_step", lambda *_args, **_kwargs: "roadmap:waiting:jobs")
    monkeypatch.setattr(road.free_model_monitor, "maybe_run_daily", lambda **_kwargs: 1 / 0)
    assert relay.main(["serve", "--once", "--no-notify"]) == 0
    assert calls == ["serve"]


AA_PAGE = (
    '{\\"id\\":\\"a\\",\\"release\\":{\\"slug\\":\\"gpt-6-luna\\",\\"name\\":\\"GPT-6 Luna\\"},'
    '\\"name\\":\\"GPT-6 Luna (Max)\\",\\"shortName\\":\\"x\\",\\"suffix\\":\\"Max\\",\\"deprecated\\":false,'
    '\\"isReasoning\\":true,\\"intelligenceIndex\\":23.6,\\"scores\\":{\\"a\\":1}},'
    '{\\"id\\":\\"b\\",\\"release\\":{\\"slug\\":\\"muse-ember-1-1\\",\\"name\\":\\"Muse\\"},'
    '\\"name\\":\\"Muse Ember 1.1 (Max)\\",\\"shortName\\":\\"x\\",\\"suffix\\":\\"Max\\",\\"deprecated\\":false,'
    '\\"intelligenceIndex\\":37.2,\\"scores\\":{}},'
    '{\\"id\\":\\"c\\",\\"release\\":{\\"slug\\":\\"glm-5-3\\",\\"name\\":\\"GLM\\"},'
    '\\"name\\":\\"GLM-5.3 (Max)\\",\\"shortName\\":\\"x\\",\\"suffix\\":\\"Max\\",\\"deprecated\\":false,'
    '\\"intelligenceIndex\\":null,\\"scores\\":{}}'
)


def test_scores_come_from_the_leaderboard_read_now_and_unscored_models_are_not_admitted(tmp_path: Path) -> None:
    control, target = fixture(tmp_path)
    document = read(target)
    document.update({"reference": "luna", "reference_aa": "gpt-6-luna", "scores": {"luna": 99},
                     "catalog_scores": {"stale:free": 99}})
    target.write_text(json.dumps(document), encoding="utf-8")

    def opener(url: str, *_: Any) -> dict[str, Any]:
        if url == monitor.OPENROUTER:
            return {"data": [{"id": "z-ai/glm-5.3:free"}, {"id": "stale:free"}]}
        return {"data": [{"id": "muse-ember-1.1-free"}]}

    monitor.check(control_dir=control, now=NOW, opener=opener, aa_fetch=lambda _url: AA_PAGE)
    after = read(target)
    assert after["reference_score"] == 24  # the bar is the reference at its highest variant
    assert after["catalog_scores"] == {"muse-ember-1.1-free": 37}
    assert after["scores_source"]["read_at"] == "2026-11-24T12:00:00Z"
    auto = [p for p in after["pools"] if p.get("auto_managed")]
    assert [p["model"] for p in auto] == ["muse-ember-1.1-free"] and "expires_at" not in auto[0]
    # delisted: the pool leaves by itself
    monitor.check(control_dir=control, now=NOW + timedelta(days=1), opener=lambda *_: {"data": []},
                  aa_fetch=lambda _url: AA_PAGE)
    assert not any(p.get("auto_managed") for p in read(target)["pools"])


def test_unreadable_leaderboard_keeps_the_last_reading(tmp_path: Path) -> None:
    control, target = fixture(tmp_path)
    document = read(target)
    document.update({"reference": "luna", "reference_aa": "gpt-6-luna", "scores": {"luna": 24}})
    target.write_text(json.dumps(document), encoding="utf-8")

    def broken(_url: str) -> str:
        raise OSError("offline")

    monitor.check(control_dir=control, now=NOW, opener=lambda *_: {"data": []}, aa_fetch=broken)
    assert read(target)["scores"]["luna"] == 24 and read(target)["catalog_scores"]["strong:free"] == 42


def test_failed_delivery_retries_and_atomic_replace(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    control, target = fixture(tmp_path)
    replacements: list[tuple[Path, Path]] = []
    original_replace = monitor.os.replace

    def replace(source: str | Path, destination: str | Path) -> None:
        replacements.append((Path(source), Path(destination)))
        original_replace(source, destination)

    monkeypatch.setattr(monitor.os, "replace", replace)
    def opener(url, *_):
        return {"data": [{"id": "strong:free"}]} if url == monitor.OPENROUTER else {"data": []}
    monitor.check(control_dir=control, now=NOW, opener=opener, notify_fn=lambda *_: False)
    assert {destination for _, destination in replacements} == {target, tmp_path / "free-model-monitor-state.json"}
    assert all(source.parent == destination.parent and source != destination for source, destination in replacements)
    alerts: list[str] = []
    monitor.check(control_dir=control, now=NOW + timedelta(hours=1), opener=opener,
                  notify_fn=lambda _kind, message: alerts.append(message))
    assert alerts == ["Nuovo modello gratuito disponibile: strong:free su OpenRouter."]


def test_source_failure_keeps_previous_pool_and_alert_state(tmp_path: Path) -> None:
    control, target = fixture(tmp_path)
    alerts: list[str] = []
    def notify(_kind, message):
        return alerts.append(message)
    def good(url, *_):
        return {"data": [{"id": "strong:free"}]} if url == monitor.OPENROUTER else {"data": []}
    monitor.check(control_dir=control, now=NOW, opener=good, notify_fn=notify)
    assert len(alerts) == 1

    def broken(url: str, *_args: Any) -> dict[str, Any]:
        if url == monitor.OPENROUTER:
            raise OSError("private credential")
        return {"data": []}

    monitor.check(control_dir=control, now=NOW + timedelta(days=1), opener=broken, notify_fn=notify)
    assert len(alerts) == 1
    assert "strong:free" in {p["model"] for p in read(target)["pools"]}
    assert read(tmp_path / "free-model-monitor-state.json")["alert_hits"]["openrouter_public"] == ["strong:free"]


def test_offline_host_retries_hourly_not_every_loop(tmp_path: Path) -> None:
    control, _target = fixture(tmp_path)

    def offline(*_args: Any) -> dict[str, Any]:
        raise OSError("network unreachable")

    assert monitor.maybe_run_daily(control_dir=control, now=NOW, opener=offline)["checked"]
    state = read(tmp_path / "free-model-monitor-state.json")
    assert "last_checked_at" not in state and state["last_attempt_at"] == NOW.isoformat()
    assert monitor.maybe_run_daily(control_dir=control, now=NOW + timedelta(minutes=30),
                                   opener=lambda *_: pytest.fail("retried while offline"))["reason"] == "retry_backoff"
    result = monitor.maybe_run_daily(control_dir=control, now=NOW + timedelta(hours=1, minutes=1),
                                     opener=lambda url, *_: {"data": [{"id": "zen-free"}]} if url == monitor.ZEN
                                     else offline())
    assert result["sources"] == ["opencode_zen"]


def test_unkeyed_router_and_below_bar_models_are_never_kept(tmp_path: Path) -> None:
    control, target = fixture(tmp_path)

    def lists(url: str, *_args: Any) -> dict[str, Any]:
        return {"data": [{"id": "strong:free"}, {"id": "manual:free"}]} if url == monitor.OPENROUTER else {"data": []}

    monitor.check(control_dir=control, now=NOW, opener=lists)
    assert "strong:free" in {p["model"] for p in read(target)["pools"]}
    doc = read(target)
    doc["catalog_scores"]["strong:free"] = 10
    target.write_text(json.dumps(doc), encoding="utf-8")
    monitor.check(control_dir=control, now=NOW + timedelta(days=1), opener=lists)
    assert {p["model"] for p in read(target)["pools"]} == {"manual:free"}
    doc = read(target)
    doc["catalog_scores"]["strong:free"] = 42
    doc["pools"][0].pop("key_file")
    target.write_text(json.dumps(doc), encoding="utf-8")
    monitor.check(control_dir=control, now=NOW + timedelta(days=2), opener=lists)
    assert not [p for p in read(target)["pools"] if p.get("auto_managed")]


def test_configured_source_must_use_free_suffix(tmp_path: Path) -> None:
    control, target = fixture(tmp_path)
    key = tmp_path / "key"
    key.write_text("k", encoding="utf-8")
    (tmp_path / "free-monitor-sources.json").write_text(json.dumps({"sources": [{
        "source_id": "custom", "provider": "Example", "free_list": "openai_models",
        "base_url": "https://example.invalid/v1", "key_file": str(key), "free_suffix": "",
        "rate_limits": "", "data_policy": "",
    }]}), encoding="utf-8")
    urls: list[str] = []

    def lists(url: str, *_args: Any) -> dict[str, Any]:
        urls.append(url)
        return {"data": [{"id": "custom:free", "pricing": {"prompt": "0"}}]}

    monitor.check(control_dir=control, now=NOW, opener=lists)
    assert not any("example.invalid" in url for url in urls)


def test_delisted_free_model_alerts_once_and_leaves_routing(tmp_path: Path) -> None:
    """The alert for a model that disappears is sent once, and the auto pool goes with it."""
    control, target = fixture(tmp_path)
    document = read(target)
    document["pools"].append({"name": "gone", "model": "strong:free", "source_id": "openrouter_public",
                              "auto_managed": True, "index_score": 42})
    target.write_text(json.dumps(document), encoding="utf-8")
    (tmp_path / "free-model-monitor-state.json").write_text(
        json.dumps({"alert_hits": {"openrouter_public": ["strong:free"]}}), encoding="utf-8")
    alerts: list[str] = []

    def nothing_listed(url: str, *_: Any) -> dict[str, Any]:
        return {"data": []}

    for day in range(3):
        monitor.check(control_dir=control, now=NOW + timedelta(days=day), opener=nothing_listed,
                      notify_fn=lambda _kind, message: alerts.append(message))
    assert alerts == ["Il modello gratuito strong:free su OpenRouter non è più disponibile."]
    assert not any(p.get("auto_managed") for p in read(target)["pools"])


def test_a_new_strong_openrouter_free_model_enters_by_itself(tmp_path: Path) -> None:
    """Nothing on OpenRouter clears the bar at first; the day a strong :free model is listed, a pool appears with no edit."""
    control, target = fixture(tmp_path)
    document = read(target)
    document.update({"reference": "luna", "reference_aa": "gpt-6-luna", "scores": {}, "catalog_scores": {}})
    target.write_text(json.dumps(document), encoding="utf-8")
    strong = (AA_PAGE.rstrip() + ',{\\"id\\":\\"s\\",\\"release\\":{\\"slug\\":\\"newco-strong-x\\",\\"name\\":\\"S\\"},'
              '\\"name\\":\\"Strong X (High)\\",\\"shortName\\":\\"x\\",\\"suffix\\":\\"High\\",\\"deprecated\\":false,'
              '\\"intelligenceIndex\\":52.0,\\"scores\\":{}}')
    weak = (AA_PAGE.rstrip() + ',{\\"id\\":\\"w\\",\\"release\\":{\\"slug\\":\\"newco-weak-y\\",\\"name\\":\\"W\\"},'
            '\\"name\\":\\"Weak Y (High)\\",\\"shortName\\":\\"x\\",\\"suffix\\":\\"High\\",\\"deprecated\\":false,'
            '\\"intelligenceIndex\\":9.0,\\"scores\\":{}}')

    def listing(*ids: str) -> Any:
        def opener(url: str, *_: Any) -> dict[str, Any]:
            if url == monitor.OPENROUTER:
                return {"data": [{"id": i, "pricing": {"prompt": "0", "completion": "0"}} for i in ids]}
            return {"data": []}
        return opener

    monitor.check(control_dir=control, now=NOW, opener=listing("newco/weak-y:free"), aa_fetch=lambda _u: weak)
    assert not any(p.get("auto_managed") for p in read(target)["pools"])
    monitor.check(control_dir=control, now=NOW + timedelta(days=1),
                  opener=listing("newco/weak-y:free", "newco/strong-x:free"), aa_fetch=lambda _u: strong)
    auto = [p for p in read(target)["pools"] if p.get("auto_managed")]
    assert [p["model"] for p in auto] == ["newco/strong-x:free"] and auto[0]["index_score"] == 52
    assert auto[0]["free_list"] == "openrouter_public"

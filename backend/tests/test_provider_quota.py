"""Offline unit tests for free models and prepaid balances in provider quota (spec 346)."""
from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from app.modules.coding import provider_quota as pq

NOW = datetime(2026, 11, 22, 1, 0, tzinfo=UTC)


def test_free_models_and_prepaid_balances_fallback_when_files_absent(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    empty_control = tmp_path / "empty_control"
    empty_control.mkdir()
    monkeypatch.setenv("TEMP_POOLS_FILE", str(empty_control / "nonexistent-temp-pools.json"))
    monkeypatch.setenv("PREPAID_BALANCES_FILE", str(empty_control / "nonexistent-prepaid.json"))

    assert pq.read_free_models(empty_control) == []
    assert pq.read_prepaid_balances(empty_control) == []

    payload = pq.normalize({}, NOW)
    assert payload["free_models"] == []
    assert payload["prepaid_balances"] == []


def test_free_models_and_prepaid_balances_fallback_when_corrupted_json(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    pools = tmp_path / "temp-pools.json"
    pools.write_text("invalid json {", encoding="utf-8")
    monkeypatch.setenv("TEMP_POOLS_FILE", str(pools))

    prepaid = tmp_path / "prepaid-balances.json"
    prepaid.write_text("not json [", encoding="utf-8")
    monkeypatch.setenv("PREPAID_BALANCES_FILE", str(prepaid))

    assert pq.read_free_models(tmp_path) == []
    assert pq.read_prepaid_balances(tmp_path) == []


def test_free_models_parsing_and_secret_path_stripping(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    secret_key = tmp_path / "secret.key"
    secret_key.write_text("API_KEY_PLACEHOLDER_12345", encoding="utf-8")

    pools_data = {
        "reference": "luna",
        "scores": {"luna": 28, "sol": 40},
        "coding_reference": "luna",
        "coding_scores": {"luna": 35, "sol": 45},
        "pools": [
            {
                "name": "high-pool",
                "label": "High Tier Model",
                "provider": "Nous",
                "model": "nousresearch/hermes-3-llama-3.1-8b",
                "key_file": str(secret_key),
                "api_key": "sk-live-1234567890abcdef1234567890",
                "token": "API_KEY_PLACEHOLDER_12345a",
                "base_url": "https://api.nous.invalid/v1",
                "free_list": "openai_models",
                "index_score": 42,
                "coding_index": 44,
                "remaining_percent": 85.4,
                "status": "active",
            },
            {
                "name": "zen-pool",
                "label": "OpenCode Zen Pool",
                "provider": "OpenCode Zen",
                "free_list": "opencode_zen",
                "model": "zen-free",
                "index_score": 35,
                "coding_index": 38,
                "limit_kind": "live_dot",
                "status": "active",
            },
            {
                "name": "exhausted-pool",
                "label": "Exhausted Model",
                "provider": "OpenRouter",
                "free_list": "openrouter_public",
                "model": "deepseek/deepseek-chat:free",
                "index_score": 30,
                "coding_index": 36,
                "remaining_percent": 0.0,
                "exhausted": True,
            },
            {
                "name": "unqualified-pool",
                "label": "Low Score Model",
                "provider": "Public",
                "free_list": "openai_models",
                "model": "low-model",
                "index_score": 20,
                "coding_index": 22,
            },
        ],
    }

    pools_file = tmp_path / "temp-pools.json"
    pools_file.write_text(json.dumps(pools_data), encoding="utf-8")
    monkeypatch.setenv("TEMP_POOLS_FILE", str(pools_file))

    now_str = "2026-11-22T00:55:00Z"
    lists_file = tmp_path / "temp-pool-lists.json"
    lists_file.write_text(
        json.dumps({
            "sources": {
                "https://api.nous.invalid/v1": {
                    "ids": ["nousresearch/hermes-3-llama-3.1-8b", "low-model"],
                    "pricing": {
                        "nousresearch/hermes-3-llama-3.1-8b": {"prompt": 0, "completion": 0},
                        "low-model": {"prompt": 0, "completion": 0},
                    },
                    "read_at": now_str,
                },
                "opencode_zen": {
                    "ids": ["zen-free"],
                    "pricing": {
                        "zen-free": {"prompt": 0, "completion": 0},
                    },
                    "read_at": now_str,
                },
                "openrouter_public": {
                    "ids": ["deepseek/deepseek-chat:free"],
                    "pricing": {
                        "deepseek/deepseek-chat:free": {"prompt": 0, "completion": 0},
                    },
                    "read_at": now_str,
                },
            },
            "probes": {
                "high-pool": {"status": "ok", "code": 200, "answered": True, "at": now_str},
                "zen-pool": {"status": "ok", "code": 200, "answered": True, "at": now_str},
                "exhausted-pool": {"status": "ok", "code": 200, "answered": True, "at": now_str},
            },
            "bridge": {
                "zen-pool": {"state": "throttled", "at": now_str},
            },
        }),
        encoding="utf-8",
    )

    models = pq.read_free_models(tmp_path, now=NOW)
    assert len(models) == 3

    # 1. High pool
    m1 = models[0]
    assert m1["id"] == "high-pool"
    assert m1["label"] == "High Tier Model"
    assert m1["source"] == "Nous"
    assert m1["model_id"] == "nousresearch/hermes-3-llama-3.1-8b"
    assert m1["intelligence_index"] == 42
    assert m1["coding_index"] == 44
    assert m1["status"] == "active"
    assert m1["limit_kind"] == "ring"
    assert m1["remaining_percent"] == 85.4
    assert m1["exhausted"] is False

    # Verify strictly no secrets / keys / host paths in the dict
    for forbidden in ("key_file", "api_key", "token", "base_url", "secret.key"):
        assert forbidden not in m1
    serialized = json.dumps(m1)
    assert "API_KEY_PLACEHOLDER" not in serialized
    assert "sk-live-123456" not in serialized
    assert str(tmp_path) not in serialized

    # 2. Zen pool (throttled by bridge state, live_dot limit kind)
    m2 = models[1]
    assert m2["id"] == "zen-pool"
    assert m2["status"] == "throttled"
    assert m2["limit_kind"] == "live_dot"
    assert m2["remaining_percent"] is None
    assert m2["exhausted"] is False

    # 3. Exhausted pool
    m3 = models[2]
    assert m3["id"] == "exhausted-pool"
    assert m3["status"] == "exhausted"
    assert m3["remaining_percent"] == 0.0
    assert m3["exhausted"] is True

    # 4. Unqualified pool is omitted completely per spec 349
    assert "unqualified-pool" not in [m["id"] for m in models]


def test_prepaid_balances_parsing_and_secret_path_stripping(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    balances_data = {
        "balances": [
            {
                "provider": "deepseek",
                "label": "DeepSeek Prepaid",
                "balance_usd": 14.50,
                "api_key": "sk-test-secret-1234abcd",
                "key_file": str(tmp_path / "deepseek.key"),
                "status": "ok",
            },
            {
                "provider": "zai",
                "label": "Z.ai Balance",
                "spent_eur": 0.0,
                "cap_eur": 5.0,
                "status": "ok",
            },
            {
                "provider": "gemini_paid",
                "label": "Gemini Paid",
                "spent_eur": 1.25,
                "cap_eur": 3.0,
                "status": "unavailable",
                "reason": "Quota a pagamento disabilitata",
            },
        ]
    }

    balances_file = tmp_path / "prepaid-balances.json"
    balances_file.write_text(json.dumps(balances_data), encoding="utf-8")
    monkeypatch.setenv("PREPAID_BALANCES_FILE", str(balances_file))

    balances = pq.read_prepaid_balances(tmp_path)
    assert len(balances) == 3

    b1 = balances[0]
    assert b1["provider"] == "deepseek"
    assert b1["label"] == "DeepSeek Prepaid"
    assert b1["mode"] == "read_only"
    assert b1["balance_usd"] == 14.50
    assert b1["spent_eur"] is None
    assert b1["cap_eur"] is None
    assert b1["status"] == "ok"
    assert b1["reason"] is None

    # Verify no secrets or host paths
    for forbidden in ("api_key", "key_file", ".secrets"):
        assert forbidden not in b1
    serialized = json.dumps(b1)
    assert "sk-test-secret" not in serialized
    assert str(tmp_path) not in serialized

    b2 = balances[1]
    assert b2["provider"] == "zai"
    assert b2["spent_eur"] == 0.0
    assert b2["cap_eur"] == 5.0
    assert b2["status"] == "ok"

    b3 = balances[2]
    assert b3["provider"] == "gemini_paid"
    assert b3["status"] == "unavailable"
    assert b3["reason"] == "Quota a pagamento disabilitata"


def test_normalize_payload_includes_free_models_and_prepaid_balances() -> None:
    mock_free = [
        {
            "id": "mock-free-1",
            "label": "Mock Free",
            "source": "OpenCode",
            "model_id": "mock/model",
            "intelligence_index": 50,
            "status": "active",
            "limit_kind": "ring",
            "remaining_percent": 90.0,
            "exhausted": False,
        }
    ]
    mock_prepaid = [
        {
            "provider": "mock-prepaid-1",
            "label": "Mock Prepaid",
            "mode": "read_only",
            "balance_usd": 10.0,
            "spent_eur": None,
            "cap_eur": None,
            "status": "ok",
            "reason": None,
        }
    ]

    readings: dict[str, Any] = {
        "free_models": mock_free,
        "prepaid_balances": mock_prepaid,
    }

    payload = pq.normalize(readings, NOW)
    assert "free_models" in payload
    assert "prepaid_balances" in payload
    assert payload["free_models"] == mock_free
    assert payload["prepaid_balances"] == mock_prepaid
    assert len(payload["providers"]) == 4


def test_resolve_claude_credentials_path_uses_cli_config_and_rejects_divergence(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    fake_home = tmp_path / "home"
    fake_home.mkdir()
    monkeypatch.setattr(Path, "home", lambda: fake_home)
    monkeypatch.delenv("JARVISOS_CLAUDE_CONFIG_DIR", raising=False)
    monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)

    canonical_dir = fake_home / ".claude"
    canonical_dir.mkdir(parents=True)
    canonical_file = canonical_dir / ".credentials.json"
    canonical_file.write_text('{"canonical": true}', encoding="utf-8")

    sandbox_dir = fake_home / ".local" / "share" / "jarvisos-sandbox" / "state" / "claude"
    sandbox_dir.mkdir(parents=True)
    sandbox_file = sandbox_dir / ".credentials.json"
    sandbox_file.write_text('{"sandbox": true}', encoding="utf-8")

    # With no override, the canonical CLI login is preferred over sandbox state.
    target, configured = pq._resolve_claude_credentials_path()
    assert configured is True
    assert target == canonical_file

    # The supported quota-only override selects its own credentials file.
    quota_dir = tmp_path / "quota_claude"
    quota_dir.mkdir()
    quota_file = quota_dir / ".credentials.json"
    quota_file.write_text('{"quota": true}', encoding="utf-8")
    monkeypatch.setenv("JARVISOS_CLAUDE_CONFIG_DIR", str(quota_dir))
    assert pq._resolve_claude_credentials_path() == (quota_file, True)
    monkeypatch.delenv("JARVISOS_CLAUDE_CONFIG_DIR")

    # The CLI's pinned config wins even when the canonical host login also exists.
    cli_dir = tmp_path / "pinned_claude"
    cli_dir.mkdir()
    cli_file = cli_dir / ".credentials.json"
    cli_file.write_text('{"pinned": true}', encoding="utf-8")
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(cli_dir))
    target, configured = pq._resolve_claude_credentials_path()
    assert configured is True
    assert target == cli_file

    # A quota override through a symlink to the pinned directory is the same login.
    linked_dir = tmp_path / "linked_claude"
    linked_dir.symlink_to(cli_dir, target_is_directory=True)
    monkeypatch.setenv("JARVISOS_CLAUDE_CONFIG_DIR", str(linked_dir))
    target, configured = pq._resolve_claude_credentials_path()
    assert configured is True
    assert target == cli_file

    # A distinct quota override cannot silently select another login.
    divergent_dir = tmp_path / "other_claude"
    divergent_dir.mkdir()
    (divergent_dir / ".credentials.json").write_text('{"other": true}', encoding="utf-8")
    monkeypatch.setenv("JARVISOS_CLAUDE_CONFIG_DIR", str(divergent_dir))
    target, configured = pq._resolve_claude_credentials_path()
    assert configured is True
    assert target is None

    monkeypatch.delenv("JARVISOS_CLAUDE_CONFIG_DIR")
    monkeypatch.delenv("CLAUDE_CONFIG_DIR")
    # When canonical is absent, retain the existing sandbox-state fallback.
    canonical_file.unlink()
    target, configured = pq._resolve_claude_credentials_path()
    assert configured is True
    assert target == sandbox_file

    sandbox_file.unlink()
    target, configured = pq._resolve_claude_credentials_path()
    assert configured is False
    assert target is None

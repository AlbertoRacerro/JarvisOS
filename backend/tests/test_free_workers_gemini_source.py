"""Offline unit tests for the gemini_free source in scripts/free_model_monitor.py."""
from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from typing import Any

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "free_model_monitor.py"
SPEC = importlib.util.spec_from_file_location("free_model_monitor", SCRIPT)
assert SPEC and SPEC.loader
monitor = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = monitor
SPEC.loader.exec_module(monitor)


def _gemini_source(key_path: Path) -> dict[str, Any]:
    return {
        "source_id": "gemini_free",
        "provider": "Gemini free tier",
        "free_list": "gemini_free",
        "base_url": "https://example.invalid/v1beta/openai",
        "key_file": str(key_path),
        "free_suffix": "",
    }


def test_source_items_gemini_free_strips_prefix_and_sends_bearer_key(tmp_path: Path) -> None:
    key_text = "fake-gemini-key"
    key_path = tmp_path / "gemini-key"
    key_path.write_text(key_text, encoding="utf-8")
    source = _gemini_source(key_path)
    calls: list[tuple[str, dict[str, str], float]] = []

    def opener(url: str, headers: dict[str, str], timeout: float) -> dict[str, Any]:
        calls.append((url, headers, timeout))
        return {"data": [{"id": "models/gemini-a"}, {"id": "gemini-b"}]}

    result = monitor._source_items(source, opener)

    assert result == {"gemini-a", "gemini-b"}
    assert len(calls) == 1
    url, headers, _timeout = calls[0]
    assert url == "https://example.invalid/v1beta/openai/models"
    assert headers == {"Authorization": f"Bearer {key_text}"}


def test_source_items_gemini_free_missing_key_raises_oserror(tmp_path: Path) -> None:
    source = _gemini_source(tmp_path / "missing-key")

    with pytest.raises(OSError):
        monitor._source_items(source, lambda *_args: pytest.fail("opener should not be called"))


def test_sources_accepts_gemini_free_only_with_empty_suffix(tmp_path: Path) -> None:
    source = {
        **_gemini_source(tmp_path / "gemini-key"),
        "rate_limits": "x",
        "data_policy": "y",
    }

    accepted = monitor._sources({"sources": [source]})
    assert any(item["source_id"] == "gemini_free" for item in accepted)

    rejected = monitor._sources({"sources": [{**source, "free_suffix": ":free"}]})
    assert all(item["source_id"] != "gemini_free" for item in rejected)

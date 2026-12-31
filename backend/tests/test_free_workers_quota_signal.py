from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "opencode_worker.py"
SPEC = importlib.util.spec_from_file_location("opencode_worker_quota_signal_under_test", SCRIPT)
assert SPEC and SPEC.loader
ow = importlib.util.module_from_spec(SPEC)
sys.modules["opencode_worker_quota_signal_under_test"] = ow
SPEC.loader.exec_module(ow)


def test_quota_exhausted_for_provider_quota_and_daily_limit() -> None:
    stdout = '{"type":"error","error":{"type":"provider.quota","message":"Free usage limit reached","status":429}}'
    assert ow.quota_exhausted(stdout, "") is True
    assert ow.quota_exhausted("", "Daily limit exceeded") is True


def test_quota_exhausted_false_for_rate_limit_and_empty() -> None:
    assert ow.quota_exhausted("", "HTTP 429 Too Many Requests\nRetry-After: 30") is False
    assert ow.quota_exhausted("", "") is False


def test_detect_rate_limit_parses_retry_after_and_ignores_500() -> None:
    assert ow.detect_rate_limit("", "HTTP 429 Too Many Requests\nRetry-After: 30") == (True, 30.0)
    assert ow.detect_rate_limit("", "HTTP 500 upstream failure") == (False, None)


def test_detect_rate_limit_retry_after_is_never_clamped() -> None:
    assert ow.detect_rate_limit("", "HTTP 429 Too Many Requests\nRetry-After: 900") == (True, 900.0)

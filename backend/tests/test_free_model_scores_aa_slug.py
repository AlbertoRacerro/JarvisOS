"""Offline tests for Artificial Analysis slug mapping and score refresh."""
from __future__ import annotations

import copy
import importlib.util
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "free_model_monitor.py"
SPEC = importlib.util.spec_from_file_location("free_model_monitor", SCRIPT)
assert SPEC and SPEC.loader
monitor = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = monitor
SPEC.loader.exec_module(monitor)
NOW = datetime(2026, 11, 24, 12, tzinfo=UTC)


def _record(slug: str, *, deprecated: bool, value: str) -> str:
    return (
        '{\\"id\\":\\"x\\",\\"release\\":{\\"slug\\":\\"' + slug
        + '\\",\\"name\\":\\"Model\\"},\\"name\\":\\"Model\\",\\"shortName\\":\\"M\\",'
        '\\"suffix\\":\\"Max\\",\\"deprecated\\":' + ("true" if deprecated else "false")
        + ',\\"isReasoning\\":true,\\"intelligenceIndex\\":' + value
        + ',\\"scores\\":{}}'
    )


def _page(*records: str) -> str:
    return "[" + ",".join(records) + "]"


def test_aa_slug_maps_free_model_ids() -> None:
    assert monitor.aa_slug("z-ai/glm-5.3:free") == "glm-5-3"
    assert monitor.aa_slug("deepseek-v4.1-flash-free") == "deepseek-v4-1-flash"
    assert monitor.aa_slug("Muse-Ember-1.1-free") == "muse-ember-1-1"


def test_parse_aa_leaderboard_keeps_highest_and_skips_unscored_or_deprecated() -> None:
    page = _page(
        _record("glm-5-3", deprecated=False, value="28.5"),
        _record("glm-5-3", deprecated=False, value="41.2"),
        _record("old-release", deprecated=True, value="99"),
        _record("no-score", deprecated=False, value="null"),
    )
    assert monitor.parse_aa_leaderboard(page) == {"glm-5-3": 41.2}


def test_refresh_scores_matches_unique_suffix_and_rejects_ambiguous() -> None:
    page = _page(
        _record("gpt-6-luna", deprecated=False, value="23.6"),
        _record("tencent-hy4-flash", deprecated=False, value="34.2"),
        _record("alpha-glm-5-3", deprecated=False, value="50"),
        _record("beta-glm-5-3", deprecated=False, value="60"),
    )
    pool: dict[str, Any] = {
        "reference": "luna",
        "reference_aa": "gpt-6-luna",
        "scores": {"luna": 99},
        "catalog_scores": {"stale:free": 99},
    }
    models = {"opencode/hy4-flash:free", "z-ai/glm-5.3:free"}
    urls: list[str] = []

    def fetch(url: str) -> str:
        urls.append(url)
        return page

    assert monitor.refresh_scores(pool, models, NOW, fetch) is True
    assert urls == [monitor.AA_LEADERBOARD]
    assert pool["scores"]["luna"] == 24
    assert pool["catalog_scores"] == {"opencode/hy4-flash:free": 34}


def test_refresh_scores_leaves_pool_untouched_when_fetch_fails() -> None:
    pool: dict[str, Any] = {
        "reference": "luna",
        "reference_aa": "gpt-6-luna",
        "scores": {"luna": 24},
        "catalog_scores": {"opencode/hy4-flash:free": 34},
    }
    before = copy.deepcopy(pool)

    def fetch(_url: str) -> str:
        raise OSError("offline")

    assert monitor.refresh_scores(pool, {"opencode/hy4-flash:free"}, NOW, fetch) is False
    assert pool == before

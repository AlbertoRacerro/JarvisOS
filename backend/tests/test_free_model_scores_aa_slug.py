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
    assert pool["reference_score"] == 24
    assert "luna" in pool["scores_source"]["unlisted_workers"]  # the page has no Luna at the effort the worker runs
    assert pool["catalog_scores"] == {"opencode/hy4-flash:free": 34}


def test_workers_are_scored_at_the_effort_they_run_and_unlisted_ones_are_reported() -> None:
    def variant(slug: str, label: str, value: str) -> str:
        return _record(slug, deprecated=False, value=value).replace('\\"name\\":\\"Model\\",\\"shortName', f'\\"name\\":\\"M ({label})\\",\\"shortName')

    page = _page(variant("gpt-6-luna", "Max", "24.38"), variant("gpt-6-luna", "Medium", "16.27"),
                 variant("gemini-helium", "Low", "25.1"), variant("gemini-helium", "High", "50.07"),
                 variant("gemini-helium", "Xhigh", "55.31"), variant("claude-sonnet-5-6", "High, Default Fallback", "54.2"))
    pool: dict[str, Any] = {"reference": "luna", "reference_aa": "gpt-6-luna", "scores": {"haiku": 34}}
    assert monitor.refresh_scores(pool, set(), NOW, lambda _url: page) is True
    assert pool["reference_score"] == 24
    assert pool["scores"]["luna"] == 16 and pool["scores"]["helium-low"] == 25 and pool["scores"]["helium-high"] == 50
    assert pool["scores"]["sonnet"] == 54 and "helium-medium" in pool["scores_source"]["unlisted_workers"]
    assert "haiku" not in pool["scores"] and "haiku" in pool["scores_source"]["unlisted_workers"]  # stays out, reported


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

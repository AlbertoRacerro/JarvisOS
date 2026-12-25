"""The Runtime page asks for several things at once: the supervisor's module is loaded once and never seen half loaded."""

import sys
from concurrent.futures import ThreadPoolExecutor

import pytest

from app.modules.coding import relay_monitor


def test_first_requests_together_all_get_a_whole_module(monkeypatch: pytest.MonkeyPatch) -> None:
    before = {name: module for name, module in sys.modules.items() if name.startswith("relay_")}
    try:
        for _ in range(3):
            monkeypatch.setattr(relay_monitor, "_observe", None)
            sys.modules.pop("relay_continuity", None)
            with ThreadPoolExecutor(8) as pool:
                loaded = list(pool.map(lambda _: relay_monitor.observe(), range(8)))
            assert len({id(module) for module in loaded}) == 1
            assert callable(loaded[0].rc.control_root)
    finally:
        sys.modules.update(before)

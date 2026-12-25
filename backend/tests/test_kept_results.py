"""An adviser's answer is still there when the answer is written."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from app.modules.agents.hermes.kept_results import HOW_TO_READ, is_shortened_file, keep_running_turn, read_shortened

STUB = "[jarvis_frontier_ask] (29,341 chars result) — full result: ~/cache/pruned/s1_20261225T052605Z_jarvis_frontier_ask_ab12.txt"


class Compressor:
    context_length = 65_536

    def _prune_old_tool_results(self, messages: list[dict[str, Any]], protect_tail_count: int = 0) -> tuple[list[dict[str, Any]], int]:
        out = [{**row, "content": STUB} if row["role"] == "tool" else row for row in messages]
        return out, sum(row["role"] == "tool" for row in messages)

    def _demote_stale_tail_tools(self, messages: list[dict[str, Any]], tail_start: int) -> list[dict[str, Any]]:
        return self._prune_old_tool_results(messages)[0]


def _turns(advice: str) -> list[dict[str, Any]]:
    return [{"role": "user", "content": "first"}, {"role": "tool", "content": "old result"}, {"role": "assistant", "content": "done"},
            {"role": "user", "content": "brainstorm"}, {"role": "assistant", "content": ""}, {"role": "tool", "content": advice}]


def test_the_turn_in_progress_stays_whole_and_the_older_ones_are_shortened() -> None:
    compressor: Any = Compressor()
    keep_running_turn(compressor)
    keep_running_turn(compressor)  # the same conversation, its next message
    rows, count = compressor._prune_old_tool_results(_turns("advice " * 4000), protect_tail_count=2)
    assert rows[1]["content"] == STUB + HOW_TO_READ and rows[5]["content"].startswith("advice") and count == 1
    assert compressor._prune_old_tool_results(rows)[0][1]["content"] == STUB + HOW_TO_READ, "said once"
    assert compressor._demote_stale_tail_tools(_turns("advice"), 3)[5]["content"] == "advice"


def test_a_turn_too_large_for_the_window_is_shortened_like_the_rest() -> None:
    compressor: Any = Compressor()
    keep_running_turn(compressor)
    rows, count = compressor._prune_old_tool_results(_turns("x" * 200_000))
    assert rows[5]["content"] == STUB + HOW_TO_READ and count == 2


@pytest.fixture
def home(tmp_path: Path) -> Path:
    folder = tmp_path / "cache" / "pruned"
    folder.mkdir(parents=True)
    (folder / "s1_20261225T052605Z_jarvis_frontier_ask_ab12.txt").write_text("a" * 16_000 + "the end")
    (tmp_path / "state.txt").write_text("private")
    return tmp_path


def test_a_shortened_result_is_read_in_parts(home: Path) -> None:
    name = STUB.rsplit("full result: ", 1)[1]
    first = read_shortened(home, "s1", name)
    assert first["status"] == "ok" and first["next_offset"] == 16_000
    assert read_shortened(home, "s1", name, 16_000) == {**first, "text": "the end", "next_offset": None}


@pytest.mark.parametrize("session,name", [("s2", "s1_20261225T052605Z_jarvis_frontier_ask_ab12.txt"),
                                          ("s1", "../../state.txt"), ("s1", "s1_missing.txt"), ("..", "../state.txt")])
def test_only_results_of_this_conversation_are_opened(home: Path, session: str, name: str) -> None:
    assert read_shortened(home, session, name)["status"] == "not_found"


def test_a_consult_id_is_not_a_file() -> None:
    assert not is_shortened_file("5aee6242-d923-4c9c-8062-2a9742ba7d51")

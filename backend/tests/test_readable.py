"""What a tool answers, told once to any model: nothing lost, nothing invented."""
from __future__ import annotations

import json
from typing import Any

from app.modules.agents.hermes import refusals
from app.modules.ai.conversation_turns import plain_result
from app.modules.ai.readable import said_once


def _whole(value: Any) -> Any:
    if isinstance(value, dict):
        if set(value) == {"in_every_row", "rows"}:
            return [{**value["in_every_row"], **_whole(row)} for row in value["rows"]]
        return {name: _whole(item) for name, item in value.items()}
    return [_whole(item) for item in value] if isinstance(value, list) else value


def test_what_every_row_shares_is_told_once_and_nothing_is_lost() -> None:
    rows = [{"id": n, "workspace": "a-long-workspace-name-repeated", "kind": "calculation", "value": n / 3,
             "updated_at": f"2026-12-29T05:00:00.{n:06d}+00:00"} for n in range(6)]
    data = {"op": "list", "records": rows, "names": ["a", "b", "c"], "few": rows[:2]}
    told = said_once(data)
    assert told["records"]["in_every_row"] == {"workspace": "a-long-workspace-name-repeated", "kind": "calculation"}
    assert told["names"] == ["a", "b", "c"] and told["few"] == rows[:2]
    assert _whole(told) == data  # also the moments, which are given back exactly to change a record
    assert len(json.dumps(told["records"])) < 0.7 * len(json.dumps(rows))


def test_one_and_true_are_not_the_same_and_equal_rows_stay_rows() -> None:
    mixed = [{"flag": flag, "note": f"{n} " + "x" * 90} for n, flag in enumerate((1, True, 1.0))]
    assert said_once(mixed) == mixed
    same = [{"note": "x" * 90}] * 4
    assert said_once(same) == same


def test_a_tool_result_reaches_the_model_told_once() -> None:
    rows = [{"n": n, "source": "https://example.org/a-long-address/of-the-same-page"} for n in range(5)]
    done = {"capability_id": "x", "status": "succeeded", "result": {"rows_found": rows}}
    assert json.loads(plain_result(json.dumps(done)))["rows_found"]["rows"] == [{"n": n} for n in range(5)]


def test_what_was_stopped_here_says_why_or_what_to_change() -> None:
    refusals.note_kept_in("one", {"message": "Use general words."})
    refusals.note_kept_in("two", {})
    assert refusals.take_refusal("one") == "Use general words."
    assert "Nothing was sent" in str(refusals.take_refusal("two"))

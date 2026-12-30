"""An adviser's answer is still there when the answer is written."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from app.modules.agents.hermes.kept_results import (
    HOW_TO_READ,
    compact_turn_history,
    is_shortened_file,
    keep_running_turn,
    read_shortened,
    say_how_to_open,
)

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


def test_compact_turn_history_strips_reasoning_and_creates_described_pointers(tmp_path: Path) -> None:
    big_doc = json.dumps({
        "path": "Atlas/docs/notes.md",
        "title": "Appunti tecnici — Allegato A",
        "text": "Cronologia delle note tecniche e revisione con lo studio legale. " + ("dettaglio " * 200),
    })
    big_calc = json.dumps({"stdout": "Re = 18500, deltaP = 3.4 kPa\n" + ("row 123\n" * 200)})
    messages = [
        {"role": "user", "content": "Riassumi NDA e calcola perdita di carico"},
        {
            "role": "assistant",
            "content": None,
            "reasoning_content": "lungo ragionamento interno " * 300,
            "tool_calls": [
                {
                    "id": "c1",
                    "type": "function",
                    "function": {
                        "name": "mcp__jarvis__jarvis_repo_read",
                        "arguments": json.dumps({"path": "Atlas/docs/notes.md", "op": "read"}),
                    },
                },
                {
                    "id": "c2",
                    "type": "function",
                    "function": {"name": "mcp__jarvis__jarvis_python", "arguments": json.dumps({"code": "print(1)"})},
                },
                {
                    "id": "c3",
                    "type": "function",
                    "function": {"name": "mcp__jarvis__jarvis_records_read", "arguments": "{}"},
                },
            ],
        },
        {"role": "tool", "tool_call_id": "c1", "content": big_doc},
        {"role": "tool", "tool_call_id": "c2", "content": big_calc},
        {"role": "tool", "tool_call_id": "c3", "content": '{"decisions": ["Tubo 40mm"]}'},
        {"role": "assistant", "content": "Ecco il riepilogo.", "reasoning_content": "pensiero finale " * 200},
    ]

    compacted = compact_turn_history(messages, home=tmp_path, session_id="sess_42")
    # Reasoning stripped from closed assistant messages
    assert "reasoning_content" not in compacted[1]
    assert "reasoning_content" not in compacted[5]
    # Small tool result kept verbatim
    assert compacted[4]["content"] == '{"decisions": ["Tubo 40mm"]}'
    # Local file turned into described path pointer without re-reading unless needed
    doc_ptr = compacted[2]["content"]
    assert doc_ptr.startswith("[Già letto: Atlas/docs/notes.md")
    assert "Non rileggerlo nel dubbio" in doc_ptr
    assert len(doc_ptr) < len(big_doc)
    # Ephemeral python output archived losslessly and readable via read_shortened
    calc_ptr = compacted[3]["content"]
    assert calc_ptr.startswith("[Output archiviato: jarvis_python")
    assert "jarvis_consult_read" in calc_ptr
    archive_name = calc_ptr.split("Testo completo in ", 1)[1].split(" ", 1)[0]
    opened = read_shortened(tmp_path, "sess_42", archive_name)
    assert opened["status"] == "ok" and opened["text"] == big_calc
    # Support doc created and readable via read_shortened
    support = read_shortened(tmp_path, "sess_42", "sess_42_support.md")
    assert support["status"] == "ok"
    assert "Atlas/docs/notes.md" in support["text"]
    assert archive_name in support["text"]
    assert "NON riaprire questi path nel dubbio" in support["text"]
    # Running a second time is idempotent
    assert compact_turn_history(compacted, home=tmp_path, session_id="sess_42") == compacted


def test_hermes_compression_tuned_to_70_percent_and_pointer_rule() -> None:
    from app.modules.agents.hermes.supervisor import _with_compression_pointer_rule
    from app.modules.agents.hermes.worker_shim import pinned_config

    cfg = pinned_config("http://127.0.0.1:1/v1", "tok")["compression"]
    assert cfg["threshold"] == 0.70
    assert cfg["protect_last_n"] == 8
    assert cfg["protect_first_n"] == 2
    assert cfg["target_ratio"] == 0.20

    msgs = [{"role": "system", "content": "You are a summarization agent."}]
    once = _with_compression_pointer_rule(msgs)
    assert "Consulted Sources & Paths" in once[0]["content"]
    assert _with_compression_pointer_rule(once) == once


def test_a_result_put_in_a_file_names_the_tool_that_opens_it_here(tmp_path: Path) -> None:
    name = "655ef9c6d762404a80404795c19842c1.txt"

    class Results:
        @staticmethod
        def _build_persisted_message(preview: str, path: str) -> str:
            return (f"Full output saved to: {path}\nUse the read_file tool with offset and limit.\nRecovery: page with "
                    f"read_file or execute_code.\n\nPreview (first 5 chars):\n{preview}")

    results: Any = Results()
    say_how_to_open(results)
    say_how_to_open(results)  # once is enough
    told = results._build_persisted_message("hello", f"/x/cache/spillover/{name}")
    assert "jarvis_consult_read opens it" in told and "read_file" not in told and told.endswith("hello") and name in told

    (tmp_path / "cache" / "spillover").mkdir(parents=True)
    (tmp_path / "cache" / "spillover" / name).write_text("the whole page", encoding="utf-8")
    assert read_shortened(tmp_path, "s1", f"/x/cache/spillover/{name}")["text"] == "the whole page"
    assert read_shortened(tmp_path, "s1", "../secrets.txt")["status"] == "not_found"

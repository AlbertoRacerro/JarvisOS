"""A result longer than the window is read part by part: nothing of it goes unread, and the notes on it only grow."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from app.modules.agents.hermes import batch_reading, oversize
from app.modules.agents.hermes.message_budget import fit_local_messages

QUESTION = "Which valve sizes does the manual give?"
CAPACITY = 12_000


@pytest.fixture(autouse=True)
def _folder(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    for module in (oversize, batch_reading):
        monkeypatch.setattr(module, "spillover_folder", lambda: tmp_path)
    return tmp_path


def _manual(pages: int = 60) -> str:
    return "\n\n".join(f"[page {n}]\n" + "The line is flushed before use. " * 40 + f"\n\nValve V{n} is DN{n * 5}." for n in range(1, pages + 1))


class Reader:
    """Notes the valves of each part, as a model would, and may ask for some parts again."""

    def __init__(self, again: str = '{"parts": []}', silent_on: int = 0) -> None:
        self.asked: list[str] = []
        self.again, self.silent_on = again, silent_on

    def __call__(self, prompt: str) -> str | None:
        self.asked.append(prompt)
        if "worth reading again" in prompt:
            return self.again
        part = prompt.split("\nPART ")[1]
        if int(part.split(" ")[0]) == self.silent_on:
            return None
        return " ".join(re.findall(r"Valve V\d+ is DN\d+\.", part)) or "NOTHING"


def _turn(content: str, earlier: list[dict[str, str]] | None = None) -> list[dict[str, str]]:
    return [{"role": "system", "content": "rules"}, {"role": "user", "content": QUESTION}, *(earlier or []),
            {"role": "assistant", "content": "I read it."}, {"role": "tool", "content": content}]


def _read(messages: list[dict[str, str]], ask: Reader, question: str = QUESTION, **more) -> list[dict[str, str]]:
    return batch_reading.read_what_does_not_fit(
        messages, question, arrives=lambda some: fit_local_messages(some, [], "", 0, CAPACITY)[0],
        part_tokens=CAPACITY // 3, ask=ask, **more)


def test_the_parts_cover_the_whole_text_and_break_where_it_pauses() -> None:
    text = _manual()
    parts = batch_reading.split_parts(text, 9_000)
    assert parts[0][0] == 0 and parts[-1][1] == len(text)
    assert all(start < previous_end <= start + batch_reading.OVERLAP_CHARS for (_, previous_end), (start, _) in zip(parts, parts[1:], strict=False))
    assert all(text[:end].endswith("\n\n") for _, end in parts[:-1])


def test_every_part_is_read_and_every_fact_reaches_the_model(_folder: Path) -> None:
    text, ask = _manual(), Reader()
    sent = _read(_turn(text), ask)
    notes = sent[-1]["content"]
    assert all(f"Valve V{n} is DN{n * 5}." in notes for n in range(1, 61))
    assert "pages 1-" in notes and oversize.TRIMMED_MARKER not in notes
    assert all(QUESTION in prompt for prompt in ask.asked)
    assert fit_local_messages(sent, [], "", 0, CAPACITY)[0][-1]["content"] == notes
    assert [path.read_text(encoding="utf-8") for path in _folder.glob("*.txt")] == [text]


def test_what_fits_is_never_touched() -> None:
    messages, ask = _turn(_manual(10)), Reader()
    assert _read(messages, ask) == messages
    assert not ask.asked


def test_the_same_notes_serve_the_next_steps_and_the_next_questions() -> None:
    first, ask = _turn(_manual()), Reader()
    notes = _read(first, ask)[-1]["content"]
    count = len(ask.asked)
    later = [*first, {"role": "assistant", "content": "Done."}, {"role": "user", "content": "And the largest?"}]
    assert _read(first, ask)[-1]["content"] == notes
    assert _read(later, ask, "And the largest?")[3]["content"] == notes
    assert len(ask.asked) == count


def test_a_part_asked_for_again_is_read_with_all_the_notes() -> None:
    ask = Reader(again='The first. {"parts": [1, 99]}')
    notes = _read(_turn(_manual()), ask)[-1]["content"]
    assert ask.asked[-1].split("\nPART ")[1].startswith("1 OF")
    assert "Valve V60 is DN300." in ask.asked[-1]
    assert "Read again: Valve V1 is DN5." in notes


def test_a_part_without_an_answer_is_named_and_the_rest_is_not_read_again() -> None:
    ask = Reader(silent_on=2)
    assert "Not read: parts 2." in _read(_turn(_manual()), ask)[-1]["content"]
    again = Reader()
    assert "Not read: parts 2." in _read(_turn(_manual()), again)[-1]["content"] and not again.asked


def test_text_from_outside_stays_marked_as_such() -> None:
    wrapped = f'<untrusted_tool_result source="page">\n{_manual()}\n</untrusted_tool_result>'
    notes = _read(_turn(wrapped), Reader())[-1]["content"]
    assert notes.startswith('<untrusted_tool_result source="page">') and notes.endswith("</untrusted_tool_result>")


def test_stop_ends_the_reading_at_once() -> None:
    ask = Reader()
    _read(_turn(_manual()), ask, stopped=lambda: len(ask.asked) >= 1)
    assert len(ask.asked) == 1
    again = Reader()
    assert "Not read" not in _read(_turn(_manual()), again)[-1]["content"]


def test_a_text_cut_twice_still_leads_to_its_original(_folder: Path) -> None:
    text = _manual()
    for middle in (False, True):
        twice = oversize.keep_whole(oversize.keep_whole(text, 9_000, middle=middle), 5_000, middle=middle)
        assert len(twice) <= 5_000 and f"of {len(text)} characters are not shown" in twice
    assert [path.read_text(encoding="utf-8") for path in _folder.glob("*.txt")] == [text]

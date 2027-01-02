"""A model with a long window must be able to use it: no length limit of ours may bite before the window does."""

from __future__ import annotations

import json

from app.modules.agents.hermes import supervisor
from app.modules.agents.hermes.message_budget import fit_local_messages

WINDOW = 262_144


def test_full_prompt_beyond_the_old_character_limit_survives() -> None:
    prompt = "word " * 330_000
    messages = [{"role": "user", "content": prompt}]
    fitted, size = fit_local_messages(messages, [], "", 0, 550_000)
    assert fitted == messages and size is not None and not size["over_budget"]


def test_a_full_window_is_not_shortened_by_a_limit_in_characters() -> None:
    page = "The flow in the pipe is laminar and the wall is warm. " * 2_000
    messages = [{"role": "user", "content": "Which one?"}]
    for step in range(6):
        messages += [{"role": "assistant", "content": f"step {step}"}, {"role": "user", "content": page}]
    fitted, size = fit_local_messages(messages, [], "", 0, WINDOW - 8_192, (0, 0))
    assert fitted == messages and size is not None and not size["over_budget"]


def test_the_worker_can_send_a_full_window_in_one_line() -> None:
    line = json.dumps({"type": "relay_request", "messages": [{"role": "user", "content": "a \"b\"\n" * 230_000}]})
    assert len(line) < supervisor._MAX_FRAME

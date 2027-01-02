"""Advice from outside models: only on the user's word, only a general question, one adviser less is not a lost answer."""

from __future__ import annotations

import json
import sqlite3
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

from app.core.database import initialize_database, open_sqlite_connection
from app.modules.agents.hermes import ways as ways_module
from app.modules.ai.agent_contracts import AgentSessionRef, StructuredToolCall
from app.modules.consult import frontier, mcp_server, outgoing_query
from app.modules.consult.render import render_consult_blocks
from app.modules.consult.transport import build_consult_manifest

QUESTION = "How do other industries keep flexible joints alive in waves?"


@pytest.fixture()
def store(tmp_path, monkeypatch):
    monkeypatch.setenv("JARVISOS_DATA_ROOT", str(tmp_path / "data"))
    initialize_database()
    monkeypatch.setattr(frontier, "prepare_outgoing_question",
                        lambda text, _workspace: outgoing_query.OutgoingQuery(outgoing_query.widen_numbers(text)))


def ask(session, *, advisors=("claude",), question=QUESTION, turn="turn-1", kind="advice", **more):
    return frontier.ask_frontier(question, kind=kind, advisors=advisors, workspace_id="w", thread_id="t", turn_id=turn,
                                 session=session, **more)


def call(**arguments):
    now = datetime.now(UTC)
    ref = AgentSessionRef(jarvis_thread_id="t", workspace_id="w", hermes_session_id="h", profile_id="p",
                          generation=1, upstream_revision="r")
    return StructuredToolCall(call_id="c", capability_id="jarvis.frontier_ask", grant_id="session-turn", correlation_id="c",
                              session_ref=ref, arguments=arguments, requested_at=now, deadline_at=now + timedelta(minutes=1))


def test_only_the_users_word_opens_it(store, monkeypatch):
    monkeypatch.setattr(frontier, "ask_frontier", lambda *_a, **k: {"status": "answered", "kind": k["kind"]})
    for ways, expected in (((), "needs_the_user"), (("explore",), "needs_the_user"), (("advice",), "answered")):
        result, error = frontier.dispatch_frontier_tool(call(question=QUESTION), turn_id="x", ways=ways)
        assert (result["status"], error) == (expected, "")
    for way, kind in (("deep_research", "research"), ("brainstorm", "brainstorm")):
        assert frontier.dispatch_frontier_tool(call(question=QUESTION), turn_id="x", ways=(way,))[0]["kind"] == kind
    for wrong in ({}, {"question": " "}, {"question": QUESTION, "advisors": ["other"]}):
        assert frontier.dispatch_frontier_tool(call(**wrong), turn_id="x", ways=("advice",)) == (None, "invalid_arguments")


def test_the_answer_is_kept_and_shown_with_what_was_sent(store):
    seen = {}

    def session(agent, model, packet, **options):
        seen.update(agent=agent, packet=packet, arguments=options["session_args"])
        return "Use a molded bend, not a hinge."

    result = ask(session, question="Joints of 63 mm that bend with every wave: what lasts?")
    assert result["status"] == "answered" and result["untrusted_data"] is True
    assert result["answers"] == [{"from": "Claude Opus", "answer": "Use a molded bend, not a hinge."}]
    assert "63" not in seen["packet"] and result["sent"] in seen["packet"]
    assert "WebSearch" in seen["arguments"] and "Bash" not in " ".join(seen["arguments"])
    with open_sqlite_connection() as connection:
        connection.row_factory = None
        block, = render_consult_blocks(connection, "turn-1", "")
    assert (block.state, block.model_id, block.byte_identical) == ("sent", "Claude-Opus", True)
    assert ask(session)["status"] == "already_asked"


def test_who_has_no_quota_does_not_stop_the_other(store):
    def session(agent, _model, _packet, **_options):
        if agent == "codex":
            raise RuntimeError("ERROR: You've hit your usage limit. Visit x or try again at Dec 27th, 2026 1:23 AM.")
        return "An answer."

    result = ask(session, advisors=("claude", "gpt"))
    assert result["status"] == "answered"
    assert result["answers"][1] == {"from": "GPT", "not_available": "its quota is used up until Dec 27th, 2026 1:23 AM"}
    alone = ask(session, advisors=("gpt",), turn="turn-2")
    assert [("answer" in item) for item in alone["answers"]] == [False, True]  # the other one answers instead


def test_a_brainstorm_is_two_minds_with_different_parts_and_at_most_two_rounds(store):
    seen = []

    def session(agent, _model, packet, **_options):
        seen.append((agent, "strange ideas; you bring" in packet, "second round" in packet))
        if agent == "codex":
            raise RuntimeError("usage limit")
        return "An answer."

    result = ask(session, kind="brainstorm", advisors=("claude", "gpt"))
    assert [item["part"] for item in result["answers"] if "answer" in item] == ["far", "practice"]
    assert sorted(seen) == [("claude", False, False), ("claude", True, False), ("codex", True, False)]
    assert ask(session, kind="brainstorm", question="And if the joint is a rope?")["status"] == "answered"
    assert seen[-1][2]
    assert ask(session, kind="brainstorm", question="And if it is a net?")["status"] == "already_asked"


def test_nobody_answers_and_stop_asks_nobody_else(store):
    def session(*_args, **_options):
        raise RuntimeError("consult_stopped")

    result = ask(session, stopped=lambda: True)
    assert result["status"] == "nobody_available" and len(result["answers"]) == 1
    assert result["answers"][0]["not_available"] == "stopped by the user"


def test_nothing_leaves_without_the_local_check(store, monkeypatch):
    monkeypatch.setattr(frontier, "prepare_outgoing_question", lambda *_a: outgoing_query.OutgoingQuery(None))
    assert ask(lambda *_a, **_k: pytest.fail("sent"))["status"] == "not_sent"
    monkeypatch.setattr(frontier, "prepare_outgoing_question", lambda text, _w: outgoing_query.OutgoingQuery(text))
    monkeypatch.setattr(frontier, "evaluate_zone_c_request", lambda *_a, **_k: SimpleNamespace(allowed=False))
    assert ask(lambda *_a, **_k: pytest.fail("sent"))["status"] == "not_sent"


@pytest.mark.parametrize(("written", "sent"), [
    ("flow of 4.2 L/min at 0.53 bar", "flow of 2.5-7.5 L/min at 0.45-1 bar"),
    ("pipes of 10-20 cm and waves of 1-2 m", "pipes of 10-20 cm and waves of 1-2 m"),
    ("from 4.1 to 4.3 m/s", "from 2.5-7.5 m/s"),
    ("AISI 316L at 23 °C for 24 h", "AISI 316L at 5-25 °C for 24 h"),
    ("tube 127 x 5 x 2000 mm", "tube 1500-4500 mm"),
    ("a robot , here : how?", "a robot, here: how?"),
])
def test_the_measures_of_a_question_become_a_class(written, sent):
    assert outgoing_query.widen_numbers(written) == sent


def test_a_cut_taken_from_the_sheet_does_not_touch_the_question(store):
    def runner(**_options):
        changes = [{"cut": "closed floating plant with four transparent tubes in waves", "put": "a plant"}]
        return SimpleNamespace(response=SimpleNamespace(text=json.dumps({"changes": changes})))

    kept = outgoing_query._apply("How do hoses last in waves?", json.loads(runner().response.text)["changes"], "")
    assert kept == ("How do hoses last in waves?", [])


def test_a_yes_is_read_with_what_was_offered():
    seen = {}

    def runner(**options):
        seen["prompt"] = options["user_prompt"]
        return SimpleNamespace(response=SimpleNamespace(text='{"ways": ["advice"]}'))

    found = ways_module.recognise_ways("sì", [], closing="A long answer. Vuoi che consulti i frontier?", runner=runner,
                                       route_class=None, workspace_id=None, session="s")
    assert found == ["advice"] and "Vuoi che consulti i frontier?" in seen["prompt"]


def test_gpt_sees_only_its_own_program_folder(tmp_path, monkeypatch):
    home, release = tmp_path / "user", tmp_path / "user/.codex/release"
    (release / "bin").mkdir(parents=True)
    (home / ".local/bin").mkdir(parents=True)
    (release / "bin/codex").write_text("#!/bin/sh\n")
    (release / "bin/codex").chmod(0o755)
    (home / ".local/bin/codex").symlink_to(release / "bin/codex")
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("PATH", "/usr/bin")
    folder = tmp_path / "run"
    manifest = build_consult_manifest({"agents": {"codex": {"command": "codex"}}}, "codex", folder / "w", folder / "h",
                                      folder / "c", folder / "r", session_args=["exec"])
    assert manifest["agents"]["codex"]["tool_roots"] == [str(release.resolve())]


def test_a_record_that_fails_does_not_lose_the_other_answer(store, monkeypatch):
    recorded = frontier._record

    def record(*args, **options):
        if "gpt" in str(args).lower() + str(options).lower():
            raise sqlite3.OperationalError("database is locked")
        return recorded(*args, **options)

    monkeypatch.setattr(frontier, "_record", record)
    result = ask(lambda *_a, **_o: "An answer.", advisors=("claude", "gpt"))
    assert [("answer" in item) for item in result["answers"]] == [True, False]


def test_a_second_call_does_not_open_a_second_session_while_the_first_works(store):
    inner = []

    def session(*_args, **_options):
        inner.append(ask(session)["status"])
        return "An answer."

    assert ask(session)["status"] == "answered"
    assert inner == ["being_asked"]


def test_a_consult_left_open_by_a_restart_is_closed(store):
    def session(*_args, **_options):
        raise SystemExit  # Jarvis goes away while the adviser works

    with pytest.raises(SystemExit):
        ask(session)
    frontier.recover_interrupted()
    with open_sqlite_connection() as connection:
        assert connection.execute("SELECT state, result_code FROM consult_attempts").fetchone()[:] == (
            "failed", "Jarvis was restarted")


def test_an_adviser_is_not_told_which_words_were_cut():
    assert "secret" not in mcp_server._told({"results": [], "removed": ["secret"]})


@pytest.mark.parametrize("message", ["You've hit your limit · resets 3pm", "5-hour limit reached"])
def test_every_way_of_saying_no_quota_is_understood(message):
    assert frontier._why(RuntimeError(message)).startswith("its quota is used up")


def test_a_plain_search_never_reaches_outside_models() -> None:
    def runner(**_request):
        return SimpleNamespace(response=SimpleNamespace(text='{"ways": ["state_of_art", "deep_research"]}'))

    def ways(message: str, previous: tuple[str, ...] = ()) -> list[str]:
        return ways_module.recognise_ways(message, previous, runner=runner, route_class=None, workspace_id=None, session="s")

    for message in ("fammi una ricerca sui modelli piccoli", "fammi una ricerca sulle pompe e confrontale", "consulta la memoria e cerca"):
        assert ways(message) == ["state_of_art"]
    for message in ("chiedi a Codex", "chiedi un parere a un altro modello", "consultiamoci con gli esperti"):
        assert "deep_research" in ways(message)
    assert ways("fammi una deep research con i frontier") == ["state_of_art", "deep_research"]
    assert ways("ancora", ("deep_research",)) == ["state_of_art", "deep_research"]

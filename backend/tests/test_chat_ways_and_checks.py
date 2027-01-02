"""The chat reads the user's own words, starts from the state of the project and checks its estimates afterwards."""

from __future__ import annotations

import json
import re
import threading
import time
from types import SimpleNamespace
from typing import Any

import pytest

from app.core.database import initialize_database, open_sqlite_connection
from app.modules.agents.hermes import browser_page_tool as pages
from app.modules.agents.hermes import number_check as checks
from app.modules.agents.hermes import paper_pdf_tool
from app.modules.agents.hermes import supervisor as hermes
from app.modules.agents.hermes.calc_run_tool import run_script
from app.modules.agents.hermes.supervisor import HERMES_TOOL_ALLOWLIST, is_unlabelled_answer, run_governed_inference
from app.modules.agents.hermes.ways import (
    CONVERSATION_RULES,
    NEEDS,
    WAYS,
    WAYS_EVENT,
    interaction_ways,
    previous_ways,
    recognise_ways,
    thread_needs,
)
from app.modules.ai import thread_service
from app.modules.ai.kept_answers import NOTE_PREFIX
from app.modules.ai.live_usage import RunningRequest
from app.modules.ai.project_sheet import MAX_SHEET_CHARS, project_sheet
from app.modules.ai.settings import ensure_ai_settings
from app.modules.ai.thread_models import AIThreadCreate, AIThreadSubmit
from app.modules.ai.thread_service import _turn_tools
from app.modules.consult.heuristics import search_heuristics
from app.modules.consult.method_sheets import METHOD_SHEETS, method_sheets_for, method_sheets_text
from app.modules.events.service import log_event
from app.modules.modeling.models import DecisionCreate
from app.modules.modeling.project_knowledge_owner import create_decision_in_transaction
from tests.test_tool_path_repair_426 import _envelope

NOW = "2026-12-24T01:00:00Z"


@pytest.fixture(autouse=True)
def project(tmp_path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("JARVISOS_DATA_ROOT", str(tmp_path))
    initialize_database()
    with open_sqlite_connection() as connection:
        connection.execute("INSERT INTO workspaces (id, name, slug, description, created_at, updated_at) "
                           "VALUES ('loop', 'Water loop', 'loop', 'A closed loop on a bench.', ?, ?)", (NOW, NOW))
        connection.commit()
    ensure_ai_settings()


def _reply(text: str, status: str = "success") -> SimpleNamespace:
    return SimpleNamespace(status=status, response=SimpleNamespace(text=text, finish_reason="stop", usage=None,
                                                                   raw_provider_metadata={}), flow_id=None, ledger_id=None)


def _model(replies: list[str], seen: list[dict[str, Any]]):
    def run(**request: Any) -> SimpleNamespace:
        seen.append(request)
        return _reply(replies.pop(0))
    return run


def _thread() -> str:
    return thread_service.create_thread(AIThreadCreate(workspace_id="loop", title="Loop")).id


def _ask(question: str, thread: str):
    return thread_service.submit_interaction(workspace_id="loop", thread_id=thread, payload=AIThreadSubmit(
        request_id=question.replace(" ", "-"), prompt=question, route_class=None)).interaction


# --- ways of working -------------------------------------------------------------------------------------------------
def test_the_words_of_the_message_choose_the_ways_and_again_repeats_them() -> None:
    seen: list[dict[str, Any]] = []
    asked = recognise_ways("ancora", ["explore"], runner=_model(['{"ways": ["explore", "nonsense", "explore"]}'], seen),
                           route_class="local:x", workspace_id="w", session="s")
    assert asked == ["explore"]
    assert "previous message asked for: explore" in seen[0]["user_prompt"] and seen[0]["user_prompt"].endswith("ancora")
    assert seen[0]["metadata"]["cache_prompt"] is False
    assert all(f"\n{name}: " in seen[0]["user_prompt"] for name in WAYS)
    for unreadable in ("", "[]", '{"other": 1}'):
        assert recognise_ways("q", [], runner=_model([unreadable], []), route_class=None, workspace_id=None, session="s") == []


def test_what_a_message_needs_is_read_from_its_meaning_not_from_a_list_of_words() -> None:
    reply = '{"ways": ["decide"], "needs": ["write_down", "costs", "nonsense"]}'
    found = recognise_ways("segnati che il tubo è da 5 mm", [], runner=_model([reply], []), route_class=None,
                           workspace_id=None, session="s")
    assert found == ["decide", "write_down", "costs"]
    names = {tool.removeprefix("mcp__jarvis__jarvis_") for tool in _turn_tools("none", "segnati che è da 5 mm", ["write_down"])}
    assert {"records_read", "records_act", "python", "web_search", "knowledge_read"} <= names
    assert "records_act" not in {tool.removeprefix("mcp__jarvis__jarvis_") for tool in _turn_tools("none", "segnati che è da 5 mm")}
    for need in NEEDS:
        tools = _turn_tools("process", "", ["source", need])
        assert set(tools) <= HERMES_TOOL_ALLOWLIST and "mcp__jarvis__jarvis_process_act" in tools and need not in WAYS


def test_a_message_remembers_its_ways_for_the_next_one_and_for_the_chat() -> None:
    thread = _thread()
    first, second, third = (_ask(question, thread) for question in ("one", "two", "three"))
    with open_sqlite_connection() as connection:
        log_event(connection, event_type=WAYS_EVENT, actor="jarvis", target_type="ai_thread_interaction",
                  target_id=first.id, workspace_id="loop", payload={"ways": ["explore"]})
        connection.commit()
        assert previous_ways(connection, thread, third.id) == []  # only the message just before counts
        assert interaction_ways(connection, first.id) == ["Esploriamo"] and interaction_ways(connection, second.id) == []
    assert thread_service.get_thread(workspace_id="loop", thread_id=thread).interactions[0].ways == ["Esploriamo"]


def test_each_way_brings_its_tools_whatever_words_were_used() -> None:
    names = {tool.removeprefix("mcp__jarvis__jarvis_") for tool in _turn_tools("none", "cosa fanno gli altri?", ["state_of_art"])}
    assert {"web_search", "browser_page_read", "paper_search", "paper_pdf_read", "patent_read"} <= names
    assert {"records_read", "records_act"} <= {
        tool.removeprefix("mcp__jarvis__jarvis_") for tool in _turn_tools("process", "scegliamo", ["decide"])}
    names = {tool.removeprefix("mcp__jarvis__jarvis_") for tool in _turn_tools("none", "che pompa serve?", ["source"])}
    assert {"web_search", "browser_page_read", "records_read"} <= names
    assert "mcp__jarvis__jarvis_process_act" in _turn_tools("process", "scegliamo", ["decide"])
    for way in WAYS:
        tools = _turn_tools("none", "", [way])
        assert set(tools) <= HERMES_TOOL_ALLOWLIST and len(tools) == len(set(tools))


def test_a_conversation_is_sent_the_question_and_few_instructions(monkeypatch: pytest.MonkeyPatch) -> None:
    """A small model argues with every rule it is given: what the user asked must be most of what it reads."""
    for ways in ([], ["source"]):
        worker, sent = hermes.HermesSupervisor("python"), []
        monkeypatch.setattr(worker, "session", SimpleNamespace(
            jarvis_thread_id="t", hermes_session_id="h", profile_id="isaac", workspace_id="loop"))
        monkeypatch.setattr(worker, "_alive", lambda: True)
        monkeypatch.setattr(worker, "_send", sent.append)
        monkeypatch.setattr(worker, "_await", lambda *_, **__: (_ for _ in ()).throw(ValueError("sent")))
        with pytest.raises(ValueError, match="sent"):
            worker.turn("Che pompa serve?", ways=ways, context_blocks=[{"source": "jarvis:method-sheets", "content": "SHEET"}])
        prompt = next(item["prompt"] for item in sent if item.get("type") == "turn")
        assert "Che pompa serve?" in prompt and "SHEET" in prompt and "grant_id" not in prompt
        assert len(prompt) < 600
    assert len(CONVERSATION_RULES) < 700
    assert all(len(way.guide) < 260 for way in WAYS.values())


def test_asking_to_be_told_is_not_the_announcement_of_an_action() -> None:
    assert hermes.is_unlabelled_answer("It loses 3 kPa. Let me know which diameter you prefer.", conversation=True)
    assert hermes.is_unlabelled_answer("It loses 3 kPa. I will record it as a decision once you confirm.", conversation=True)
    for action in ("Let me open the maker's page.", "Let me check if this pump covers your flow.", "I will search when you see this."):
        assert not hermes.is_unlabelled_answer(f"It loses 3 kPa. {action}", conversation=True)


def test_looking_for_something_to_buy_is_work_and_opening_a_screen_is_not() -> None:
    for text, weight in (("trovami una pompa peristaltica", "work"), ("dove compro la valvola?", "work"),
                         ("dove trovo le impostazioni?", "light"), ("open settings", "light"), ("grazie", "light")):
        assert thread_service.turn_weight(text, has_ui_context=True) == weight


def test_quantities_are_seen_with_their_english_names() -> None:
    for text in ("3 metres", "200 litres", "40 watts", "250 euros", "$270", "12 percent", "28 degrees"):
        assert checks._QUANTITY.search(checks._MARKUP.sub("", text)), text


def test_in_a_conversation_a_short_reply_is_the_answer_and_an_announcement_is_not(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("app.modules.local_ai.runtime.model_registry.get_active_model_entry", lambda: None)

    def replies(texts: list[str], conversation: bool) -> tuple[str, int]:
        seen: list[dict[str, Any]] = []
        result = run_governed_inference(_envelope(), runner=_model(texts, seen), structured_output_schema={"type": "object"},
                                        max_continuations=1, conversation=conversation)
        return result["text"], len(seen)

    assert replies(["Sì, basta un tubo da 40."], True) == ("Sì, basta un tubo da 40.", 1)
    assert replies(["Ora cerco i dati:", "Basta un tubo da 40."], True) == ("Basta un tubo da 40.", 2)
    long_answer = "The peristaltic pump wins because nothing touches the water. " * 8 + "I will compare the prices."
    text, asked = replies([long_answer, "Nothing else to add."], True)  # seemed unfinished: it must not be lost
    assert asked == 2 and text == f"{long_answer}\n\nNothing else to add."
    assert replies([long_answer, '{"answer": "Buy the first."}'], True)[0] == f"{long_answer}\n\nBuy the first."
    again = "The peristaltic pump wins, and the first model is cheaper. " * 8
    assert replies([long_answer, again], True)[0].strip() == again.strip()  # written again: shown once
    assert replies(["Yes, 40 is enough.", "Answer: 40."], False) == ("Answer: 40.", 2)  # the fixed format still wants its label


_PDF = b"""%PDF-1.4
1 0 obj<</Type/Catalog/Pages 2 0 R>>endobj
2 0 obj<</Type/Pages/Kids[3 0 R]/Count 1>>endobj
3 0 obj<</Type/Page/Parent 2 0 R/MediaBox[0 0 300 100]/Contents 4 0 R/Resources<</Font<</F1 5 0 R>>>>>>endobj
4 0 obj<</Length 53>>stream
BT /F1 12 Tf 10 50 Td (Max pressure 2 bar at 4 L/min) Tj ET
endstream endobj
5 0 obj<</Type/Font/Subtype/Type1/BaseFont/Helvetica>>endobj
trailer<</Root 1 0 R>>
%%EOF"""


def test_a_datasheet_in_pdf_is_read_as_text(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(pages, "find_chromium_binary", lambda: "/no/browser")
    monkeypatch.setattr(paper_pdf_tool, "download_pdf",
                        lambda url, target, **_: (bool(target.write_bytes(_PDF)), None, url))
    read = pages.execute_browser_page_read("https://maker.example/pump%20curve.pdf", dns_resolver=lambda _: ["93.184.216.34"])
    assert read["status"] == "succeeded" and read["title"] == "pump curve.pdf"
    assert "[page 1]" in read["text"] and "Max pressure 2 bar" in read["text"]


# --- the state of the project ----------------------------------------------------------------------------------------
def _decide(title: str, text: str = "Because.", **extra: Any) -> str:
    with open_sqlite_connection() as connection:
        row = create_decision_in_transaction(connection, "loop", DecisionCreate(
            title=title, decision_text=text, **{"status": "accepted", **extra}))
        connection.commit()
    return str(row["id"])


def test_the_sheet_holds_what_is_true_now_and_nothing_replaced() -> None:
    assert project_sheet("loop") is None and project_sheet("missing") is None
    current = _decide("Tubes in PVC")
    _decide("Tubes in glass", ledger_state="superseded", ledger_reason="fragile", superseded_by_decision_id=current)
    _decide("Cooling by fan", ledger_state="discarded", ledger_reason="Air is warmer than the water.")
    _decide("Second pump", ledger_state="parked", ledger_reason="Too early.", reopen_condition="the flow doubles")
    _decide("Kept from the chat", notes=f"{NOTE_PREFIX}i1")
    for status in ("draft", "proposed", "rejected"):
        _decide("Not accepted", status=status)
    with open_sqlite_connection() as connection:
        for key, value, replaces, status in (("p1", "0.3", None, "accepted"), ("p2", "0.5", "p1", "accepted"),
                                             ("p3", "9.9", "p2", "proposed"), ("p4", "8.8", "p2", "rejected")):
            connection.execute("INSERT INTO parameters (id, workspace_id, name, value, unit, supersedes_parameter_id, source_ref, "
                               "status, created_at, updated_at) VALUES (?, 'loop', 'velocity', ?, 'm/s', ?, 'test 3', ?, ?, ?)",
                               (key, value, replaces, status, NOW, NOW))
        connection.execute("INSERT INTO parameters (id, workspace_id, name, value_min, unit, created_at, updated_at) "
                           "VALUES ('p5', 'loop', 'gap', 2, 'mm', ?, ?)", (NOW, NOW))
        connection.execute("INSERT INTO freshness_invalidations VALUES ('i1', 'loop', 'p1', 'p2', 'd', 1, 0, 0, ?)", (NOW,))
        connection.execute("INSERT INTO freshness_marks VALUES ('m1', 'loop', 'i1', 'calc_run:r1', 'calc_run', 'r1', 'c', '[]', 'd', ?)",
                           (NOW,))
        connection.execute("INSERT INTO design_questions (id, workspace_id, title, what_changes, created_at, updated_at) "
                           "VALUES ('q1', 'loop', 'Where does the sensor go?', 'the node', ?, ?)", (NOW, NOW))
        connection.commit()
    sheet = project_sheet("loop") or ""
    for present in ("Water loop", "A closed loop", "Tubes in PVC", "velocity = 0.5 m/s", "gap = at least 2 mm", "velocity went from 0.3 to 0.5 m/s", "1 earlier result(s)", "test 3", "Air is warmer",
                    "Reopen if: the flow doubles", "Where does the sensor go? — the node"):
        assert present in sheet
    for absent in ("glass", "= 0.3 m/s", "9.9", "8.8", "Kept from the chat", "Not accepted"):
        assert absent not in sheet
    assert sheet.index("Tubes in PVC") < sheet.index("Ideas set aside") < sheet.index("Cooling by fan")


def test_a_long_sheet_says_what_it_leaves_out() -> None:
    for number in range(60):
        _decide(f"Choice {number}", "word " * 80)
    sheet = project_sheet("loop") or ""
    assert len(sheet) < MAX_SHEET_CHARS + 500
    shown = sum(line.startswith("- Choice") for line in sheet.splitlines())
    assert f"and {60 - shown} more: read them with" in sheet and "Choice 59" in sheet


# --- method sheets ---------------------------------------------------------------------------------------------------
def test_method_sheets_are_found_in_both_languages_and_by_the_heuristics_tool() -> None:
    for question, sheet in (("Quanta potenza per la pompa?", "method-pump"), ("How much heat does the exchanger move?", "method-heat"),
                            ("La perdita di carico nel tubo", "method-pressure-drop"), ("Il telaio affonda? serve più spinta", "method-buoyancy"),
                            ("Quanto ossigeno togliere con le bolle", "method-gas-exchange")):
        assert method_sheets_for(question)[0]["id"] == sheet
    assert method_sheets_text("Grazie, chiaro.") is None
    assert any(item["id"] == "method-pump" for item in search_heuristics(None, query="pump power")["items"])
    assert all(len(item["checklist"]) == 4 for item in METHOD_SHEETS)


# --- the check after the answer --------------------------------------------------------------------------------------
_POINTS = json.dumps({"conclusion_holds": False, "summary": "Too small.", "points": [
    {"said": "5 W", "found": "50 W", "why": "Efficiency.", "judgement": "wrong"},
    {"said": "1 m/s", "found": "1 m/s", "why": "Fine.", "judgement": "right"}]})
_ANSWER = "About 5 W, at 1 m/s, with 3 kPa."


def _wait(interaction_id: str, state: str) -> checks.NumberCheckRead:
    for _ in range(200):
        with open_sqlite_connection() as connection:
            found = checks.number_check(connection, interaction_id)
        if found is not None and found.state == state:
            return found
        time.sleep(0.02)
    raise AssertionError(f"never {state}: {found}")


def _schedule(interaction_id: str, runner: Any, answer: str = _ANSWER) -> bool:
    return checks.schedule(interaction_id=interaction_id, workspace_id="loop", route_class="local:x", question="Which pump?",
                           answer=answer, runner=runner)


def test_the_check_corrects_and_the_next_question_knows(monkeypatch: pytest.MonkeyPatch) -> None:
    ran = []
    monkeypatch.setattr("app.modules.agents.hermes.calc_run_tool.run_script",
                        lambda code: (ran.append(code) or "P 50 W", len(ran) > 1))  # the first script fails
    thread = _thread()
    interaction = _ask("Which pump", thread)
    seen: list[dict[str, Any]] = []
    assert _schedule(interaction.id, _model(["```python\nbad\n```", "Efficiency is low.\n```python\ngood\n```", _POINTS], seen))
    done = _wait(interaction.id, "done")
    assert ran == ["bad\n", "good\n"] and "did not run" in seen[1]["user_prompt"]
    assert [(item.said, item.found) for item in done.findings] == [("5 W", "50 W")] and done.conclusion_holds is False
    assert "Efficiency is low." in seen[2]["user_prompt"] and seen[2]["metadata"]["session"] == checks.SESSION
    assert all(call["metadata"]["cache_prompt"] is False for call in seen)
    assert "found 50 W" in checks.checked_block(thread)[0]["content"] and checks.checked_block(_thread()) == []


def test_an_answer_without_numbers_is_not_checked() -> None:
    for answer in ("Use a pump. It is quieter.", "1. Usa un tubo\n2. Chiedi al fornitore\n3) Prova\n\nHai 3 opzioni, 2 prove e 4 tubi."):
        assert not _schedule("none", _model([], []), answer)
    assert checks.has_numbers_to_check("Circa 3,5 m³/h, 2–3 kPa e $20\\,\\text{W}$.")


def test_the_check_sees_what_the_answer_had() -> None:
    thread = _thread()
    worker = SimpleNamespace(turn_tool_outputs=[{"price": 42}])
    data = checks.data_of_answer(worker, thread, [{"source": "x", "content": "SHEET"}], [SimpleNamespace(name="a.csv", text="flow 7")], 1)
    for part in ("flow 7", "1 image(s) that you cannot see", '{"price": 42}', "SHEET"):
        assert part in data
    assert len(checks.data_of_answer(worker, thread, [{"source": "x", "content": "y" * 90_000}], None, 0)) < 24_100
    assert checks.data_of_answer(object(), thread, [], None, 0) == ""  # an answer is never lost for its check


def test_stop_before_the_first_step_ends_the_question() -> None:
    worker = SimpleNamespace(stopped_turns={"stopped"})
    thread_service._end_if_stopped(worker, "running")
    with pytest.raises(RuntimeError):
        thread_service._end_if_stopped(worker, "stopped")


def test_a_word_from_the_user_is_heard_while_the_ways_are_read(monkeypatch: pytest.MonkeyPatch) -> None:
    worker = hermes.HermesSupervisor("python")
    worker.session = SimpleNamespace(jarvis_thread_id=_thread(), workspace_id="loop")  # type: ignore[assignment]
    worker.selected_turn_route = lambda: "local:x"  # type: ignore[method-assign]
    heard = []
    monkeypatch.setattr(hermes, "recognise_ways", lambda *_, **__: heard.append(worker.add_note("not so")) or ["explore"])
    assert worker.read_ways("ideas?", "i1") == ["explore"] and heard == [True] and worker.waiting_notes == ["not so"]


def test_the_users_question_ends_the_checks_of_earlier_answers(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("app.modules.agents.hermes.calc_run_tool.run_script", lambda code: ("P 50 W", True))
    asking, free, calls = threading.Event(), threading.Event(), []

    def runner(**request: Any) -> SimpleNamespace:
        calls.append(request)
        asking.set()
        if len(calls) == 1:
            free.wait(5)
        return _reply(_POINTS if "structured_output_schema" in request else "```python\nx\n```")

    first, second, last = (_ask("Which pump", _thread()) for _ in range(3))
    assert _schedule(first.id, runner) and asking.wait(5) and _schedule(second.id, runner)
    with checks.user_turn():
        free.set()
        _wait(first.id, "stopped")
        _wait(second.id, "stopped")
        assert len(calls) == 1  # nothing is asked while the user waits for an answer
    assert calls[0]["max_output_tokens"] == checks.BEHIND_TOKENS and calls[0]["metadata"]["keeps_limit"] == "true"
    assert _schedule(last.id, runner)
    _wait(last.id, "done")
    assert len(calls) == 3  # one abandoned, two for the last answer, none again for the earlier ones


def test_a_check_lost_with_the_server_is_not_shown_as_running() -> None:
    interaction = _ask("Which pump", _thread())
    checks._record(interaction.id, "loop", checks.NumberCheckRead(state="running"))
    with open_sqlite_connection() as connection:
        found = checks.number_check(connection, interaction.id)
    assert found is not None and found.state == "stopped"


def test_a_script_outside_the_conversation_says_whether_it_ended_well(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("JARVISOS_STUDIO_USER_CODE_ENABLED", "0")
    text, ended_well = run_script("print(1)")
    assert not ended_well and "disabled" in text


def test_only_a_conversation_estimates_and_leaves_the_fixed_format() -> None:
    worker = hermes.HermesSupervisor("python")
    assert not worker.turn_conversation and not worker.turn_estimates
    assert not thread_service._is_conversation(SimpleNamespace(selected_turn_route=lambda: "local:x"))
    chat = SimpleNamespace(selected_turn_route=lambda: "local:x", read_ways=lambda *_: [])
    assert thread_service._is_conversation(chat)
    chat.bench_preserve_context = True
    assert not thread_service._is_conversation(chat)


def test_a_cloud_route_never_reads_the_decisions_of_the_project() -> None:
    from datetime import UTC, datetime, timedelta

    from app.modules.agents.hermes.records_tool import dispatch_records_read_tool
    from app.modules.ai.agent_contracts import CapabilityGrantRef, CapabilityScope

    _decide("Tubes in PVC")
    now = datetime.now(UTC)
    read = {}
    for route in ("local:qwen", "openrouter:some-model"):
        grant = CapabilityGrantRef(
            grant_id="g", capability_id="jarvis.records_read", issuer="jarvis_policy", scope=CapabilityScope(workspace_id="loop"),
            constraints=thread_service._turn_route(SimpleNamespace(selected_turn_route=lambda route=route: route)),
            issued_at=now, expires_at=now + timedelta(minutes=1))
        read[route], _ = dispatch_records_read_tool(SimpleNamespace(arguments={}, session_ref=None), "loop", "error", grant=grant)
    assert [row["title"] for row in read["local:qwen"]["decisions"]["items"]] == ["Tubes in PVC"]
    assert read["openrouter:some-model"]["decisions"]["items"] == []
    assert "1 decisions exist but" in read["openrouter:some-model"]["notice"]


def test_now_you_can_is_an_answer_and_now_i_compute_is_not() -> None:
    assert is_unlabelled_answer("Annullato. Ora puoi pensarci ancora.", conversation=True)
    assert is_unlabelled_answer("Fatto. Ora sono due valori distinti.", conversation=True)
    for announcement in ("Ora calcolo la portata.", "Ho i dati. Adesso lo verifico.", "Ora devo leggere la scheda."):
        assert not is_unlabelled_answer(announcement, conversation=True)


def _written(pieces: list[str]) -> list[bytes]:
    lines = [json.dumps({"choices": [{"delta": {"reasoning_content": piece}}]}) for piece in pieces]
    lines += [json.dumps({"choices": [{"delta": {"content": "Yes."}, "finish_reason": "stop"}]}), "[DONE]"]
    return [f"data: {line}\n".encode() for line in lines]


def test_reasoning_that_only_repeats_itself_ends_and_keeps_what_came_before() -> None:
    thought = [f"step {number} weighs another side of the question, with its own figures; " for number in range(400)]
    loop = ["I should answer the user now with one short sentence that says what was undone and nothing else, "
            "then check it against the tool result once more, because the instruction may come from somebody else. "] * 900
    running = RunningRequest("s1")
    answer = running.read(_written(thought + loop))["choices"][0]
    assert answer["finish_reason"] == "length" and answer["message"]["content"] == ""
    assert "".join(thought) in "".join(running.thinking) and len(running.thinking[0]) < len("".join(thought)) + 600
    whole = RunningRequest("s2").read(_written(thought * 2 + ["| --- | --- |\n"] * 900))["choices"][0]
    assert whole["finish_reason"] == "stop" and whole["message"]["content"] == "Yes."


@pytest.mark.parametrize(("conversation", "ways", "again"), [
    (True, [], False), (True, ["memory"], False), (True, ["explore"], False), (True, ["calculate"], True), (False, [], True)])
def test_an_answer_is_written_twice_only_for_a_requested_calculation(conversation: bool, ways: list[str], again: bool) -> None:
    worker = hermes.HermesSupervisor("python")
    worker.turn_conversation, worker.turn_ways = conversation, ways
    assert worker.asks_again_for_numbers() is again
    worker.turn_number_repair_used = True
    assert not worker.asks_again_for_numbers()


def test_what_stays_the_same_opens_the_request_and_is_not_said_again(monkeypatch: pytest.MonkeyPatch) -> None:
    worker = hermes.HermesSupervisor("python", route_for_role=lambda _role: "local:fake")
    worker.session = SimpleNamespace(jarvis_thread_id="t", hermes_session_id="h", profile_id="isaac",  # type: ignore[assignment]
                                     workspace_id="loop")
    sent: list[dict[str, Any]] = []
    monkeypatch.setattr("app.modules.local_ai.runtime.model_registry.get_active_model_entry", lambda: None)
    monkeypatch.setattr(worker, "_alive", lambda: True)
    monkeypatch.setattr(worker, "_send", sent.append)
    known: list[float] = []

    def answer(_request: str, **_: Any) -> dict[str, Any]:
        known.extend(item.value for item in worker.turn_evidence_ledger)
        return {"status": "failed"}

    monkeypatch.setattr(worker, "_await", answer)

    def ask(ways: list[str], page: str) -> str:
        worker.turn("How long is it?", effort="low", ways=ways, context_blocks=[
            {"source": "jarvis:project-sheet", "content": "Project sheet: tube 5.7 m"},
            {"source": "jarvis:living-memory", "content": "Living memory: prefers tables"},
            {"source": "jarvis:visible-page", "content": page}])
        return worker.compact_system_prompt

    first, second = ask([], "Page one"), ask(["explore"], "Page two")
    assert first == second and "Project sheet: tube 5.7 m" in first and "Living memory: prefers tables" in first
    assert WAYS["explore"].guide not in sent[0]["prompt"] and WAYS["explore"].guide in sent[1]["prompt"]
    assert all("Project sheet" not in frame["prompt"] and "Living memory" not in frame["prompt"] for frame in sent)
    assert "Page one" in sent[0]["prompt"] and "Page two" in sent[1]["prompt"]
    assert known.count(5.7) == 2  # its numbers still have a source


def test_the_tools_a_conversation_needed_stay_for_a_short_follow_up() -> None:
    thread, other = _thread(), _thread()
    for owner, ways in [(thread, ["memory", "explore"]), (other, ["costs"]), (thread, ["code", "memory"]), (thread, [])]:
        asked = _ask("q", owner)
        with open_sqlite_connection() as connection:
            log_event(connection, event_type=WAYS_EVENT, actor="jarvis", target_type="ai_thread_interaction",
                      target_id=asked.id, workspace_id="loop", payload={"ways": ways})
            connection.commit()
    with open_sqlite_connection() as connection:
        assert thread_needs(connection, thread) == ["memory", "code"]  # a way of working is asked for each time
    assert "mcp__jarvis__jarvis_dev_read" in _turn_tools("none", "e gli altri?", ["memory", "code"])


def test_auto_never_asks_more_reasoning_than_the_model_is_worth(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.modules.local_ai.runtime import model_registry

    worker = hermes.HermesSupervisor("python", route_for_role=lambda _role: "local:fake", runner=_model([], []))
    worker.session = SimpleNamespace(jarvis_thread_id=_thread(), hermes_session_id="h", profile_id="isaac",  # type: ignore[assignment]
                                     workspace_id="loop")
    for ceiling, chosen in ((None, "high"), ("high", "high"), ("medium", "medium"), ("low", "low")):
        monkeypatch.setattr(model_registry, "get_active_model_entry", lambda ceiling=ceiling: SimpleNamespace(auto_effort_max=ceiling))
        worker.read_effort = "high"
        assert worker._choose_effort("Which one is better?", None, "local:fake") == chosen


def test_one_question_reads_the_ways_and_the_reasoning_and_its_instructions_are_read_once(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[dict[str, Any]] = []
    worker = hermes.HermesSupervisor("python", route_for_role=lambda _role: "local:fake",
                                     runner=_model(['{"ways": [], "needs": ["costs"], "effort": "high"}',
                                                    '{"ways": [], "needs": [], "effort": "low"}'], seen))
    thread = _thread()
    worker.session = SimpleNamespace(jarvis_thread_id=thread, hermes_session_id="h", profile_id="isaac",  # type: ignore[assignment]
                                     workspace_id="loop")
    assert worker.read_ways("Which one costs less?", _ask("one", thread).id) == ["costs"]
    assert worker._choose_effort("Which one costs less?", None, "local:fake") == "high"
    worker.read_ways("thanks", _ask("two", thread).id)
    assert worker._choose_effort("thanks", None, "local:fake") == "medium" and len(seen) == 2
    starts = [request["user_prompt"].partition(request["metadata"]["read_once_until"])[0] for request in seen]
    assert starts[0] == starts[1] and "Which one" not in starts[0]


def test_work_behind_the_conversation_waits_for_the_answer_and_starts_again_when_cut_short() -> None:
    begun, cut, calls = threading.Event(), threading.Event(), []

    def runner(**request: Any) -> SimpleNamespace:
        calls.append(request)
        begun.set()
        if len(calls) == 1:
            cut.wait(5)
            return _reply("", status="provider_error")
        return _reply("done")

    replies: list[Any] = []
    work = threading.Thread(target=lambda: replies.append(checks.when_free(runner)(user_prompt="note it")))
    work.start()
    assert begun.wait(5)
    with checks.user_turn():
        cut.set()
        time.sleep(0.2)
        assert len(calls) == 1 and not replies  # nothing is asked while the user waits
    work.join(5)
    assert len(calls) == 2 and replies[0].status == "success"
    assert calls[0]["max_output_tokens"] == checks.BEHIND_TOKENS and calls[0]["metadata"]["keeps_limit"] == "true"


def test_a_failure_of_its_own_is_not_repeated() -> None:
    calls: list[Any] = []
    checks.when_free(lambda **request: calls.append(request) or _reply("", status="provider_error"))(user_prompt="note it")
    assert len(calls) == 1


def test_every_conversation_has_the_same_things_to_read_with(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(thread_service, "is_pc_access_enabled", lambda: True)
    monkeypatch.setattr("app.modules.memory.living_memory.is_living_memory_active", lambda: True)
    everything = thread_service._always_at_hand()
    assert {"mcp__jarvis__jarvis_dev_read", "mcp__jarvis__jarvis_shell", "mcp__jarvis__jarvis_memory_read"} < set(everything)
    monkeypatch.setattr(thread_service, "is_pc_access_enabled", lambda: False)
    monkeypatch.setattr("app.modules.memory.living_memory.is_living_memory_active", lambda: False)
    # What this computer does not allow is not offered.
    assert set(everything) - set(thread_service._always_at_hand()) == {"mcp__jarvis__jarvis_shell", "mcp__jarvis__jarvis_memory_read"}


def test_every_tool_the_conversation_is_told_about_is_really_offered() -> None:
    from app.modules.agents.hermes.ways import CONVERSATION_RULES

    told = set(re.findall(r"jarvis_[a-z_]+", CONVERSATION_RULES))
    assert told and {f"mcp__jarvis__{name}" for name in told} <= set(thread_service._always_at_hand())

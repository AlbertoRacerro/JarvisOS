from __future__ import annotations

import io
import json
import socket
import subprocess
import sys
import threading
import time
import zipfile
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from pydantic import ValidationError

from app.modules.agents.hermes.session_pool import HermesSessionPool
from app.modules.agents.hermes.supervisor import _SPAWNER
from app.modules.ai import live_usage, thread_attachments, thread_routes
from app.modules.ai.contracts import AIRequest, AITaskType
from app.modules.ai.providers.local_llamacpp_adapter import LocalLlamaCppAdapter
from app.modules.ai.thread_attachments import (
    AttachmentError,
    ThreadAttachment,
    extract_file,
    files_block,
    with_files,
)
from app.modules.ai.thread_models import AIThreadSubmit
from app.modules.local_ai.runtime import live_requests, model_registry
from app.modules.local_ai.runtime.model_registry import ModelEntry
from app.modules.voice.service import DictationOwner, VoiceError


def _zip(members: dict[str, str], method: int = zipfile.ZIP_STORED) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", method) as archive:
        for name, text in members.items():
            archive.writestr(name, text)
    return buffer.getvalue()


def _damaged() -> bytes:
    raw = bytearray(_zip({"word/document.xml": "<w>" + "abc " * 200 + "</w>"}, zipfile.ZIP_DEFLATED))
    raw[60:75] = b"\xff" * 15
    return bytes(raw)


def _locked() -> bytes:
    raw = bytearray(_zip({"word/document.xml": "<w/>"}))
    raw[6] |= 1
    raw[raw.index(b"PK\x01\x02") + 8] |= 1
    return bytes(raw)


def test_word_excel_and_text_files_become_text() -> None:
    word = _zip({"word/document.xml": '<w:document xmlns:w="w"><w:p><w:r><w:t>Tube </w:t></w:r><w:r><w:t>80 mm</w:t></w:r></w:p><w:p><w:r><w:AlternateContent><w:Choice><w:txbxContent><w:p><w:r><w:t>Box</w:t></w:r></w:p></w:txbxContent></w:Choice><w:Fallback><w:p><w:r><w:t>Box</w:t></w:r></w:p></w:Fallback></w:AlternateContent></w:r></w:p></w:document>'})
    assert extract_file("a.docx", word).text == "Tube 80 mm\n\nBox"
    sheet = _zip({
        "xl/workbook.xml": '<workbook xmlns:r="r"><sheets><sheet name="Chart" r:id="r1"/><sheet name="Loop" r:id="r2"/></sheets></workbook>',
        "xl/_rels/workbook.xml.rels": '<Relationships><Relationship Id="r2" Target="worksheets/sheet1.xml"/><Relationship Id="r1" Target="chartsheets/sheet1.xml"/></Relationships>',
        "xl/sharedStrings.xml": "<sst><si><t>Flow</t></si></sst>",
        "xl/worksheets/sheet1.xml": '<worksheet><sheetData><row><c r="A1" t="s"><v>0</v></c><c r="B1"><v>5.5</v></c></row></sheetData></worksheet>',
    })
    assert extract_file("b.xlsx", sheet).text == "[sheet Loop]\nA1=Flow\tB1=5.5"
    assert extract_file("C:\\x\\note.csv", "però;1".encode("cp1252")).model_dump()["name"] == "note.csv"
    assert extract_file("note.csv", "però;1".encode("cp1252")).text == "però;1"


@pytest.mark.parametrize(("name", "raw"), [
    ("a.exe", b"MZ\x00\x00"), ("a.txt", b"  "), ("a.docx", b"not a zip"), ("a.pdf", b"%PDF-broken"),
    ("a.docx", _damaged()), ("a.docx", _locked()),
    ("a.docx", _zip({"word/document.xml": "<!DOCTYPE x [<!ENTITY a 'b'>]><x/>"})),
])
def test_unreadable_files_are_refused(name: str, raw: bytes) -> None:
    with pytest.raises(AttachmentError):
        extract_file(name, raw)


def test_the_parts_of_a_file_share_one_unpacked_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(thread_attachments, "_MAX_XML_BYTES", 400)
    with pytest.raises(AttachmentError, match="too large"):
        extract_file("a.docx", _zip({"word/document.xml": f"<w>{' ' * 500}</w>"}))


def test_two_pdfs_are_never_read_at_the_same_time(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    from app.modules.memory import pdf_text

    inside: list[int] = []
    most: list[int] = []

    def slow(_path: Path) -> list[str]:
        inside.append(1)
        most.append(len(inside))
        time.sleep(0.02)
        inside.pop()
        return ["x"]

    monkeypatch.setattr(pdf_text, "_read_pdf_pages", slow)
    readers = [threading.Thread(target=pdf_text.read_pdf_pages, args=(tmp_path,)) for _ in range(4)]
    for reader in readers:
        reader.start()
    for reader in readers:
        reader.join()
    assert most == [1, 1, 1, 1]


def test_files_beyond_the_old_character_share_arrive_complete_when_tokens_fit() -> None:
    text = "word " * 39_000
    block = files_block([ThreadAttachment(name=name, text=text) for name in "abcde"], 10_000_000)
    assert block.count(text) == 5 and "[file cut here" not in block


def test_files_still_share_the_token_window() -> None:
    block = files_block([ThreadAttachment(name=name, text="word " * 39_000) for name in "abcde"], 8192)
    assert "[file cut here" in block


def test_numbers_of_an_attached_file_do_not_leave_in_a_consult(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.modules.agents.hermes import consult_tool

    seen: list[Any] = []

    def consult(_connection: Any, request: Any, **_kwargs: Any) -> Any:
        seen.append(request)
        return SimpleNamespace(status="refused", code="x", consult_id=None, reason=None, offending=(), answer=None)

    monkeypatch.setattr(consult_tool, "request_consult", consult)
    call = SimpleNamespace(session_ref=SimpleNamespace(workspace_id="w", jarvis_thread_id="t"),
                           arguments={"kind": "review", "question": "Is 4.73 bar plausible?"})
    consult_tool.dispatch_consult_tool(call, turn_id="i", turn_tool_outputs=[], turn_files=("pressure 4.73 bar",))  # type: ignore[arg-type]
    assert seen[0].tool_outputs == ("pressure 4.73 bar",)
    from app.modules.consult.gate import GateSources, number_taint
    assert number_taint("Is 4.73 bar plausible?", GateSources(tool_outputs=seen[0].tool_outputs))[0].result == "rewrite_required"


def test_files_go_next_to_the_question_and_leave_half_of_the_window() -> None:
    files = [ThreadAttachment(name="long.txt", text="1234567890 " * 9_000), ThreadAttachment(name="short.txt", text="L = 12 m")]
    messages = [{"role": "system", "content": "s"}, {"role": "user", "content": "Read it"}, {"role": "tool", "content": "t"}]
    sent = with_files(messages, files, 30_000)
    assert messages[1]["content"] == "Read it" and sent[0] == messages[0] and sent[2] == messages[2]
    text = sent[1]["content"]
    assert text.startswith("Read it\n\nAttached file \"long.txt\"") and "L = 12 m" in text and "[file cut here" in text
    from app.modules.agents.hermes.message_budget import dense_tokens
    assert dense_tokens(text) < 15_500


def test_effort_and_files_are_validated() -> None:
    base = {"request_id": "r", "prompt": "p", "task_kind": "general"}
    assert AIThreadSubmit(**base, effort="high").effort == "high"
    for wrong in ({"effort": "max"}, {"files": [{"name": "a", "text": "b"}] * 5}):
        with pytest.raises(ValidationError):
            AIThreadSubmit(**base, **wrong)


def _written(*chunks: dict[str, Any], end: bool = True) -> list[bytes]:
    """The stream of a model server, broken at places that are not the ends of its lines."""
    text = "".join(f"data: {json.dumps(chunk, ensure_ascii=False)}\n\n" for chunk in chunks) + ("data: [DONE]\n\n" if end else "")
    return [text.encode()[at:at + 7] for at in range(0, len(text.encode()), 7)]


def _piece(**delta: str) -> dict[str, Any]:
    return {"choices": [{"delta": delta, "finish_reason": None}]}


def test_the_reasoning_can_be_read_while_the_model_writes() -> None:
    live_usage.begin_turn("s", "one")
    assert live_usage.turn_thinking("s", "one") is None
    seen: list[Any] = []

    def arriving() -> Any:
        yield from _written(_piece(role="assistant"), _piece(reasoning_content="First "), _piece(reasoning_content="idea."), end=False)
        seen.append((live_usage.turn_thinking("s", "one"), live_usage.turn_thinking("s", "one", 6), live_usage._counted_here("s")))
        yield from _written(_piece(content="42"), {"choices": [{"delta": {}, "finish_reason": "stop"}], "timings": {"prompt_n": 3}},
                            {"choices": [], "usage": {"prompt_tokens": 3, "completion_tokens": 4}})

    with live_usage.RunningRequest("s") as request:
        body = request.read(arriving())
    whole, rest, counted = seen[0]
    assert (whole.start, whole.end, whole.text, rest.start, rest.text) == (0, 11, "First idea.", 6, "idea.")
    assert counted.generated_tokens == 2
    assert body == {"timings": {"prompt_n": 3}, "usage": {"prompt_tokens": 3, "completion_tokens": 4}, "choices": [{
        "index": 0, "message": {"role": "assistant", "content": "42", "reasoning_content": "First idea."}, "finish_reason": "stop"}]}
    # the next step of the same turn adds to it; a new question starts afresh and never shows the old one
    live_usage.begin_turn("s", "one")
    with live_usage.RunningRequest("s") as request:
        request.read(_written(_piece(reasoning_content="Second.")))
    after = live_usage.turn_thinking("s", "one", 999)
    assert after is not None and (after.start, after.text, after.repeating) == (0, "First idea.\n\nSecond.", False)
    assert live_usage.turn_thinking("s", "two") is None
    live_usage.begin_turn("s", "two")
    assert live_usage.turn_thinking("s", "one") is None and live_usage.turn_thinking("s", "two") is None


def test_every_character_the_model_writes_arrives() -> None:
    text = "a\u2028b\u2029c\u0085d 𝑥 = 2 🔹 è"
    with live_usage.RunningRequest("s") as request:
        body = request.read(_written(_piece(content=text)))
    assert body["choices"][0]["message"]["content"] == text


def test_the_agent_waits_longer_than_one_step_may_take(tmp_path: Path) -> None:
    from app.modules.agents.hermes.supervisor import worker_environment
    from app.modules.agents.hermes.worker_shim import LOCAL_STEP_SECONDS

    env = worker_environment(tmp_path, tmp_path)
    assert min(float(env[name]) for name in ("HERMES_LOCAL_STREAM_STALE_TIMEOUT", "HERMES_API_TIMEOUT")) > LOCAL_STEP_SECONDS


def test_the_conversations_kept_in_memory_are_few() -> None:
    for number in range(30):
        live_usage.begin_turn(f"many-{number}", "i")
    assert len(live_usage._turns) == live_usage._KEPT_TURNS and "many-29" in live_usage._turns


@pytest.mark.parametrize("lines", [_written(_piece(content="4"), end=False), _written({"error": {"message": "x"}})])
def test_an_answer_cut_short_is_not_taken_as_whole(lines: list[bytes]) -> None:
    with live_usage.RunningRequest("cut") as request, pytest.raises(ValueError, match="model server"):
        request.read(lines)


def test_reasoning_that_goes_round_in_circles_is_pointed_out() -> None:
    circle = "Wait, maybe the pressure drop counts twice, so let me check the loop again from the pump to the header. "
    varied = " ".join(f"Step {n} looks at tube {n * 7} and finds {n * n} litres." for n in range(60))
    for number, (text, expected) in enumerate(((circle * 6, True), (varied, False), ("short " * 3, False))):
        live_usage.begin_turn("loop", str(number))
        with live_usage.RunningRequest("loop") as request:
            request.read(_written(_piece(reasoning_content=text)))
        found = live_usage.turn_thinking("loop", str(number))
        assert found is not None and found.repeating is expected


@pytest.mark.parametrize(("metadata", "sent"), [
    ({}, "medium"), ({"reasoning_effort": "high"}, "high"), ({"reasoning_effort": "low"}, "low"),
    ({"reasoning_effort": "high", "reasoning_phase": "final"}, "low"),
])
def test_the_chosen_effort_reaches_the_model(monkeypatch: pytest.MonkeyPatch, metadata: dict[str, str], sent: str) -> None:
    entry = ModelEntry(id="m", label="Model X (engine)", runtime="strata", qualification="default", port=1,
                       served_model="served", reasoning_effort_analysis="medium", reasoning_effort_final="low", thinking="on")
    monkeypatch.setattr(model_registry, "get_active_model_entry", lambda: entry)
    monkeypatch.setattr("app.modules.local_ai.runtime.host_start.get_strata_controller",
                        lambda: SimpleNamespace(get_state=lambda *_a: SimpleNamespace(state="ready")))
    seen: dict[str, Any] = {}

    class Client:
        @contextmanager
        def stream(self, _method: str, _url: str, *, json: Any, headers: dict[str, str], timeout: float,
                   extensions: Any) -> Any:
            seen.update(json, headers=headers)
            yield SimpleNamespace(is_error=False, raise_for_status=lambda: None, iter_bytes=lambda: iter(_written(
                {"choices": [{"delta": {"content": "ok"}, "finish_reason": "stop"}]})))

    answer = LocalLlamaCppAdapter(client_factory=Client).complete(
        AIRequest(prompt="p", task_type=AITaskType.synthesis, metadata={**metadata, "session": "jarvis-t"}))
    assert answer.text == "ok" and answer.finish_reason == "stop"
    assert seen["chat_template_kwargs"]["reasoning_effort"] == sent
    assert seen["headers"]["X-Session-Id"] == "jarvis-t"
    assert seen["stream"] is True and "max_tokens" not in seen


def test_stop_hangs_up_on_the_model_server(monkeypatch: pytest.MonkeyPatch) -> None:
    """The server must see its reader leave, and the caller must get its thread back at once."""
    server = socket.create_server(("127.0.0.1", 0))
    entry = ModelEntry(id="m", label="M", runtime="strata", qualification="default", host="127.0.0.1",
                       port=server.getsockname()[1], served_model="served")
    monkeypatch.setattr(model_registry, "get_active_model_entry", lambda: entry)
    monkeypatch.setattr("app.modules.local_ai.runtime.host_start.get_strata_controller",
                        lambda: SimpleNamespace(get_state=lambda *_a: SimpleNamespace(state="ready")))
    answers: list[Any] = []
    request = AIRequest(prompt="p", task_type=AITaskType.synthesis, metadata={"session": "jarvis-t"})
    caller = threading.Thread(target=lambda: answers.append(LocalLlamaCppAdapter().complete(request)))
    caller.start()
    server.settimeout(5)
    reader, _address = server.accept()
    reader.settimeout(5)
    assert b"X-Session-Id: jarvis-t" in reader.recv(65536)
    assert live_usage.abort_request("jarvis-other") is False
    assert live_usage.abort_request("jarvis-t") is True
    while reader.recv(65536):
        pass
    caller.join(timeout=5)
    reader.close()
    server.close()
    assert not caller.is_alive() and answers[0].error.message == "Stopped by the user."


def test_live_usage_reads_the_running_request(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(live_requests, "_engine_url", lambda: "http://127.0.0.1:1")
    rows: list[dict[str, Any]] = [{"is_processing": False}]
    monkeypatch.setattr(live_requests.httpx, "get", lambda *_a, **_k: SimpleNamespace(json=lambda: rows))
    assert live_usage.engine_usage() is None
    rows.append({"is_processing": True, "state": "decoding", "generated": 114, "tok_s": 163.5, "prompt_tokens": 35,
                 "prefill_done": 35, "n_ctx": 65536})
    usage = live_usage.engine_usage()
    assert usage is not None and (usage.generated_tokens, usage.tokens_per_second, usage.context_window) == (114, 163.5, 65536)


def test_turn_usage_adds_every_step() -> None:
    import sqlite3

    connection = sqlite3.connect(":memory:")
    connection.row_factory = sqlite3.Row
    assert live_usage.turn_usage(connection, "i") is None
    connection.execute("CREATE TABLE events (event_type TEXT, target_id TEXT, payload TEXT)")
    for given, made in ((4000, 200), (9000, 700)):
        connection.execute("INSERT INTO events VALUES ('hermes.step_measurement', 'i', ?)",
                           (json.dumps({"input_tokens": given, "output_tokens": made, "reasoning_tokens": None}),))
    usage = live_usage.turn_usage(connection, "i")
    assert usage is not None and usage.model_dump() == {
        "steps": 2, "input_tokens": 13000, "output_tokens": 900, "reasoning_tokens": 0, "context_tokens": 9700}


def test_the_chat_names_the_model_that_answers(monkeypatch: pytest.MonkeyPatch) -> None:
    entry = ModelEntry(id="qwen-x", label="Qwen X (engine)", runtime="strata", qualification="default",
                       ctx_size=65536, vision=True, reasoning_effort_analysis="low")
    monkeypatch.setattr(model_registry, "get_active_model_entry", lambda: entry)
    active = thread_routes._active_model()
    assert active is not None and active.model_dump() == {
        "id": "qwen-x", "label": "Qwen X", "context_window": 65536, "reads_images": True, "default_effort": "low"}


def test_stop_ends_only_a_running_turn() -> None:
    killed: list[bool] = []
    process = SimpleNamespace(poll=lambda: None, kill=lambda: killed.append(True))
    worker = SimpleNamespace(process=process, active_interaction_id=None, stop_requested=False,
                             active_turn_effort="high", stopped_turns=set())
    pool = HermesSessionPool(lambda: worker)  # type: ignore[arg-type, return-value]
    assert pool.stop_turn("t") is False
    pool.for_thread("t")
    assert pool.stop_turn("t") is False and not killed
    pool.answer_now("t")
    assert worker.active_turn_effort == "high"
    worker.active_interaction_id = "i"
    pool.answer_now("t")
    assert worker.active_turn_effort == "low"
    assert pool.stop_turn("t") is True and killed == [True] and worker.stop_requested is True
    assert worker.stopped_turns == {"i"}


FAKE_WORKER = """
import json, sys
print(json.dumps({"ready": True}), flush=True)
for line in sys.stdin:
    data = open(json.loads(line)["path"], "rb").read()
    print(json.dumps({"text": data.decode()}) if data != b"bad" else json.dumps({"error": "X"}), flush=True)
"""


def test_dictation_runs_in_its_own_process_and_can_restart(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    owner = DictationOwner()
    monkeypatch.delenv("JARVIS_DICTATION_PYTHON", raising=False)
    assert owner.status().state == "unavailable"
    with pytest.raises(VoiceError):
        owner.transcribe(b"ciao")
    monkeypatch.setenv("JARVIS_DICTATION_PYTHON", sys.executable)
    monkeypatch.setenv("JARVIS_DICTATION_MODEL", str(tmp_path))
    (tmp_path / "dictation_worker.py").write_text(FAKE_WORKER)
    monkeypatch.setattr("app.modules.voice.service.__file__", str(tmp_path / "service.py"))
    assert owner.status().state == "idle"
    try:
        assert owner.transcribe(b"ciao").text == "ciao" and owner.status().state == "ready"
        with pytest.raises(VoiceError):
            owner.transcribe(b"bad")
        owner.stop()
        assert owner.status().state == "idle" and owner.transcribe(b"di nuovo").text == "di nuovo"
    finally:
        owner.stop()


def test_the_worker_outlives_the_thread_that_asked_for_it() -> None:
    """A process tied to its starting thread dies with it; the spawner thread stays."""
    code = "import ctypes, signal, time; ctypes.CDLL(None).prctl(1, signal.SIGKILL); print(1, flush=True); time.sleep(30)"
    started: list[subprocess.Popen[str]] = []

    def spawn() -> None:
        started.append(_SPAWNER.submit(subprocess.Popen, [sys.executable, "-c", code],
                                       stdout=subprocess.PIPE, text=True).result())
        assert started[0].stdout is not None and started[0].stdout.readline()

    request_thread = threading.Thread(target=spawn)
    request_thread.start()
    request_thread.join()
    try:
        with pytest.raises(subprocess.TimeoutExpired):
            started[0].wait(timeout=0.5)
    finally:
        started[0].kill()


def test_a_stuck_dictation_process_is_ended(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    from app.modules.voice import service

    (tmp_path / "dictation_worker.py").write_text(
        "import sys, time\nprint('{\"ready\": true}', flush=True)\nsys.stdin.readline()\ntime.sleep(60)\n")
    monkeypatch.setattr(service, "__file__", str(tmp_path / "service.py"))
    monkeypatch.setattr(service, "ANSWER_IDLE_SECONDS", 0.3)
    monkeypatch.setenv("JARVIS_DICTATION_PYTHON", sys.executable)
    monkeypatch.setenv("JARVIS_DICTATION_MODEL", str(tmp_path))
    owner = DictationOwner()
    began = time.monotonic()
    with pytest.raises(VoiceError):
        owner.transcribe(b"ciao")
    assert time.monotonic() - began < 5 and owner.status().state == "idle"
    owner.stop()


def test_a_newer_request_ends_the_older_one_and_stays_stoppable() -> None:
    first, second = live_usage.RunningRequest("s"), live_usage.RunningRequest("s")
    here, there = socket.socketpair()
    with first:
        with second:
            assert first.aborted and not second.aborted
            first.__exit__()
            assert live_usage.abort_request("s") is True and second.aborted
            # stopped before the connection was there: it ends as soon as it opens
            second.trace("connection.connect_tcp.complete",
                         {"return_value": SimpleNamespace(get_extra_info=lambda _name: here)})
            there.settimeout(2)
            assert there.recv(1) == b""
    here.close()
    there.close()
    assert live_usage.abort_request("s") is False


def test_answers_of_a_dead_server_are_closed_at_start(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from app.core.database import initialize_database, open_sqlite_connection
    from app.modules.ai.thread_service import recover_interrupted

    monkeypatch.setenv("JARVISOS_DATA_ROOT", str(tmp_path))
    initialize_database()
    now = "2026-12-23T10:00:00+00:00"
    with open_sqlite_connection() as db:
        db.execute("INSERT INTO workspaces (id, slug, name, created_at, updated_at) VALUES ('w','w','w',?,?)", (now, now))
        db.execute("INSERT INTO ai_threads (id, workspace_id, title, created_at, last_activity_at) VALUES ('t','w','t',?,?)", (now, now))
        for name in ("open", "alone"):
            db.execute("INSERT INTO ai_flows (id, task_kind, state, created_at, updated_at) VALUES (?,'general','running',?,?)", (name, now, now))
        db.execute("INSERT INTO ai_thread_interactions (id, thread_id, request_id, request_digest, interaction_index, user_text, "
                   "flow_id, persistence_state, created_at, updated_at) VALUES ('i','t','r',?,1,'q','open','dispatching',?,?)", ("a" * 64, now, now))
        db.commit()
    assert recover_interrupted() == 1 and recover_interrupted() == 0
    with open_sqlite_connection() as db:
        states = {row["id"]: (row["state"], row["terminal_reason"]) for row in db.execute("SELECT * FROM ai_flows")}
        kept = db.execute("SELECT persistence_state FROM ai_thread_interactions").fetchone()[0]
    assert states == {"open": ("cancelled_terminal", "server_restarted"), "alone": ("running", None)} and kept == "capture_failed"

from __future__ import annotations

import io
import json
import subprocess
import sys
import threading
import zipfile
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from pydantic import ValidationError

from app.modules.agents.hermes.session_pool import HermesSessionPool
from app.modules.agents.hermes.supervisor import _SPAWNER
from app.modules.ai import live_usage, thread_routes
from app.modules.ai.contracts import AIRequest, AITaskType
from app.modules.ai.providers.local_llamacpp_adapter import LocalLlamaCppAdapter
from app.modules.ai.thread_attachments import (
    AttachmentError,
    ThreadAttachment,
    extract_file,
    with_files,
)
from app.modules.ai.thread_models import AIThreadSubmit
from app.modules.local_ai.runtime import model_registry
from app.modules.local_ai.runtime.model_registry import ModelEntry
from app.modules.voice.service import DictationOwner, VoiceError


def _zip(members: dict[str, str]) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for name, text in members.items():
            archive.writestr(name, text)
    return buffer.getvalue()


def test_word_excel_and_text_files_become_text() -> None:
    word = _zip({"word/document.xml": '<w:document xmlns:w="w"><w:p><w:r><w:t>Tube </w:t></w:r><w:r><w:t>80 mm</w:t></w:r></w:p></w:document>'})
    assert extract_file("a.docx", word).text == "Tube 80 mm"
    sheet = _zip({
        "xl/workbook.xml": '<workbook><sheets><sheet name="Loop"/></sheets></workbook>',
        "xl/sharedStrings.xml": "<sst><si><t>Flow</t></si></sst>",
        "xl/worksheets/sheet1.xml": '<worksheet><sheetData><row><c r="A1" t="s"><v>0</v></c><c r="B1"><v>5.5</v></c></row></sheetData></worksheet>',
    })
    assert extract_file("b.xlsx", sheet).text == "[sheet Loop]\nA1=Flow\tB1=5.5"
    assert extract_file("C:\\x\\note.csv", "però;1".encode("cp1252")).model_dump()["name"] == "note.csv"
    assert extract_file("note.csv", "però;1".encode("cp1252")).text == "però;1"


@pytest.mark.parametrize(("name", "raw"), [
    ("a.exe", b"MZ\x00\x00"), ("a.txt", b"  "), ("a.docx", b"not a zip"), ("a.pdf", b"%PDF-broken"),
    ("a.docx", _zip({"word/document.xml": "<!DOCTYPE x [<!ENTITY a 'b'>]><x/>"})),
])
def test_unreadable_files_are_refused(name: str, raw: bytes) -> None:
    with pytest.raises(AttachmentError):
        extract_file(name, raw)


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
        def post(self, _url: str, *, json: Any, headers: dict[str, str], timeout: float) -> Any:
            seen.update(json, headers=headers)
            return SimpleNamespace(raise_for_status=lambda: None, json=lambda: {
                "choices": [{"message": {"content": "ok"}, "finish_reason": "stop"}]})

    LocalLlamaCppAdapter(client_factory=Client).complete(
        AIRequest(prompt="p", task_type=AITaskType.synthesis, metadata=metadata))
    assert seen["chat_template_kwargs"]["reasoning_effort"] == sent
    assert seen["headers"]["X-Session-Id"] == live_usage.CHAT_SESSION


def test_live_usage_reads_the_running_request(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(live_usage, "_engine_url", lambda: "http://127.0.0.1:1")
    rows: list[dict[str, Any]] = [{"is_processing": False}]
    monkeypatch.setattr(live_usage.httpx, "get", lambda *_a, **_k: SimpleNamespace(json=lambda: rows))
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
                             active_turn_effort="high")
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


@pytest.mark.skipif(sys.platform != "linux", reason="parent-death signals are a Linux feature")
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

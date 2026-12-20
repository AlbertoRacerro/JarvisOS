"""Offline boundary tests for the PageIndex host measurement operation."""

from __future__ import annotations

import fcntl
import http.client
import http.server
import importlib.util
import json
import os
import socket
import subprocess
import sys
import threading
import time
from datetime import UTC, datetime
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "host_ops.py"
spec = importlib.util.spec_from_file_location("host_ops", SCRIPT)
assert spec and spec.loader
h = sys.modules.get("host_ops") or importlib.util.module_from_spec(spec)
if "host_ops" not in sys.modules:
    sys.modules["host_ops"] = h
    spec.loader.exec_module(h)


class Upstream(http.server.BaseHTTPRequestHandler):
    calls = []
    status = 200
    payload = b'{"data":[{"id":"model-a"}]}'
    extras = {}

    def log_message(self, *_args):
        pass

    def do_GET(self):
        self._reply()

    def do_POST(self):
        self._reply()

    def _reply(self):
        self.calls.append((self.command, self.path, dict(self.headers)))
        self.send_response(self.status)
        for key, value in self.extras.items():
            self.send_header(key, value)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(self.payload)


@pytest.fixture
def upstream():
    Upstream.calls = []
    Upstream.status = 200
    Upstream.payload = b'{"data":[{"id":"model-a"}]}'
    Upstream.extras = {}
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Upstream)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{server.server_port}/v1"
    server.shutdown()
    server.server_close()
    thread.join()


@pytest.fixture
def policy_ctx(tmp_path):
    paths = h.Paths(tmp_path)
    paths.config.mkdir(parents=True)
    key = paths.config / "local-key"
    key.write_text("secret-host-token")
    key.chmod(0o600)
    pdfs = tmp_path / "pdfs"
    (pdfs / "nested").mkdir(parents=True)
    (pdfs / "nested" / "paper.pdf").write_bytes(b"%PDF-1.4\n")
    questions = tmp_path / "questions.json"
    questions.write_text(json.dumps({"questions": [{"id": "q1", "query": "where", "expected_ids": ["nested/paper.pdf#p1"]}]}))
    python = paths.install / "python" / "bin" / "python"
    python.parent.mkdir(parents=True)
    for parent in (paths.home / ".local" / "share", paths.install, python.parent.parent, python.parent):
        parent.chmod(0o700)
    python.write_bytes(b"#!/bin/sh\n")
    python.chmod(0o700)
    bench = {"base_url": "http://127.0.0.1:12345/v1", "credential_file": str(key), "model": "model-a", "python": str(python),
             "pdf_dir": str(pdfs), "questions_file": str(questions), "timeout_s": 30,
             "memory_max": "2G", "cpu_quota": "200%", "tasks_max": 32}
    ctx = h.Context(paths, {"ops": {"pageindex_bench.run": {"benchmarks": {"case": bench}}}},
                    {"id": "a" * 32, "args": {"bench": "case"}}, lambda *_a, **_k: None,
                    lambda *_a: 200, lambda: datetime.now(UTC), lambda: False, [])
    return ctx, bench


def test_policy_args_and_credential(policy_ctx):
    ctx, bench = policy_ctx
    upstream = bench["base_url"]
    assert "pageindex_bench.run" in h.OPERATIONS
    assert "pageindex_bench.run" not in h.DEFAULT_POLICY["ops"]
    with pytest.raises(h.Refused, match="not enabled"):
        h.op_pageindex_bench_run(h.Context(ctx.paths, h.DEFAULT_POLICY, ctx.request, ctx.run, ctx.post,
                                           ctx.now, ctx.cancelled, []), _test_base=upstream)
    for arg in ("base_url", "host", "port", "model", "script", "argv", "command", "python", "questions",
                "pdf_dir", "out", "worktree", "credential_file"):
        ctx.request["args"] = {arg: "value"}
        with pytest.raises(h.Refused, match="arguments are invalid"):
            h.op_pageindex_bench_run(ctx, _test_base=upstream)
    ctx.request["args"] = {"bench": "absent"}
    with pytest.raises(h.Refused, match="not registered"):
        h.op_pageindex_bench_run(ctx, _test_base=upstream)
    ctx.request["args"] = {}
    for value in ("https://127.0.0.1:123/v1", "http://localhost:123/v1", "http://127.0.0.1:123/v1"):
        bench["base_url"] = value
        with pytest.raises(h.Refused):
            h.op_pageindex_bench_run(ctx, _test_base=upstream)
    bench["base_url"] = upstream
    key = Path(bench["credential_file"])
    for raw, mode in (("secret-host-token\n", 0o600), (" secret-host-token", 0o600), ("secret-host-token", 0o640)):
        key.write_text(raw)
        key.chmod(mode)
        with pytest.raises(h.Refused):
            h.op_pageindex_bench_run(ctx, _test_base=upstream)
    key.unlink()
    with pytest.raises(h.Refused):
        h.op_pageindex_bench_run(ctx, _test_base=upstream)
    key.symlink_to(ctx.paths.home / "missing-key")
    with pytest.raises(h.Refused):
        h.op_pageindex_bench_run(ctx, _test_base=upstream)


def test_untrusted_interpreter(policy_ctx):
    ctx, bench = policy_ctx
    original = bench["python"]
    linked = Path(original).with_name("linked-python")
    linked.symlink_to(original)
    with pytest.raises(h.Refused):
        h._pageindex_trusted_python(str(linked), ctx.paths)


def test_python_bind_stays_within_trusted_prefix(policy_ctx):
    ctx, bench = policy_ctx
    assert h._pageindex_python_bind(bench["python"], ctx.paths) == ctx.paths.install / "python"
    assert h._pageindex_python_bind("/opt/pageindex/bin/python", ctx.paths) == Path("/opt/pageindex")
    assert h._pageindex_python_bind("/usr/bin/python3", ctx.paths) is None
    for path in ("/opt/bin/python", str(ctx.paths.home / "bin" / "python"), "/tmp/venv/bin/python"):
        with pytest.raises(h.Refused, match="outside trusted roots"):
            h._pageindex_python_bind(path, ctx.paths)


@pytest.mark.parametrize("opt_python", [False, True])
def test_operation_uses_isolated_runner_and_projects_output(policy_ctx, monkeypatch, opt_python):
    ctx, bench = policy_ctx
    if opt_python:
        bench["python"] = "/opt/pageindex/bin/python"
        monkeypatch.setattr(h, "_pageindex_trusted_python", lambda value, _paths: value)
    release = ctx.paths.install / "releases" / ("a" * 40)
    script = release / "scripts" / "benchmarks" / "pageindex_bench.py"
    script.parent.mkdir(parents=True)
    script.write_text("# installed fixture\n")
    (ctx.paths.install / "current").symlink_to(release, target_is_directory=True)
    monkeypatch.setattr(h, "_pageindex_readiness", lambda *_a, **_k: None)

    class FakeProxy:
        def __init__(self, *_a):
            pass

        def serve_forever(self):
            pass

        def shutdown(self):
            pass

        def server_close(self):
            pass

    monkeypatch.setattr(h, "_PageIndexProxy", FakeProxy)
    recorded = []

    class FakeProcess:
        returncode = 0

        def __init__(self, argv, **kwargs):
            recorded.append((argv, kwargs))
            out_dir = Path(argv[argv.index("/output") - 1])
            result = {"arm": "pageindex", "model": "model-a", "library_version": "fake",
                      "retrieval_path": "tree", "prompt_version": "1", "index_build_seconds": 0.1,
                      "index_calls": 1, "index_tokens": 2,
                      "questions": [{"id": "q1", "hit": True, "first_matching_rank": 1,
                                     "range_width": 1, "calls": 1, "tokens": 2, "wall_seconds": 0.2,
                                     "query": "private query", "selections": ["private excerpt"], "error": None}]}
            (out_dir / "result.json").write_text(json.dumps(result))

        def poll(self):
            return 0

    monkeypatch.setattr(h.subprocess, "Popen", FakeProcess)
    detail = h.op_pageindex_bench_run(ctx, _test_base=bench["base_url"])
    argv, kwargs = recorded[0]
    assert argv[:3] == ["systemd-run", "--user", "--scope"]
    assert ["bwrap", "--unshare-net"] == argv[argv.index("bwrap"):argv.index("bwrap") + 2]
    assert "--clearenv" in argv and "--ro-bind" in argv and "--bind" in argv
    python_root = str(Path(bench["python"]).parent.parent)
    assert ["--ro-bind", python_root, python_root] == argv[argv.index(python_root) - 1:argv.index(python_root) + 2]
    assert ["--ro-bind", str(ctx.paths.home), str(ctx.paths.home)] not in [argv[i:i + 3] for i in range(len(argv) - 2)]
    assert "secret-host-token" not in json.dumps(argv)
    assert "secret-host-token" not in json.dumps(kwargs["env"])
    assert "private" not in json.dumps(detail)


def test_missing_installed_script_is_refused(policy_ctx, monkeypatch):
    ctx, bench = policy_ctx
    monkeypatch.setattr(h, "_pageindex_readiness", lambda *_a, **_k: None)
    with pytest.raises(h.Refused, match="installed script is unavailable"):
        h.op_pageindex_bench_run(ctx, _test_base=bench["base_url"])


def test_credential_read_value_error_is_refused(policy_ctx, monkeypatch):
    ctx, bench = policy_ctx
    original = h.read_regular
    reads = 0

    def failing_second_read(*args):
        nonlocal reads
        reads += 1
        if reads == 2:
            raise ValueError("file grew past its limit")
        return original(*args)

    monkeypatch.setattr(h, "read_regular", failing_second_read)
    with pytest.raises(h.Refused, match="credential is invalid"):
        h.op_pageindex_bench_run(ctx, _test_base=bench["base_url"])


def test_signed_receipt_scrubs_escaped_credential(policy_ctx, monkeypatch):
    ctx, _ = policy_ctx
    token = "secret-雪\\quoted"
    monkeypatch.setattr(h, "sign", lambda *_a: b"fake-signature")
    logs = []
    executor = h.Executor(ctx.paths, post=lambda *_a: 200, log=logs.append, version="test")
    request = {"id": "b" * 32, "op": "pageindex_bench.run", "args": {"bench": token},
               "sha": None, "requested_at": None, "requester": token}
    executor._finish(request, "ok", {"model": token}, token, started=datetime.now(UTC), credential=token)
    receipt = json.loads((ctx.paths.receipts / (request["id"] + ".json")).read_text())
    assert receipt["outcome"] == "failed"
    assert token not in json.dumps(receipt, ensure_ascii=False)
    assert receipt["detail"] == {} and receipt["error"] is None
    assert token not in json.dumps(logs, ensure_ascii=False)
    assert json.loads(ctx.paths.state.joinpath("journal.jsonl").read_text().splitlines()[-1])["outcome"] == "failed"


def test_readiness_and_lock(policy_ctx, upstream):
    ctx, bench = policy_ctx
    bench["base_url"] = upstream
    h._pageindex_readiness(upstream, "model-a", "secret-host-token")
    with pytest.raises(h.Failed):
        h._pageindex_readiness(upstream, "missing", "secret-host-token")
    with pytest.raises(h.Failed):
        h._pageindex_readiness("http://127.0.0.1:1/v1", "model-a", "secret-host-token")
    assert [row[1] for row in Upstream.calls] == ["/v1/models", "/v1/models"]
    ctx.paths.state.mkdir(parents=True)
    lock = ctx.paths.state / "pageindex-bench.lock"
    with lock.open("w") as fd:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        with pytest.raises(h.Refused, match="already running"):
            h.op_pageindex_bench_run(ctx, _test_base=upstream)
    assert bench["base_url"] == upstream


@pytest.fixture
def proxy(tmp_path, upstream):
    path = tmp_path / "proxy.sock"
    server = h._PageIndexProxy(str(path), upstream, "model-a", "secret-host-token", time.monotonic() + 30)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield path
    server.shutdown()
    server.server_close()
    thread.join()


def send(path, method="GET", target="/v1/models", body=None, headers=None):
    conn = http.client.HTTPConnection("localhost")
    conn.sock = socket.socket(socket.AF_UNIX)
    conn.sock.connect(str(path))
    conn.request(method, target, body=body, headers=headers or {})
    response = conn.getresponse()
    result = response.status, dict(response.getheaders()), response.read()
    conn.close()
    return result


def test_proxy_timeout_uses_remaining_run_budget(tmp_path, monkeypatch):
    intervals = []
    forwarded = []

    class FakeTimer:
        def __init__(self, interval, _callback):
            intervals.append(interval)
            self.daemon = False

        def start(self):
            pass

        def cancel(self):
            pass

    def fake_response(*_args, **kwargs):
        forwarded.append(kwargs["timeout"])
        return 200, {"Content-Type": "application/json"}, b"{}"

    monkeypatch.setattr(h.threading, "Timer", FakeTimer)
    monkeypatch.setattr(h, "_pageindex_response", fake_response)
    deadline = time.monotonic() + 1800
    path = tmp_path / "proxy.sock"
    server = h._PageIndexProxy(str(path), "http://127.0.0.1:12345/v1", "model-a", "secret-host-token", deadline)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        assert send(path, headers={"Authorization": "Bearer sk-local-dummy"})[0] == 200
    finally:
        server.shutdown()
        server.server_close()
        thread.join()
    assert 30 < intervals[0] <= 300
    assert 30 < forwarded[0] <= 300
    assert 30 < h._pageindex_request_timeout(deadline) <= 300


def test_upstream_deadline_timer_cancelled(upstream, monkeypatch):
    timers = []

    class FakeTimer:
        def __init__(self, _interval, _callback):
            self.daemon = False
            self.cancelled = False
            timers.append(self)

        def start(self):
            pass

        def cancel(self):
            self.cancelled = True

    monkeypatch.setattr(h.threading, "Timer", FakeTimer)
    assert h._pageindex_response(upstream + "/models", "secret-host-token")[0] == 200
    Upstream.status = 400
    assert h._pageindex_response(upstream + "/models", "secret-host-token")[0] == 400
    assert len(timers) == 2 and all(timer.cancelled for timer in timers)


def test_proxy_surface_and_headers(proxy):
    auth = {"Authorization": "Bearer sk-local-dummy"}
    assert send(proxy)[0] == 401
    assert send(proxy, headers={"Authorization": "Bearer wrong"})[0] == 401
    assert not Upstream.calls
    for method, path in (("GET", "/slots"), ("POST", "/unload"), ("GET", "/v1/models?x=1"),
                         ("GET", "/v1/../slots"), ("CONNECT", "example.com:443")):
        assert send(proxy, method, path, headers=auth)[0] in (403, 404)
    assert not Upstream.calls
    wrong = json.dumps({"model": "wrong"})
    assert send(proxy, "POST", "/v1/chat/completions", wrong,
                {**auth, "Content-Type": "application/json"})[0] == 403
    streaming = json.dumps({"model": "model-a", "stream": True})
    assert send(proxy, "POST", "/v1/chat/completions", streaming,
                {**auth, "Content-Type": "application/json"})[0] == 403
    assert send(proxy, "POST", "/v1/chat/completions", "not json",
                {**auth, "Content-Type": "text/plain"})[0] == 403
    assert send(proxy, "POST", "/v1/chat/completions", None,
                {**auth, "Content-Type": "application/json",
                 "Content-Length": str(h._PAGEINDEX_REQUEST_MAX + 1)})[0] == 413
    status, headers, body = send(proxy, headers={**auth, "Cookie": "private", "X-Forwarded-For": "1.2.3.4"})
    assert status == 200 and body == Upstream.payload
    assert "Cookie" not in Upstream.calls[-1][2]
    assert "X-Forwarded-For" not in Upstream.calls[-1][2]
    assert Upstream.calls[-1][2]["Authorization"] == "Bearer secret-host-token"
    assert set(headers).isdisjoint({"Set-Cookie", "Location"})
    Upstream.extras = {"Set-Cookie": "private", "Location": "http://example.test/"}
    _, headers, _ = send(proxy, headers=auth)
    assert set(headers).isdisjoint({"Set-Cookie", "Location"})


def test_proxy_response_fail_closed(proxy):
    auth = {"Authorization": "Bearer sk-local-dummy"}
    Upstream.status = 400
    Upstream.payload = b"upstream error detail"
    assert send(proxy, headers=auth) == (400, {"Content-Length": "0"}, b"")
    for status in (200, 400):
        Upstream.status = status
        Upstream.payload = b"secret-host-token"
        code, _, body = send(proxy, headers=auth)
        assert code == 502 and b"secret-host-token" not in body
        Upstream.payload = b"safe"
        Upstream.extras = {"X-Private": "secret-host-token"}
        code, _, body = send(proxy, headers=auth)
        assert code == 502 and b"secret-host-token" not in body
    Upstream.extras = {"Location": "http://127.0.0.1:1/leak"}
    Upstream.status = 302
    assert send(proxy, headers=auth)[0] == 502
    Upstream.status = 200
    Upstream.payload = b"x" * (h._PAGEINDEX_RESPONSE_MAX + 1)
    assert send(proxy, headers=auth)[0] == 502


def test_staging_and_projection(policy_ctx, tmp_path):
    _, bench = policy_ctx
    stage = tmp_path / "stage"
    stage.mkdir()
    assert h._pageindex_stage(bench["pdf_dir"], bench["questions_file"], stage) == {"q1"}
    assert (stage / "pdf_dir" / "nested" / "paper.pdf").read_bytes() == b"%PDF-1.4\n"
    raw = {"arm": "pageindex", "model": "model-a", "library_version": "1", "retrieval_path": "tree",
           "prompt_version": "1", "index_build_seconds": 1.0, "index_calls": 1, "index_tokens": 9,
           "questions": [{"id": "q1", "hit": False, "first_matching_rank": None, "range_width": None,
                          "calls": 1, "tokens": 2, "wall_seconds": .2, "query": "secret query",
                          "selections": ["secret excerpt"], "error": "RuntimeError: secret exception"}]}
    detail = h._pageindex_project(raw, "model-a", {"q1"})
    serialized = json.dumps(detail)
    assert "secret" not in serialized
    assert detail["questions"][0]["error_type"] == "RuntimeError"
    pdfs = Path(bench["pdf_dir"])
    (pdfs / ".env").write_text("SECRET=1")
    (tmp_path / "bad").mkdir()
    with pytest.raises(h.Refused):
        h._pageindex_stage(bench["pdf_dir"], bench["questions_file"], tmp_path / "bad")
    (pdfs / ".env").unlink()
    (pdfs / "link.pdf").symlink_to(pdfs / "nested" / "paper.pdf")
    (tmp_path / "bad2").mkdir()
    with pytest.raises(h.Refused):
        h._pageindex_stage(bench["pdf_dir"], bench["questions_file"], tmp_path / "bad2")


def test_staging_limits_and_symlinked_directory(policy_ctx, tmp_path):
    _, bench = policy_ctx
    pdfs = Path(bench["pdf_dir"])
    with (pdfs / "oversize.pdf").open("wb") as stream:
        stream.truncate((64 << 20) + 1)
    destination = tmp_path / "oversize-stage"
    destination.mkdir()
    with pytest.raises(h.Refused):
        h._pageindex_stage(bench["pdf_dir"], bench["questions_file"], destination)
    (pdfs / "oversize.pdf").unlink()
    link = tmp_path / "pdf-link"
    link.symlink_to(pdfs, target_is_directory=True)
    with pytest.raises(h.Refused):
        h._pageindex_stage(str(link), bench["questions_file"], destination)


def test_bridge_to_proxy_and_fake_upstream(proxy, tmp_path):
    script = tmp_path / "fake_pageindex_bench.py"
    script.write_text(
        "import json, os, sys, urllib.request\n"
        "from pathlib import Path\n"
        "base = os.environ['OPENAI_BASE_URL']\n"
        "req = urllib.request.Request(base + '/chat/completions', "
        "data=json.dumps({'model':'model-a','stream':False}).encode(), "
        "headers={'Authorization':'Bearer ' + os.environ['OPENAI_API_KEY'], "
        "'Content-Type':'application/json'})\n"
        "with urllib.request.urlopen(req, timeout=5) as response: assert response.status == 200\n"
        "result = {'arm':'pageindex','model':'model-a','library_version':'fake','retrieval_path':'tree',"
        "'prompt_version':'1','index_build_seconds':0.1,'index_calls':1,'index_tokens':3,"
        "'questions':[{'id':'q1','hit':True,'first_matching_rank':1,'range_width':1,'calls':1,"
        "'tokens':2,'wall_seconds':0.2,'query':'private query','selections':['private excerpt'],"
        "'error':None}]}\n"
        "Path(sys.argv[sys.argv.index('--out') + 1]).write_text(json.dumps(result))\n"
    )
    questions = tmp_path / "questions.json"
    questions.write_text("[]")
    pdfs = tmp_path / "pdfs"
    pdfs.mkdir()
    output = tmp_path / "result.json"
    proc = subprocess.run([sys.executable, "-c", h._PAGEINDEX_BRIDGE, str(proxy), sys.executable,
                           str(script), str(questions), str(pdfs), str(output), "model-a"],
                          cwd=tmp_path, capture_output=True, timeout=15, check=False)
    assert proc.returncode == 0, proc.stderr.decode()
    output_fd = h.open_dir(tmp_path)
    try:
        raw = h.read_regular(output_fd, "result.json", h._PAGEINDEX_RESULT_MAX)
    finally:
        os.close(output_fd)
    detail = h._pageindex_project(json.loads(raw), "model-a", {"q1"})
    assert "private" not in json.dumps(detail)
    assert Upstream.calls[-1][1] == "/v1/chat/completions"

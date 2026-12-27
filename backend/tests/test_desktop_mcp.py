"""The desktop connector lends reads only: no write tool, no grant argument, no writable database."""
import io
import json
import sqlite3

import pytest

from app.core import packs
from app.modules.agents.hermes import desktop_mcp


def _call(name: str, arguments: dict) -> dict:
    answer = desktop_mcp.reply({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                "params": {"name": name, "arguments": arguments}})
    assert answer is not None
    return answer


def test_lists_only_reads_without_the_grant_argument():
    listed = desktop_mcp.tools()
    names = [tool["name"] for tool in listed]
    assert len(names) == len(set(names)) == 11
    assert not [name for name in names if name.endswith(("_act", "_run", "_draft", "_python"))]
    assert all("grant_id" not in str(tool["inputSchema"]) for tool in listed)


def test_the_chat_definitions_stay_untouched():
    desktop_mcp.tools()
    assert "grant_id" in desktop_mcp.broker_mcp._DEV_READ_TOOL["inputSchema"]["properties"]


@pytest.mark.parametrize("name", ["jarvis_process_act", "jarvis_records_act", "jarvis_python", "nope"])
def test_refuses_every_other_tool(name):
    assert _call(name, {})["error"]["code"] == -32601


def test_reads_cannot_write(tmp_path, monkeypatch):
    path = tmp_path / "x.db"
    sqlite3.connect(path).execute("CREATE TABLE t (a)")
    before = sqlite3.connect

    def writes(_name, _arguments):
        sqlite3.connect(path).execute("INSERT INTO t VALUES (1)")
        return {}, ""

    monkeypatch.setattr(desktop_mcp, "_read", writes)
    assert _call("jarvis_records_read", {})["result"]["isError"] is True
    assert sqlite3.connect is before
    assert sqlite3.connect(path).execute("SELECT COUNT(*) FROM t").fetchone() == (0,)


def test_a_private_query_never_reaches_the_network(monkeypatch):
    from types import SimpleNamespace

    from app.modules.agents.hermes import paper_search_tool
    from app.modules.consult import mcp_server, zone_c_guard

    monkeypatch.setattr(packs, "sensitivity_terms", lambda: ("a private name",))
    monkeypatch.setattr(mcp_server, "evaluate_search_guard", lambda *_a, **_k: (False, "sensitive"))
    monkeypatch.setattr(zone_c_guard, "evaluate_zone_c_request",
                        lambda *_a, **_k: SimpleNamespace(allowed=False, reason_code="sensitive", refusal_message="sensitive"))
    for source in ("europe_pmc", "crossref", "openalex", "semantic_scholar"):
        monkeypatch.setattr(paper_search_tool, f"search_{source}", lambda *_a, **_k: pytest.fail("went out"))
    for name in ("jarvis_web_search", "jarvis_paper_search"):
        result = _call(name, {"query": "private"})["result"]
        assert result["isError"] is True and "sensitive" in result["content"][0]["text"]


def test_check_reports_the_guard_verdict(monkeypatch, capsys):
    from app.modules.consult import mcp_server

    monkeypatch.setattr(packs, "sensitivity_terms", lambda: ("a private name",))
    monkeypatch.setattr(mcp_server, "evaluate_search_guard", lambda text, **_k: (text == "public", "pack_term"))
    for text, allowed in (("public", True), ("private", False)):
        monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps({"kind": "web_search", "text": text})))
        with monkeypatch.context() as scoped:
            scoped.setattr("sys.stdout", __import__("sys").stdout)
            desktop_mcp.check()
        assert json.loads(capsys.readouterr().out)["allowed"] is allowed


@pytest.mark.parametrize("name", ["jarvis_web_search", "jarvis_paper_search"])
def test_no_search_leaves_when_no_private_terms_are_loaded(monkeypatch, name):
    monkeypatch.setattr(packs, "sensitivity_terms", lambda: ())
    result, succeeded = desktop_mcp.call_tool(name, {"query": "raceway pond"})
    assert not succeeded and result["error"] == "search_guard_blocked:private_terms_not_loaded"

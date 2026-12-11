import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
from test_server import TOKEN, call, server  # noqa: F401  (fixture)
from test_service import seed

from tieline import mcp
from tieline.config import load_config
from tieline.store import Store


@pytest.fixture
def ctx(tmp_path):
    s = Store(tmp_path / "db.sqlite3", tmp_path / "m")
    seed(s)
    cfg = load_config(path=tmp_path / "none.toml", env={}, cli={})
    yield mcp.Ctx(s, cfg, agent="Hermes")
    s.close()


def rpc(ctx, method, params=None, mid=1, session=None):
    return mcp.handle({"jsonrpc": "2.0", "id": mid, "method": method, "params": params or {}}, ctx, session)


def call_tool(ctx, name, **args):
    return rpc(ctx, "tools/call", {"name": name, "arguments": args})["result"]


def test_initialize_negotiates_version():
    out = mcp.handle({"jsonrpc": "2.0", "id": 1, "method": "initialize",
                      "params": {"protocolVersion": "2025-06-18", "clientInfo": {"name": "hermes"}}}, None, s := {})
    assert out["result"]["protocolVersion"] == "2025-06-18" and s["agent"] == "hermes"
    assert out["result"]["serverInfo"]["name"] == "tieline" and "tools" in out["result"]["capabilities"]
    old = mcp.handle({"jsonrpc": "2.0", "id": 2, "method": "initialize", "params": {"protocolVersion": "1999-01-01"}},
                     None, {})
    assert old["result"]["protocolVersion"] == mcp.SUPPORTED_VERSIONS[0]


def test_notifications_get_no_reply_and_unknown_methods_error(ctx):
    assert mcp.handle({"jsonrpc": "2.0", "method": "notifications/initialized"}, ctx) is None
    assert rpc(ctx, "nope")["error"]["code"] == -32601
    assert mcp.handle({"id": 1, "method": "x"}, ctx)["error"]["code"] == -32600


def test_tools_list_has_schemas(ctx):
    tools = rpc(ctx, "tools/list")["result"]["tools"]
    names = {t["name"] for t in tools}
    assert {"tieline_search", "tieline_dossier", "tieline_draft_outreach", "tieline_log_interaction"} <= names
    for t in tools:
        assert t["inputSchema"]["type"] == "object" and "required" in t["inputSchema"]


def test_read_mode_hides_and_refuses_writes(ctx, tmp_path):
    ro = mcp.Ctx(ctx.store, load_config(path=tmp_path / "none.toml", env={"TIELINE_AGENTS_MODE": "read"}, cli={}))
    names = {t["name"] for t in rpc(ro, "tools/list")["result"]["tools"]}
    assert "tieline_log_interaction" not in names and "tieline_search" in names
    res = call_tool(ro, "tieline_log_interaction", person="A B")
    assert res["isError"] and "read-only" in res["content"][0]["text"]


def test_search_dossier_path_and_draft(ctx):
    res = call_tool(ctx, "tieline_search", query="maya")
    assert json.loads(res["content"][0]["text"])["results"][0]["name"] == "Maya Chen"
    assert res["structuredContent"]["results"][0]["name"] == "Maya Chen"
    d = call_tool(ctx, "tieline_dossier", entity="Maya Chen")["structuredContent"]
    assert d["name"] == "Maya Chen" and d["ties"]
    p = call_tool(ctx, "tieline_intro_path", to="Theo Okafor")["structuredContent"]
    assert [n["name"] for n in p["path"]] == ["Ben Vaccaro", "Maya Chen", "Theo Okafor"]
    dr = call_tool(ctx, "tieline_draft_outreach", entity="Theo Okafor", goal="Coffee?")["structuredContent"]
    assert dr["body"] and "Never send" in dr["agent_guidance"]


def test_tool_errors_are_results_not_protocol_errors(ctx):
    res = call_tool(ctx, "tieline_dossier", entity="Nobody Here")
    assert res["isError"] and "no entity" in res["content"][0]["text"]
    bad = call_tool(ctx, "tieline_search", limit="ten")
    assert bad["isError"] and "integer" in bad["content"][0]["text"]
    extra = call_tool(ctx, "tieline_search", hack=1)
    assert extra["isError"]
    assert rpc(ctx, "tools/call", {"name": "rm_rf"})["error"]["code"] == -32602


def test_log_interaction_names_the_agent(ctx):
    res = call_tool(ctx, "tieline_log_interaction", person="Priya Raman", note="Intro call went well",
                    org="Harbor & Pine")
    cap = ctx.store.get_capture(res["structuredContent"]["capture_id"])
    assert "hermes" in cap["tags"] and cap["kind"] == "agent"


def test_http_transport_sessions_and_auth(server):  # noqa: F811
    base = server()
    init = {"jsonrpc": "2.0", "id": 1, "method": "initialize",
            "params": {"protocolVersion": "2025-06-18", "clientInfo": {"name": "claude"}, "capabilities": {}}}
    status, body, headers = call(base, "POST", "/mcp", init)
    sid = headers["Mcp-Session-Id"]
    assert status == 200 and body["result"]["protocolVersion"] == "2025-06-18" and sid
    status, body, _ = call(base, "POST", "/mcp", {"jsonrpc": "2.0", "method": "notifications/initialized"},
                           headers={"Mcp-Session-Id": sid})
    assert status == 202
    status, body, _ = call(base, "POST", "/mcp", {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
                           headers={"Mcp-Session-Id": sid})
    assert status == 200 and body["result"]["tools"]
    assert call(base, "POST", "/mcp", {"jsonrpc": "2.0", "id": 3, "method": "ping"},
                headers={"Mcp-Session-Id": "stale"})[0] == 404
    assert call(base, "POST", "/mcp", init, token="wrong")[0] == 401
    assert call(base, "POST", "/mcp", init, headers={"Origin": "https://evil.example"})[0] == 403
    assert call(base, "GET", "/mcp")[0] == 405


def test_stdio_bridge_end_to_end(server, tmp_path):  # noqa: F811
    base = server()
    port = base.rsplit(":", 1)[1]
    msgs = [
        {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-06-18",
                                                                         "clientInfo": {"name": "hermes"}}},
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
        {"jsonrpc": "2.0", "id": 2, "method": "tools/call",
         "params": {"name": "tieline_log_interaction", "arguments": {"person": "Sam Rivera", "note": "Met at demo day"}}},
        {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "tieline_search", "arguments": {"query": "sam"}}},
    ]
    env = {**os.environ, "TIELINE_TOKEN": TOKEN, "PYTHONPATH": str(Path(__file__).parents[1] / "src")}
    proc = subprocess.run([sys.executable, "-m", "tieline.cli", "--port", port, "--data-dir", str(tmp_path / "x"), "mcp"],
                          input="\n".join(json.dumps(m) for m in msgs) + "\n", capture_output=True, text=True,
                          env=env, timeout=30)
    lines = [json.loads(x) for x in proc.stdout.splitlines()]
    assert [m["id"] for m in lines] == [1, 2, 3], proc.stderr
    assert lines[1]["result"]["isError"] is False
    assert json.loads(lines[2]["result"]["content"][0]["text"])["results"][0]["name"] == "Sam Rivera"
    _, ent, _ = call(base, "GET", "/api/entities")
    sam = next(e for e in ent["entities"] if e["name"] == "Sam Rivera")
    _, full, _ = call(base, "GET", f"/api/entities/{sam['id']}")
    assert "hermes" in full["mentions"][0]["tags"]


def test_stdio_bridge_reports_server_down(tmp_path):
    env = {**os.environ, "TIELINE_TOKEN": TOKEN, "PYTHONPATH": str(Path(__file__).parents[1] / "src")}
    proc = subprocess.run([sys.executable, "-m", "tieline.cli", "--port", "1", "--data-dir", str(tmp_path), "mcp"],
                          input=json.dumps({"jsonrpc": "2.0", "id": 9, "method": "ping"}) + "\n",
                          capture_output=True, text=True, env=env, timeout=30)
    [out] = [json.loads(x) for x in proc.stdout.splitlines()]
    assert out["id"] == 9 and "not running" in out["error"]["message"]

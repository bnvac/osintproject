import base64
import json
import threading
import urllib.error
import urllib.request

import pytest

from tieline.config import load_config
from tieline.server import make_server

TOKEN = "t" * 40


@pytest.fixture
def server(tmp_path):
    def start(**cfg_overrides):
        toml = tmp_path / "c.toml"
        extra = cfg_overrides.pop("toml", "")
        toml.write_text(f'[paths]\ndata_dir = "{tmp_path / "data"}"\nvault_dir = "{tmp_path / "vault"}"\n{extra}')
        cfg = load_config(path=toml, env={}, cli={"port": 0})
        srv = make_server(cfg, token=TOKEN)
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        started.append(srv)
        return f"http://127.0.0.1:{srv.server_address[1]}"

    started = []
    yield start
    for s in started:
        s.shutdown()
        s.server_close()


def call(base, method, path, body=None, token=TOKEN, headers=None):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(base + path, data=data, method=method)
    req.add_header("Content-Type", "application/json")
    if token:
        req.add_header("Authorization", f"Bearer {token}")
    for k, v in (headers or {}).items():
        req.add_header(k, v)
    try:
        with urllib.request.urlopen(req) as r:
            raw = r.read()
            return r.status, (json.loads(raw) if raw and r.headers.get_content_type() == "application/json" else raw), r.headers
    except urllib.error.HTTPError as e:
        raw = e.read()
        return e.code, (json.loads(raw) if raw else None), e.headers


CAPTURE = {
    "url": "https://acme.io/team",
    "title": "Team",
    "text": "Jane Doe joined Acme Robotics Inc. SSN 123-45-6789",
    "entities": [{"name": "Jane Doe", "kind": "person"}, {"name": "Acme Robotics Inc", "kind": "org"}],
    "relations": [{"src": "Jane Doe", "dst": "Acme Robotics Inc", "type": "works_at"}],
}


def test_rejects_missing_token(server):
    base = server()
    status, _, _ = call(base, "GET", "/api/graph", token=None)
    assert status == 401


def test_rejects_wrong_token(server):
    base = server()
    status, _, _ = call(base, "GET", "/api/graph", token="nope")
    assert status == 401


def test_capture_then_graph(server):
    base = server()
    status, body, _ = call(base, "POST", "/api/captures", CAPTURE)
    assert status == 201
    status, graph, _ = call(base, "GET", "/api/graph")
    assert {n["name"] for n in graph["nodes"]} == {"Jane Doe", "Acme Robotics Inc"}
    assert graph["edges"][0]["strength"] > 0


def test_capture_text_is_redacted(server):
    base = server()
    _, body, _ = call(base, "POST", "/api/captures", CAPTURE)
    _, cap, _ = call(base, "GET", f"/api/captures/{body['id']}")
    assert "123-45-6789" not in cap["text"]


def test_extract_endpoint_suggests(server):
    base = server()
    status, body, _ = call(base, "POST", "/api/extract", {"text": "I met Jane Doe from Globex LLC"})
    assert status == 200
    assert {"name": "Jane Doe", "kind": "person"} in body["entities"]
    assert body["sensitive"] == []


def test_block_policy_rejects_sensitive(server):
    base = server(toml='[privacy]\nsensitive_policy = "block"\n')
    payload = dict(CAPTURE, text="Jane was diagnosed with cancer")
    status, body, _ = call(base, "POST", "/api/captures", payload)
    assert status == 422
    assert "health" in body["error"]


def test_flag_policy_stores_flag(server):
    base = server()
    payload = dict(CAPTURE, text="Jane was diagnosed with cancer")
    _, body, _ = call(base, "POST", "/api/captures", payload)
    _, cap, _ = call(base, "GET", f"/api/captures/{body['id']}")
    assert cap["sensitive"] == ["health"]


def test_screenshot_data_url_saved(server):
    base = server()
    png = base64.b64encode(b"\x89PNG\r\n\x1a\nfake").decode()
    payload = dict(CAPTURE, screenshot=f"data:image/png;base64,{png}")
    _, body, _ = call(base, "POST", "/api/captures", payload)
    _, cap, _ = call(base, "GET", f"/api/captures/{body['id']}")
    assert cap["screenshot"].endswith(".png")


def test_body_too_large(server):
    base = server(toml="[server]\nmax_body_bytes = 100\n")
    status, _, _ = call(base, "POST", "/api/captures", dict(CAPTURE, text="x" * 500))
    assert status == 413


def test_bad_payload_is_400(server):
    base = server()
    status, body, _ = call(base, "POST", "/api/captures", {"title": "no url"})
    assert status == 400
    assert "url" in body["error"]


def test_cors_allows_extension_origin_only(server):
    base = server()
    _, _, h = call(base, "OPTIONS", "/api/captures", token=None, headers={"Origin": "chrome-extension://abc"})
    assert h["Access-Control-Allow-Origin"] == "chrome-extension://abc"
    _, _, h = call(base, "OPTIONS", "/api/captures", token=None, headers={"Origin": "https://evil.example"})
    assert h.get("Access-Control-Allow-Origin") is None


def test_path_between_entities(server):
    base = server()
    call(base, "POST", "/api/captures", CAPTURE)
    call(base, "POST", "/api/captures", dict(
        CAPTURE, entities=[{"name": "Acme Robotics Inc", "kind": "org"}, {"name": "Bob Ray", "kind": "person"}],
        relations=[]))
    status, body, _ = call(base, "GET", "/api/path?from=Jane%20Doe&to=Bob%20Ray")
    assert status == 200
    assert [n["name"] for n in body["path"]] == ["Jane Doe", "Acme Robotics Inc", "Bob Ray"]


def test_forget_entity(server):
    base = server()
    call(base, "POST", "/api/captures", CAPTURE)
    _, graph, _ = call(base, "GET", "/api/graph")
    jane = next(n["id"] for n in graph["nodes"] if n["name"] == "Jane Doe")
    status, _, _ = call(base, "DELETE", f"/api/entities/{jane}")
    assert status == 200
    _, graph, _ = call(base, "GET", "/api/graph")
    assert "Jane Doe" not in {n["name"] for n in graph["nodes"]}


def test_export_endpoint_writes_vault(server, tmp_path):
    base = server()
    call(base, "POST", "/api/captures", CAPTURE)
    status, body, _ = call(base, "POST", "/api/export", {})
    assert status == 200
    assert (tmp_path / "vault" / "Tieline" / "People" / "Jane Doe.md").exists()


def test_ui_served_without_token(server):
    base = server()
    status, body, h = call(base, "GET", "/", token=None)
    assert status == 200
    assert b"<html" in body.lower()

import base64
import json
import threading
import urllib.error
import urllib.request

import pytest
from test_imaging import jpeg_seg, make_jpeg, make_png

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
    png = base64.b64encode(make_png()).decode()
    payload = dict(CAPTURE, screenshot=f"data:image/png;base64,{png}")
    _, body, _ = call(base, "POST", "/api/captures", payload)
    _, cap, _ = call(base, "GET", f"/api/captures/{body['id']}")
    assert [(i["role"], i["mime"]) for i in cap["images"]] == [("screenshot", "image/png")]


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


def data_url(data: bytes, mime="image/jpeg") -> str:
    return f"data:{mime};base64," + base64.b64encode(data).decode()


EXIF_JPEG = make_jpeg([jpeg_seg(0xE1, b"Exif\x00\x00MM\x00*GPSLatitude 42.13")])


def get_raw(base, path, token=TOKEN):
    req = urllib.request.Request(base + path)
    if token:
        req.add_header("Authorization", f"Bearer {token}")
    try:
        with urllib.request.urlopen(req) as r:
            return r.status, r.read(), r.headers
    except urllib.error.HTTPError as e:
        return e.code, e.read(), e.headers


def test_photo_upload_is_stripped_and_served_with_real_type(server):
    base = server()
    payload = dict(CAPTURE, images=[{"data": data_url(EXIF_JPEG), "entity": "Jane Doe",
                                     "source_url": "https://acme.io/jane.jpg"}])
    status, body, _ = call(base, "POST", "/api/captures", payload)
    assert status == 201
    image_id = body["image_ids"][0]
    status, raw, h = get_raw(base, f"/api/images/{image_id}")
    assert status == 200
    assert h["Content-Type"] == "image/jpeg"
    assert b"GPSLatitude" not in raw
    assert raw == make_jpeg()
    assert h["Content-Security-Policy"] == "default-src 'none'"
    _, graph, _ = call(base, "GET", "/api/graph")
    jane = next(n for n in graph["nodes"] if n["name"] == "Jane Doe")
    assert jane["photo_image_id"] == image_id


def test_image_bytes_need_token(server):
    base = server()
    _, body, _ = call(base, "POST", "/api/captures", dict(CAPTURE, images=[{"data": data_url(make_png(), "image/png")}]))
    status, _, _ = get_raw(base, f"/api/images/{body['image_ids'][0]}", token=None)
    assert status == 401


def test_svg_is_refused(server):
    base = server()
    svg = data_url(b"<svg xmlns='http://www.w3.org/2000/svg'><script>alert(1)</script></svg>", "image/svg+xml")
    status, body, _ = call(base, "POST", "/api/captures", dict(CAPTURE, images=[{"data": svg}]))
    assert status == 400
    assert "PNG, JPEG, WebP or GIF" in body["error"]


def test_too_many_images_refused(server):
    base = server()
    imgs = [{"data": data_url(make_png(), "image/png")}] * 21
    status, body, _ = call(base, "POST", "/api/captures", dict(CAPTURE, images=imgs))
    assert status == 400
    assert "20" in body["error"]


def test_set_entity_photo_by_upload(server):
    base = server()
    call(base, "POST", "/api/captures", CAPTURE)
    _, graph, _ = call(base, "GET", "/api/graph")
    jane = next(n["id"] for n in graph["nodes"] if n["name"] == "Jane Doe")
    status, body, _ = call(base, "POST", f"/api/entities/{jane}/photo",
                           {"data": data_url(EXIF_JPEG), "filename": "jane headshot.jpg"})
    assert status == 201
    _, ent, _ = call(base, "GET", f"/api/entities/{jane}")
    assert ent["photo_image_id"] == body["image_id"]
    upload = next(m for m in ent["mentions"] if m["kind"] == "upload")
    assert upload["url"] == "upload:jane headshot.jpg"


def test_photo_for_unknown_entity_is_404(server):
    base = server()
    status, _, _ = call(base, "POST", "/api/entities/999/photo", {"data": data_url(make_jpeg())})
    assert status == 404


def test_promote_existing_image_to_photo(server):
    base = server()
    _, body, _ = call(base, "POST", "/api/captures", dict(CAPTURE, images=[{"data": data_url(make_png(), "image/png")}]))
    image_id = body["image_ids"][0]
    jane = body["entity_ids"]["Jane Doe"]
    status, _, _ = call(base, "POST", f"/api/entities/{jane}/photo", {"image_id": image_id})
    assert status == 200
    _, ent, _ = call(base, "GET", f"/api/entities/{jane}")
    assert ent["photo_image_id"] == image_id


def test_promote_unknown_image_is_404(server):
    base = server()
    _, body, _ = call(base, "POST", "/api/captures", CAPTURE)
    status, _, _ = call(base, "POST", f"/api/entities/{body['entity_ids']['Jane Doe']}/photo", {"image_id": 999})
    assert status == 404


def test_sample_data_round_trip(server):
    base = server()
    assert call(base, "GET", "/api/sample")[1] == {"loaded": False}
    status, body, _ = call(base, "POST", "/api/sample", {})
    assert status == 201 and body["captures"] > 0
    assert call(base, "GET", "/api/sample")[1] == {"loaded": True}
    _, graph, _ = call(base, "GET", "/api/graph")
    assert len(graph["nodes"]) >= 8
    status, body, _ = call(base, "DELETE", "/api/sample")
    assert status == 200
    _, graph, _ = call(base, "GET", "/api/graph")
    assert graph["nodes"] == []

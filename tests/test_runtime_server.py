"""Runtime sidecar transport tests (frozen v1 protocol, wired + unwired)."""

from __future__ import annotations

import base64
import http.client
import json
import subprocess
import sys
import threading
import urllib.error
import urllib.request
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from runtime import server as runtime_server  # noqa: E402

TOKEN = "test-runtime-token"


def _serve(srv):
    thread = threading.Thread(
        target=srv.serve_forever,
        kwargs={"poll_interval": 0.01},
        daemon=True,
    )
    thread.start()
    try:
        yield srv
    finally:
        srv.shutdown()
        srv.server_close()
        thread.join(timeout=2)


@pytest.fixture
def runtime_server_instance(tmp_path):
    # Default production wiring: the real PARTH/NALA backend driver.
    srv = runtime_server.create_server(
        token=TOKEN,
        port=0,
        journal_file=tmp_path / "turn_events.jsonl",
    )
    yield from _serve(srv)


@pytest.fixture
def unwired_server_instance(tmp_path):
    from runtime.backend import RuntimeBackend

    srv = runtime_server.create_server(
        token=TOKEN,
        port=0,
        backend=RuntimeBackend(),
        journal_file=tmp_path / "turn_events.jsonl",
    )
    yield from _serve(srv)


def _request(port: int, path: str, token: str | None = TOKEN) -> tuple[int, dict]:
    url = f"http://127.0.0.1:{port}{path}"
    req = urllib.request.Request(url)
    if token is not None:
        req.add_header("Authorization", f"Bearer {token}")
    try:
        with urllib.request.urlopen(req, timeout=3) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        try:
            payload = json.loads(exc.read().decode("utf-8"))
        finally:
            exc.close()
        return exc.code, payload


def _delete(port: int, path: str, token: str | None = TOKEN) -> tuple[int, dict]:
    url = f"http://127.0.0.1:{port}{path}"
    req = urllib.request.Request(url, method="DELETE")
    if token is not None:
        req.add_header("Authorization", f"Bearer {token}")
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        try:
            body = json.loads(exc.read().decode("utf-8"))
        finally:
            exc.close()
        return exc.code, body


def _post_json(port: int, path: str, payload: dict, token: str | None = TOKEN) -> tuple[int, dict]:
    url = f"http://127.0.0.1:{port}{path}"
    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        method="POST",
        headers={"Content-Type": "application/json"},
    )
    if token is not None:
        req.add_header("Authorization", f"Bearer {token}")
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        try:
            body = json.loads(exc.read().decode("utf-8"))
        finally:
            exc.close()
        return exc.code, body


def test_health_requires_token(runtime_server_instance):
    port = runtime_server_instance.server_port
    status, payload = _request(port, "/health", token=None)
    assert status == 401
    assert payload["error"]["code"] == "unauthorized"

    status, payload = _request(port, "/health", token="wrong-token")
    assert status == 401
    assert payload["error"]["code"] == "unauthorized"

    # The alternate header is accepted too.
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=3)
    try:
        conn.request("GET", "/health", headers={"X-Yukteva-Token": TOKEN})
        resp = conn.getresponse()
        assert resp.status == 200
        resp.read()
    finally:
        conn.close()


def test_health_reports_wired_phase4_capabilities(runtime_server_instance):
    port = runtime_server_instance.server_port
    status, payload = _request(port, "/health")
    assert status == 200
    assert payload["status"] == "ok"
    assert payload["service"] == "yukteva-runtime"
    assert payload["version"] == runtime_server.RUNTIME_VERSION == "2.0.0"
    assert payload["protocol_version"] == runtime_server.PROTOCOL_VERSION == 1
    assert payload["phase"] == 4
    assert payload["mock"] is False
    assert payload["turns_available"] is True
    assert set(payload["agents"]) == {"parth", "nala"}
    for api_agent, info in payload["agents"].items():
        assert info["available"] is True, (api_agent, info)
        assert info["reason"] == "ready"
        assert isinstance(info.get("model"), str) and info["model"]


def test_health_reports_unwired_backend_honestly(unwired_server_instance):
    port = unwired_server_instance.server_port
    status, payload = _request(port, "/health")
    assert status == 200
    assert payload["phase"] == 4
    assert payload["mock"] is False
    assert payload["turns_available"] is False
    assert set(payload["agents"]) == {"parth", "nala"}
    for info in payload["agents"].values():
        assert info == {"available": False, "reason": "not_wired"}


def test_unknown_routes_and_method_mismatches(runtime_server_instance):
    port = runtime_server_instance.server_port
    status, payload = _request(port, "/v1/unknown")
    assert status == 404
    assert payload["error"]["code"] == "not_found"

    req = urllib.request.Request(
        f"http://127.0.0.1:{port}/v1/not-a-route",
        data=b"{}",
        method="POST",
        headers={"Authorization": f"Bearer {TOKEN}", "Content-Type": "application/json"},
    )
    with pytest.raises(urllib.error.HTTPError) as info:
        urllib.request.urlopen(req, timeout=3)
    assert info.value.code == 404
    assert json.loads(info.value.read().decode("utf-8"))["error"]["code"] == "not_found"
    info.value.close()

    req = urllib.request.Request(
        f"http://127.0.0.1:{port}/health",
        data=b"{}",
        method="POST",
        headers={"Authorization": f"Bearer {TOKEN}", "Content-Type": "application/json"},
    )
    with pytest.raises(urllib.error.HTTPError) as info:
        urllib.request.urlopen(req, timeout=3)
    assert info.value.code == 405
    assert info.value.headers.get("Allow") == "GET, HEAD"
    assert json.loads(info.value.read().decode("utf-8"))["error"]["code"] == "method_not_allowed"
    info.value.close()


def test_unwired_backend_is_honestly_503(unwired_server_instance):
    port = unwired_server_instance.server_port
    status, payload = _request(port, "/v1/conversations")
    assert status == 503
    assert payload["error"]["code"] == "backend_unavailable"
    assert payload["error"]["details"] == {"reason": "not_wired"}

    req = urllib.request.Request(
        f"http://127.0.0.1:{port}/v1/conversations",
        data=json.dumps({"agent": "parth", "title": "Hello"}).encode("utf-8"),
        method="POST",
        headers={"Authorization": f"Bearer {TOKEN}", "Content-Type": "application/json"},
    )
    with pytest.raises(urllib.error.HTTPError) as info:
        urllib.request.urlopen(req, timeout=3)
    assert info.value.code == 503
    assert json.loads(info.value.read().decode("utf-8"))["error"]["code"] == "backend_unavailable"
    info.value.close()

    status, payload = _request(port, "/v1/conversations/conv-x/events")
    assert status == 503
    assert payload["error"]["code"] == "backend_unavailable"


def test_create_server_enforces_loopback_and_token():
    with pytest.raises(ValueError):
        runtime_server.create_server(token=TOKEN, host="0.0.0.0")
    with pytest.raises(ValueError):
        runtime_server.create_server(token="", port=0)
    with pytest.raises(ValueError):
        runtime_server.create_server(token=TOKEN, port=70000)


def test_cli_ready_line_and_health_roundtrip(tmp_path):
    proc = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "runtime.server",
            "--port",
            "0",
            "--token",
            TOKEN,
            "--journal-file",
            str(tmp_path / "turn_events.jsonl"),
        ],
        cwd=str(ROOT),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        assert proc.stdout is not None
        line = proc.stdout.readline()
        assert line.startswith(runtime_server.READY_PREFIX), line
        ready = json.loads(line[len(runtime_server.READY_PREFIX):])
        assert ready["event"] == "ready"
        assert ready["host"] == "127.0.0.1"
        assert ready["version"] == runtime_server.RUNTIME_VERSION
        assert ready["protocol_version"] == runtime_server.PROTOCOL_VERSION
        assert "token" not in ready  # parent-supplied token is not echoed

        status, payload = _request(ready["port"], "/health")
        assert status == 200
        assert payload["status"] == "ok"
        assert payload["phase"] == 4
        assert payload["version"] == "2.0.0"

        status, _ = _request(ready["port"], "/health", token=None)
        assert status == 401
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=5)
        if proc.stdout is not None:
            proc.stdout.close()
        if proc.stderr is not None:
            proc.stderr.close()


def test_cors_preflight_and_origin_allowlist(runtime_server_instance):
    port = runtime_server_instance.server_port

    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=3)
    try:
        conn.request(
            "OPTIONS",
            "/v1/conversations",
            headers={
                "Origin": "http://tauri.localhost",
                "Access-Control-Request-Method": "POST",
                "Access-Control-Request-Headers": "authorization, content-type",
            },
        )
        resp = conn.getresponse()
        assert resp.status == 204
        headers = {k.lower(): v for k, v in resp.getheaders()}
        assert headers["access-control-allow-origin"] == "http://tauri.localhost"
        assert "POST" in headers["access-control-allow-methods"]
        assert "Authorization" in headers["access-control-allow-headers"]
        assert "Last-Event-ID" in headers["access-control-allow-headers"]
        resp.read()
    finally:
        conn.close()

    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=3)
    try:
        conn.request(
            "OPTIONS",
            "/v1/conversations",
            headers={"Origin": "https://evil.example", "Access-Control-Request-Method": "POST"},
        )
        resp = conn.getresponse()
        assert resp.status == 403
        assert "access-control-allow-origin" not in {k.lower() for k, _ in resp.getheaders()}
        resp.read()
    finally:
        conn.close()

    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=3)
    try:
        conn.request(
            "GET",
            "/health",
            headers={"Origin": "http://tauri.localhost", "Authorization": f"Bearer {TOKEN}"},
        )
        resp = conn.getresponse()
        assert resp.status == 200
        headers = {k.lower(): v for k, v in resp.getheaders()}
        assert headers["access-control-allow-origin"] == "http://tauri.localhost"
        resp.read()
    finally:
        conn.close()


@pytest.fixture
def parity_server_instance(tmp_path, monkeypatch):
    from runtime.agents_backend import AgentsBackend, _load_parth

    _load_parth()
    monkeypatch.setenv("YUKTEVA_WORKSPACE", str(tmp_path))
    journal = tmp_path / "turn_events.jsonl"
    backend = AgentsBackend(journal_file=journal, data_dir=tmp_path / "data")
    srv = runtime_server.create_server(
        token=TOKEN,
        port=0,
        journal_file=journal,
        backend=backend,
    )
    yield from _serve(srv)


def test_parity_routes_attachments_study_models_settings(parity_server_instance, tmp_path, monkeypatch):
    from runtime.agents_backend import _load_parth
    from runtime.attachments import MAX_ATTACHMENT_BODY_BYTES

    P = _load_parth()
    port = parity_server_instance.server_port

    # -- attachments ---------------------------------------------------- #
    png = b"\x89PNG\r\n\x1a\n" + b"\x00" * 32
    status, uploaded = _post_json(
        port,
        "/v1/attachments",
        {"name": "shot.png", "data": base64.b64encode(png).decode("ascii")},
    )
    assert status == 201
    assert uploaded["ok"] is True
    attachment = uploaded["attachment"]
    assert attachment["kind"] == "image"
    assert attachment["name"] == "shot.png"
    assert uploaded["url"] == f"/v1/attachments/{attachment['id']}"

    req = urllib.request.Request(
        f"http://127.0.0.1:{port}/v1/attachments/{attachment['id']}",
        headers={"Authorization": f"Bearer {TOKEN}"},
    )
    with urllib.request.urlopen(req, timeout=3) as resp:
        assert resp.status == 200
        assert resp.headers.get("Content-Type") == "image/png"
        assert resp.read() == png
    req = urllib.request.Request(f"http://127.0.0.1:{port}/v1/attachments/{attachment['id']}")
    with pytest.raises(urllib.error.HTTPError) as info:
        urllib.request.urlopen(req, timeout=3)
    assert info.value.code == 401
    info.value.close()

    status, error = _post_json(
        port,
        "/v1/attachments",
        {"name": "bad.png", "data": base64.b64encode(b"not an image").decode("ascii")},
    )
    assert status == 400
    assert error["error"]["code"] == "invalid_request"
    status, error = _request(port, "/v1/attachments/missing.png")
    assert status == 404
    assert error["error"]["code"] == "attachment_not_found"

    # Oversized body is rejected from Content-Length before reading.
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=3)
    try:
        conn.putrequest("POST", "/v1/attachments")
        conn.putheader("Authorization", f"Bearer {TOKEN}")
        conn.putheader("Content-Type", "application/json")
        conn.putheader("Content-Length", str(MAX_ATTACHMENT_BODY_BYTES + 1))
        conn.endheaders()
        resp = conn.getresponse()
        assert resp.status == 413
        assert json.loads(resp.read().decode("utf-8"))["error"]["code"] == "payload_too_large"
    finally:
        conn.close()

    # -- study ---------------------------------------------------------- #
    notes = tmp_path / "notes"
    notes.mkdir()
    (notes / "unit1.md").write_text(
        "# Cells\nCells are the basic unit of life.\n\n## Nucleus\nThe nucleus holds DNA.\n",
        encoding="utf-8",
    )
    status, study = _request(port, "/v1/study")
    assert status == 200
    assert study["subjects"] == []

    status, added = _post_json(
        port,
        "/v1/study/add_subject",
        {"name": "Biology", "folder": str(notes)},
    )
    assert status == 200
    assert added["ok"] is True
    subject = added["state"]["subjects"][0]
    assert subject["name"] == "Biology"
    assert subject["folder"] == str(notes.resolve())
    assert subject["folder_exists"] is True

    status, unit = _post_json(
        port,
        "/v1/study/add_unit",
        {"subject_id": subject["id"], "title": "Cells", "file": "unit1.md"},
    )
    assert status == 200
    assert unit["ok"] is True
    conversation = unit["conversation"]
    assert conversation["agent"] == "parth"
    assert conversation["study"] == {
        "subject_id": subject["id"],
        "unit_id": unit["state"]["subjects"][0]["units"][0]["id"],
    }
    row = unit["state"]["subjects"][0]["units"][0]
    assert row["file_exists"] is True
    assert row["conversation_id"] == conversation["id"]

    status, listed = _request(port, "/v1/study/list")
    assert status == 200
    assert [s["name"] for s in listed["subjects"]] == ["Biology"]

    status, error = _post_json(port, "/v1/study/nope", {})
    assert status == 404
    status, error = _post_json(port, "/v1/study/add_subject", {"name": "X", "folder": str(tmp_path / "missing")})
    assert status == 400
    assert error["error"]["code"] == "invalid_request"

    status, removed = _post_json(
        port,
        "/v1/study/delete_unit",
        {"subject_id": subject["id"], "unit_id": row["id"]},
    )
    assert status == 200
    assert removed["removed_conversation_ids"] == [conversation["id"]]
    status, removed = _post_json(
        port, "/v1/study/delete_subject", {"subject_id": subject["id"]}
    )
    assert status == 200
    assert removed["state"]["subjects"] == []

    # -- models and settings -------------------------------------------- #
    monkeypatch.setattr(
        P,
        "list_models",
        lambda: [
            {"name": "qwen3.5-9b-text", "size": 1, "params": "9B", "family": "qwen3"},
            {"name": "vision-model", "size": 2, "params": "7B", "family": "llava"},
        ],
    )
    monkeypatch.setattr(P, "unload_model", lambda: f"{P.state['model']} unloaded")
    status, models = _request(port, "/v1/models")
    assert status == 200
    assert [row["name"] for row in models["models"]] == ["qwen3.5-9b-text", "vision-model"]
    assert models["current"]

    status, chosen = _post_json(port, "/v1/models/current", {"model": "vision-model"})
    assert status == 200
    assert chosen == {"ok": True, "model": "vision-model", "current": "vision-model"}
    status, models = _request(port, "/v1/models")
    assert models["current"] == "vision-model"
    status, error = _post_json(port, "/v1/models/current", {"model": "missing"})
    assert status == 400
    assert error["error"]["code"] == "model_not_installed"
    assert error["error"]["message"] == "that model is not installed"

    status, settings = _request(port, "/v1/settings")
    assert status == 200
    assert settings["tools"] is True
    assert settings["think"] is False
    status, updated = _post_json(port, "/v1/settings", {"tools": False, "think": True})
    assert status == 200
    assert updated["tools"] is False
    assert updated["think"] is True
    status, error = _post_json(port, "/v1/settings", {"tools": "no"})
    assert status == 400
    assert error["error"]["code"] == "invalid_request"

    status, unload = _post_json(port, "/v1/models/unload", {})
    assert status == 200
    assert unload["ok"] is True
    assert unload["pending"] is False
    assert unload["message"] == "vision-model unloaded"

    # -- turn rejects unknown attachment ids before starting ------------- #
    status, conv = _post_json(port, "/v1/conversations", {"agent": "parth", "title": "Image"})
    assert status == 201
    status, error = _post_json(
        port,
        f"/v1/conversations/{conv['id']}/messages",
        {
            "agent": None,
            "text": "what is this?",
            "user_message_id": "u-1",
            "assistant_message_id": "a-1",
            "attachments": [{"id": "missing.png", "kind": "image", "name": "x.png"}],
        },
    )
    assert status == 400
    assert error["error"]["code"] == "invalid_request"

    # -- conversation delete --------------------------------------------- #
    status, deleted = _delete(port, f"/v1/conversations/{conv['id']}")
    assert status == 200
    assert deleted == {"ok": True, "id": conv["id"]}
    status, error = _request(port, f"/v1/conversations/{conv['id']}")
    assert status == 404
    assert error["error"]["code"] == "conversation_not_found"
    status, error = _delete(port, f"/v1/conversations/{conv['id']}")
    assert status == 404
    assert error["error"]["code"] == "conversation_not_found"
    status, listed = _request(port, "/v1/conversations")
    assert all(row["id"] != conv["id"] for row in listed["conversations"])
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=3)
    try:
        conn.request(
            "POST",
            f"/v1/conversations/{conv['id']}",
            body=b"{}",
            headers={
                "Authorization": f"Bearer {TOKEN}",
                "Content-Type": "application/json",
            },
        )
        resp = conn.getresponse()
        assert resp.status == 405
        assert resp.getheader("Allow") == "GET, PATCH, DELETE"
        resp.read()
    finally:
        conn.close()

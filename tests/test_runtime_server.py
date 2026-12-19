"""Runtime sidecar transport tests (frozen v1 protocol, wired + unwired)."""

from __future__ import annotations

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
    assert payload["version"] == runtime_server.RUNTIME_VERSION == "0.4.0"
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
        assert payload["version"] == "0.4.0"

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

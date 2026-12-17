"""Phase 1 tests for the YUKTEVA runtime sidecar scaffold."""

from __future__ import annotations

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


@pytest.fixture
def runtime_server_instance():
    srv = runtime_server.create_server(token=TOKEN, port=0)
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
    assert payload == {"error": "unauthorized"}

    status, payload = _request(port, "/health", token="wrong-token")
    assert status == 401
    assert payload == {"error": "unauthorized"}


def test_health_reports_honest_phase1_capabilities(runtime_server_instance):
    port = runtime_server_instance.server_port
    status, payload = _request(port, "/health")
    assert status == 200
    assert payload["status"] == "ok"
    assert payload["service"] == "yukteva-runtime"
    assert payload["version"] == runtime_server.RUNTIME_VERSION
    assert payload["protocol_version"] == runtime_server.PROTOCOL_VERSION
    assert payload["phase"] == 1
    assert payload["turns_available"] is False
    assert set(payload["agents"]) == {"PARTH", "NALA"}
    for info in payload["agents"].values():
        assert info == {"available": False, "reason": "not_wired"}


def test_unknown_route_and_post_return_404_with_auth(runtime_server_instance):
    port = runtime_server_instance.server_port
    status, payload = _request(port, "/v1/conversations")
    assert status == 404
    assert payload == {"error": "not_found"}

    req = urllib.request.Request(
        f"http://127.0.0.1:{port}/v1/messages",
        data=b"{}",
        method="POST",
        headers={"Authorization": f"Bearer {TOKEN}", "Content-Type": "application/json"},
    )
    with pytest.raises(urllib.error.HTTPError) as info:
        urllib.request.urlopen(req, timeout=3)
    assert info.value.code == 404
    info.value.close()


def test_create_server_enforces_loopback_and_token():
    with pytest.raises(ValueError):
        runtime_server.create_server(token=TOKEN, host="0.0.0.0")
    with pytest.raises(ValueError):
        runtime_server.create_server(token="", port=0)
    with pytest.raises(ValueError):
        runtime_server.create_server(token=TOKEN, port=70000)


def test_cli_ready_line_and_health_roundtrip():
    proc = subprocess.Popen(
        [sys.executable, "-m", "runtime.server", "--port", "0", "--token", TOKEN],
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
        assert "token" not in ready  # parent-supplied token is not echoed

        status, payload = _request(ready["port"], "/health")
        assert status == 200
        assert payload["status"] == "ok"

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

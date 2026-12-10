"""The panel socket refuses browser pages, foreign hosts and callers without the session token."""
import asyncio
import json
import threading

import pytest
import websockets

from illustrator_mcp.bridge import panel_token
from illustrator_mcp.bridge.server import WebSocketServer


@pytest.fixture(autouse=True)
def token_dir(tmp_path, monkeypatch):
    monkeypatch.setenv(panel_token.TOKEN_DIR_ENV, str(tmp_path))
    return tmp_path


async def _serve():
    async def on_message(_):
        return None
    server = WebSocketServer(0, on_message)
    task = asyncio.create_task(server.run(threading.Event()))
    for _ in range(100):
        if server.bound_port:
            break
        await asyncio.sleep(0.02)
    return server, task


async def _try(token="valid", **kwargs):
    server, task = await _serve()
    try:
        url = f"ws://127.0.0.1:{server.bound_port}"
        if token == "valid":
            token = json.loads(panel_token.token_path(server.bound_port).read_text())["token"]
        if token:
            kwargs["subprotocols"] = [panel_token.PROTOCOL_PREFIX + token]
        try:
            async with websockets.connect(url, open_timeout=3, **kwargs) as ws:
                return ("open", ws.subprotocol)
        except websockets.exceptions.InvalidStatus as exc:
            return exc.response.status_code
    finally:
        server.stop()
        await asyncio.wait_for(task, 5)


def run(coro):
    return asyncio.run(coro)


def test_client_with_token_is_accepted_and_protocol_echoed():
    status, protocol = run(_try())
    assert status == "open" and protocol.startswith(panel_token.PROTOCOL_PREFIX)


def test_cep_panel_origin_with_token_is_accepted():
    assert run(_try(origin="file://"))[0] == "open"


def test_missing_token_is_refused():
    assert run(_try(token=None)) == 401


def test_wrong_token_is_refused():
    assert run(_try(token="x" * 43)) == 401


@pytest.mark.parametrize("origin", ["http://evil.example", "https://localhost", "null"])
def test_browser_origins_are_refused_even_with_token(origin):
    assert run(_try(origin=origin)) == 403


def test_foreign_host_header_is_refused():
    assert run(_try(additional_headers={"Host": "attacker.example"})) == 403


def test_token_file_is_removed_on_stop(token_dir):
    run(_try())
    assert list(token_dir.glob("panel-token-*.json")) == []


def test_token_off_accepts_tokenless_client(monkeypatch):
    from illustrator_mcp.config import config
    monkeypatch.setattr(config, "panel_token", "off")
    assert run(_try(token=None))[0] == "open"

"""The per-session secret on the panel WebSocket.

The Origin check stops browser pages, but any local process can still connect to the
loopback port and drive Illustrator, and ExtendScript can read and write files. The token
closes that gap: when the listener binds, the server writes a fresh random secret to
``~/.illustrator-mcp/panel-token-<port>.json``, readable only by this user. The panel reads
the file through CEP's Node.js and offers ``mcp.token.<secret>`` as its WebSocket
subprotocol; the server compares it in constant time and answers 401 otherwise. The file is
deleted when the listener stops, and every start issues a new secret.
"""
from __future__ import annotations

import hmac
import json
import os
import secrets
from pathlib import Path
from typing import Iterable, Optional

PROTOCOL_PREFIX = "mcp.token."
TOKEN_DIR_ENV = "ILLUSTRATOR_MCP_TOKEN_DIR"


def token_dir() -> Path:
    override = os.environ.get(TOKEN_DIR_ENV)
    return Path(override) if override else Path.home() / ".illustrator-mcp"


def token_path(port: int) -> Path:
    return token_dir() / f"panel-token-{int(port)}.json"


def new_token() -> str:
    return secrets.token_urlsafe(32)


def write_token(port: int, token: str) -> Path:
    """Write the token file atomically, private to this user where the OS allows it."""
    directory = token_dir()
    directory.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(directory, 0o700)
    except OSError:
        pass
    target = token_path(port)
    temp = target.with_suffix(".tmp")
    fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        json.dump({"port": int(port), "token": token, "pid": os.getpid()}, handle)
    os.replace(temp, target)
    return target


def remove_token(port: Optional[int], token: Optional[str]) -> None:
    """Delete the file only if it still holds this server's token (another may have replaced it)."""
    if port is None or token is None:
        return
    path = token_path(port)
    try:
        if json.loads(path.read_text(encoding="utf-8")).get("token") == token:
            path.unlink()
    except (OSError, ValueError):
        pass


def offered_token(protocols: Iterable[str]) -> Optional[str]:
    for protocol in protocols:
        protocol = protocol.strip()
        if protocol.startswith(PROTOCOL_PREFIX):
            return protocol[len(PROTOCOL_PREFIX):]
    return None


def matches(offered: Optional[str], expected: Optional[str]) -> bool:
    return bool(offered and expected) and hmac.compare_digest(offered.encode(), expected.encode())


def header_protocols(values: Iterable[str]) -> list:
    """Split ``Sec-WebSocket-Protocol`` header values into protocol names."""
    out = []
    for value in values:
        out.extend(p.strip() for p in value.split(",") if p.strip())
    return out

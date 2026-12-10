"""The experimental HTTP adapter (Q9.5): the service's operations as JSON over local HTTP.

Mounted by the shared service beside ``/mcp``, inside the same guard (secret, loopback Host, no
Origin). It is a front like the MCP server and the Python SDK: it decodes a request, calls
``invoke()`` with the front-neutral dispatch, and encodes the outcome. It keeps no queue, retry,
deduplication or recovery of its own (SERVICE_CONTRACT S1 to S3, S27 to S33).

Routes, all JSON, contract version ``0.1`` (docs/HTTP_API.md):

    GET    /v0/meta                     contract version, result schema version, operations
    POST   /v0/sessions                 open a client session        -> {"sessionId"}
    DELETE /v0/sessions/{sessionId}     close it (frees editing ownership, as an MCP disconnect)
    POST   /v0/invoke                   {"operation", "params", "detail"?} -> {"result", "attachments"}
    GET    /v0/jobs/{jobId}             the status operation for one job

``/v0/invoke`` and ``/v0/jobs`` need the header ``Illustrator-Session: <sessionId>``. Unlike the
MCP front, an argument the operation does not declare is refused here before anything else
(``E_INVALID_PARAMS``), because a new client should learn of a misspelt argument rather than
have it ignored. That check only refuses; what an accepted call does is the same on every front.

``"detail": "compact"`` on ``/v0/invoke`` (I6) returns the compact object the MCP front shows by
default (``illustrator_mcp.projection``) as ``result``, marked ``"detail": "compact"``; omitted or
``"full"``, the reply is the full canonical result, as before.

This module imports no MCP code and no web framework.
"""
from __future__ import annotations

import json
import uuid
from typing import Any, Dict, Optional, Tuple

from illustrator_mcp.dispatch import dispatch, find, input_model, refusal
from illustrator_mcp.results import RESULT_SCHEMA_VERSION, ToolOutcome

CONTRACT_VERSION = "0.1"
PREFIX = "/v0/"
SESSION_HEADER = "illustrator-session"
MAX_BODY_BYTES = 8 * 1024 * 1024


class _Sessions:
    """The HTTP clients' sessions, by ID. Opened and closed explicitly; no expiry."""

    def __init__(self):
        self.by_id: Dict[str, Any] = {}

    def open(self):
        from illustrator_mcp.execution.client_session import ClientSession, request_client_policy
        from illustrator_mcp.runtime import get_runtime
        session = ClientSession(session_id=f"http-{uuid.uuid4().hex}", client_policy=request_client_policy.get())
        get_runtime().own_editing().attached(session)
        self.by_id[session.session_id] = session
        return session

    def close(self, session_id: str) -> bool:
        from illustrator_mcp.runtime import get_runtime
        session = self.by_id.pop(session_id, None)
        if session is None:
            return False
        get_runtime().own_editing().detached(session)
        return True


SESSIONS = _Sessions()


# ── encoding ────────────────────────────────────────────────────────────────────

def encode_outcome(outcome: ToolOutcome) -> Dict[str, Any]:
    """The JSON body of an invoke reply: the canonical result and its attachments."""
    attachments = []
    for item in outcome.attachments:
        if item.kind == "image":
            attachments.append({"type": "image", "mimeType": item.mime_type, "data": item.data})
        else:
            attachments.append({"type": "text", "text": item.text})
    return {"contractVersion": CONTRACT_VERSION, "result": outcome.result.to_structured(),
            "attachments": attachments}


def encode_compact(outcome: ToolOutcome, name: str, params: Dict[str, Any]) -> Dict[str, Any]:
    """The invoke reply with the compact object as ``result`` (``"detail": "compact"``, I6)."""
    request = None
    op = find(name)
    if op is not None:
        try:
            request = input_model(op.fn).model_validate(params)
        except Exception:  # an invalid call is already a failed outcome; flags keep their defaults
            request = None
    return {**encode_outcome(outcome), "detail": "compact", "result": outcome.compact(request=request)}


def undeclared_arguments(name: str, params: Dict[str, Any]) -> list:
    """Argument names the operation's model does not declare (by field name or alias)."""
    op = find(name)
    if op is None:
        return []
    fields = input_model(op.fn).model_fields
    known = set(fields) | {f.alias for f in fields.values() if f.alias}
    return sorted(key for key in params if key not in known)


def metadata() -> Dict[str, Any]:
    from illustrator_mcp import operations
    from illustrator_mcp.__version__ import __version__
    listed = []
    for op in operations.load():
        listed.append({"name": op.name, "description": (op.fn.__doc__ or "").strip().split("\n")[0],
                       "annotations": _annotations(op), "inputSchema":
                       input_model(op.fn).model_json_schema(by_alias=True)})
    return {"contractVersion": CONTRACT_VERSION, "resultSchemaVersion": RESULT_SCHEMA_VERSION,
            "serviceVersion": __version__, "sessionHeader": "Illustrator-Session", "operations": listed}


def _annotations(op) -> Dict[str, Any]:
    value = getattr(op, "annotations", None)
    if value is None:
        return {}
    if hasattr(value, "model_dump"):
        return value.model_dump(exclude_none=True)
    return dict(value) if isinstance(value, dict) else {}


# ── requests ────────────────────────────────────────────────────────────────────

def _problem(status: int, code: str, message: str) -> Tuple[int, Dict[str, Any]]:
    """A protocol error: the request never reached an operation."""
    return status, {"contractVersion": CONTRACT_VERSION, "error": {"code": code, "message": message}}


async def handle(method: str, path: str, headers: Dict[str, str], body: bytes) -> Tuple[int, Dict[str, Any]]:
    """Route one request. Every call that reaches an operation answers 200 with its result."""
    route = path[len(PREFIX):].strip("/").split("/")
    if route == ["meta"] and method == "GET":
        return 200, metadata()
    if route == ["sessions"] and method == "POST":
        return 201, {"contractVersion": CONTRACT_VERSION, "sessionId": SESSIONS.open().session_id}
    if len(route) == 2 and route[0] == "sessions" and method == "DELETE":
        if SESSIONS.close(route[1]):
            return 200, {"contractVersion": CONTRACT_VERSION, "closed": route[1]}
        return _problem(404, "UNKNOWN_SESSION", f"No open session {route[1]!r}.")
    if (route == ["invoke"] and method == "POST") or (len(route) == 2 and route[0] == "jobs" and method == "GET"):
        session_id = headers.get(SESSION_HEADER)
        if not session_id:
            return _problem(400, "SESSION_REQUIRED", "Open a session (POST /v0/sessions) and send its ID in the "
                                                     "Illustrator-Session header.")
        session = SESSIONS.by_id.get(session_id)
        if session is None:
            return _problem(404, "UNKNOWN_SESSION", f"No open session {session_id!r}.")
        if route[0] == "jobs":
            name, params = "illustrator_job_status", {"jobId": route[1]}
        else:
            request = _json(body)
            if not isinstance(request, dict) or not isinstance(request.get("operation"), str) \
                    or not isinstance(request.get("params", {}), dict) \
                    or set(request) - {"operation", "params", "detail"} \
                    or request.get("detail", "full") not in ("full", "compact"):
                return _problem(400, "BAD_REQUEST", 'The body must be {"operation": <name>, "params": {...}}, '
                                                    'optionally with "detail": "full" or "compact".')
            name, params = request["operation"], request.get("params") or {}
            if request.get("detail") == "compact":
                return 200, encode_compact(await call(name, params, session), name, params)
        return 200, encode_outcome(await call(name, params, session))
    return _problem(404, "NO_ROUTE", f"No route {method} {path}.")


async def call(name: str, params: Dict[str, Any], session) -> ToolOutcome:
    """One operation call from an HTTP client: the strict argument check, then ``invoke()``."""
    from illustrator_mcp.invoke import invoke
    extra = undeclared_arguments(name, params)
    if extra:
        return refusal(name, "E_INVALID_PARAMS",
                       f"{name} does not take {', '.join(extra)}. The HTTP interface refuses undeclared "
                       "arguments; see GET /v0/meta for each operation's input schema.",
                       undeclaredArguments=extra)
    return await invoke(name, {"params": params}, dispatch=dispatch, session=session)


def _json(body: bytes) -> Optional[Any]:
    try:
        return json.loads(body.decode("utf-8")) if body else None
    except (UnicodeDecodeError, ValueError):
        return None


# ── ASGI ────────────────────────────────────────────────────────────────────────

def mount(inner):
    """An ASGI app that serves ``/v0/`` here and passes everything else to ``inner``."""
    async def app(scope, receive, send):
        if scope["type"] != "http" or not scope.get("path", "").startswith(PREFIX):
            return await inner(scope, receive, send)
        body, more = b"", True
        while more:
            message = await receive()
            body += message.get("body", b"")
            more = message.get("more_body", False)
            if len(body) > MAX_BODY_BYTES:
                return await _send(send, *_problem(413, "TOO_LARGE", "The request body is too large."))
        headers = {k.decode("latin-1").lower(): v.decode("latin-1") for k, v in scope.get("headers", [])}
        status, payload = await handle(scope.get("method", "GET"), scope["path"], headers, body)
        return await _send(send, status, payload)
    return app


async def _send(send, status: int, payload: Dict[str, Any]) -> None:
    data = json.dumps(payload).encode("utf-8")
    await send({"type": "http.response.start", "status": status,
                "headers": [(b"content-type", b"application/json"), (b"content-length", str(len(data)).encode())]})
    await send({"type": "http.response.body", "body": data})

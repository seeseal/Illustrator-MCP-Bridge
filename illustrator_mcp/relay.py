"""The stdio entry point attached to a running service (Q3 gate 2).

Existing registrations run ``illustrator-mcp`` over stdio. When a shared
service is running, that process becomes a relay: it forwards every
JSON-RPC message from the client's stdin to the service over streamable HTTP,
and every message back to stdout. It changes nothing, so tools, progress,
cancellation and errors behave as they do on the service. With no service it
is not used and the server runs embedded.

It reads one thing: the ID of each request in flight, and the ``jobId`` a tool
call carries. That is so a service that dies mid-call is never silence (W1,
docs/plans/OPEN_ITEMS_REVIEW_2026-11-26.md). The MCP client library drops a
reply stream that ends without an answer, so without this the client would
wait for its own timeout. When the service process ends, or the connection to
it fails or closes, every request still in flight is answered with an error
that says its outcome is unknown and how to reconcile it. The relay then exits,
so the client shows this server as stopped; restarting it starts a new service.

``scripts/mcp_relay.py`` is not related: it spawns a server per call.
"""
from __future__ import annotations

import logging
import os
import sys
from typing import Any, Callable, Dict, Optional

import anyio

logger = logging.getLogger(__name__)

#: The JSON-RPC error code of a request the relay answers because the service is gone
#: (the implementation-defined server-error range).
SERVICE_LOST_CODE = -32000
#: ``error.data.code`` of that answer.
SERVICE_LOST = "SERVICE_LOST"
#: The relay's exit status after the service is lost: not 0, so a client can tell it from a
#: normal end of session.
SERVICE_LOST_EXIT = 3
#: How often the relay checks that the service process is still running, in seconds.
WATCH_INTERVAL = 0.5


def _job_id_of(params: Any) -> Optional[str]:
    """The ``jobId`` of a ``tools/call``, wherever the tool's arguments carry it."""
    if not isinstance(params, dict):
        return None
    arguments = params.get("arguments")
    if not isinstance(arguments, dict):
        return None
    for holder in (arguments.get("params"), arguments):
        if isinstance(holder, dict) and isinstance(holder.get("jobId"), str) and holder["jobId"]:
            return holder["jobId"]
    return None


class InFlight:
    """The client's requests the service has not answered yet."""

    def __init__(self) -> None:
        self.requests: Dict[Any, dict] = {}

    def sent(self, message: Any) -> None:
        from mcp.types import JSONRPCRequest
        root = getattr(getattr(message, "message", None), "root", None)
        if isinstance(root, JSONRPCRequest):
            tool = root.params.get("name") if root.method == "tools/call" and isinstance(root.params, dict) else None
            self.requests[root.id] = {"method": root.method, "tool": tool,
                                      "jobId": _job_id_of(root.params) if tool else None}

    def answered(self, message: Any) -> None:
        from mcp.types import JSONRPCError, JSONRPCResponse
        root = getattr(getattr(message, "message", None), "root", None)
        if isinstance(root, (JSONRPCResponse, JSONRPCError)):
            self.requests.pop(root.id, None)

    def take(self) -> Dict[Any, dict]:
        pending, self.requests = self.requests, {}
        return pending


def lost_reply(request_id: Any, request: dict, reason: str) -> Any:
    """The JSON-RPC error that answers a request the service will never answer."""
    from mcp.shared.message import SessionMessage
    from mcp.types import ErrorData, JSONRPCError, JSONRPCMessage
    job_id = request.get("jobId")
    if request.get("method") == "tools/call":
        if job_id:
            advice = (f"Its outcome is unknown: it may or may not have run in Illustrator. It carried "
                      f"jobId {job_id!r}. Restart this MCP server (that starts a new service), then call "
                      f"illustrator_job_status with that jobId before retrying.")
        else:
            advice = ("Its outcome is unknown: it may or may not have run in Illustrator. It carried no "
                      "jobId, so it cannot be reconciled: restart this MCP server, inspect the document "
                      "before retrying, and send a jobId with edits.")
        what = f"The call to {request.get('tool')}"
    else:
        advice = "Restart this MCP server; that starts a new service."
        what = f"The request {request.get('method')!r}"
    message = f"{what} got no reply: the Illustrator MCP service stopped ({reason}). {advice}"
    data = {"code": SERVICE_LOST, "execution": "unknown" if request.get("method") == "tools/call" else None,
            "jobId": job_id, "method": request.get("method"), "tool": request.get("tool"), "reason": reason}
    error = JSONRPCError(jsonrpc="2.0", id=request_id,
                         error=ErrorData(code=SERVICE_LOST_CODE, message=message,
                                         data={k: v for k, v in data.items() if v is not None}))
    return SessionMessage(JSONRPCMessage(error))


async def answer_unresolved(inflight: InFlight, client_write: Any, reason: str) -> int:
    """Answer every request still in flight; the number answered."""
    pending = inflight.take()
    for request_id, request in pending.items():
        try:
            await client_write.send(lost_reply(request_id, request, reason))
        except (anyio.ClosedResourceError, anyio.BrokenResourceError):
            break  # the client went away too
    if pending:
        logger.warning("Relay: the service stopped (%s); answered %d request(s) in flight as unknown",
                       reason, len(pending))
    return len(pending)


async def pump(client_read: Any, client_write: Any, service_read: Any, service_write: Any, *,
               inflight: Optional[InFlight] = None,
               service_alive: Optional[Callable[[], bool]] = None,
               interval: float = WATCH_INTERVAL) -> Optional[str]:
    """Forward messages both ways until either side closes.

    Returns None when the client went away, or why the service is gone: then every request in
    flight has been answered.
    """
    inflight = inflight if inflight is not None else InFlight()
    outcome: Dict[str, Any] = {"lost": None, "client_gone": False}

    async with anyio.create_task_group() as group:
        async def service_gone(reason: str) -> None:
            # Closing the service side after the client left also ends service_read: not a loss.
            if outcome["lost"] is None and not outcome["client_gone"]:
                outcome["lost"] = reason
                await answer_unresolved(inflight, client_write, reason)
            group.cancel_scope.cancel()

        async def upstream():
            async with service_write:
                async for message in client_read:
                    if isinstance(message, Exception):
                        logger.warning("Relay: unreadable message from the client: %s", message)
                        continue
                    inflight.sent(message)
                    await service_write.send(message)
                outcome["client_gone"] = True
            group.cancel_scope.cancel()  # the client went away

        async def downstream():
            async for message in service_read:
                if isinstance(message, Exception):
                    logger.warning("Relay: transport error from the service: %s", message)
                    continue
                inflight.answered(message)
                await client_write.send(message)
            await service_gone("the service closed the connection")

        async def watch():
            while True:
                await anyio.sleep(interval)
                if not service_alive():
                    await service_gone("its process ended")

        group.start_soon(upstream)
        group.start_soon(downstream)
        if service_alive is not None:
            group.start_soon(watch)
    return outcome["lost"]


def service_alive_check(found: dict) -> Callable[[], bool]:
    """Whether the service this relay attached to is still running: its process when the record
    names one, else its port."""
    from illustrator_mcp import service
    pid = found.get("pid")
    if isinstance(pid, int) and pid > 0:
        return lambda: service.pid_alive(pid)
    port = found.get("port")
    return lambda: service._port_answers(port)


def exit_after_loss(lost: str) -> None:
    """End this process after the service was lost and every request in flight was answered."""
    logger.error("The Illustrator MCP service stopped (%s); this relay exits. Restart the MCP "
                 "server to start a new service.", lost)
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.flush()
        except (OSError, ValueError):
            pass
    # Not SystemExit: stdio's stdin reader blocks in a worker thread until the client writes or
    # closes stdin, so leaving stdio_server normally would wait for the client.
    os._exit(SERVICE_LOST_EXIT)


def loopback_http_client(headers: Optional[dict] = None, timeout: Any = None, auth: Any = None) -> Any:
    """The relay's HTTP client: the MCP library's defaults, without an environment proxy.

    httpx honours HTTP_PROXY and the like by default. For the loopback service that would send
    every request, and the secret, to the proxy, or fail to attach at all (K2.3). Also an
    ``McpHttpClientFactory``, for the library's older entry point.
    """
    import httpx
    return httpx.AsyncClient(headers=headers, follow_redirects=True, trust_env=False, auth=auth,
                             timeout=timeout or httpx.Timeout(30.0, read=300.0))


def _service_transport(url: str, headers: dict) -> Any:
    """The streamable HTTP client context for ``url``, whichever entry point the installed MCP
    library offers (``streamable_http_client`` replaced the deprecated ``streamablehttp_client``)."""
    from contextlib import asynccontextmanager
    from mcp.client import streamable_http
    new = getattr(streamable_http, "streamable_http_client", None)
    if new is None:  # an older library: the deprecated name, with this factory
        return streamable_http.streamablehttp_client(url, headers=headers,
                                                     httpx_client_factory=loopback_http_client)

    @asynccontextmanager
    async def transport():
        async with loopback_http_client(headers) as http:
            async with new(url, http_client=http) as streams:
                yield streams
    return transport()


async def relay(url: str, secret: str, found: Optional[dict] = None, *,
                on_lost: Callable[[str], None] = exit_after_loss) -> None:
    """Relay until the client goes. If the service goes first, answer what is in flight and call
    ``on_lost`` from inside the stdio context (by default the process exits there)."""
    from mcp.server.stdio import stdio_server
    from illustrator_mcp import service_settings
    from illustrator_mcp.service import RELAY_PID_HEADER
    # The process ID lets the service tell that this relay was killed without closing its session.
    # The policy header reports this client's own file roots and settings (D4): the service
    # confines this client's calls to its roots as well, and says when its settings differ.
    headers = {"Authorization": f"Bearer {secret}", RELAY_PID_HEADER: str(os.getpid()),
               service_settings.CLIENT_POLICY_HEADER: service_settings.encode(service_settings.client_policy())}
    inflight = InFlight()
    alive = service_alive_check(found) if found else None
    async with stdio_server() as (client_read, client_write):
        try:
            async with _service_transport(url, headers) as (
                    service_read, service_write, _session_id):
                lost = await pump(client_read, client_write, service_read, service_write,
                                  inflight=inflight, service_alive=alive)
        except Exception as exc:  # noqa: BLE001 - the transport failed: the service is unreachable
            lost = f"the connection failed: {type(exc).__name__}"
            logger.warning("Relay: the connection to the service failed: %r", exc)
        if lost is not None:
            await answer_unresolved(inflight, client_write, lost)
            await client_write.aclose()
            await anyio.sleep(0.3)  # let stdio's writer flush the answers
            on_lost(lost)


def run(found: dict) -> None:
    logger.info("Attached to the Illustrator MCP service at %s", found["url"])
    # One INFO line per relayed HTTP request would flood the client's stderr log.
    logging.getLogger("httpx").setLevel(logging.WARNING)
    anyio.run(relay, found["url"], found["secret"], found)

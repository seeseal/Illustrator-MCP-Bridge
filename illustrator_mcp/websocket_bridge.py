"""
Integrated WebSocket bridge for Adobe Illustrator CEP panel.

This module acts as a facade, coordinating:
- Transport (via bridge.server.WebSocketServer)
- Request lifecycle (via bridge.request_registry.RequestRegistry)

Job policy (admission, job binding, settlement) is not here: it is
``execution.host_dispatch.BridgeJobPolicy``, supplied by the composition root
(``runtime.default_bridge_policy``). This module imports nothing from the
execution layer; ``tests/test_runtime_composition.py`` enforces that.
"""

import asyncio
import json
import logging
import threading
import time
import uuid
from enum import Enum, auto
from typing import Any, Optional, Dict

from illustrator_mcp.config import config, BRIDGE_STARTUP_TIMEOUT
from illustrator_mcp.types import (
    CommandMetadata,
    ExecutionResponse,
)
from illustrator_mcp.bridge.server import WebSocketServer
from illustrator_mcp.bridge.request_registry import RequestRegistry
from illustrator_mcp.bridge.file_handoff import FileReceiver, HandoffStore, PayloadError, file_name as handoff_file_name
from illustrator_mcp.bridge.control_status import PanelControlStatus, CAPABILITY as CONTROL_CAPABILITY, RESPONSE as CONTROL_RESPONSE
from illustrator_mcp.bridge.transport_constants import (
    FRAME_COMPLETE, FRAME_PROGRESS, FRAME_ACK, FRAME_HEARTBEAT, FILE_CAPABILITY, FILE_VERSION,
)

#: Heartbeat capability for request-bound callback evidence. The same string
#: as ``execution.request_evidence.CAPABILITY``; a test keeps them equal so
#: the transport need not import the execution layer.
EXECUTION_CAPABILITY = "execution_evidence_v1"

logger = logging.getLogger(__name__)


class ConnectionState(Enum):
    """WebSocket connection state."""
    DISCONNECTED = auto()
    CONNECTING = auto()
    LISTENING = auto()      # Server listening, no client connected
    SHUTTING_DOWN = auto()  # Shutdown initiated, no new requests
    ERROR = auto()


# Explicit transition table — illegal transitions are rejected.
ALLOWED_TRANSITIONS: Dict[ConnectionState, set] = {
    ConnectionState.DISCONNECTED:  {ConnectionState.CONNECTING},
    ConnectionState.CONNECTING:    {ConnectionState.LISTENING, ConnectionState.ERROR, ConnectionState.SHUTTING_DOWN},
    ConnectionState.LISTENING:     {ConnectionState.SHUTTING_DOWN, ConnectionState.ERROR},
    ConnectionState.SHUTTING_DOWN: {ConnectionState.DISCONNECTED},
    ConnectionState.ERROR:         {ConnectionState.DISCONNECTED, ConnectionState.SHUTTING_DOWN},
}


class WebSocketBridge:
    """
    Coordinator facade for Illustrator WebSocket communication.
    Delegates transport to WebSocketServer and state to RequestRegistry.
    """

    def __init__(self, port: int = None, policy=None):
        self.port = config.ws_port if port is None else port
        #: Job policy (execution/host_dispatch.BridgeJobPolicy); resolved from
        #: the composition root on first use when not given.
        self.policy = policy
        self.registry = RequestRegistry()
        self.loop: Optional[asyncio.AbstractEventLoop] = None
        self._thread: Optional[threading.Thread] = None
        self._started = threading.Event()
        self._stop_requested = threading.Event()
        self._server_task = None
        self._stop_signalled = False
        self._cleanup_error = None
        self._ready = threading.Event()  # Ready after server is actually listening
        self.state = ConnectionState.DISCONNECTED
        self._state_lock = threading.Lock()
        
        # Initialize server (will be run in loop)
        self.server = WebSocketServer(
            port=self.port,
            on_message=self._handle_message,
            on_disconnect=self._handle_disconnect
        )

        # E1: Panel health watchdog
        self._watchdog_task: Optional[asyncio.Task] = None

        # Heartbeat tracking
        self._last_heartbeat: float = 0.0
        self._panel_busy: bool = False
        self._panel_idle = asyncio.Event()
        self._panel_active_request: Optional[int] = None
        #: Q5 file handoff negotiated with the panel: the only route for results.
        #: The job policy refuses to dispatch while it is not negotiated.
        self._file_capable = False
        self.handoff = HandoffStore.for_port(self.port)
        self._payload_session = uuid.uuid4().hex
        self._host_payload_session: Optional[str] = None
        self.control_status = PanelControlStatus(self)
        self._execution_capable = False
        self._panel_session = None


    def _transition(self, new_state: ConnectionState, reason: str = "") -> bool:
        """Thread-safe state transition with validation and side-effect dispatch.

        Bridge emits lifecycle events only; the registry decides what to
        do with requests (cancel_all is called by the disconnect handler,
        not by _transition itself, to preserve the registry as the
        single source of truth for request state).

        Returns:
            True if transition was applied, False if rejected.
        """
        with self._state_lock:
            old = self.state
            if old == new_state:
                return True  # no-op
            allowed = ALLOWED_TRANSITIONS.get(old, set())
            if new_state not in allowed:
                logger.error(
                    f"Illegal transition {old.name} → {new_state.name} ({reason})"
                )
                return False
            self.state = new_state
            logger.info(f"Bridge: {old.name} → {new_state.name} ({reason})")

        # Side effects (outside state lock — registry has its own lock)
        if new_state in (
            ConnectionState.ERROR,
            ConnectionState.SHUTTING_DOWN,
        ):
            self.registry.cancel_all(reason)
            self._ready.set()  # unblock startup waiters on failure

        return True

    async def _handle_disconnect(self) -> None:
        """Called when the CEP panel disconnects.

        Keep pending futures and correlate replayed completions after reconnect.
        Transport loss is not evidence that the host stopped. The server stays
        LISTENING and the coordinator quarantines unresolved work.
        """
        logger.warning("CEP panel disconnected — retaining unresolved requests for completion replay")

        # T12: rotate the connection generation. Callbacks from the old
        # connection must not resolve or unlock jobs belonging to the new one,
        # and any job that was RUNNING becomes UNKNOWN rather than being
        # treated as never having happened — Illustrator may well have
        # finished it.
        try:
            self._job_policy().on_disconnect()
        except Exception as exc:  # pragma: no cover - never block disconnect
            logger.debug("Could not rotate connection generation: %s", exc)

        # Age the last observation, but never turn loss of contact into idle.
        self._last_heartbeat = 0.0
        self._file_capable = False
        # The panel that connects next may belong to another Illustrator process (it was
        # restarted, or another version was opened). Forget the host session learned from the
        # old one, or every later request would be refused as stale_host_session until this
        # process restarts. It is learned again from the next reply. A request already
        # dispatched keeps the value it was sent with, so a completion replayed by a
        # different host is still refused.
        self._host_payload_session = None
        self.control_status.disconnect()
        self._execution_capable = False
        self._panel_session = None
        # State stays LISTENING (server running, no client) — no transition needed
        # since we're already LISTENING

    async def _handle_message(self, message: str) -> None:
        """Callback for incoming WebSocket messages."""
        # I6: Use configurable limit from config (default: 10 MB)
        max_msg_bytes = config.max_message_size_mb * 1024 * 1024
        if len(message.encode("utf-8")) > max_msg_bytes:
            logger.warning(f"Rejecting oversized message: {len(message)} bytes (limit: {config.max_message_size_mb} MB)")
            return
            
        try:
            data = json.loads(message)
            msg_type = data.get("type", FRAME_COMPLETE)

            if msg_type == CONTROL_RESPONSE:
                self.control_status.receive(data)
                return

            # Heartbeat messages (no request_id needed)
            if msg_type == FRAME_HEARTBEAT:
                self._handle_heartbeat(data)
                return

            if msg_type not in (FRAME_COMPLETE, FRAME_PROGRESS):
                # Includes the removed paging frames (payload_descriptor,
                # payload_chunk): never applied to a request.
                logger.warning("Dropping a %r frame: not part of the bridge protocol", msg_type)
                return

            request_id = data.get("id")
            wire_evidence = data.get("evaluationEvidence")
            terminal_unresolved = (wire_evidence is not None and
                (not isinstance(wire_evidence, dict) or wire_evidence.get("outstandingTransport") != []))

            if request_id:
                pending = self.registry.get_pending(request_id)
                if pending is None and msg_type == FRAME_COMPLETE:
                    # A repeated terminal frame can refine callback evidence
                    # after the first delivery failed. It never restores lost
                    # payload data or reruns the logical-job/export finalizer.
                    self._job_policy().on_uncorrelated_completion(data)
                    # Q5: a settled request's file is gone by design; acknowledge
                    # again without reading. Any other file completion (an earlier
                    # server process dispatched it) is quarantined, never applied.
                    if "fileHandoff" in data:
                        token = data.get("requestToken")
                        if not self.registry.was_completed(request_id, token):
                            self.handoff.quarantine_completion(data)
                        elif isinstance(token, str) and token:
                            # Settled, or a retired readiness probe whose late file was
                            # never read: nothing will read it, so it is not left behind.
                            FileReceiver({"fileName": handoff_file_name(token)}, self.handoff.results).discard()
                handoff_receiver = None
                if (msg_type == FRAME_COMPLETE and pending
                        and pending.request_token == data.get("requestToken")):
                    # Q5: the result is in the request's file, never in the frame.
                    handoff_receiver = pending.payload
                    try:
                        if not isinstance(handoff_receiver, FileReceiver):
                            raise PayloadError("C014", "no_file_handoff")
                        payload, integrity = handoff_receiver.finish(data)
                        data["result"] = payload
                        data["integrity"] = integrity
                        self._host_payload_session = integrity["descriptor"]["hostSession"]
                    except PayloadError as exc:
                        if isinstance(handoff_receiver, FileReceiver):
                            handoff_receiver.failure = exc
                        else:
                            handoff_receiver = None
                        data.update(exc.response({"jobId": data.get("jobId"),
                                                  "requestToken": data.get("requestToken")}
                                                 if handoff_receiver is None else handoff_receiver.expected))
                        data.pop("result", None)
                if msg_type == FRAME_PROGRESS and pending and pending.progress_queue is not None:
                    if pending.request_token == data.get("requestToken"):
                        try:
                            pending.progress_queue.put_nowait(data)
                        except asyncio.QueueFull:
                            pass  # Progress is advisory; never lose final completion.
                    return
                # Check if this is a streaming request
                if self.registry.is_streaming(request_id):
                    if msg_type == FRAME_PROGRESS:
                        # Push progress update to streaming queue
                        self.registry.push_update(request_id, data)
                        logger.debug(f"Progress update for streaming request {request_id}")
                    else:
                        # Final result - complete the streaming
                        self.registry.complete_streaming(request_id, data)
                        if handoff_receiver is not None:
                            self._release_handoff(handoff_receiver, data, True)
                        logger.debug(f"Streaming request {request_id} completed")
                else:
                    # Regular (non-streaming) request
                    accepted = (
                        self.registry.was_completed(request_id, data.get("requestToken"))
                        or self.registry.complete_request(request_id, data)
                    )
                    if handoff_receiver is not None:
                        # Q5 order: read and check (above), settle (complete_request),
                        # delete the file, then acknowledge (below).
                        self._release_handoff(handoff_receiver, data, accepted)
                    if accepted:
                        logger.debug(f"Request {request_id} completed")
                        self._job_policy().on_completion_accepted(request_id, data, msg_type, FRAME_COMPLETE)
                        if self._panel_active_request == request_id and not terminal_unresolved:
                            self._panel_busy = False
                            self._panel_active_request = None
                    else:
                        logger.debug(f"Received response for unknown/done request: {request_id}")
                        # A panel can reconnect to a fresh Python process with a
                        # completion retained from the process that dispatched
                        # it.  The result cannot be applied without that old
                        # registry entry, but receipt does prove the panel's
                        # host call has finished.  Discard it explicitly so the
                        # panel does not remain permanently admission-blocked.
                        if (msg_type == FRAME_COMPLETE and data.get("requestToken")
                                and pending is None and self.registry.pending_count == 0
                                and not terminal_unresolved
                                and self._panel_active_request in (None, request_id)):
                            self._panel_busy = False
                            self._panel_active_request = None
                    # ACK is receipt/discard confirmation, not acceptance as a
                    # result for a current request. Correlation by token lets a
                    # stale completion be released without settling a colliding
                    # current request ID.
                    if msg_type == FRAME_COMPLETE and data.get("requestToken"):
                        acknowledgement = {"type": FRAME_ACK, "requestToken": data["requestToken"]}
                        if type(data.get("evaluationRevision")) is int:
                            acknowledgement["evaluationRevision"] = data["evaluationRevision"]
                        await self.server.send(json.dumps(acknowledgement))
            else:
                logger.warning("Received message without ID")

        except json.JSONDecodeError as e:
            logger.error(f"Invalid JSON from CEP panel: {e}")

    def _release_handoff(self, receiver: FileReceiver, data: dict, settled: bool) -> None:
        """Delete a settled, verified result file; keep anything else for diagnosis."""
        if settled and receiver.failure is None:
            receiver.discard()
        elif "fileHandoff" in data:
            self.handoff.quarantine_completion(data, owned=True)
        else:
            receiver.discard()  # nothing was published; drop a stray temporary file

    def _thread_main(self):
        """Main function for the server thread."""
        self.loop = asyncio.new_event_loop()
        asyncio.set_event_loop(self.loop)

        try:
            # Run server on this loop
            self._server_task = self.loop.create_task(self.server.run(self._started))
            if self._stop_requested.is_set():
                self.loop.call_soon(self._signal_stop)
            self.loop.run_until_complete(self._server_task)
        except asyncio.CancelledError:
            pass  # Requested startup cancellation; run() owns socket cleanup.
        except Exception as e:
            logger.error(f"Server thread error: {e}")
            startup_failure = e is self.server._start_error
            if self.server._start_error is None:
                self.server._start_error = e
            if self.state != ConnectionState.SHUTTING_DOWN:
                self._transition(ConnectionState.ERROR, f"Server thread error: {e}")
            if not startup_failure:
                self._cleanup_error = e
        finally:
            # _transition to SHUTTING_DOWN handles cancel_all + unblocking _ready
            self._transition(ConnectionState.SHUTTING_DOWN, "Bridge shutting down")
            try:
                pending = asyncio.all_tasks(self.loop)
                for task in pending:
                    task.cancel()
                if pending:
                    results = self.loop.run_until_complete(asyncio.gather(*pending, return_exceptions=True))
                    for result in results:
                        if isinstance(result, Exception):
                            self._cleanup_error = result
                            logger.error("Bridge background task cleanup failed: %r", result)
                self.loop.run_until_complete(self.loop.shutdown_asyncgens())
            except Exception as exc:
                self._cleanup_error = exc
                logger.exception("Bridge task cleanup failed")
            finally:
                self.loop.close()
                self._started.set()

    def _signal_stop(self):
        """Run exactly once on the bridge loop, including during delayed bind."""
        if self._stop_signalled:
            return
        self._stop_signalled = True
        self.server.stop()
        if not self._started.is_set() and self._server_task:
            self._server_task.cancel()

    def start(self):
        """Start the WebSocket server in a background thread."""
        if self._thread and self._thread.is_alive():
            if self.is_running():
                return
            raise RuntimeError("Bridge is still stopping; restart through the owning MCP client")
        if self._thread is not None:
            raise RuntimeError("Bridge instances cannot be restarted; restart the MCP integration")

        self._transition(ConnectionState.CONNECTING, "Starting bridge")
        logger.info("Starting WebSocket bridge thread...")
        self._started.clear()
        self._ready.clear()
        self._thread = threading.Thread(target=self._thread_main, daemon=True, name="WebSocketBridge")
        self._thread.start()

        # Wait for server to start
        if not self._started.wait(timeout=BRIDGE_STARTUP_TIMEOUT):
            if self.server._start_error is None:
                self.server._start_error = TimeoutError(
                    f"WebSocket bridge startup timed out after {BRIDGE_STARTUP_TIMEOUT} seconds")
        elif self.server and self.server._start_error:
            err = self.server._start_error
            logger.error(f"WebSocket bridge failed to start: {err}")
        else:
            if (self._thread.is_alive() and self.state == ConnectionState.CONNECTING
                    and self._transition(ConnectionState.LISTENING, "Server started")):
                logger.info("WebSocket bridge thread started successfully")
                # Q5: this process now owns the port, so no other live server
                # can own a result file left in the handoff directory.
                try:
                    self.handoff.sweep()
                except OSError as exc:  # pragma: no cover - never block startup
                    logger.warning("Handoff sweep failed: %s", exc)
                self._ready.set()
                return
            self.server._start_error = RuntimeError("WebSocket bridge exited during startup")

        error = self.server._start_error
        try:
            self.stop()
        except Exception:
            logger.exception("Startup cleanup failed; bridge retained")
        raise error

    def wait_until_ready(self, timeout: float = 10.0) -> bool:
        """Wait until the bridge is ready to accept connections.
        
        Args:
            timeout: Maximum time to wait in seconds.
            
        Returns:
            True if ready, False if timeout expired.
        """
        return self._ready.wait(timeout=timeout) and self.is_running()

    def stop(self):
        """Stop the WebSocket server."""
        if self._thread is None:
            return
        self._stop_requested.set()
        if self._thread and self._thread.is_alive():
            self._transition(ConnectionState.SHUTTING_DOWN, "Stop requested")
            if self.loop:
                try:
                    self.loop.call_soon_threadsafe(self._signal_stop)
                except RuntimeError:
                    if not self.loop.is_closed():
                        raise
            self._thread.join(timeout=10.0)
            if self._thread.is_alive():
                raise TimeoutError("Bridge shutdown exceeded 10 seconds; instance retained")
        if self._cleanup_error:
            raise RuntimeError("Bridge cleanup failed; instance retained") from self._cleanup_error
        
        # SHUTTING_DOWN → DISCONNECTED (SHUTTING_DOWN set by _thread_main.finally)
        self._transition(ConnectionState.DISCONNECTED, "Bridge stopped")

    def is_running(self) -> bool:
        """Check if the bridge thread is alive and running."""
        return (self.state == ConnectionState.LISTENING
                and self._thread is not None and self._thread.is_alive())

    def is_connected(self) -> bool:
        """Check if Illustrator CEP panel is connected."""
        return self.server.is_connected()

    def get_connection_info(self) -> dict:
        """Get information about the current connection state.
        
        Returns:
            Dictionary with connection status, port, state, and client info.
        """
        # I14: Capture once to avoid TOCTOU between gate and return value
        connected = self.is_connected()
        client = self.server.client if connected else None
        client_info = None
        if client:
            client_info = {
                "remote_address": str(getattr(client, 'remote_address', 'unknown')),
            }
        
        return {
            "host": self.server.bound_host or self.server.host,
            "endpoint": self.server.endpoint,
            "requested_endpoint": f"ws://{self.server.host}:{self.server.port}",
            "bound_endpoint": self.server.endpoint if self.server.bound_port is not None else None,
            "startup_error": str(self.server._start_error) if self.server and self.server._start_error else None,
            "is_connected": connected,
            "port": self.server.bound_port if self.server.bound_port is not None else self.port,
            "state": self.state.value if hasattr(self.state, 'value') else str(self.state),
            "is_running": self.is_running(),
            "client_info": client_info
        }

    # ==================== Heartbeat ====================

    def _handle_heartbeat(self, data: dict) -> None:
        """Update panel health tracking from a heartbeat message."""
        self._last_heartbeat = time.time()
        self._file_capable = FILE_CAPABILITY in (data.get("capabilities") or [])
        self.control_status.supported = CONTROL_CAPABILITY in (data.get("capabilities") or [])
        self._panel_session = data.get("panelSession")
        self._execution_capable = (EXECUTION_CAPABILITY in (data.get("capabilities") or [])
                                   and self.control_status.supported and isinstance(self._panel_session, str)
                                   and 0 < len(self._panel_session) <= 256)
        self._panel_busy = data.get("busy", False)
        self._panel_active_request = data.get("activeRequestId")
        # When the panel first reported this request as running: how long it has been busy.
        mark = getattr(self, "_panel_busy_mark", None)
        if not self._panel_busy:
            self._panel_busy_mark = None
        elif mark is None or mark[0] != self._panel_active_request:
            self._panel_busy_mark = (self._panel_active_request, time.time())
        if not self._panel_busy:
            self._panel_idle.set()
        logger.debug(
            f"Heartbeat: busy={self._panel_busy}, "
            f"active={self._panel_active_request}, "
            f"uptime={data.get('uptimeMs', 0)}ms"
        )
        # E1: Start watchdog on first heartbeat if not already running
        if self._watchdog_task is None or self._watchdog_task.done():
            self._watchdog_task = self.loop.create_task(self._watchdog_loop())
            logger.debug("Panel watchdog started")

    def get_panel_health(self) -> dict:
        """Get panel health status based on heartbeats.

        Returns:
            Dictionary with:
            - last_heartbeat_ago_ms: ms since last heartbeat (None if never)
            - busy: whether panel reported busy
            - active_request_id: ID of script being executed (if busy)
            - stale: True if no heartbeat within watchdog_stale_threshold
        """
        if self._last_heartbeat == 0.0:
            return {
                "last_heartbeat_ago_ms": None,
                "busy": False,
                "active_request_id": None,
                "stale": True,
            }
        ago_ms = (time.time() - self._last_heartbeat) * 1000
        threshold_ms = config.watchdog_stale_threshold * 1000
        health = {
            "last_heartbeat_ago_ms": round(ago_ms),
            "busy": self._panel_busy,
            "active_request_id": self._panel_active_request,
            "stale": ago_ms > threshold_ms,
        }
        mark = getattr(self, "_panel_busy_mark", None)
        if self._panel_busy and mark is not None and mark[0] == self._panel_active_request:
            health["busy_for_s"] = round(time.time() - mark[1], 1)
        return health

    async def _watchdog_loop(self) -> None:
        """E1: Periodically check panel health and disconnect if stale.

        Fires _handle_disconnect if the panel has sent no heartbeat for
        longer than watchdog_stale_threshold AND there is no active request
        (to avoid killing long-running scripts).
        """
        interval = config.watchdog_interval
        while True:
            await asyncio.sleep(interval)
            if await self._watchdog_tick():
                break  # stop watchdog; will restart on next heartbeat

    async def _watchdog_tick(self) -> bool:
        """Single watchdog check iteration.

        Returns True if disconnect was triggered (caller should stop loop).
        Extracted for deterministic unit testing.
        """
        health = self.get_panel_health()
        if (
            health["stale"]
            and not health["busy"]
            and self.is_connected()
        ):
            ago_s = health["last_heartbeat_ago_ms"]
            if ago_s is not None:
                ago_s = round(ago_s / 1000, 1)
            logger.warning(
                f"PANEL_WATCHDOG_STALE: no heartbeat for {ago_s}s "
                f"(threshold={config.watchdog_stale_threshold}s) — "
                f"forcing disconnect"
            )
            # F4: Grab local ref before _handle_disconnect (which resets state)
            ws = self.server.client
            try:
                await self._handle_disconnect()
            except asyncio.CancelledError:
                pass
            # F4: Force-close the stale WebSocket so server.client is cleared
            if ws is not None:
                try:
                    await ws.close(1001, "stale heartbeat")
                except Exception:
                    pass
            return True
        return False

    # ==================== Dispatch ====================

    def _job_policy(self):
        """The job policy this bridge reports to, from the composition root by default.

        The bridge sends frames and correlates replies; what a reply means for
        a logical job is decided by the policy (execution/host_dispatch.py).
        """
        if self.policy is None:
            from illustrator_mcp.runtime import default_bridge_policy
            self.policy = default_bridge_policy()
        return self.policy

    def request_frame(self, *, request_id, script: str, request_token: str, job_id, generation: int,
                      command: Optional[CommandMetadata], command_info, trace_id: Optional[str],
                      streaming: bool, evidence: bool) -> str:
        """Serialize one request and arm the file receiver its result arrives through (Q5).

        The job policy dispatches only to a panel that negotiated file handoff.
        """
        from illustrator_mcp.libraries import inject_libraries
        message_data: Dict[str, Any] = {"id": request_id, "script": script,
                                       "requestToken": request_token,
                                       "jobId": job_id, "connectionGeneration": generation}
        if evidence:
            message_data["executionEvidenceVersion"] = 1
        budget = command.params.get("effectsBudget") if command else None
        if isinstance(budget, int) and budget > 0:
            message_data["effects"] = {"budget": budget}  # Q6: host snapshots around the script
            tag = command.params.get("effectsTag")
            if isinstance(tag, int) and tag > 0:
                message_data["effects"]["tag"] = tag  # and tags the items it saw created
            rows = command.params.get("effectsRows")
            if isinstance(rows, int) and rows > 0:
                message_data["effects"]["rows"] = rows  # I3b (experimental): describe the changed items
        # The host publishes the result as a request-owned file.
        expected = {"jobId": job_id, "requestId": request_id, "requestToken": request_token,
                    "sessionId": self._payload_session, "hostSession": self._host_payload_session,
                    "documentId": (command.params.get("transportDocumentId") if command else None),
                    "fileName": handoff_file_name(request_token)}
        receiver = self.handoff.receiver(expected)
        pending = self.registry.get_pending(request_id)
        if pending is not None:
            pending.payload = receiver
        message_data["transport"] = {
            "handoff": FILE_VERSION, "sessionId": expected["sessionId"],
            "hostSession": expected["hostSession"], "expectedDocumentId": expected["documentId"],
            "handoffDir": str(receiver.directory), "fileName": expected["fileName"],
            "bindingPrelude": inject_libraries("", ["doc_session"]),
        }
        if streaming:
            message_data["streaming"] = True
        if command_info:
            message_data["command"] = command_info
        if trace_id:
            message_data["trace_id"] = trace_id
        return json.dumps(message_data)

    async def execute_script_async(
        self,
        script: str,
        timeout: float = 30.0,
        command: Optional[CommandMetadata] = None,
        trace_id: Optional[str] = None,
        _progress_queue: Optional[asyncio.Queue] = None,
        _request_token: Optional[str] = None,
        _on_correlated_result=None,
    ) -> ExecutionResponse:
        """Execute a script in Illustrator (async version).

        Admission, job binding and settlement are the job policy's
        (``execution/host_dispatch.py``); this bridge provides the frame, the
        correlated future and the send.

        Args:
            script: JavaScript code to execute
            timeout: Execution timeout in seconds
            command: Optional CommandMetadata for context
            trace_id: Optional trace ID for request correlation

        Returns:
            ExecutionResponse with result or error
        """
        return await self._job_policy().dispatch(
            self, script, timeout=timeout, command=command, trace_id=trace_id,
            progress_queue=_progress_queue, request_token=_request_token,
            on_correlated_result=_on_correlated_result)

    async def execute_script_streaming(
        self, 
        script: str, 
        timeout: float = 300.0,
        command: Optional[CommandMetadata] = None,
        trace_id: Optional[str] = None
    ):
        """
        Execute a script with streaming progress updates.
        
        Use this for long-running operations that emit progress events.
        The script must send progress messages via the CEP panel.
        
        Args:
            script: JavaScript code to execute
            timeout: Client wait deadline for the host request. The evaluation
                remains registered if this deadline expires.
            command: Optional CommandMetadata for context
            trace_id: Optional trace ID for request correlation
            
        Yields:
            Progress updates and final result as dictionaries.
            Each update has a "type" field: "progress" or "complete".
        """
        # Streaming shares the same shielded dispatch and completion lifetime.
        # Cancelling its consumer never cancels the host evaluation.
        queue = asyncio.Queue(maxsize=1000)
        task = asyncio.create_task(self.execute_script_async(
            script, timeout, command, trace_id, _progress_queue=queue))
        update_task = None
        try:
            while not task.done():
                update_task = asyncio.create_task(queue.get())
                done, _ = await asyncio.wait((task, update_task),
                                            return_when=asyncio.FIRST_COMPLETED)
                if update_task in done:
                    yield update_task.result()
                else:
                    update_task.cancel()
                await asyncio.gather(update_task, return_exceptions=True)
                update_task = None
            while not queue.empty():
                yield queue.get_nowait()
            response = await task
            yield dict(response, type=FRAME_COMPLETE)
        finally:
            if update_task is not None:
                update_task.cancel()
                await asyncio.gather(update_task, return_exceptions=True)
            if not task.done():
                task.cancel()
            await asyncio.gather(task, return_exceptions=True)


# NOTE: Use get_runtime().get_bridge() directly.
# Standalone get_bridge() was removed to eliminate duplicate accessor paths.


def get_server():
    """Get the WebSocket server from the bridge."""
    from illustrator_mcp.runtime import get_runtime
    bridge = get_runtime().get_bridge()
    return bridge.server

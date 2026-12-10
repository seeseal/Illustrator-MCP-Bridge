"""
WebSocket server for Illustrator CEP bridge.
"""

import asyncio
import threading
import json
import logging
import websockets
from websockets.server import WebSocketServerProtocol
from typing import Optional, Callable, Awaitable

from illustrator_mcp.config import config
from illustrator_mcp.bridge import panel_token

logger = logging.getLogger(__name__)


class WebSocketServer:
    """
    Manages the WebSocket server and client connection.
    Does not handle request logic, only transport.
    """
    
    def __init__(self, port: int, on_message: Callable[[str], Awaitable[None]],
                 on_disconnect: Optional[Callable[[], Awaitable[None]]] = None):
        self.port = port
        self.host = config.ws_host
        self.bound_host: Optional[str] = None
        self.bound_port: Optional[int] = None
        self.on_message = on_message
        self.on_disconnect = on_disconnect
        self.client: Optional[WebSocketServerProtocol] = None
        self.server = None
        self._shutdown_event: Optional[asyncio.Event] = None
        self._start_error: Optional[Exception] = None
        # Per-session panel secret (bridge/panel_token.py); None when PANEL_TOKEN=off.
        self.token: Optional[str] = None
        self._token_port: Optional[int] = None
        
    async def run(self, started_event: Optional[threading.Event] = None):
        """Run the WebSocket server."""
        self._shutdown_event = asyncio.Event()
        self.token = panel_token.new_token() if config.panel_token == "required" else None
        
        try:
            # F20: pass the CONFIGURED message limit to the transport.
            #
            # These flags were previously omitted, so websockets applied its
            # own 1 MiB default while the application believed the limit was
            # config.max_message_size_mb (10 MB). A response over 1 MiB was
            # therefore not rejected by the application check in
            # websocket_bridge._handle_message — the library closed the
            # connection first, which surfaces as an abrupt
            # "CEP panel is not connected" on the NEXT call rather than as an
            # error about the oversized message. Worth keeping in proportion:
            # the injected library prelude for execute_task is already ~509 KB,
            # so half the old default was spent before a script did anything.
            max_size = config.max_message_size_mb * 1024 * 1024
            self.server = await websockets.serve(
                self._handle_client,
                self.host,
                self.port,
                ping_interval=30,
                ping_timeout=10,
                max_size=max_size,
                # Do not let the library buffer more than one oversized frame
                # before the handler sees it.
                max_queue=32,
                close_timeout=2,
                # Q3: refuse browser pages and foreign hosts before the handshake.
                process_request=self._check_handshake,
                # The panel offers its token as a subprotocol; Chromium drops a connection
                # whose offered subprotocol is not echoed, so the server selects it.
                select_subprotocol=self._select_subprotocol,
            )
            address = self.server.sockets[0].getsockname()
            self.bound_host, self.bound_port = address[0], address[1]
            if self.token is not None:
                path = panel_token.write_token(self.bound_port, self.token)
                self._token_port = self.bound_port
                logger.info("Panel token written to %s", path)
            logger.info(
                "WebSocket max message size: %d MB", config.max_message_size_mb
            )
            
            logger.info(f"="*50)
            logger.info(f"WebSocket bridge STARTED at {self.endpoint}")
            logger.info(f"CEP panel should connect to: {self.endpoint}")
            logger.info(f"="*50)
            
            if started_event:
                started_event.set()

            # Keep server running until shutdown event
            await self._shutdown_event.wait()
            
        except OSError as e:
            self._start_error = e
            if started_event:
                started_event.set()
            # Publish failure immediately; stop() still joins this thread so
            # bounded diagnostic evidence is emitted before process exit.
            from illustrator_mcp.startup_diagnostics import log_bind_failure
            log_bind_failure(e, self.host, self.port)
            raise
        except Exception as e:
            logger.error(f"WebSocket server error: {e}")
            self._start_error = e
            if started_event:
                started_event.set()
            raise
        finally:
            # Cancellation and startup errors take the same socket cleanup path.
            try:
                if self.server is not None:
                    self.server.close()
                    await self.server.wait_closed()
            finally:
                panel_token.remove_token(self._token_port, self.token)
                self._token_port = None
                # A completed listener lifetime must not advertise an old bind.
                self.bound_host = None
                self.bound_port = None

    def _check_handshake(self, connection, request):
        """Origin and Host validation for the panel socket (Q3, checkpoint C3).

        Measured on Illustrator 30.8.2 / CEP 12.1.1 (docs/evidence/
        q3-panel-origin-20261113.json): the panel sends ``Origin: file://`` and
        ``Host: 127.0.0.1:<port>``. A web page sends its own origin and a local
        file in an ordinary browser sends ``null``, so only the configured panel
        origins (``PANEL_ORIGINS``, default ``file://``) or no Origin at all (a
        non-browser client, such as the tests and live harness) are accepted,
        and Host must name loopback. A refusal is HTTP 403 before any frame.
        """
        from http import HTTPStatus
        headers = request.headers
        hosts, origins = headers.get_all("Host"), headers.get_all("Origin")
        host = hosts[0].rsplit(":", 1)[0].strip("[]").lower() if len(hosts) == 1 else None
        if host not in ("127.0.0.1", "localhost"):
            logger.warning("Panel connection refused: Host %r is not one loopback address", hosts)
            return connection.respond(HTTPStatus.FORBIDDEN, "Host must be the loopback bridge address\n")
        if len(origins) > 1 or (origins and origins[0] not in config.panel_origin_set):
            logger.warning("Panel connection refused: Origin %r is not a CEP panel origin", origins)
            return connection.respond(HTTPStatus.FORBIDDEN, "Origin not allowed\n")
        if self.token is not None:
            offered = panel_token.offered_token(
                panel_token.header_protocols(headers.get_all("Sec-WebSocket-Protocol")))
            if not panel_token.matches(offered, self.token):
                logger.warning("Panel connection refused: missing or wrong panel token")
                return connection.respond(HTTPStatus.UNAUTHORIZED,
                    "Panel token missing or wrong. Reload the panel after the MCP server starts.\n")
        return None

    def _select_subprotocol(self, connection, subprotocols):
        """Echo the token protocol the handshake check already accepted."""
        for protocol in subprotocols:
            if protocol.startswith(panel_token.PROTOCOL_PREFIX):
                return protocol
        return None

    async def _handle_client(self, websocket: WebSocketServerProtocol):
        """Handle a connected client."""
        # Reject if there is already an active connection
        if self.client is not None and self.is_connected():
            logger.warning(
                "Connection rejected: Another panel is already connected."
            )
            await websocket.close(
                4001,
                "Another panel is already connected to this bridge. "
                "Release it before retrying."
            )
            return

        # Clean up zombie connections (disconnected but not yet cleaned)
        if self.client is not None:
            logger.info("Cleaning up stale connection")
            try:
                await self.client.close(1000, "Stale connection cleanup")
            except Exception:
                pass
            self.client = None

        logger.info("Illustrator CEP panel connected")
        self.client = websocket

        try:
            async for message in websocket:
                await self.on_message(message)

        except websockets.exceptions.ConnectionClosed:
            logger.info("Illustrator CEP panel disconnected")
        finally:
            if self.client == websocket:
                self.client = None
                if self.on_disconnect:
                    try:
                        await self.on_disconnect()
                    except Exception as e:
                        logger.error(f"on_disconnect callback error: {e}")

    async def send(self, message: str):
        """Send message to connected client."""
        ws = self.client  # snapshot to avoid TOCTOU race
        if ws is None:
            raise ConnectionError("No client connected")
        if not self.is_connected():
            self.client = None
            raise ConnectionError("Client connection is closed")
        await ws.send(message)

    @property
    def endpoint(self) -> str:
        """Actual address while listening, otherwise the requested address."""
        return f"ws://{self.bound_host or self.host}:{self.bound_port if self.bound_port is not None else self.port}"

    def stop(self):
        """Signal shutdown."""
        # This must be called from the loop thread or via call_soon_threadsafe
        if self._shutdown_event:
            self._shutdown_event.set()

    def is_connected(self) -> bool:
        """Check if client is connected."""
        if self.client is None:
            return False
        try:
            # websockets 16+: use state enum (client.open is deprecated)
            if hasattr(self.client, 'state'):
                from websockets.protocol import State
                return self.client.state == State.OPEN
            # Fallback for older websockets versions
            if hasattr(self.client, 'open'):
                return self.client.open
            if hasattr(self.client, 'closed'):
                return not self.client.closed
            return False  # Safe default: assume disconnected if unknown
        except Exception:
            return False

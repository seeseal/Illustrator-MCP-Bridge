"""CEP implementation of the host gateway (P7).

This module, :mod:`illustrator_mcp.websocket_bridge` and the
:mod:`illustrator_mcp.bridge` package are the CEP layer. Nothing else in the
package imports the bridge; ``tests/test_host_gateway.py`` enforces that.

The gateway is given two accessors instead of a bridge object. ``get_bridge``
may start the listener (it is what the execution path uses); ``peek_bridge``
never does (it is what status reporting uses, which must not start or
reconnect anything as a side effect).
"""
from __future__ import annotations

import asyncio
from typing import Any, Callable, Dict, Optional

from illustrator_mcp.config import config
from illustrator_mcp.connection_helpers import check_connection_or_error
from illustrator_mcp.types import CommandMetadata, ExecutionResponse


def create_bridge():
    """Construct the WebSocket bridge, not yet started. The only place one is constructed.

    The caller keeps the object before starting it, so a listener that fails
    to bind is still held and reported instead of being rebuilt on each call.
    """
    from illustrator_mcp.websocket_bridge import WebSocketBridge
    return WebSocketBridge()


def connection_state_name(state: Any) -> str:
    """Display name of a bridge connection state value."""
    from illustrator_mcp.websocket_bridge import ConnectionState
    try:
        return ConnectionState(state).name
    except (ValueError, TypeError):
        return str(state)


class CepHostGateway:
    """Host gateway over the CEP panel's WebSocket connection."""

    def __init__(self, get_bridge: Callable[[], Any], peek_bridge: Optional[Callable[[], Any]] = None):
        self._get_bridge = get_bridge
        self._peek_bridge = peek_bridge or get_bridge

    # -- evaluation --------------------------------------------------------
    async def evaluate(self, script: str, *, timeout: float,
                       command: Optional[CommandMetadata] = None,
                       trace_id: Optional[str] = None,
                       request_token: Optional[str] = None,
                       on_correlated_result: Optional[Callable[[Any, Any], None]] = None,
                       ) -> ExecutionResponse:
        """Hand the script to the bridge's own event loop and await its reply.

        The bridge runs on a background thread with its own loop; the reply is
        brought back to the caller's loop. Timeouts and connection errors
        propagate as exceptions for the host-call layer to classify.
        """
        bridge = self._get_bridge()
        observation = ({"_request_token": request_token, "_on_correlated_result": on_correlated_result}
                       if request_token is not None else {})
        future = asyncio.run_coroutine_threadsafe(
            bridge.execute_script_async(script=script, timeout=timeout, command=command,
                                        trace_id=trace_id, **observation),
            bridge.loop)
        return await asyncio.wrap_future(future)

    async def capture(self, script: str, *, timeout: float,
                      command: Optional[CommandMetadata] = None) -> ExecutionResponse:
        # CEP has no capture call of its own: the script exports the region.
        return await self.evaluate(script, timeout=timeout, command=command)

    # -- connection --------------------------------------------------------
    def started(self) -> bool:
        return self._peek_bridge() is not None

    def is_connected(self) -> bool:
        bridge = self._peek_bridge()
        return bool(bridge is not None and bridge.is_connected())

    def connection_error(self, context: str = "") -> Optional[ExecutionResponse]:
        connected, error = check_connection_or_error(self._get_bridge, config.ws_port, context)
        return None if connected else error

    def session(self) -> Optional[Dict[str, Any]]:
        bridge = self._peek_bridge()
        if bridge is None:
            return None
        info = dict(bridge.get_connection_info())
        info["state"] = connection_state_name(info.get("state"))
        return info

    def capabilities(self) -> Dict[str, Any]:
        bridge = self._peek_bridge()
        if bridge is None:
            return {}
        return {"fileHandoff": bool(getattr(bridge, "_file_capable", False)),
                "executionEvidence": bool(getattr(bridge, "_execution_capable", False)),
                "controlStatus": getattr(bridge, "control_status", None) is not None,
                "transport": "cep-websocket"}

    def result_quarantine(self) -> Optional[Dict[str, Any]]:
        bridge = self._peek_bridge()
        store = getattr(bridge, "handoff", None) if bridge is not None else None
        if store is None:
            return None
        status = store.status()
        return status if status["count"] or status["unreconciledWithoutFile"] else None

    def liveness(self) -> Dict[str, Any]:
        bridge = self._peek_bridge()
        if bridge is None:
            return {}
        return bridge.get_panel_health()

    def pending_requests(self) -> int:
        bridge = self._peek_bridge()
        return bridge.registry.pending_count if bridge is not None else 0

    async def control_status(self) -> Any:
        from illustrator_mcp.bridge import control_status
        return await control_status.inspect_panel(self._peek_bridge())


def quarantine_command(args) -> int:
    """``illustrator-mcp quarantine``: the bridge's command, reached through this layer."""
    from illustrator_mcp.bridge import quarantine
    return quarantine.main(args)

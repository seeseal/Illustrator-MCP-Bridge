"""
Connection check and error helpers for Illustrator MCP.

This module provides standardized connection error responses and
connection-checking logic. It depends only on types.py.

Uses dependency injection (bridge_accessor callable) instead of
importing runtime, keeping this layer free of upward dependencies.
"""

import logging
from typing import Callable, Optional, Tuple

from illustrator_mcp.types import ExecutionResponse
from illustrator_mcp.errors import ErrorCode, format_code

logger = logging.getLogger(__name__)


# ── Recovery steps, named once ─────────────────────────────────────
# Both the connection error raised mid-call and the status tool's report hand
# the caller the same instructions. They were previously only in the error
# string below, which meant the status tool would have had to restate them and
# they would have drifted apart.

SERVER_RECOVERY_STEPS: Tuple[str, ...] = (
    "The local WebSocket server is not running in this process.",
    "Check the owning MCP client's server logs for the startup identity and bind error.",
    "Release the integration through its owning client, then reconnect the destination "
    "client. Retrying a tool does not restart a failed bridge.",
)

PANEL_RECOVERY_STEPS: Tuple[str, ...] = (
    "Open Adobe Illustrator if it is not running",
    "Window > Extensions > MCP Control",
    "Click 'Connect' in the panel",
)

#: From this long on one request, a busy panel is described as possibly blocked.
BUSY_HINT_AFTER_S = 60.0


def busy_hint(health: dict) -> "str | None":
    """What a long-busy panel may mean and what can be done, or None while it is unremarkable.

    The server cannot tell a long native call from a dialog waiting in Illustrator, and it cannot
    cancel either; the text says so instead of suggesting a longer timeout or a retry.
    """
    seconds = health.get("busy_for_s") if isinstance(health, dict) else None
    if not health or not health.get("busy") or not isinstance(seconds, (int, float)) or seconds < BUSY_HINT_AFTER_S:
        return None
    return (f"Illustrator has been running request {health.get('active_request_id')} for {seconds:.0f} s. "
            "Either one long native call is still running (for example, item-by-item duplication "
            "into another document) or a dialog is waiting in Illustrator. Nothing can cancel it "
            "from here, and resending the job is unsafe. Ask the user to look at the Illustrator "
            "window and dismiss any dialog. If Illustrator does not respond: save what can be "
            "saved, restart Illustrator, reopen Window > Extensions > MCP Control, then call "
            "illustrator_connection_status (docs/P0_HOST_LIFETIME.md, manual recovery).")


#: For a connected panel that does not advertise ``file-handoff-v1`` (panels
#: before 1.0.3): results arrive only by file handoff since paging was removed.
PANEL_UPDATE_STEPS: Tuple[str, ...] = (
    "Install the current panel: run `python install_cep.py` in the Illustrator_MCP folder",
    "Once no job is running, close and reopen Window > Extensions > MCP Control in Illustrator",
    "Call illustrator_connection_status to confirm the panel is connected",
)

ILLUSTRATOR_RECOVERY_STEPS: Tuple[str, ...] = (
    "The panel is connected but Illustrator did not answer.",
    "Check whether Illustrator is busy with a modal dialog and dismiss it.",
    "If it is unresponsive, restart Illustrator and reconnect the panel.",
)


def create_connection_error(port: int, context: str = "", *, endpoint: Optional[str] = None) -> ExecutionResponse:
    """
    Create a standardized connection error response with actionable suggestions.
    
    Args:
        port: The WebSocket port number.
        context: Optional context string (e.g., command type).
        endpoint: Resolved bridge URL when known; otherwise report only the port.
        
    Returns:
        ExecutionResponse with error message and quick fixes.
    """
    ctx = f" ({context})" if context else ""
    return {
        "error": format_code(ErrorCode.C_DISCONNECTED,
            f"CEP panel is not connected{ctx}.\n\n"
            "Quick Fixes:\n"
            + "".join(f"{i}. {step}\n"
                      for i, step in enumerate(PANEL_RECOVERY_STEPS, start=1))
            + "\n"
            f"(Bridge endpoint: {endpoint or ('configured port ' + str(port))})\n"
            "Call illustrator_connection_status for a full report.")
    }


def create_panel_outdated_error() -> ExecutionResponse:
    """Refusal for a panel without ``file-handoff-v1``: nothing was sent to Illustrator."""
    return {
        "error": format_code(ErrorCode.C_PROTOCOL,
            "The connected MCP Control panel is too old for this server: it does not offer "
            "file handoff (file-handoff-v1), the only way results are returned. "
            "Nothing was sent to Illustrator.\n\n"
            "Quick Fixes:\n"
            + "".join(f"{i}. {step}\n" for i, step in enumerate(PANEL_UPDATE_STEPS, start=1))),
        "execution": "failed",
        "dispatched": False,
    }


def create_duplicate_connection_error(port: int, *, endpoint: Optional[str] = None) -> ExecutionResponse:
    """
    Create a standardized error for duplicate connection attempts.
    
    Args:
        port: The WebSocket port number.
        endpoint: Resolved bridge URL when known; otherwise report only the port.
        
    Returns:
        ExecutionResponse with error message and quick fixes.
    """
    return {
        "error": format_code(ErrorCode.C_BRIDGE_ERROR,
            f"Another panel connection occupies the bridge at {endpoint or ('configured port ' + str(port))}.\n\n"
            "Quick Fixes:\n"
            "1. Release the existing panel connection, then retry\n"
            "2. Use illustrator_connection_status to inspect the bridge\n"
            "3. Check server logs for connection details")
    }


def check_connection_or_error(
    bridge_accessor: Callable,
    port: int,
    context: str = "",
) -> Tuple[bool, Optional[ExecutionResponse]]:
    """
    Check bridge connection and return error response if disconnected.
    
    Uses dependency injection: callers supply a bridge_accessor callable
    (e.g., ``_get_bridge``) instead of this module importing runtime.
    
    Args:
        bridge_accessor: Callable that returns the WebSocketBridge instance.
        port: The WebSocket port number.
        context: Optional context string for error message.
        
    Returns:
        Tuple of (is_connected, error_response_or_none).
        If connected: (True, None)
        If disconnected: (False, ExecutionResponse with error)
    """
    try:
        bridge = bridge_accessor()
    except Exception as e:
        logger.warning(f"Bridge accessor failed: {e}")
        return False, create_connection_error(port, context)

    info = bridge.get_connection_info()
    if isinstance(info, dict) and info.get("startup_error"):
        endpoint = str(info.get("host", "localhost")) + ":" + str(info.get("port", port))
        return False, {"error": format_code(ErrorCode.C_BRIDGE_ERROR,
            "Listener startup failed at " + endpoint + ": " + str(info["startup_error"]) +
            ". Another process may own the endpoint. Call illustrator_connection_status for details.")}
    if not bridge.is_connected():
        endpoint = info.get('endpoint') if isinstance(info, dict) else None
        return False, create_connection_error(port, context, endpoint=endpoint)
    
    return True, None

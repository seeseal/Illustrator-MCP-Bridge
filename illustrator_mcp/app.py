"""
Application composition for Illustrator MCP.

Owns the FastMCP singleton and server lifespan wiring.
This is the only module that constructs the MCP application instance.
"""

import logging
import sys
from contextlib import asynccontextmanager
from typing import AsyncIterator, Dict, Any

from mcp.server.fastmcp import FastMCP

logger = logging.getLogger(__name__)


@asynccontextmanager
async def server_lifespan(server: FastMCP) -> AsyncIterator[Dict[str, Any]]:
    """
    Manage MCP server startup and shutdown lifecycle.

    This ensures the WebSocket bridge is properly started before
    any tools are called, and cleanly shut down when the server stops.
    """
    from illustrator_mcp.runtime import get_runtime

    runtime = get_runtime()
    if getattr(runtime, "service_owned", False) is True:
        # Shared service (Q3): the SDK runs this lifespan once per attached MCP
        # session, in the task that serves that session. The service started the
        # bridge and stops it on exit; one client session ending must not.
        # The session's own client session is made current here, so every call
        # on it (handled in tasks started from this one) runs as that client,
        # and its end is known.
        from illustrator_mcp.execution.client_session import attach_client
        with attach_client(runtime):
            yield {}
        return

    logger.info("=" * 60)
    logger.info("Adobe Illustrator MCP Server - LIFESPAN STARTUP")
    logger.info("=" * 60)
    
    bridge = None
    try:
        # Start the WebSocket bridge via runtime
        logger.info("Starting WebSocket bridge...")
        bridge = get_runtime().get_bridge()
        
        # Verify bridge started successfully
        if bridge.is_running():
            logger.info("WebSocket bridge started at %s", bridge.server.endpoint)
            logger.info("  CEP panel should connect to: %s", bridge.server.endpoint)
        else:
            error = RuntimeError("WebSocket bridge is not listening")
            if bridge.server._start_error is not None:
                raise error from bridge.server._start_error
            raise error
        
        # Dynamic tool count
        try:
            tools = await server.list_tools()
            tool_count = len(tools)
            msg = f"{tool_count} tools registered"
        except Exception:
            msg = "tools registered"

        logger.info("")
        logger.info(f"MCP server ready ({msg})")
        logger.info("=" * 60)
        
        # Yield empty context - bridge is accessed via get_runtime().get_bridge()
        yield {}
        
    finally:
        primary_error = sys.exc_info()[1]
        # Clean up on shutdown
        logger.info("=" * 60)
        logger.info("Adobe Illustrator MCP Server - LIFESPAN SHUTDOWN")
        logger.info("=" * 60)
        
        # Use runtime.shutdown() for full cleanup (bridge + proxy)
        try:
            from illustrator_mcp.runtime import get_runtime
            get_runtime().shutdown()
            logger.info("Runtime shutdown complete (bridge + proxy)")
        except Exception as e:
            logger.error(f"Error during runtime shutdown: {e}")
            if primary_error is None:
                raise
            # Preserve the startup/request exception; runtime retains the bridge.
            logger.exception("Cleanup also failed while handling %r", primary_error)
        else:
            logger.info("Server shutdown complete")


class IllustratorFastMCP(FastMCP):
    """FastMCP that applies editing ownership in the shared service.

    Each attached MCP session runs as its own client session (set by the
    per-session lifespan). Before a call is dispatched, editing ownership and
    the busy rule decide whether it may run (execution/editing.py). A refusal
    is an ordinary failed result and nothing reaches the host. Embedded (one
    client, stdio) nothing changes.
    """

    async def call_tool(self, name, arguments):
        # File roots and editing admission run in the service entry point (Q9.2).
        from illustrator_mcp.invoke import invoke
        from illustrator_mcp.results import ToolOutcome
        from illustrator_mcp.mcp_result import for_the_wire
        outcome = await invoke(name, arguments, dispatch=super().call_tool)
        if isinstance(outcome, ToolOutcome):
            # A refusal before dispatch: presented like every other reply (I2), compact unless
            # the caller asked for detail='full'.
            from illustrator_mcp.mcp_result import to_call_result
            from illustrator_mcp.presentation import present
            params = (arguments or {}).get("params") if isinstance(arguments, dict) else None
            detail = params.get("detail") if isinstance(params, dict) else None
            return for_the_wire(present(to_call_result(outcome), detail if isinstance(detail, str) else None))
        # I0: the last step before the client; nothing inside the server sees this form.
        return for_the_wire(outcome)


# Create MCP server with lifespan management
from illustrator_mcp.public_surface import SERVER_INSTRUCTIONS  # noqa: E402

mcp = IllustratorFastMCP(
    "illustrator_mcp",
    lifespan=server_lifespan,
    instructions=SERVER_INSTRUCTIONS,  # I4: cross-tool rules, shown where clients show them
)

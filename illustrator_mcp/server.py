#!/usr/bin/env python3
"""
Adobe Illustrator MCP Server.

This server provides tools to interact with Adobe Illustrator via the
Model Context Protocol, enabling AI assistants to control Illustrator
using natural language.

Architecture (SIMPLIFIED - Single Process!):
- MCP server runs as main process (stdio transport for Claude Code)
- Integrated loopback WebSocket server (configurable port, default 8081) for CEP
- NO separate Node.js proxy server needed!

How it works:
1. Claude Code connects to this server via stdio
2. CEP panel in Illustrator connects to its configured WebSocket endpoint
3. MCP tools send scripts through the WebSocket bridge to Illustrator

Lifecycle:
- WebSocket bridge starts via lifespan management (see shared.py)
- Bridge is automatically shut down when server stops

SCRIPTING FIRST ARCHITECTURE:
Following the blender-mcp pattern, this server exposes a minimal toolset.
Most Illustrator operations should be done via the illustrator_execute_script tool.

Core tools (~15 total):
- execute: Run any ExtendScript code (PRIMARY tool)
- documents: Create, open, save, export, import, undo/redo
- context: Get document structure, selection info, app info
"""

import logging
from illustrator_mcp.log_config import configure_logging

# Configure logging
configure_logging()
logger = logging.getLogger(__name__)

# Import the shared mcp instance (includes lifespan management)
from illustrator_mcp.shared import mcp

# Import tool registration function
from illustrator_mcp.tools import register_tools

# Register tools explicitly
# Only essential tools are enabled - use execute_script for everything else
register_tools(mcp)


def main(argv=None):
    """Entry point.

    ``illustrator-mcp``          stdio: attach to a running service, else start the service and attach
                                 (with START_MODE=embedded: else run embedded)
    ``illustrator-mcp --embedded``  stdio: run embedded, whatever is running or set
    ``illustrator-mcp serve``    run the shared service (Q3), until ``stop``
    ``illustrator-mcp stop``     stop the service; refused while a job is active or unresolved
    ``illustrator-mcp status``   print the running service's status
    ``illustrator-mcp release``  release editing ownership (refused while the owner has open work)
    ``illustrator-mcp doctor``   report what is installed and running, and the next step (changes nothing)
    ``illustrator-mcp quarantine``  list quarantined result files; ``clear --older-than 24h`` or
                                 ``clear --all`` removes them (nothing is removed by default)
    """
    import sys
    args = list(sys.argv[1:] if argv is None else argv)
    command = args[0] if args else None
    if command == "doctor":
        from illustrator_mcp import doctor
        raise SystemExit(doctor.main(args[1:]))
    if command == "quarantine":
        from illustrator_mcp.host.cep import quarantine_command
        raise SystemExit(quarantine_command(args[1:]))
    if command in ("serve", "stop", "status", "release"):
        from illustrator_mcp import service
        if command == "serve":
            port = int(args[args.index("--port") + 1]) if "--port" in args else None
            # Optional, repeatable file roots for typed tools (Q3).
            from illustrator_mcp import file_roots
            values = lambda flag: [args[i + 1] for i, a in enumerate(args[:-1]) if a == flag]  # noqa: E731
            if "--read-root" in args or "--write-root" in args:
                file_roots.configure(values("--read-root"), values("--write-root"))
            # --auto-started is passed by the stdio command (autostart.py), not by users.
            raise SystemExit(service.serve(port, auto_started="--auto-started" in args))
        actions = {"stop": service.stop, "status": service.status, "release": service.release}
        raise SystemExit(actions[command]())
    if command not in (None, "--embedded"):
        raise SystemExit(f"Unknown command {command!r}; use serve, stop, status, release, doctor, "
                         "quarantine or no argument")
    if command is None:
        from illustrator_mcp import service
        found = service.discover()
        if not found:
            from illustrator_mcp.config import config
            if config.start_mode == "auto-service":
                # Start the shared service and relay to it. A failure is an error, never a
                # silent fall back to embedded (two clients would compete for the bridge port).
                from illustrator_mcp import autostart
                try:
                    found = autostart.ensure_service()
                except service.ServiceError as exc:
                    raise SystemExit(f"ERROR: {exc}")
        if found:
            from illustrator_mcp import relay
            relay.run(found)
            return
    from illustrator_mcp.startup_diagnostics import log_startup_identity
    log_startup_identity()
    logger.info("Starting Adobe Illustrator MCP Server...")
    logger.info("(WebSocket bridge will start via lifespan management)")
    logger.info("")
    
    # Run the MCP server (lifespan handles bridge startup/shutdown)
    mcp.run()


if __name__ == "__main__":
    main()

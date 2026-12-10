"""
Tool module imports for illustrator_mcp.

SCRIPTING FIRST ARCHITECTURE:
This MCP uses a minimal toolset following the blender-mcp pattern.
Most operations should be done via illustrator_execute_script.

Consolidated tool inventory (15 registered; 14 listed by default):
- execute_script: Run any ExtendScript code
- execute_task: Structured task protocol operations. Deprecated as an MCP tool
  and not listed unless ILLUSTRATOR_MCP_ENABLE_EXECUTE_TASK=1 (see
  public_surface.py). The implementation and its typed Python entry points stay.
- job_status: Reconcile retained structured-job outcomes without replay
- observe: Coordinated preview, context, annotation map, and exact handles
- document: Create/open/save/close documents (unified)
- export_document: Multi-format export
- history: Undo/redo/checkpoints
- place_file: Place external files
- set_reference: Reference image overlay
- get_document: Document structure + app info (scope param)
- query_items: Declarative item queries
- preflight_check: Validation checks
- path_boolean: Boolean path operations
- path_import_svg: SVG path data import
- connection_status: Which link in the chain to Illustrator is broken
"""

# Authoritative list of expected tool names (single source of truth).
# Registry snapshot test imports this to prevent drift.
EXPECTED_TOOL_NAMES = {
    "illustrator_execute_script",
    "illustrator_execute_task",
    "illustrator_job_status",
    "illustrator_observe",
    "illustrator_document",
    "illustrator_export_document",
    "illustrator_history",
    "illustrator_place_file",
    "illustrator_set_reference",
    "illustrator_get_document",
    "illustrator_query_items",
    "illustrator_preflight_check",
    "illustrator_path_boolean",
    "illustrator_path_import_svg",
    "illustrator_connection_status",
    "illustrator_search_tools",
    "illustrator_get_tool_schema",
    "illustrator_invoke_tool",
    "illustrator_verify_connection",
}


def import_tool_modules():
    """Import every tool module, which declares its operations in the registry (Q9.3)."""
    # Core tool - the primary way to interact with Illustrator
    from illustrator_mcp.tools import execute

    # Document operations (essential file I/O)
    from illustrator_mcp.tools import documents

    # Context tools (for document structure)
    from illustrator_mcp.tools import context

    # Task Protocol tools (pilot refactor)
    from illustrator_mcp.tools import query

    # SVG import tool (path_import_svg)
    from illustrator_mcp.tools import import_svg

    # Task execution (execute_task) + path boolean (split from execute.py)
    from illustrator_mcp.tools import task_execution
    from illustrator_mcp.tools import observe

    # Connection diagnostics — importable and callable with
    # Illustrator closed, which is the case it reports on.
    from illustrator_mcp.tools import connection

    # The catalog front door (search / schema / invoke / verify), Premiere-bridge style.
    from illustrator_mcp.tools import catalog_tools

    return [execute, documents, context, query, import_svg,
            task_execution, observe, connection, catalog_tools]


def register_tools(mcp):
    """Register every declared operation and resource with a FastMCP instance.

    Tool modules declare operations in ``illustrator_mcp.operations``; this is the MCP front's
    registration of them (``mcp_adapter.register_operations``), followed by the MCP wrappers:
    the removed-argument refusal around the journal scope.
    """
    modules = import_tool_modules()
    from illustrator_mcp.mcp_adapter import register_operations
    register_operations(mcp)

    from illustrator_mcp.execution.journal import wrap_registered_tool
    from illustrator_mcp.registration import registered_tools
    from illustrator_mcp import public_surface
    for name, tool in registered_tools(mcp).items():
        # Removed 4.0.0 arguments are refused outside the journal: nothing is
        # admitted, dispatched or retained for a call that is not valid.
        tool.fn = public_surface.enforce_public_surface(wrap_registered_tool(tool.fn, name), name)
    public_surface.install(mcp)

    return modules

__all__ = ["register_tools", "import_tool_modules", "EXPECTED_TOOL_NAMES"]

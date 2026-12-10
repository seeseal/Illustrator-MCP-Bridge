"""Compatibility boundary for FastMCP's executable registration metadata.

FastMCP.list_tools() supplies the public wire schemas, but not the function or
argument model needed to install the journal boundary and audit registration.
Keep the necessary SDK-manager access here until its public API exposes those
same executable Tool objects. The SDK major remains pinned below 2.
"""


def registered_tools(mcp):
    """Return a name-indexed snapshot of the actual registered Tool objects."""
    return {tool.name: tool for tool in mcp._tool_manager.list_tools()}


def registered_tool(mcp, name):
    """Return executable metadata for one registration, or None if absent."""
    return mcp._tool_manager.get_tool(name)

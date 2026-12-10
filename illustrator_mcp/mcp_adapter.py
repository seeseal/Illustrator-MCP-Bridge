"""What the MCP front adds to a call (Q9.2): request-bound facilities only FastMCP knows about.

The service core (illustrator_mcp.invoke and execution/) takes these as plain values, so a
call that does not come through MCP (the SDK, the HTTP adapter) supplies its own or none.
"""
from __future__ import annotations

from typing import Optional

from illustrator_mcp.execution.progress import ProgressSink


def request_progress_sink() -> Optional[ProgressSink]:
    """MCP progress for the current request, or None when the client sent no progress token."""
    from illustrator_mcp.shared import mcp
    context = mcp.get_context()
    try:
        meta = context.request_context.meta
        enabled = meta is not None and meta.progressToken is not None
    except ValueError:  # Direct Python calls have no MCP request.
        enabled = False
    if not enabled:
        return None

    async def sink(count: int, message: str) -> None:
        await context.report_progress(count, total=None, message=message)

    return sink


def mcp_presenter(params):
    """The MCP presentation of a journaled outcome: ``presentation.present`` with the caller's detail.

    A deduplicated reply is shown exactly as the body returned it when that was already an MCP
    result; otherwise the outcome is converted first.
    """
    def present(outcome, *, retained, original=None):
        from illustrator_mcp import presentation
        from illustrator_mcp.mcp_result import to_call_result
        form = original if getattr(original, "structuredContent", None) is not None else to_call_result(outcome)
        return presentation.present(form, presentation.requested_detail(params), retained=retained,
                                    request=params)
    return present


def register_operations(mcp_app) -> None:
    """Register every operation and resource of the registry with ``mcp_app`` (idempotent).

    Each operation becomes a FastMCP tool built from its function, as ``@mcp.tool`` did before
    Q9.3, so names, descriptions and parameter schemas are unchanged. A strict operation gets
    a closed outer argument model.
    """
    from illustrator_mcp import operations
    from illustrator_mcp.registration import registered_tool
    for op in operations.operations():
        if registered_tool(mcp_app, op.name) is None:
            mcp_app.tool(name=op.name, annotations=op.annotations)(_mcp_callable(op.fn))
            if op.strict_arguments:
                _forbid_extra_arguments(mcp_app, op.name)
    registered = {str(template) for template in getattr(mcp_app._resource_manager, "_templates", {})}
    registered |= {str(uri) for uri in getattr(mcp_app._resource_manager, "_resources", {})}
    for res in operations.resources():
        if res.uri not in registered:
            kwargs = {"mime_type": res.mime_type} if res.mime_type else {}
            mcp_app.resource(res.uri, **kwargs)(res.fn)


def _forbid_extra_arguments(mcp_app, tool_name: str) -> None:
    """Close FastMCP's generated outer argument model, at runtime and in the published schema.

    FastMCP builds an argument wrapper around a function signature in addition to any Pydantic
    model used by an individual parameter. Its wrapper ignores unknown sibling arguments by
    default and offers no decorator option to change that behaviour.
    """
    from pydantic import ConfigDict
    from illustrator_mcp.registration import registered_tool
    tool = registered_tool(mcp_app, tool_name)
    argument_model = tool.fn_metadata.arg_model
    config = dict(argument_model.model_config)
    config["extra"] = "forbid"
    argument_model.model_config = ConfigDict(**config)
    argument_model.model_rebuild(force=True)
    tool.parameters = argument_model.model_json_schema(by_alias=True)


def _mcp_callable(fn):
    """The function FastMCP registers for an operation: the operation itself, declared as
    returning the MCP result.

    FastMCP builds the parameter schema and description from the function and decides from its
    return type whether to publish an output schema. An operation may return a ``ToolOutcome``
    (converted by the journal scope's MCP presenter) or still the MCP result; either way the
    registered function states ``CallToolResult``, as every tool did before Q9.3, so the
    published listing is unchanged.
    """
    import functools
    import inspect
    from mcp.types import CallToolResult

    @functools.wraps(fn)
    async def call(*args, **kwargs):
        return await fn(*args, **kwargs)

    signature = inspect.signature(fn)
    parameters = []
    for parameter in signature.parameters.values():
        annotation = parameter.annotation
        if isinstance(annotation, str):
            annotation = eval(annotation, fn.__globals__)  # noqa: S307 - the module's own names
        parameters.append(parameter.replace(annotation=annotation))
    call.__signature__ = signature.replace(parameters=parameters, return_annotation=CallToolResult)
    call.__annotations__ = {**{p.name: p.annotation for p in parameters}, "return": CallToolResult}
    return call

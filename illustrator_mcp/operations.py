"""The operation registry (Q9.3): what the service offers, independent of any front.

Tool modules declare their operations here with :func:`operation` (and their read-only
documents with :func:`resource`). Nothing here imports MCP. Fronts read the registry: the MCP
adapter registers every entry with FastMCP (``mcp_adapter.register_operations``), and the SDK
calls the functions directly (``illustrator_mcp.sdk``).

The functions are the tool bodies as they always were; the registry only records them with
their name, annotations and whether their outer arguments are strict.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable, Dict, List, Optional


@dataclass
class Operation:
    name: str
    fn: Callable[..., Any]
    annotations: Any = None
    #: The front must reject unknown top-level arguments (FastMCP's wrapper ignores them by default).
    strict_arguments: bool = False
    #: How the input model is shown to an agent (``agent_profile.AgentProfile``); None publishes
    #: the model as it is (I6).
    profile: Any = None


@dataclass
class Resource:
    uri: str
    fn: Callable[..., Any]
    mime_type: Optional[str] = None


_OPERATIONS: Dict[str, Operation] = {}
_RESOURCES: Dict[str, Resource] = {}


def operation(name: str, *, annotations: Any = None, profile: Any = None):
    """Declare a tool body as the operation ``name``. Returns the function unchanged.

    ``profile`` is the operation's ``agent_profile.AgentProfile``, declared beside its input model.

    When the function is an :func:`outcome_tool` (its MCP form), the registry holds its outcome
    core, so every front receives a ``ToolOutcome``; the module keeps the MCP form under its
    name for direct callers.
    """
    def register(fn):
        previous = _OPERATIONS.get(name)
        _OPERATIONS[name] = Operation(name, getattr(fn, "__outcome__", fn), annotations,
                                      strict_arguments=bool(previous and previous.strict_arguments),
                                      profile=profile if profile is not None else (previous.profile if previous else None))
        return fn
    return register


def outcome_tool(core):
    """The MCP form of a tool whose body returns a ``ToolOutcome`` (Q9.3).

    Returns a function with the core's name and docstring that converts the outcome to the MCP
    result, for callers that call the tool function directly; ``__outcome__`` is the core,
    which :func:`operation` registers. The conversion is imported at call time, so declaring a
    tool needs no MCP type.
    """
    import functools

    @functools.wraps(core)
    async def mcp_form(*args, **kwargs):
        from illustrator_mcp.execution.logical_job import presented_as
        from illustrator_mcp.mcp_result import to_call_result
        outcome = await core(*args, **kwargs)
        form = to_call_result(outcome)
        presented_as(outcome, form)
        return form

    mcp_form.__outcome__ = core
    return mcp_form


def strict_arguments(name: str):
    """Mark an operation's outer arguments strict. Apply above :func:`operation`."""
    def mark(fn):
        if name not in _OPERATIONS:  # pragma: no cover - decorator order is deterministic
            raise RuntimeError(f"Operation {name!r} must be declared before its arguments can be strict")
        _OPERATIONS[name].strict_arguments = True
        return fn
    return mark


def resource(uri: str, *, mime_type: Optional[str] = None):
    """Declare a read-only document the service publishes at ``uri``."""
    def register(fn):
        _RESOURCES[uri] = Resource(uri, fn, mime_type)
        return fn
    return register


def operations() -> List[Operation]:
    """Every declared operation, in declaration order."""
    return list(_OPERATIONS.values())


def get(name: str) -> Optional[Operation]:
    return _OPERATIONS.get(name)


def resources() -> List[Resource]:
    return list(_RESOURCES.values())


def load() -> List[Operation]:
    """Import every tool module so the registry is complete, and return it."""
    from illustrator_mcp.tools import import_tool_modules
    import_tool_modules()
    return operations()

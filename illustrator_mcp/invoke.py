"""One entry point for a tool call, whatever the front (Q9.2).

``invoke`` runs a call in the service's order:

1. file roots: a path outside the configured roots, or (shared service only) a relative path, is
   refused before dispatch;
2. editing admission (shared service only): a non-owner's mutation, or a call the busy rule
   refuses, is refused before dispatch;
3. dispatch: argument validation, removed-argument refusal, journal scope, logical job, the
   tool body, journal reduction, result retention and presentation, as the registered tool
   performs them (``tools/__init__``: public surface around the journal wrapper).

A refusal in 1 or 2 is an ordinary failed outcome and nothing reaches the host. Before Q9.2,
1 and 2 lived in ``IllustratorFastMCP.call_tool``; the MCP front now calls ``invoke`` and other
fronts (the SDK in Q9.3, the HTTP adapter in Q9.5) call it with their own ``dispatch``.
"""
from __future__ import annotations

from typing import Any, Awaitable, Callable, Dict, Optional

from illustrator_mcp.results import CanonicalResult, ExecutionStatus, ToolError, ToolOutcome

Dispatch = Callable[[str, Optional[Dict[str, Any]]], Awaitable[Any]]


def refused(tool: str, refusal: Dict[str, Any]) -> ToolOutcome:
    """A refusal before dispatch: failed, nothing dispatched."""
    return ToolOutcome(result=CanonicalResult(
        execution=ExecutionStatus.FAILED, tool=tool,
        error=ToolError(code=refusal["code"], message=refusal["message"], details=refusal.get("details")),
        diagnostics={"dispatched": False}))


def admission_refusal(name: str, arguments: Optional[Dict[str, Any]], session: Any = None) -> Optional[Dict[str, Any]]:
    """The refusal of steps 1 and 2 for this call, or None when it may be dispatched."""
    from illustrator_mcp.file_roots import refusal_for_call, relative_refusal
    from illustrator_mcp.runtime import get_runtime
    params = (arguments or {}).get("params")
    runtime = get_runtime()
    shared = getattr(runtime, "service_owned", False) is True
    if shared:
        relative = relative_refusal(name, params)
        if relative is not None:
            return relative
    outside = refusal_for_call(name, params)
    if outside is not None:
        return outside
    if not shared:
        return None
    if session is None:
        from illustrator_mcp.execution.client_session import _current
        session = _current.get()
    if session is None:
        return None
    from illustrator_mcp.file_roots import client_refusal
    theirs = client_refusal(name, params, getattr(session, "client_policy", None))
    if theirs is not None:
        return theirs
    return runtime.own_editing().admit(session, name, params, runtime.get_coordinator())


def policy_warnings(session: Any) -> list:
    """Once per client session on a shared service: its settings differ from the service's (D4)."""
    from illustrator_mcp.runtime import get_runtime
    if session is None:
        from illustrator_mcp.execution.client_session import _current
        session = _current.get()
    if (session is None or getattr(get_runtime(), "service_owned", False) is not True
            or getattr(session, "policy_warned", True)):
        return []
    from illustrator_mcp import service_settings
    names = service_settings.differing_settings(getattr(session, "client_policy", None))
    session.policy_warned = True
    return [service_settings.mismatch_warning(names)] if names else []


async def invoke(name: str, arguments: Optional[Dict[str, Any]], *, dispatch: Dispatch, session: Any = None):
    """Run one call: admission, then ``dispatch``. A refusal returns a :class:`ToolOutcome`.

    ``session`` binds a client session for the call (``use_session``); without one the session
    already bound to the context, if any, applies.
    """
    if session is not None:
        from illustrator_mcp.execution.client_session import use_session
        with use_session(session):
            return await _invoke(name, arguments, dispatch, session)
    return await _invoke(name, arguments, dispatch, None)


async def _invoke(name, arguments, dispatch, session):
    # I2: arguments are normalized and checked first, the same for every front.
    from illustrator_mcp.execution.arguments import add_warnings, check
    checked = check(name, arguments)
    if checked.refusal is not None:
        return refused(name, checked.refusal)
    arguments = checked.arguments
    refusal = admission_refusal(name, arguments, session)
    if refusal is not None:
        return refused(name, refusal)
    return add_warnings(await dispatch(name, arguments), checked.warnings + policy_warnings(session))

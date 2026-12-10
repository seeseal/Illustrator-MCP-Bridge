"""The front-neutral dispatch for ``invoke()``: argument model, removed arguments, journal scope.

The MCP front dispatches through FastMCP (``IllustratorFastMCP.call_tool``), which validates
arguments with its own wrapper and presents the outcome as an MCP result. Every other front (the
embedded Python SDK, the HTTP adapter) uses :func:`dispatch` here and receives the full
``ToolOutcome``. Both run the same operation through the same journal scope, logical job,
coordinator and bridge (SERVICE_CONTRACT S1 to S3). This module imports no MCP code.
"""
from __future__ import annotations

import inspect
from typing import Any, Dict, Optional

from illustrator_mcp import operations
from illustrator_mcp.results import CanonicalResult, ExecutionStatus, ToolError, ToolOutcome


def refusal(tool: str, code: str, message: str, **diagnostics: Any) -> ToolOutcome:
    """A canonical result for a call refused before anything was dispatched."""
    return ToolOutcome(result=CanonicalResult(
        tool=tool, execution=ExecutionStatus.FAILED, error=ToolError(code=code, message=message),
        diagnostics={"dispatched": False, **diagnostics}))


def input_model(fn):
    """The argument model of an operation: the annotation of its one parameter."""
    parameter = next(iter(inspect.signature(fn).parameters.values()))
    annotation = parameter.annotation
    if isinstance(annotation, str):
        annotation = eval(annotation, getattr(inspect.unwrap(fn), "__globals__", {}))  # noqa: S307
    return annotation


def find(name: str):
    """The registered operation called ``name``, or None."""
    op = operations.get(name)
    if op is None:
        operations.load()
        op = operations.get(name)
    return op


async def dispatch(name: str, arguments: Optional[Dict[str, Any]]) -> ToolOutcome:
    """Validate, refuse removed arguments, then run the operation in its journal scope."""
    from pydantic import ValidationError
    from illustrator_mcp.execution.journal import run_journaled
    from illustrator_mcp.execution.logical_job import as_outcome
    from illustrator_mcp.agent_profile import removed_argument_error
    op = find(name)
    if op is None:
        return refusal(name, "E_UNKNOWN_OPERATION", f"No operation named {name!r}.")
    try:
        params = input_model(op.fn).model_validate((arguments or {}).get("params") or {})
    except ValidationError as exc:
        return refusal(name, "E_INVALID_PARAMS", str(exc))
    problem = removed_argument_error(name, params)
    if problem:
        return refusal(name, "E_REMOVED_IN_4_0", problem)

    def present(outcome, *, retained, original=None):
        return outcome  # non-MCP fronts receive the full outcome

    value = await run_journaled(op.fn, name, (params,), {}, present=present)
    return value if isinstance(value, ToolOutcome) else as_outcome(value, name)

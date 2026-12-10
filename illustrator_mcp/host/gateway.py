"""The host gateway: the one interface between policy and a host (P7).

Everything the server needs from "the thing that runs scripts in Illustrator"
is here. Today there is one real implementation, the CEP gateway
(:mod:`illustrator_mcp.host.cep`), which is the only code that knows about
WebSocket frames, result file handoff, panel sessions and heartbeats. Adobe has
published a CEP removal date, so the layer that will be replaced is this one
and nothing above it; see docs/UXP_MIGRATION_NOTE.md.

The gateway carries no policy. Job admission, document intent, fences,
journal recording and result classification stay above it.
"""
from __future__ import annotations

from typing import Any, Callable, Dict, Optional, Protocol, runtime_checkable

from illustrator_mcp.types import CommandMetadata, ExecutionResponse


@runtime_checkable
class HostGateway(Protocol):
    """What a host must provide."""

    async def evaluate(
        self,
        script: str,
        *,
        timeout: float,
        command: Optional[CommandMetadata] = None,
        trace_id: Optional[str] = None,
        request_token: Optional[str] = None,
        on_correlated_result: Optional[Callable[[Any, Any], None]] = None,
    ) -> ExecutionResponse:
        """Evaluate one fully assembled script (libraries already injected).

        Returns the host's response, or a response with ``error`` set. A wait
        that ends before the host answered is reported with
        ``execution: "unknown"`` and is never retried by the gateway.
        """

    async def capture(self, script: str, *, timeout: float,
                      command: Optional[CommandMetadata] = None) -> ExecutionResponse:
        """Evaluate a script whose effect is to write an image of a region to a file.

        Separate from :meth:`evaluate` so a host with a native capture call
        can implement it without ExtendScript.
        """

    def started(self) -> bool:
        """Whether this process has a transport at all. Never starts one."""

    def is_connected(self) -> bool:
        """Whether a host is attached and can be sent work right now."""

    def connection_error(self, context: str = "") -> Optional[ExecutionResponse]:
        """An error response when the host cannot be reached, else None.

        May start the transport if that is how this gateway comes up.
        """

    def session(self) -> Optional[Dict[str, Any]]:
        """Transport and host-session facts, without starting anything.

        ``None`` when the transport was never started in this process.
        Includes at least ``is_running``, ``is_connected``, ``state`` (a
        display name), ``endpoint`` and ``startup_error`` where they apply.
        """

    def capabilities(self) -> Dict[str, Any]:
        """What the attached host negotiated (file handoff, evidence, control status)."""

    def liveness(self) -> Dict[str, Any]:
        """Heartbeat facts: ``busy``, ``stale``, ``active_request_id``, age of the last beat.

        Empty when nothing is known. A heartbeat is never completion evidence.
        """

    def result_quarantine(self) -> Optional[Dict[str, Any]]:
        """Result files this process could not settle (Q5), or None when there are none."""
        return None

    async def control_status(self) -> Any:
        """A non-evaluating status snapshot from the host side, bounded in time."""


def current_gateway() -> HostGateway:
    """The gateway of the current runtime."""
    from illustrator_mcp.runtime import get_runtime
    return get_runtime().get_gateway()


def gateway_of(runtime: Any) -> HostGateway:
    """The gateway of ``runtime``, for callers handed a runtime-like object.

    A real ``RuntimeContext`` answers for itself. Anything else that merely
    carries a ``bridge`` attribute gets the CEP gateway over that bridge,
    without starting one.
    """
    getter = getattr(runtime, "get_gateway", None)
    if getter is not None:
        return getter()
    from illustrator_mcp.host.cep import CepHostGateway
    peek = lambda: getattr(runtime, "bridge", None)  # noqa: E731
    return CepHostGateway(get_bridge=peek, peek_bridge=peek)

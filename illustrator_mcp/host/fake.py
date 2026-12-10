"""A host gateway with no Illustrator behind it, for tests (P7).

Install it on a runtime and enter that runtime::

    gateway = FakeHostGateway(lambda call: {"ok": True, "data": {"items": 3}})
    with use_runtime(RuntimeContext(gateway=gateway)):
        result = await tool.run({"params": {...}}, convert_result=False)
    assert "pageItems" in gateway.calls[-1].script

The responder receives each :class:`HostCall` and returns either the value the
host script would have produced (it is wrapped in the host envelope) or a
complete response dictionary with ``result`` or ``error``. Raising
``TimeoutError`` or ``ConnectionError`` from it exercises those paths.
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional

from illustrator_mcp.types import CommandMetadata, ExecutionResponse


@dataclass
class HostCall:
    script: str
    timeout: float
    command: Optional[CommandMetadata] = None
    trace_id: Optional[str] = None
    request_token: Optional[str] = None
    kind: str = "evaluate"

    @property
    def command_type(self) -> Optional[str]:
        return getattr(self.command, "command_type", None)


def host_envelope(value: Any) -> ExecutionResponse:
    """What the real host returns for a script whose value is ``value``."""
    return {"result": json.dumps({"ok": True, "data": value})}


def host_thrown(message: str, line: Optional[int] = None) -> ExecutionResponse:
    """What the real host returns when the script throws."""
    return {"result": json.dumps({"ok": False, "thrown": True,
                                  "error": {"message": message, "line": line, "name": "Error"}})}


@dataclass
class FakeHostGateway:
    responder: Callable[[HostCall], Any] = lambda call: None
    connected: bool = True
    calls: List[HostCall] = field(default_factory=list)
    health: Dict[str, Any] = field(default_factory=lambda: {"busy": False, "stale": False})

    async def evaluate(self, script: str, *, timeout: float,
                       command: Optional[CommandMetadata] = None, trace_id: Optional[str] = None,
                       request_token: Optional[str] = None,
                       on_correlated_result: Optional[Callable[[Any, Any], None]] = None,
                       ) -> ExecutionResponse:
        return self._respond(HostCall(script, timeout, command, trace_id, request_token),
                             on_correlated_result)

    async def capture(self, script: str, *, timeout: float,
                      command: Optional[CommandMetadata] = None) -> ExecutionResponse:
        return self._respond(HostCall(script, timeout, command, kind="capture"), None)

    def _respond(self, call: HostCall, on_correlated_result) -> ExecutionResponse:
        self.calls.append(call)
        value = self.responder(call)
        response = value if isinstance(value, dict) and ("result" in value or "error" in value) \
            else host_envelope(value)
        if on_correlated_result is not None and call.request_token is not None:
            on_correlated_result(call.request_token, response)
        return response

    def started(self) -> bool:
        return True

    def is_connected(self) -> bool:
        return self.connected

    def connection_error(self, context: str = "") -> Optional[ExecutionResponse]:
        if self.connected:
            return None
        from illustrator_mcp.connection_helpers import create_connection_error
        return create_connection_error(0, context)

    def session(self) -> Optional[Dict[str, Any]]:
        return {"is_running": True, "is_connected": self.connected, "state": "LISTENING",
                "endpoint": "fake://host", "startup_error": None, "client_info": "fake host"}

    def capabilities(self) -> Dict[str, Any]:
        return {"fileHandoff": False, "executionEvidence": False, "controlStatus": False,
                "transport": "fake"}

    def liveness(self) -> Dict[str, Any]:
        return dict(self.health)

    def result_quarantine(self) -> Optional[Dict[str, Any]]:
        return None

    def pending_requests(self) -> int:
        return 0

    async def control_status(self) -> Any:
        return {"status": "unavailable", "reason": "fake host"}

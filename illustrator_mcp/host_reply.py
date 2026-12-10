"""R7 typed reply boundary; producer policy is selected by the caller.

Legacy adapters remain named and bounded. They must not be selected from keys
inside a successfully decoded user value.
"""
from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass
from typing import Any, Literal

from illustrator_mcp.utils.response import try_parse_json


@dataclass(frozen=True)
class HostReply:
    """One known host wrapper, with its untouched metadata kept separately."""

    value: Any
    error: Any
    wrapped: bool
    raw: dict
    ok: bool | None = None


@dataclass(frozen=True)
class OperationOutcome:
    """Producer interpretation, before effect reduction and presentation."""

    execution: Literal["succeeded", "failed", "partial", "unknown"]
    result: Any = None
    error_message: str | None = None
    error_line: int | None = None
    error_operation: str | None = None

    @property
    def ok(self) -> bool:
        return self.execution == "succeeded"


class LegacyHostReplyAdapter:
    """Decode the deployed CEP envelope exactly once.

    Removal: all supported peers provide an explicit versioned host reply;
    dropping older peers additionally requires the AR29 release decision.
    """

    @staticmethod
    def decode(response: dict) -> HostReply:
        raw = deepcopy(response)
        if raw.get("error"):
            return HostReply(None, raw["error"], True, raw, False)
        value = try_parse_json(raw.get("result", raw))
        if isinstance(value, dict):
            if value.get("ok") is True and "data" in value:
                return HostReply(value["data"], None, True, raw, True)
            if value.get("ok") is False and "error" in value:
                return HostReply(None, value["error"], True, raw, False)
        return HostReply(value, None, False, raw)


class LegacyDocumentReplyAdapter:
    """Interpret only the document producer's declared envelope.

    Removal: document producers return OperationOutcome directly and the R1
    document fixtures pass without legacy host/string envelopes. Other routes
    do not use this policy, especially the raw evaluator.
    """

    @staticmethod
    def outcome(reply: HostReply) -> OperationOutcome:
        if reply.wrapped:
            # A successful payload is data even if it contains error/ok/data.
            if reply.ok:
                return OperationOutcome("succeeded", try_parse_json(reply.value))
            error = reply.error
            if isinstance(error, dict):
                return OperationOutcome(
                    "failed", error_message=str(error.get("message", error)),
                    error_line=error.get("line"), error_operation=error.get("operation"),
                )
            return OperationOutcome("failed", error_message=str(error) if error is not None else "Operation failed")
        # Pre-envelope peers and existing internal callers remain supported.
        # This compatibility policy never examines a known wrapper's payload.
        from illustrator_mcp.response_classification import classify_response
        legacy = classify_response(reply.raw)
        return OperationOutcome(
            "succeeded" if legacy.ok else "failed", legacy.result,
            legacy.error_message, legacy.error_line, legacy.error_operation,
        )

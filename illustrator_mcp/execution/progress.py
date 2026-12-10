"""Request-local SDK milestones; counts are boundaries, never percentages.

Milestones go to a sink supplied per request (Q9.2). The MCP adapter supplies one that reports
MCP progress when the client sent a progress token (illustrator_mcp.mcp_adapter); with no sink,
milestones are dropped, as they always were for direct calls.
"""
import asyncio
import logging
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Awaitable, Callable, Optional

logger = logging.getLogger(__name__)

#: ``sink(count, message)``: one milestone, numbered from 1, with no known total.
ProgressSink = Callable[[int, str], Awaitable[None]]


@dataclass
class Progress:
    sink: ProgressSink
    count: int = 0


active_progress = ContextVar("active_progress", default=None)


def begin(sink: Optional[ProgressSink] = None):
    return active_progress.set(Progress(sink) if sink is not None else None)


async def milestone(message):
    state = active_progress.get()
    if state is None:
        return
    state.count += 1
    try:
        # A disconnected/slow progress consumer must not hold the host slot.
        await asyncio.wait_for(state.sink(state.count, message), timeout=0.25)
    except asyncio.CancelledError:
        if asyncio.current_task().cancelling():
            raise  # Preserve cancellation of the actual request.
        logger.debug("Progress consumer cancelled its notification")
    except Exception:
        logger.debug("Progress notification unavailable", exc_info=True)


async def outcome(value):
    data = getattr(value, "structuredContent", None)
    if data is None:
        result = getattr(value, "result", None)  # a ToolOutcome
        data = result.to_structured() if hasattr(result, "to_structured") else {}
    data = data or {}
    if data.get("diagnostics", {}).get("deduplicated"):
        await milestone("retained outcome returned; no execution")
    elif data.get("execution") == "succeeded":
        await milestone("completed")
    elif data.get("execution"):
        await milestone("outcome: " + data["execution"])

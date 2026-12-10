"""MCP presentation of results (P2): the compact object by default, ``full`` or ``summary`` on request.

The projection itself is front-neutral and lives in ``illustrator_mcp.projection`` (I6); this
module applies it to an MCP reply and decides what an omitted ``detail`` means for MCP callers.
"""
from __future__ import annotations

import json
from typing import Any, List, Optional

from mcp.types import CallToolResult, ContentBlock, TextContent

from illustrator_mcp.projection import (  # noqa: F401  (re-exported: the MCP front's names)
    COMPACT_RESULT_SCHEMA, COMPACT_SCHEMA_VERSION, DETAIL_COMPACT, DETAIL_FULL, DETAIL_SUMMARY,
    EFFECT_ITEMS_CAP, compact, compact_structured, reconciliation_call, retry_advice)

#: What an omitted ``detail`` means. Tests that pin the full evidence at the
#: registered boundary set this to ``"full"``; production never changes it.
DEFAULT_DETAIL = DETAIL_COMPACT


def requested_detail(params: Any) -> str:
    """The caller's explicit choice, or the default when ``detail`` was omitted."""
    fields_set = getattr(params, "model_fields_set", None)
    value = getattr(params, "detail", None)
    if value is not None and (fields_set is None or "detail" in fields_set):
        return value
    return DEFAULT_DETAIL


def compact_call_result(result: CallToolResult, *, retained: bool = False,
                        request: Any = None) -> CallToolResult:
    """Present a full registered reply in its compact default form.

    The first text block of a canonical reply is its summary line and the
    second is the serialized object; later blocks (images, annotation maps) are
    kept as they are.
    """
    structured = result.structuredContent
    if not isinstance(structured, dict) or "schemaVersion" not in structured or "execution" not in structured:
        return result
    texts = [block for block in result.content if getattr(block, "type", None) == "text"]
    summary = texts[0].text if texts else None
    compact = compact_structured(structured, summary=summary, retained=retained, request=request)
    blocks: List[ContentBlock] = [
        TextContent(type="text", text=json.dumps(compact, separators=(",", ":"), default=str))]
    blocks.extend(result.content[2:])
    return CallToolResult(content=blocks, structuredContent=compact, isError=result.isError)


def present(result: CallToolResult, detail: Optional[str], *, retained: bool = False,
            request: Any = None) -> CallToolResult:
    """Apply the caller's presentation preference to a full reply."""
    if detail == DETAIL_FULL:
        return result
    if detail == DETAIL_SUMMARY:
        from illustrator_mcp.mcp_result import summarize_result
        return summarize_result(result)
    return compact_call_result(result, retained=retained, request=request)

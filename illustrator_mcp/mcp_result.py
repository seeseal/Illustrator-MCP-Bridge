"""The MCP wire form of a tool outcome (Q9.1).

The only module that converts between :class:`~illustrator_mcp.results.ToolOutcome` and the
MCP ``CallToolResult``. The domain half (:mod:`illustrator_mcp.results`) decides what a caller
is told; this module only spells it in MCP content blocks:

* block 1: the summary line, as text;
* block 2: the canonical result serialised as compact JSON, as text;
* then each attachment in order (images and text notes);
* ``structuredContent`` is the canonical object and ``isError`` follows ``execution`` alone.

``finalize_tool_result`` also reads what tools still return in MCP form (an envelope string, or
content blocks around one) until Q9.3 moves those tools to attachments.
"""
from __future__ import annotations

import json
from typing import Any, Dict, List, Optional

from mcp.types import CallToolResult, ContentBlock, ImageContent, TextContent

from illustrator_mcp.results import (
    Attachment, CanonicalResult, ExecutionStatus, ImageAttachment, TextAttachment, ToolOutcome,
    apply_result_rules, outcome_from_value, project_summary,
)

__all__ = ["attachments_from_blocks", "blocks_from_attachments", "build_call_result", "for_the_wire",
           "finalize_tool_result", "image_blocks", "outcome_of", "summarize_result", "to_call_result"]


# ── attachments <-> content blocks ───────────────────────────────────────────

def attachments_from_blocks(blocks: Optional[List[ContentBlock]]) -> List[Attachment]:
    """Content blocks as attachments. Only plain text and image blocks occur; anything else is refused."""
    out: List[Attachment] = []
    for block in blocks or []:
        if isinstance(block, (ImageAttachment, TextAttachment)):
            out.append(block)  # already an attachment (tools that build them, Q9.3)
            continue
        if getattr(block, "annotations", None) is not None or getattr(block, "meta", None) is not None:
            raise TypeError(f"content block with annotations or meta has no attachment form: {block!r}")
        if isinstance(block, ImageContent):
            out.append(ImageAttachment(data=block.data, mime_type=block.mimeType))
        elif isinstance(block, TextContent):
            out.append(TextAttachment(text=block.text))
        else:
            raise TypeError(f"content block of type {type(block).__name__} has no attachment form")
    return out


def blocks_from_attachments(attachments: List[Attachment]) -> List[ContentBlock]:
    return [ImageContent(type="image", data=a.data, mimeType=a.mime_type) if isinstance(a, ImageAttachment)
            else TextContent(type="text", text=a.text) for a in attachments]


# ── outcome <-> CallToolResult ───────────────────────────────────────────────

def to_call_result(outcome: ToolOutcome) -> CallToolResult:
    """The MCP result of an outcome. ``isError`` follows execution and nothing else."""
    result = apply_result_rules(outcome.result)
    structured = result.to_structured()
    blocks: List[ContentBlock] = [
        TextContent(type="text", text=result.summary_line()),
        TextContent(type="text", text=json.dumps(structured, separators=(",", ":"), default=str)),
    ]
    blocks.extend(blocks_from_attachments(outcome.attachments))
    return CallToolResult(content=blocks, structuredContent=structured, isError=result.execution.is_error())


def for_the_wire(result: Any) -> Any:
    """The reply as sent to an MCP client: no ``structuredContent`` beside an image (I0).

    Measured 2026-11-17 (MCP interface plan, I0; scripts/probes/image_delivery_probe.py): Claude
    Code 2.1.59 replaces a result that carries ``structuredContent`` with that object as a string
    and drops every content block, so the model never received a preview image. Without it, the
    image reaches the model. Owner's decision (option 1): omit ``structuredContent`` only on
    results that carry an image. No tool declares an output schema, so it is optional.

    The object is never lost: it is omitted only when a text block already holds exactly its
    compact JSON (block 2 of the full form, block 1 of the compact form); otherwise that block
    is added first. Content, its order, ``isError`` and ``_meta`` are unchanged, and so is
    everything inside the server (journal, deduplication, job status, SDK and HTTP), which never
    passes through here. ``STRUCTURED_CONTENT_WITH_IMAGES=1`` sends today's form again.
    """
    if not isinstance(result, CallToolResult) or result.structuredContent is None:
        return result
    if not any(getattr(block, "type", None) == "image" for block in result.content or []):
        return result
    from illustrator_mcp.config import config
    if config.structured_content_with_images:
        return result
    serialized = json.dumps(result.structuredContent, separators=(",", ":"), default=str)
    content = list(result.content)
    if not any(getattr(block, "type", None) == "text" and block.text == serialized for block in content):
        content.insert(0, TextContent(type="text", text=serialized))
    return result.model_copy(update={"content": content, "structuredContent": None})


def outcome_of(result: CallToolResult) -> ToolOutcome:
    """The outcome a canonical MCP result carries (its attachments are the blocks after the second)."""
    return ToolOutcome(result=CanonicalResult.model_validate(result.structuredContent),
                       attachments=attachments_from_blocks(list(result.content[2:])))


# ── compatibility wrappers (the names callers already use) ───────────────────

def build_call_result(result: CanonicalResult, extra_content: Optional[List[ContentBlock]] = None) -> CallToolResult:
    """Turn a :class:`CanonicalResult` and trailing content blocks into the MCP result."""
    return to_call_result(ToolOutcome(result=result, attachments=attachments_from_blocks(extra_content)))


def image_blocks(blocks: Optional[List[ContentBlock]]) -> List[ContentBlock]:
    """Filter to just the image blocks of a mixed content list."""
    return [b for b in (blocks or []) if isinstance(b, ImageContent)]


def finalize_tool_result(value: Any, tool: str) -> CallToolResult:
    """Convert whatever a tool returned into the canonical MCP result.

    The single chokepoint where MCP presentation is decided, so no tool can independently
    disagree with it. It accepts the shapes tools currently produce:

    * a JSON envelope string — the common case;
    * a list of content blocks (envelope text plus images and annotation maps), as the
      auto-grounding paths return;
    * an already-built ``CallToolResult``, passed through untouched;
    * anything else, which is carried as opaque data.

    ``isError`` is derived from the envelope's ``ok``, so a result whose own JSON says
    ``ok: false`` can no longer arrive at the client as ``isError: false``.
    """
    if isinstance(value, CallToolResult):
        return value
    if isinstance(value, list):
        items = attachments_from_blocks(value)
        outcome = outcome_from_value(items, tool)
        if outcome is None:
            # No envelope in the list: keep the blocks, report success, and do
            # not invent a structured result we cannot substantiate.
            return CallToolResult(content=list(value), isError=False)
        return to_call_result(outcome)
    return to_call_result(outcome_from_value(value, tool))


def summarize_result(result: CallToolResult) -> CallToolResult:
    """Opt-in presentation projection after full journal reduction/retention.

    The projection itself is the domain step :func:`~illustrator_mcp.results.project_summary`.
    What stays here is the wire-size rule: a successful summary larger than the full reply, in
    either representation, is not used.
    """
    canonical = project_summary(CanonicalResult.model_validate(result.structuredContent).model_copy(deep=True))
    projected = build_call_result(canonical, list(result.content[2:]))
    if canonical.execution == ExecutionStatus.SUCCEEDED:
        # Summary is a presentation preference, not a promise to omit facts.
        # Include retrieval/projection metadata in the cost before choosing it.
        # Clients may consume either representation, so neither may grow.
        def presentation_sizes(reply):
            structured = json.dumps(reply.structuredContent, ensure_ascii=False,
                                    separators=(",", ":")).encode("utf-8")
            text_size = sum(len(block.text.encode("utf-8")) for block in reply.content
                            if block.type == "text")
            return len(structured), text_size

        if any(short > full for short, full in zip(
                presentation_sizes(projected), presentation_sizes(result))):
            return result
    return projected

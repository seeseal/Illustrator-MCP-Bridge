"""The published tool surface for 4.0.0 (P5 of the 2026-11-10 refactor plan).

What a client sees when it lists tools is decided here, in one place:

* **Descriptions** are one purpose line, one example and a pointer to the
  full guide, which is served as ``illustrator://tools/{name}``.
* **Input schemas** come from each operation's agent profile, declared beside
  its input model (``illustrator_mcp.agent_profile``, I6): generated ``title``
  noise and unreferenced definitions are dropped, and three tools are
  restructured (``execute_task`` without the ``payload`` route, the callbacks
  or ``batch.options``; ``execute_script`` with ``validation`` and ``safety``
  groups; ``preflight_check`` as its publication interface). This module only
  chooses the schema mode.

* **Removed arguments are refused at the registered boundary** with a pointer
  to the migration note, before anything is dispatched; the rule is the
  profile's, shared with ``dispatch`` for the other fronts.

Server-side validation is unchanged: the strict Pydantic models and the
compiled operation contracts still check every call.

The operation schema has two published forms. ``compact`` (default) describes
an operation as ``{task, targets, params}`` with loosely typed ``params``;
per-operation detail then comes from ``illustrator://ops/{name}`` and from
validation errors that name the valid fields. ``typed`` lists one schema per
operation, as 3.0.0 did: set ``ILLUSTRATOR_MCP_PUBLIC_SCHEMA=typed``.

``illustrator_execute_task`` is **deprecated as an MCP tool and not listed by
default** (owner's decision, 2026-11-15). On the regression benchmark both
models finished every task without it, with fewer tool errors
(docs/evidence/BENCHMARK_REPORT_2026-11-14.md, section "Ablation"). Its
implementation, the operation contracts and the typed Python entry points
stay; only what an agent is shown changes. While it is off:

* it is absent from ``list_tools`` and its operation catalogue
  (``illustrator://ops``) from the resource listings;
* a call to it is refused before dispatch, naming the setting below;
* the other tools' guides and the raw-script auto-tag warning do not send the
  caller to it.

``ILLUSTRATOR_MCP_ENABLE_EXECUTE_TASK=1`` lists it again for the transition.

``compact`` became the default on the 2026-11-13 benchmark run
(docs/evidence/BENCHMARK_RESULTS_2026-11-13.md): about half the cost per task of
``typed`` at the same task success, with invalid calls at 4 of 59 against
2 of 62, each repaired on the next call. That was one repetition per task.
"""
from __future__ import annotations

import functools
import json
import os
from typing import Any, Dict, List, Optional

MIGRATION_NOTE = "docs/MIGRATION_4.0.md"
SCHEMA_MODE_ENV = "ILLUSTRATOR_MCP_PUBLIC_SCHEMA"
SCHEMA_MODES = ("typed", "compact")
DEFAULT_SCHEMA_MODE = "compact"


_TASK = "illustrator_execute_task"
_SCRIPT = "illustrator_execute_script"

# The typed tool is deprecated as an MCP tool and off unless this is set.
ENABLE_TASK_ENV = "ILLUSTRATOR_MCP_ENABLE_EXECUTE_TASK"
# Resources that document only the typed tool; listed with it.
_TASK_RESOURCES = ("illustrator://ops", "illustrator://ops/{name}")
_TASK_DEPRECATION = f"Deprecated as an MCP tool; on only via {ENABLE_TASK_ENV}."


def execute_task_enabled() -> bool:
    """Whether the deprecated typed tool is exposed to MCP clients."""
    return (os.environ.get(ENABLE_TASK_ENV) or "").strip().lower() in ("1", "true", "on", "yes")


#: Tools removed from the MCP listing (I5, owner's decisions). Each stays an operation of the
#: Python SDK and the HTTP interface; an MCP call is refused before dispatch with this message.
HIDDEN_TOOLS = {
    "illustrator_set_reference": (
        "illustrator_set_reference is not exposed as an MCP tool since 2026-11-18 (see "
        f"{MIGRATION_NOTE}, section 12). To add a tracing reference, place the image with "
        "illustrator_place_file, then lock its layer, dim it and make it non-printable with "
        "illustrator_execute_script; illustrator_observe shows it. The reference's dominant-colour "
        "palette is available only through the Python SDK. During the transition, "
        "ILLUSTRATOR_MCP_EXPOSE_TOOLS=illustrator_set_reference lists it again."),
}


#: Lists hidden tools again, comma-separated (a transition switch, like ENABLE_TASK_ENV).
EXPOSE_TOOLS_ENV = "ILLUSTRATOR_MCP_EXPOSE_TOOLS"


def exposed_hidden_tools() -> frozenset:
    return frozenset(n.strip() for n in (os.environ.get(EXPOSE_TOOLS_ENV) or "").split(",") if n.strip())


def listed(name: str) -> bool:
    """Whether a registered tool is shown to clients and may be called by them."""
    if name in HIDDEN_TOOLS:
        return name in exposed_hidden_tools()
    return name != _TASK or execute_task_enabled()


def without_unlisted(text: str) -> str:
    """A guide text without what sends the caller to the typed tool while it is off."""
    if execute_task_enabled() or _TASK not in text:
        return text
    text = text.replace(f", unlike {_TASK}", "")
    text = text.replace(f"After {_TASK} returned", "After a mutating call returned")
    return "\n".join(line for line in text.split("\n") if _TASK not in line)


def effects_hint() -> str:
    """How the raw-script auto-tag warning ends: it names the typed tool only while that is listed."""
    if execute_task_enabled():
        return f" \u2014 use {_TASK} for operations whose effects must be known."
    return "."

#: One purpose line and one example per tool. The example is validated in tests.
PUBLISHED = {
    "illustrator_execute_script": (
        "Run raw ExtendScript in Illustrator. The last expression is the result; throw to fail the call.",
        {"params": {"script": "JSON.stringify({items: app.activeDocument.pageItems.length});", "read_only": True}}),
    "illustrator_execute_task": (
        "Apply structured operations (create, modify, style, text, group, layer, align, assert, measure) as one batch.",
        {"params": {"batch": {"operations": [
            {"task": "element_create", "params": {"type": "rect", "x": 40, "y": 40, "width": 200, "height": 120, "id": "box"}},
            {"task": "style_set_fill", "targets": {"type": "id", "ids": ["box"]}, "params": {"r": 0, "g": 150, "b": 136}}],
            "atomic": True}}}),
    "illustrator_job_status": (
        "Reconcile a job whose outcome is unknown, or fetch a retained job's full result. Never re-runs anything.",
        {"params": {"jobId": "job_1a2b3c", "detail": "full"}}),
    "illustrator_observe": (
        "See the artwork: an image of the artboard with a numbered map of items, their bounds and handles.",
        {"params": {"mode": "annotated", "map_detail": "compact"}}),
    "illustrator_document": (
        "Create, open, save, close, list or activate documents, or copy artwork between them. "
        "Open and a first activate also return a short overview: artboards, layers, named items, counts.",
        {"params": {"action": "open", "file_path": "C:/art/figure.ai"}}),
    "illustrator_export_document": (
        "Export the document or an artboard to PNG, JPG, SVG or PDF.",
        {"params": {"file_path": "C:/art/figure.png", "format": "png", "scale": 4.1667, "artboard_only": True}}),
    "illustrator_history": (
        "Undo, redo, or save and restore named checkpoints.",
        {"params": {"action": "undo"}}),
    "illustrator_place_file": (
        "Place an image or vector file into the document, linked or embedded.",
        {"params": {"file_path": "C:/art/photo.png", "x": 20, "y": 20}}),
    "illustrator_set_reference": (
        "Put a locked, non-printing reference image under the artwork, or clear it.",
        {"params": {"action": "set", "file_path": "C:/art/sketch.png", "opacity": 40}}),
    "illustrator_get_document": (
        "Read document structure (layers, items, positions), symbols, or application info.",
        {"params": {"max_items": 200}}),
    "illustrator_query_items": (
        "Find items with a target selector and return their identity, handles and bounds. A query "
        "does not look inside groups unless it sets \"recursive\": true.",
        {"params": {"targets": {"type": "query", "itemType": "TextFrame"}}}),
    "illustrator_preflight_check": (
        "Measure an artboard against publication limits at its printed size: output width, smallest "
        "font and stroke, image resolution, colour mode.",
        {"params": {"publication": {"output_width_mm": 89, "min_font_pt": 5, "min_stroke_pt": 0.25,
                                    "min_image_ppi": 300}}}),
    "illustrator_path_boolean": (
        "Unite, subtract, intersect or exclude paths.",
        {"params": {"operation": "unite", "subject": "shape_a", "clip": "shape_b"}}),
    "illustrator_path_import_svg": (
        "Create a path from SVG path data.",
        {"params": {"d": "M 10 10 L 110 10 L 110 60 Z", "id": "tri"}}),
    "illustrator_connection_status": (
        "Report whether Illustrator is reachable and which link is broken if not.",
        {"params": {"probe": True}}),
    "illustrator_verify_connection": (
        "Call first: launch Illustrator if needed, wait for the link, and say what the user must do if it fails.",
        {"params": {}}),
    "illustrator_search_tools": (
        "Search 120+ catalog operations (shapes, text, colour, effects, symbols, export, data merge, actions). "
        "Empty query lists categories.",
        {"params": {"query": "export png"}}),
    "illustrator_get_tool_schema": (
        "Arguments, notes and an example for one catalog operation.",
        {"params": {"name": "create_text"}}),
    "illustrator_invoke_tool": (
        "Run a catalog operation by exact name with arguments matching its schema.",
        {"params": {"name": "create_rectangle", "arguments": {"x": 40, "y": 40, "width": 200, "height": 120}}}),
}

_COMMON_NOTE = ("Default results are compact; detail='full' is a large diagnostic record. "
                "Coordinates are points; structured operations use artboard-relative Y-down.")


def schema_mode() -> str:
    mode = (os.environ.get(SCHEMA_MODE_ENV) or DEFAULT_SCHEMA_MODE).strip().lower()
    return mode if mode in SCHEMA_MODES else DEFAULT_SCHEMA_MODE


# ── descriptions ───────────────────────────────────────────────────────
def published_description(name: str, full: str) -> str:
    """Purpose, one example and where the rest is."""
    purpose, example = PUBLISHED.get(name, (None, None))
    if purpose is None:
        return full if name == _TASK else without_unlisted(full)
    lines = [purpose, "Example: " + json.dumps(example, separators=(",", ":"))]
    if name == _TASK:
        lines.append("Operation catalogue: illustrator://ops; one operation: illustrator://ops/{name}. "
                     "For boolean path operations use illustrator_path_boolean.")
        lines.append(_TASK_DEPRECATION)
    lines.append(f"Full guide: illustrator://tools/{name}. {_COMMON_NOTE}")
    return "\n".join(lines)


def tool_guide(name: str, full: str) -> str:
    """The complete guide for one tool, served as a resource."""
    return (full if name == _TASK else without_unlisted(full)).strip() + "\n"


# ── schemas ────────────────────────────────────────────────────────────
# The schema each tool publishes comes from its agent profile, declared beside its input model
# (illustrator_mcp.agent_profile, I6): this module only chooses the mode.


#: I4: the rules that hold across tools, sent once as the server's MCP ``instructions``. The
#: per-tool guides behind illustrator://tools/{name} were read zero times in recorded runs; these
#: rules are where a client shows them. At most about 1,200 characters (pinned by a test).
SERVER_INSTRUCTIONS = (
    "Rules for every Illustrator tool:\n"
    "- Coordinates in results are document points, [left, top, right, bottom], y up (top > bottom), "
    "not artboard-relative; artboard rectangles use the same space. Inputs that say otherwise "
    "(clip_box, probe_points, geometry helpers) are artboard-relative, y down.\n"
    "- In a script the value of the last expression is the result; a bare return is a syntax error. "
    "Enumeration values (justification, blendingMode, ...) serialise as {}: use String(x).\n"
    "- Address items by mcp_id or handle from a result. A name is a label and may repeat.\n"
    "- read_only: true promises the script only reads; the server then skips effect tracking and "
    "verification for it.\n"
    "- execution 'unknown' means Illustrator may have applied the change. Follow next "
    "(illustrator_job_status) before repeating an edit.\n"
    "- Every failure has error.retry: safe, inspect_first (look before repeating) or reconcile.\n"
    "- Open documents with illustrator_document and place files with illustrator_place_file, not "
    "app.open() in a script: a dialog can block Illustrator."
)


def published_schema(name: str, parameters: Dict[str, Any], mode: Optional[str] = None) -> Dict[str, Any]:
    """The input schema a client is shown for tool ``name`` (see ``agent_profile.project``)."""
    from illustrator_mcp.agent_profile import project
    return project(name, parameters, mode or schema_mode())


def definition_sizes(tools) -> Dict[str, Any]:
    """Characters of description plus compact-JSON schema per published tool."""
    rows = {tool.name: {"description": len(tool.description or ""),
                        "schema": len(json.dumps(tool.inputSchema, separators=(",", ":")))} for tool in tools}
    return {"tools": rows, "total": sum(row["description"] + row["schema"] for row in rows.values())}


# ── boundary enforcement ───────────────────────────────────────────────
from illustrator_mcp.agent_profile import removed_argument_error  # noqa: E402  (shared with dispatch)


def enforce_public_surface(fn, name: str):
    """Refuse removed arguments at the registered boundary, before dispatch."""
    if (name not in (_TASK, _SCRIPT) and name not in HIDDEN_TOOLS) or getattr(fn, "_public_surface_enforced", False):
        return fn

    @functools.wraps(fn)
    async def call(*args, **kwargs):
        params = kwargs.get("params") or (args[0] if args else None)
        if not listed(name):
            from illustrator_mcp.results import CanonicalResult, ExecutionStatus
            from illustrator_mcp.mcp_result import build_call_result
            from illustrator_mcp.presentation import present, requested_detail
            if name in HIDDEN_TOOLS:
                error = {"code": "E_TOOL_NOT_EXPOSED", "message": HIDDEN_TOOLS[name],
                         "suggestions": [f"See {MIGRATION_NOTE}. Nothing was dispatched."]}
            else:
                error = {"code": "E_TOOL_NOT_EXPOSED",
                         "message": (f"{name} is deprecated as an MCP tool and is not exposed by default; "
                                     f"start the server with {ENABLE_TASK_ENV}=1 to expose it during the transition."),
                         "suggestions": ["Use illustrator_execute_script. Nothing was dispatched."]}
            result = build_call_result(CanonicalResult(
                tool=name, execution=ExecutionStatus.FAILED, error=error,
                diagnostics={"dispatched": False}))
            return present(result, requested_detail(params))
        problem = removed_argument_error(name, params)
        if problem:
            from illustrator_mcp.results import CanonicalResult, ExecutionStatus
            from illustrator_mcp.mcp_result import build_call_result
            from illustrator_mcp.presentation import present, requested_detail
            result = build_call_result(CanonicalResult(
                tool=name, execution=ExecutionStatus.FAILED,
                error={"code": "E_REMOVED_IN_4_0", "message": problem,
                       "suggestions": [f"See {MIGRATION_NOTE}. Nothing was dispatched."]},
                diagnostics={"dispatched": False}))
            return present(result, requested_detail(params))
        return await fn(*args, **kwargs)

    call._public_surface_enforced = True
    return call


# ── installation ───────────────────────────────────────────────────────
def publish(tool):
    """The MCP ``Tool`` a client is shown for one registered tool."""
    from mcp.types import Tool as MCPTool
    return MCPTool(
        name=tool.name, title=tool.title,
        description=published_description(tool.name, tool.description or ""),
        inputSchema=published_schema(tool.name, tool.parameters),
        outputSchema=tool.output_schema, annotations=tool.annotations,
        icons=tool.icons, _meta=tool.meta)


def install(mcp) -> None:
    """Make ``list_tools`` publish the 4.0.0 surface and serve the full guides."""
    from illustrator_mcp.registration import registered_tool, registered_tools

    if getattr(mcp, "_public_surface_installed", False):
        return

    async def list_tools() -> List[Any]:
        return [publish(tool) for tool in registered_tools(mcp).values() if listed(tool.name)]

    # FastMCP registered its own bound method with the low-level server at
    # construction; the published listing replaces it there and on the object.
    mcp.list_tools = list_tools
    mcp._mcp_server.list_tools()(list_tools)

    # The typed tool's operation catalogue is listed only with the tool. It
    # stays readable by URI: validation errors of an enabled tool point to it.
    all_resources, all_templates = mcp.list_resources, mcp.list_resource_templates

    async def list_resources() -> List[Any]:
        found = await all_resources()
        return found if execute_task_enabled() else [r for r in found if str(r.uri) not in _TASK_RESOURCES]

    async def list_resource_templates() -> List[Any]:
        found = await all_templates()
        return found if execute_task_enabled() else [t for t in found if t.uriTemplate not in _TASK_RESOURCES]

    mcp.list_resources = list_resources
    mcp._mcp_server.list_resources()(list_resources)
    mcp.list_resource_templates = list_resource_templates
    mcp._mcp_server.list_resource_templates()(list_resource_templates)

    @mcp.resource("illustrator://tools/{name}")
    def tool_guide_resource(name: str) -> str:
        """The full guide for one tool: when to use it, options, examples and notes."""
        tool = registered_tool(mcp, name)
        if tool is None:
            return json.dumps({"error": f"unknown tool: {name}",
                               "tools": sorted(registered_tools(mcp))})
        return tool_guide(name, tool.description or "")

    mcp._public_surface_installed = True

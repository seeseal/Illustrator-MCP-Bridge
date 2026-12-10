"""The catalog front door: search, describe and invoke 120+ catalog operations, and verify the link.

An agent sees four small tools instead of a hundred schemas, as with the Premiere MCP bridge:

* ``illustrator_verify_connection`` launches Illustrator when it is not running, waits for the
  link (CEP panel or COM), and says plainly what the user must do when it cannot connect.
* ``illustrator_search_tools`` finds catalog operations by words or by category.
* ``illustrator_get_tool_schema`` returns one operation's arguments and an example.
* ``illustrator_invoke_tool`` validates the arguments and runs the operation through the same
  job, journal and document-pin pipeline as every other tool.

Search and schema need no host and answer with Illustrator closed.
"""
from __future__ import annotations

import asyncio
import glob
import os
import subprocess
import sys
import time
from typing import Any, Dict, Optional

from pydantic import Field

from illustrator_mcp import catalog
from illustrator_mcp.operations import operation, outcome_tool
from illustrator_mcp.results import CanonicalResult, ExecutionStatus, ToolOutcome, Verification, VerificationStatus
from illustrator_mcp.tools.base import (
    MutationInputBase, TOOL_ANNOTATIONS, ToolInputBase, canonical_tool, execute_jsx_tool,
)

SEARCH = "illustrator_search_tools"
SCHEMA = "illustrator_get_tool_schema"
INVOKE = "illustrator_invoke_tool"
VERIFY = "illustrator_verify_connection"


def _report(tool: str, data: dict, ok: bool = True, detail: str = "", warnings=None) -> ToolOutcome:
    return ToolOutcome(result=CanonicalResult(
        execution=ExecutionStatus.SUCCEEDED if ok else ExecutionStatus.FAILED,
        tool=tool, data=data,
        verification=Verification(status=VerificationStatus.PASSED if ok else VerificationStatus.FAILED,
                                  scope="catalog", detail=detail or ("ok" if ok else "failed")),
        warnings=list(warnings or [])))


# ── search ─────────────────────────────────────────────────────────────

class SearchToolsInput(ToolInputBase):
    """Find catalog operations."""
    query: str = Field(default="", max_length=200,
                       description="Words describing the task, e.g. 'export png at 2x' or 'round corners'. "
                                   "Empty lists the categories.")
    category: Optional[str] = Field(default=None, max_length=40, description="Only this category.")
    limit: int = Field(default=8, ge=1, le=60, description="Most matches.")
    with_schema: bool = Field(default=False, description="Include each match's input schema.")


@operation(name=SEARCH, annotations=TOOL_ANNOTATIONS[SEARCH])
@outcome_tool
async def illustrator_search_tools(params: SearchToolsInput) -> ToolOutcome:
    """Search the catalog of Illustrator operations (shapes, text, colour, effects, export, data merge...).

    CONTRACT: readOnly=True, destructive=False, idempotent=True, openWorld=False

    WHEN TO USE:
      - Before illustrator_invoke_tool, to find the exact operation name
      - With an empty query, to see the categories

    EXAMPLES:
      Find an operation by words:
        {"params": {"query": "export png"}}
      List one category with schemas:
        {"params": {"category": "text", "with_schema": true}}

    NOTES:
      - Needs no Illustrator; answers instantly
    """
    if params.category and params.category not in catalog.categories():
        return _report(SEARCH, {"categories": catalog.categories()}, ok=False,
                       detail=f"Unknown category {params.category!r}.")
    if not params.query and not params.category:
        return _report(SEARCH, {"total": len(catalog.load()), "categories": catalog.categories(),
                                "hint": "Search with words, or pass a category to list its operations."})
    found = catalog.search(params.query, params.category, params.limit)
    data: Dict[str, Any] = {"matches": [e.describe(full=params.with_schema) for e in found]}
    if not found:
        data["hint"] = "No match. Try other words, or an empty query for the categories."
    else:
        data["next"] = {"tool": INVOKE, "params": {"name": found[0].name, "arguments": {}}}
    return _report(SEARCH, data)


# ── schema ─────────────────────────────────────────────────────────────

class GetToolSchemaInput(ToolInputBase):
    """Describe one catalog operation."""
    name: str = Field(min_length=1, max_length=80, description="Catalog operation name from illustrator_search_tools.")


@operation(name=SCHEMA, annotations=TOOL_ANNOTATIONS[SCHEMA])
@outcome_tool
async def illustrator_get_tool_schema(params: GetToolSchemaInput) -> ToolOutcome:
    """Return a catalog operation's input schema, notes and a worked example.

    CONTRACT: readOnly=True, destructive=False, idempotent=True, openWorld=False

    EXAMPLES:
      Arguments of create_text:
        {"params": {"name": "create_text"}}

    NOTES:
      - Needs no Illustrator; answers instantly
    """
    entry = catalog.get(params.name)
    if entry is None:
        close = [e.name for e in catalog.search(params.name.replace("_", " "), limit=5)]
        return _report(SCHEMA, {"didYouMean": close}, ok=False, detail=f"No catalog operation {params.name!r}.")
    return _report(SCHEMA, entry.describe(full=True))


# ── invoke ─────────────────────────────────────────────────────────────

class InvokeToolInput(MutationInputBase):
    """Run one catalog operation."""
    name: str = Field(min_length=1, max_length=80, description="Catalog operation name.")
    arguments: Dict[str, Any] = Field(default_factory=dict, description="Arguments matching its schema.")
    timeout: Optional[float] = Field(default=None, gt=0, le=600, description="Seconds to wait for Illustrator.")

    @property
    def read_only(self) -> bool:
        entry = catalog.get(self.name)
        return bool(entry and entry.read_only)

    @property
    def lifecycle_kind(self) -> Optional[str]:
        entry = catalog.get(self.name)
        return entry.lifecycle if entry else None


def _refusal(message: str, **extra):
    from illustrator_mcp.errors import make_envelope
    return make_envelope(ok=False, error=message, **extra) if extra else make_envelope(ok=False, error=message)


@operation(name=INVOKE, annotations=TOOL_ANNOTATIONS[INVOKE])
@canonical_tool(INVOKE, reserve=True)
async def illustrator_invoke_tool(params: InvokeToolInput) -> "CallToolResult":
    """Run a catalog operation by name with validated arguments.

    CONTRACT: readOnly=False, destructive=True, idempotent=False, openWorld=True

    WHEN TO USE:
      - After illustrator_search_tools / illustrator_get_tool_schema gave the name and arguments

    EXAMPLES:
      Draw a rectangle:
        {"params": {"name": "create_rectangle", "arguments": {"x": 40, "y": 40, "width": 200, "height": 120, "fill": "#2a9d8f", "name": "card"}}}
      Export the artboard at 2x:
        {"params": {"name": "export_png", "arguments": {"path": "C:/out/card.png", "scale": 200}}}

    NOTES:
      - Coordinates are points, artboard-relative, y down
      - Items are referred to by name, "uuid:<id>" or "selection"
      - Arguments are checked against the schema before anything reaches Illustrator
    """
    entry = catalog.get(params.name)
    if entry is None:
        close = [e.name for e in catalog.search(params.name.replace("_", " "), limit=5)]
        return _refusal(f"No catalog operation {params.name!r}. Did you mean: {', '.join(close) or 'none'}? "
                        f"Use {SEARCH} to find one.")
    problem = catalog.validate(entry, params.arguments)
    if problem:
        return _refusal(f"Invalid arguments for {entry.name}: {problem}. "
                        f"{SCHEMA} with name={entry.name!r} shows the schema.")
    kwargs = {"timeout": params.timeout} if params.timeout else {}
    return await execute_jsx_tool(
        canonical=True,
        script=catalog.build_script(entry, params.arguments),
        command_type="catalog:" + entry.name,
        tool_name=INVOKE,
        params={"name": entry.name, "arguments": params.arguments},
        includes=["polyfills"],
        **kwargs,
    )


# ── verify ─────────────────────────────────────────────────────────────

class VerifyConnectionInput(ToolInputBase):
    """Make sure Illustrator is running and connected."""
    launch: bool = Field(default=True, description="Start Illustrator when it is not running.")
    wait_seconds: float = Field(default=90, ge=0, le=300,
                                description="How long to wait for Illustrator and the link to come up.")


def _illustrator_running() -> Optional[bool]:
    if sys.platform != "win32":
        try:
            out = subprocess.run(["pgrep", "-x", "Adobe Illustrator"], capture_output=True, timeout=5)
            return out.returncode == 0
        except Exception:
            return None
    try:
        out = subprocess.run(["tasklist", "/FI", "IMAGENAME eq Illustrator.exe", "/NH"],
                             capture_output=True, text=True, timeout=10)
        return "Illustrator.exe" in out.stdout
    except Exception:
        return None


def find_illustrator() -> Optional[str]:
    """The newest installed Illustrator executable, or None. ILLUSTRATOR_EXE overrides."""
    explicit = os.environ.get("ILLUSTRATOR_EXE")
    if explicit and os.path.exists(explicit):
        return explicit
    if sys.platform == "win32":
        roots = [os.environ.get("ProgramFiles", "C:/Program Files")]
        hits = []
        for root in roots:
            hits += glob.glob(os.path.join(root, "Adobe", "Adobe Illustrator*", "Support Files", "Contents",
                                           "Windows", "Illustrator.exe"))
        return sorted(hits)[-1] if hits else None
    hits = sorted(glob.glob("/Applications/Adobe Illustrator*/Adobe Illustrator.app"))
    return hits[-1] if hits else None


def _launch(path: str) -> None:
    if sys.platform == "win32":
        os.startfile(path)  # noqa: S606 (a fixed, discovered executable)
    else:
        subprocess.Popen(["open", "-a", path])


def heartbeat_path() -> str:
    base = os.environ.get("ILLUSTRATOR_MCP_TOKEN_DIR") or os.path.join(os.path.expanduser("~"), ".illustrator-mcp")
    return os.path.join(base, "panel-heartbeat.json")


def panel_heartbeat(now_ms: Optional[float] = None) -> dict:
    """What the panel's heartbeat file says: absent, fresh (written in the last 3 intervals) or stale."""
    import json
    try:
        with open(heartbeat_path(), encoding="utf-8") as f:
            record = json.load(f)
    except (OSError, ValueError):
        return {"state": "absent"}
    now_ms = time.time() * 1000 if now_ms is None else now_ms
    age = now_ms - float(record.get("writtenAtMs") or 0)
    interval = float(record.get("intervalMs") or 5000)
    fresh = record.get("status") != "unloaded" and age <= 3 * interval
    return {"state": "fresh" if fresh else "stale", "ageSeconds": round(age / 1000, 1),
            "status": record.get("status"), "endpoint": record.get("endpoint"),
            "hostVersion": record.get("hostVersion")}


async def _status() -> dict:
    from illustrator_mcp.tools.connection import ConnectionStatusInput, illustrator_connection_status
    outcome = await illustrator_connection_status.__outcome__(ConnectionStatusInput(probe=True, timeout=10))
    return dict(outcome.result.data or {})


@operation(name=VERIFY, annotations=TOOL_ANNOTATIONS[VERIFY])
@outcome_tool
async def illustrator_verify_connection(params: VerifyConnectionInput) -> ToolOutcome:
    """Check (and if needed establish) the link to Illustrator. Call this first in a session.

    CONTRACT: readOnly=True, destructive=False, idempotent=True, openWorld=True

    WHEN TO USE:
      - Once per session, before editing
      - After a connection error

    EXAMPLES:
      Launch if needed and wait:
        {"params": {}}
      Only check, never launch:
        {"params": {"launch": false, "wait_seconds": 0}}

    RESULT:
      data.ready is true when Illustrator answers. When it is false, data.userActionRequired
      and data.nextStep say what the user must do; do not retry other tools until then.
    """
    launched = None
    running = _illustrator_running()
    if running is False and params.launch:
        exe = find_illustrator()
        if exe is None:
            return _report(VERIFY, {"ready": False, "retry": False, "userActionRequired": True,
                                    "nextStep": "Illustrator is not installed where expected. Start Illustrator, "
                                                "or set ILLUSTRATOR_EXE to Illustrator.exe, then try again."},
                           ok=False, detail="Illustrator not found.")
        _launch(exe)
        launched = exe
    deadline = time.monotonic() + params.wait_seconds
    status = await _status()
    while not status.get("ready") and status.get("blockedAt") != "document" and time.monotonic() < deadline:
        await asyncio.sleep(2.0)
        status = await _status()
    blocked = status.get("blockedAt")
    ready = bool(status.get("ready")) or blocked == "document"
    data = {"ready": ready, "launched": launched, "illustratorRunning": _illustrator_running(),
            "blockedAt": blocked, "layers": status.get("layers"), "catalog": len(catalog.load())}
    if blocked == "document":
        data["note"] = "Connected; no document is open. Create one with create_document."
        data["nextStep"] = {"tool": INVOKE, "params": {"name": "create_document", "arguments": {"preset": "A4"}}}
    elif not ready:
        steps = status.get("recovery") or []
        heartbeat = panel_heartbeat()
        data["panelHeartbeat"] = heartbeat
        if blocked == "panel" and heartbeat.get("state") == "absent":
            steps = ["The MCP Control panel has not run in Illustrator. Install it (install-cep.bat), restart "
                     "Illustrator, and open Window > Extensions > MCP Control once; it then starts with Illustrator."]
        elif blocked == "panel" and heartbeat.get("state") == "fresh":
            steps = [f"The panel is running but not connected (status {heartbeat.get('status')!r}, endpoint "
                     f"{heartbeat.get('endpoint')}). Check that this server listens on that endpoint, then press "
                     "Connect in the panel."]
        elif blocked == "panel" and heartbeat.get("state") == "stale":
            steps = ["The panel stopped writing its heartbeat: it was closed, or Illustrator is frozen or busy. "
                     "Open Window > Extensions > MCP Control, or wait for Illustrator to finish."]
        data.update({"retry": False, "userActionRequired": True,
                     "nextStep": " ".join(steps) if steps else
                     "Open Illustrator and the MCP Control panel (Window > Extensions > MCP Control)."})
    return _report(VERIFY, data, ok=ready, detail="Illustrator is connected." if ready else f"Blocked at {blocked}.")

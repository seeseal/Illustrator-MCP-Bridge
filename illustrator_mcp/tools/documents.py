"""
Document operation tools for Adobe Illustrator.

This module is a thin facade that re-exports all document-related tools
from sub-modules. External code can continue to import from here.

Sub-modules:
  _models.py  — shared Pydantic models and enums
  _export.py  — illustrator_export_document
  _history.py — illustrator_history (undo/redo/checkpoints)
  _place.py   — illustrator_place_file, illustrator_set_reference

The document CRUD tool (illustrator_document) remains here since it is
small and has no shared dependencies.
"""

import json
import logging

from pydantic import Field

from illustrator_mcp.operations import operation
from illustrator_mcp import templates
from illustrator_mcp.tools.base import execute_jsx_tool, TOOL_ANNOTATIONS, canonical_tool
from illustrator_mcp.tools.cadence import (
    forget_document,
)
from illustrator_mcp.utils import escape_path_for_jsx
# Re-export for backward-compat: tests patch these at
# "illustrator_mcp.tools.documents.execute_script_with_context"
from illustrator_mcp.proxy_client import (            # noqa: F401
    execute_script_with_context,
    format_envelope,
)

logger = logging.getLogger(__name__)


# ── Re-exports from sub-modules ──────────────────────────────────────
# Importing triggers @operation() registration for each tool.

from illustrator_mcp.tools._models import (          # noqa: F401, E402
    ExportFormat,
    DocumentInput,
    ExportDocumentInput,
)
from illustrator_mcp.tools._export import (           # noqa: F401, E402
    illustrator_export_document,
)
from illustrator_mcp.tools._history import (          # noqa: F401, E402
    HistoryInput,
    illustrator_history,
)
from illustrator_mcp.tools._place import (            # noqa: F401, E402
    PlaceFileInput,
    SetReferenceInput,
    illustrator_place_file,
    illustrator_set_reference,
    _place_item_impl,
    _extract_dominant_colors,
    _SET_REFERENCE_JSX,
    _REFERENCE_LAYER_NAME,
    _TRACEABLE_EXTENSIONS,
)


# ── Document CRUD (kept here — small, no shared deps) ────────────────

_DOC_NAME = "illustrator_document"


@operation(name=_DOC_NAME, annotations=TOOL_ANNOTATIONS[_DOC_NAME])
@canonical_tool(_DOC_NAME, reserve=True)
async def illustrator_document(params: DocumentInput) -> "CallToolResult":
    """Manage documents or copy explicit artwork between document artboards.

    CONTRACT: readOnly=False, destructive=True, idempotent=False, openWorld=True

    WHEN TO USE:
      - Starting a new illustration (action='create')
      - Opening an existing .ai file (action='open', file_path required)
      - Saving current work (action='save', file_path for save-as)
      - Closing the active document (action='close')

    EXAMPLES:
      Create:
        {"params": {"action": "create", "width": 800, "height": 600, "color_mode": "RGB"}}
      Open:
        {"params": {"action": "open", "file_path": "C:/art/figure.ai"}}
      Save under a new name:
        {"params": {"action": "save", "file_path": "C:/art/figure_v2.ai"}}
      Close, saving first:
        {"params": {"action": "close", "save_before_close": true}}
      Open a large figure, waiting up to 3 minutes:
        {"params": {"action": "open", "file_path": "C:/art/figure.ai", "timeout": 180}}
      Write an EPS copy; the open document stays bound to its .ai:
        {"params": {"action": "save", "file_path": "C:/art/figure.eps", "save_copy": true}}

    NOTES:
      - close without save_before_close=True discards unsaved changes
      - open/save interact with the filesystem (openWorld)
      - Tokens: every result names a document's token documentToken; every input
        that takes one ends in _document_token. create and open return the new
        document's documentToken, so no list call is needed. The older key token
        is still returned beside it and is deprecated
      - list exposes live document tokens without changing the shared pin
      - open, and the first activate of a document in a session, add data.overview:
        artboards, layers, named items with their type (nameCount where a name
        repeats in the document), unnamed items counted by type, within 1,500
        characters; omitted items are counted. Bounds, text and styles are not in
        it: use illustrator_observe or a script. A later activate of an unchanged
        document returns one line instead
      - activate requires expected_document_token and explicitly changes the pin
      - save/close reject a mismatching active document; close never repins
      - copy requires explicit source handles and tokens; destination must be active
      - copy preserves artboard-relative placement and reports owned cleanup
      - copy takes up to 200 handles and is time-bounded: when it runs out of time it
        keeps the copies made and returns execution "partial", COPY_TIME_BUDGET and
        data.remainingHandles for the next call. Copy a group's handle rather than its
        members; never duplicate() across documents in a raw-script loop
      - copy makes the source the active document twice, briefly, to read it (an
        inactive document is far slower to read) and returns to the destination each
        time; data.activation says whether the destination's context came back unchanged
      - open waits max(configured timeout, 30 s + 2 s/MB), at most 300 s, or `timeout`.
        An open that finishes after the call timed out is not lost: illustrator_job_status
        on its jobId returns job.openedDocument and nextStep activate with its token
      - save-as writes the extension's format (.ai, .eps, .pdf; others are refused) and
        re-binds the document to that file, as Illustrator does; save_copy instead writes
        a copy and leaves the open document bound to its own file. save_copy refuses an
        existing file_path unless overwrite is true; the old file is then kept as a
        backup until the new one is verified, and an open document's file is never replaced
      - save and close-with-save return data.saveReport: what was observed on the
        destination file (fileMetadata, fileExists, bytes, saved flags, outputCheck).
        A document that was never saved is refused before any native save
    """
    action = params.action

    if action == "copy":
        from illustrator_mcp.tools._document_copy import copy_artwork
        return await copy_artwork(params)

    if action == "list":
        return _with_document_token(await execute_jsx_tool(canonical=True, reply_policy="document",
            script="JSON.stringify({ok:true,data:mcpDocList()})",
            command_type="list_documents", tool_name=_DOC_NAME, includes=["doc_session"]), "list")
    if action == "activate":
        if not params.expected_document_token:
            return await _activate_without_token()
        return await _with_overview(_with_document_token(_refused_activation(await execute_jsx_tool(
            canonical=True, reply_policy="document",
            script="JSON.stringify(mcpDocActivate(" + json.dumps(params.expected_document_token) + "))",
            command_type="activate_document", tool_name=_DOC_NAME, includes=["doc_session"]),
            params.expected_document_token), "activate"), "activate")

    if action == "create":
        color_space = "RGB" if params.color_mode.upper() == "RGB" else "CMYK"
        name = params.name or "Untitled"
        # Escape the title like every other string sent to the host.
        #
        # This was interpolated raw, so a document name was a hole straight
        # into the script: a name containing a double quote produced
        # "S005 JavaScript syntax error: Expected: ;", a name containing a
        # backslash was silently corrupted, and a name of
        # '"; app.beep(); var z="' RAN — reporting ok:true for a document
        # called "Untitled-1" whose requested name had quietly vanished.
        title_line = f'preset.title = "{escape_path_for_jsx(name)}";'
        script = templates.DOC_CREATE.substitute(
            width=params.width,
            height=params.height,
            color_space=color_space,
            title_line=title_line,
            requested_name=json.dumps(name),
        )
        return _with_document_token(await execute_jsx_tool(
            canonical=True, reply_policy="document",
            script=script,
            command_type="create_document",
            tool_name="illustrator_document",
            params={"action": action, "width": params.width, "height": params.height,
                    "color_mode": params.color_mode, "name": name}
        ), "create")
    elif action == "open":
        path = escape_path_for_jsx(params.file_path)
        script = templates.DOC_OPEN.substitute(path=path)
        outcome = await execute_jsx_tool(
            canonical=True, reply_policy="document",
            script=script,
            command_type="open_document",
            tool_name="illustrator_document",
            params={"action": action, "file_path": params.file_path},
            timeout=params.timeout if params.timeout is not None else open_budget(params.file_path),
        )
        _record_opened(outcome, params.file_path)
        return await _with_overview(_with_document_token(outcome, "open"), "open")
    elif action == "save":
        from illustrator_mcp.tools import _save_report
        if params.file_path:
            if templates.save_as_options_class(params.file_path) is None:
                # F4a: the extension chooses the format; anything else is refused before dispatch.
                return format_envelope({"error": (
                    "Save-as writes .ai, .eps or .pdf, chosen by the extension of file_path; "
                    f"'{params.file_path}' has none of them. For PNG, JPG or SVG use "
                    "illustrator_export_document. Nothing was dispatched.")},
                    diagnostics={"dispatched": False, "effects": {"created": [], "modified": [], "deleted": [],
                                                                  "complete": True}})
            if params.save_copy:
                from illustrator_mcp.tools._save_copy import save_copy
                return await save_copy(params)
            path = escape_path_for_jsx(params.file_path)
            script = templates.DOC_SAVE_AS.substitute(path=path)
            kind = "save_as"
        else:
            script = templates.DOC_SAVE
            kind = "save"
        outcome = await execute_jsx_tool(
            canonical=True, reply_policy="document",
            script=script,
            command_type="save_document",
            tool_name="illustrator_document",
            params={"action": action, "file_path": params.file_path},
            timeout=params.timeout,
        )
        _save_report.mark_refusal(outcome)
        _save_report.apply(outcome, kind)
        return outcome
    elif action == "close":
        save_opt = "SaveOptions.SAVECHANGES" if params.save_before_close else "SaveOptions.DONOTSAVECHANGES"
        script = templates.DOC_CLOSE.substitute(save_option=save_opt)
        # Whose cadence is about to become meaningless.
        from illustrator_mcp.execution.document_intent import active
        context = active.get()
        closing = context.target_token if context is not None else params.expected_document_token
        result = await execute_jsx_tool(
            canonical=True, reply_policy="document",
            script=script,
            command_type="close_document",
            tool_name="illustrator_document",
            params={"action": action, "save_before_close": params.save_before_close}
        )
        if params.save_before_close:
            from illustrator_mcp.tools import _save_report
            _save_report.mark_refusal(result)
            _save_report.apply(result, "close")
        # A closed document's unverified-mutation count must not carry over to
        # whatever document becomes active next, which would fire a checkpoint
        # against a document that had not been touched.
        execution = (result.result.execution.value if hasattr(result, "result")  # a ToolOutcome (Q9.3)
                     else (getattr(result, "structuredContent", None) or {}).get("execution"))
        if execution == "succeeded":
            closing = closing or (context.target_token if context is not None else None)
            forget_document(closing)
            # Every client session that pinned the closed document loses the pin.
            from illustrator_mcp.execution.client_session import forget_pin
            if closing:
                forget_pin(closing)
            from illustrator_mcp import overview
            overview.forget(closing)
        return result


#: F1 of the 2026-11-19 figure-edit plan: open waits 30 s plus this many seconds per MB.
OPEN_SECONDS_PER_MB = 2.0
OPEN_BASE_SECONDS = 30.0
OPEN_MAX_SECONDS = 300.0


def open_budget(file_path: str) -> float:
    """Seconds an open may take: ``max(configured, 30 s + 2 s/MB)``, at most 300 s.

    The configured timeout is a floor, so a raised one is never lowered. File size does not
    determine open time (links, fonts, effects); a slow small file needs the explicit
    ``timeout``, and a late open is still recoverable through illustrator_job_status.
    The budget covers the ``app.open`` evaluation only; the overview is a separate call.
    """
    import os
    from illustrator_mcp.config import config
    try:
        megabytes = os.path.getsize(file_path) / (1024 * 1024)
    except (OSError, TypeError, ValueError):
        megabytes = 0.0
    return min(OPEN_MAX_SECONDS, max(float(config.timeout), OPEN_BASE_SECONDS + OPEN_SECONDS_PER_MB * megabytes))


def _record_opened(outcome, requested_path) -> None:
    """Write the opened document to the job record before the overview is requested (F1).

    Only a successful open within its own call reaches here with a pin: accept_lifecycle
    pinned the binding of the same evaluation. A late completion is recorded by the dispatch
    policy instead, and never pins.
    """
    result = getattr(outcome, "result", None)
    if result is None or getattr(result.execution, "value", result.execution) != "succeeded":
        return
    from illustrator_mcp.execution import get_coordinator
    from illustrator_mcp.execution.document_intent import active
    state = active.get()
    job = getattr(state, "job", None)
    token = getattr(state, "target_token", None)
    if job is None or not token:
        return
    observed = state.observed or {}
    coordinator = get_coordinator()
    coordinator.record_opened_document(job.job_id, token,
                                       observed.get("name") if observed.get("token") == token else None,
                                       requested_path)
    coordinator.mark_opened_document_pinned(job.job_id)


def _with_document_token(outcome, action: str):
    """G3 (schematic feedback plan 2026-11-26): every result names a document's token ``documentToken``.

    The host's ``mcpDocBind`` rows keep their own key ``token``, which Python and other host
    scripts read; it stays in the result as a deprecated alias (D6). ``create`` and ``open``
    had no token at all: theirs is the binding of the same evaluation, the one that pinned the
    session (``accept_lifecycle``), and it is added only to a succeeded outcome.
    """
    from illustrator_mcp.execution.document_intent import active, with_document_token
    result = getattr(outcome, "result", None)
    if result is None or getattr(result.execution, "value", result.execution) != "succeeded":
        return outcome
    data = result.data
    if action == "list" and isinstance(data, dict):
        data = dict(data)
        if isinstance(data.get("documents"), list):
            data["documents"] = [with_document_token(row) for row in data["documents"]]
        if isinstance(data.get("active"), dict):
            data["active"] = with_document_token(data["active"])
        result.data = data
    elif action == "activate" and isinstance(data, dict):
        result.data = with_document_token(data)
    elif action in ("create", "open") and isinstance(data, dict):
        state = active.get()
        token = getattr(state, "target_token", None) if state is not None else None
        observed = (getattr(state, "observed", None) or {}) if state is not None else {}
        if token and getattr(state, "pin_transition", False) and observed.get("token") == token:
            result.data = {**data, "documentToken": token}
    return outcome


def _refused_activation(outcome, token):
    """An activate the host refused is a failed call, not a succeeded one carrying ``ok: false``.

    ``mcpDocActivate`` reports a closed, unknown or absent token as
    ``{ok: false, status, message}`` with no ``error`` key, which the reply classifier read as
    success. The pin was never at risk (only ``ok: true`` re-pins), but the public result said
    ``succeeded`` and the overview then described whichever document was active. Found while
    implementing F2 of the 2026-11-19 figure-edit plan.
    """
    result = getattr(outcome, "result", None)
    if result is None or getattr(result.execution, "value", result.execution) != "succeeded":
        return outcome
    data = result.data
    if not (isinstance(data, dict) and data.get("ok") is False):
        return outcome
    from illustrator_mcp.results import CanonicalResult, ExecutionStatus, ToolError, ToolOutcome
    status = data.get("status") or "refused"
    refused = CanonicalResult.model_validate({
        **result.model_dump(by_alias=True),
        "execution": ExecutionStatus.FAILED.value,
        "error": ToolError(
            code="DOCUMENT_TOKEN_INVALID",
            message=(f"activate refused for {token} ({status}): "
                     f"{data.get('message') or 'the token is not a live document'} "
                     "Nothing was activated and the pin is unchanged. List the open documents for a live token."),
            # G3: documentToken is the public name; token is a deprecated alias (D6).
            details={"status": status, "documentToken": token, "token": token, "boundName": data.get("boundName")},
            nextStep={"tool": "illustrator_document", "params": {"action": "list"}}).model_dump(by_alias=True),
        "diagnostics": {**result.diagnostics, "activated": False},
    })
    return ToolOutcome(result=refused, attachments=list(outcome.attachments))


async def _activate_without_token():
    """activate without a token: refused, with the open documents and their tokens (I2).

    The list is read with the same call as action=list, so the caller can pick a token without a
    second round trip. Nothing is activated.
    """
    from illustrator_mcp.results import CanonicalResult, ExecutionStatus, ToolError, ToolOutcome
    message = ("activate requires expected_document_token. The open documents and their tokens are in "
               "error.details.documents; repeat activate with the token of the one you want.")
    listed = await execute_jsx_tool(canonical=True, reply_policy="document",
        script="JSON.stringify({ok:true,data:mcpDocList()})",
        command_type="list_documents", tool_name=_DOC_NAME, includes=["doc_session"])
    result = getattr(listed, "result", None)
    if result is None or getattr(result.execution, "value", result.execution) != "succeeded":
        return format_envelope({"error": message.split(". ")[0] + "; use action=list to obtain live tokens"})
    data = result.data if isinstance(result.data, dict) else {}
    documents = [{"documentToken": d.get("token"), "token": d.get("token"), "name": d.get("name")}
                 for d in (data.get("documents") or []) if isinstance(d, dict)]
    active = data.get("active") if isinstance(data.get("active"), dict) else {}
    # A new result: the list's own result belongs to its retained job record.
    return ToolOutcome(result=CanonicalResult(
        execution=ExecutionStatus.FAILED, tool=_DOC_NAME, jobId=result.job_id,
        error=ToolError(code="E_INVALID_PARAMS", message=message,
                        details={"documents": documents, "activeDocumentToken": active.get("token"),
                                 "activeToken": active.get("token")}),
        diagnostics={"activated": False}))


def _note_open_without_overview(result) -> None:
    """The open succeeded and the overview did not come back (F1, decision 8: keep unknown).

    A timed-out overview leaves the job unknown (the host request is still outstanding and the
    host fence stays), so the public result becomes ``unknown``. It still names the document
    that opened and was pinned, and says that only the overview is missing, so the caller
    waits and reads it instead of opening it again.
    """
    from illustrator_mcp.execution import JobStatus, get_coordinator
    from illustrator_mcp.execution.document_intent import active
    state = active.get()
    job = getattr(state, "job", None)
    record = get_coordinator().get(job.job_id) if job is not None else None
    opened = record.opened_document if record is not None else None
    if not opened or record.status is not JobStatus.UNKNOWN:
        # Any other overview failure leaves a succeeded open with its warning, as before.
        return
    data = result.data if isinstance(result.data, dict) else ({"value": result.data} if result.data is not None else {})
    result.data = {**data, "openedDocument": {
        "documentToken": opened.get("token"), "token": opened.get("token"), "name": opened.get("name"),
        "requestedPath": opened.get("requestedPath"), "pinned": bool(opened.get("pinned")),
        "overview": "missing"}}
    result.warnings = list(result.warnings or []) + [
        f"The document '{opened.get('name')}' ({opened.get('token')}) is open and pinned; only its "
        "overview is missing, because Illustrator did not answer that request in time. Do not "
        "open it again: wait for Illustrator (illustrator_job_status on this jobId), then read "
        "the document with illustrator_observe or illustrator_get_document."]


async def _with_overview(outcome, action: str):
    """Add a bounded document overview to a successful open or activate (default since 2026-11-17).

    One extra host evaluation, bounded by the Q6 snapshot item budget. A failure to read it is a
    warning; it never changes the outcome of the open or activate itself. ``OVERVIEW_ON_OPEN=0``
    turns it off; ``overview`` in ILLUSTRATOR_MCP_EXPERIMENTAL still turns it on.
    """
    from illustrator_mcp import experimental
    from illustrator_mcp.config import config as _config
    if not (_config.overview_on_open or experimental.enabled("overview")):
        return outcome
    result = getattr(outcome, "result", None)
    if result is None or getattr(result.execution, "value", result.execution) != "succeeded":
        return outcome
    from illustrator_mcp import overview
    from illustrator_mcp.config import config
    from illustrator_mcp.utils.response import require_jsx_payload
    try:
        response = await execute_script_with_context(
            script=overview.overview_script(config.effects_snapshot or 1000),
            command_type="document_overview", tool_name=_DOC_NAME, includes=["doc_session"])
        payload = require_jsx_payload(response, context="document_overview", required_keys=("doc", "layers"))
        summary = overview.for_result(payload, action)
    except Exception as exc:
        result.warnings = list(result.warnings or []) + [f"Document overview unavailable: {exc}"]
        if action == "open":
            _note_open_without_overview(result)
        return outcome
    data = result.data if isinstance(result.data, dict) else ({"value": result.data} if result.data is not None else {})
    result.data = {**data, "overview": summary}
    return outcome

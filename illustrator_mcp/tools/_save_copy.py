"""``illustrator_document`` save with ``save_copy`` (F4b of the 2026-11-19 figure-edit plan).

Writes a copy in the format of the destination's extension (.ai, .eps, .pdf) from a temporary
copy of the saved file, so the open document keeps its name, path and saved state. It shares
vector export's copy route and its cleanup contract: the temporary copy is recorded on the job
before dispatch, is never deleted while completion is unknown, and is deleted afterwards only
on the host's affirmative cleanup record (``ExportFiles.settle_temp_copy``).
"""
from __future__ import annotations

import os

from illustrator_mcp import templates
from illustrator_mcp.execution import get_coordinator
from illustrator_mcp.proxy_client import execute_script_with_context, format_envelope
from illustrator_mcp.tools.base import declare_effects
from illustrator_mcp.utils import escape_path_for_jsx

#: Default wait for a copy save, as vector export uses.
SAVE_COPY_TIMEOUT = 120.0

_SIGNATURES = {".pdf": (b"%PDF-",), ".eps": (b"%!PS", b"\xc5\xd0\xd3\xc6")}


def _refuse(message, diagnostics):
    return format_envelope({"error": message}, diagnostics={**diagnostics, "dispatched": False})


async def save_copy(params):
    target = os.path.abspath(params.file_path)
    diagnostics = {"effects": declare_effects(complete=True), "file_path": target,
                   "requested_file_path": params.file_path, "route": "copy_save"}
    if os.path.islink(target) or os.path.isdir(target):
        return _refuse("save_copy destination must be a regular file path, not a directory or symbolic link.",
                       diagnostics)
    replacing = False
    if os.path.exists(target):
        if not getattr(params, "overwrite", False):
            # Refused before dispatch (decision 3); the host checks again.
            return _refuse(f"SAVE_COPY_DESTINATION_EXISTS: {target} already exists; save_copy does not replace "
                           "files unless overwrite is true. Choose a new file_path, or pass overwrite: true to "
                           "replace it. Nothing was dispatched.", diagnostics)
        # Replacing moves the existing file aside before the host writes. That must never happen
        # to a file an open document is bound to, so the open documents are read first.
        problem = await _open_document_conflict(target)
        if problem:
            return _refuse(problem, diagnostics)
        replacing = True
        diagnostics["overwrite"] = True

    import tempfile
    import uuid
    from illustrator_mcp.execution.export_files import cleanup_record_from, reserve_export_files
    copy_path = os.path.join(tempfile.gettempdir(), f"mcp-savecopy-{uuid.uuid4().hex}.ai")
    script = templates.SAVE_COPY.substitute(path=escape_path_for_jsx(target),
                                            copy_path=escape_path_for_jsx(copy_path))
    coordinator = get_coordinator()
    coordinator.assert_host_available()
    job = coordinator.get(coordinator.active_job_id)
    warnings = []
    owner = None
    try:
        # "replace" keeps a sibling backup of the existing file until the new one is verified, and
        # puts it back when the host fails (ExportFiles.finalize), exactly as export does.
        owner = reserve_export_files(coordinator, job, target, overwrite="replace" if replacing else "fail")
        if not os.path.exists(os.path.dirname(target)):
            os.makedirs(os.path.dirname(target), exist_ok=True)
            warnings.append("Created directory: " + os.path.dirname(target))
        owner.prepare()
        owner.record_temp_copy(copy_path)
    except OSError as exc:
        if owner is not None:
            owner.host_finished = True
        return format_envelope({"error": str(exc)}, diagnostics={
            **diagnostics, "exportFiles": owner.snapshot() if owner is not None else None, "dispatched": False})

    response = await execute_script_with_context(
        script=script, command_type="save_copy_document", tool_name="illustrator_document",
        params={"action": "save", "file_path": target, "save_copy": True},
        timeout=params.timeout if params.timeout is not None else SAVE_COPY_TIMEOUT)

    from illustrator_mcp.response_classification import host_reported_success
    owner.request_token = response.get("requestToken") or owner.request_token
    record = coordinator.get(job.job_id)
    owner.host_finished = not record.awaiting_host and response.get("execution") != "unknown"
    owner.host_ok = host_reported_success(response)
    if owner.host_finished:
        owner.temp_copy_cleanup = cleanup_record_from(response)
    diagnostics["exportFiles"] = owner.finalize()
    from illustrator_mcp.tools._export import temp_copy_warnings
    warnings.extend(temp_copy_warnings(owner))
    if owner.retained:
        diagnostics["nextStep"] = {"tool": "illustrator_job_status",
                                   "params": {"jobId": job.job_id, "finalize_export": True}}

    if owner.host_ok and owner.host_finished:
        problem = _output_problem(target, response)
        if problem:
            diagnostics.update(output_verified=False)
            return format_envelope({"error": problem}, context="save_copy_document",
                                   warnings=warnings, diagnostics=diagnostics)
        diagnostics["output_verified"] = True
        from illustrator_mcp.tools._save_report import eps_needed_fonts, needed_fonts_warning
        fonts = eps_needed_fonts(target)
        if fonts:
            diagnostics["neededFonts"] = fonts
            warnings.append(needed_fonts_warning(target))
    return format_envelope(response=response, context="save_copy_document",
                           warnings=warnings, diagnostics=diagnostics)


async def _open_document_conflict(target):
    """Why ``target`` cannot be replaced, or None: no open document may be bound to it.

    Unreadable is a refusal: without the list, replacing could move an open document's own file.
    """
    import json
    from illustrator_mcp.utils.response import require_jsx_payload
    script = ("(function(){var out=[];for(var i=0;i<app.documents.length;i++){"
              "try{out.push(app.documents[i].fullName.fsName);}catch(e){}}"
              "return JSON.stringify({paths:out});})()")
    try:
        response = await execute_script_with_context(
            script=script, command_type="save_copy_open_documents", tool_name="illustrator_document", timeout=10.0)
        if response.get("error") or response.get("execution") == "unknown":
            raise ValueError(str(response.get("error") or "outcome unknown"))
        paths = require_jsx_payload(response, context="save copy open documents", required_keys=("paths",))["paths"]
        if not isinstance(paths, list):
            raise ValueError("no list of paths")
    except Exception as exc:  # any unreadable answer refuses; nothing has been touched
        return ("SAVE_COPY_OVERWRITE_UNCONFIRMED: could not read which files the open documents are bound to "
                f"({str(exc)[:200]}), so {target} was not replaced. Nothing was changed.")
    wanted = os.path.normcase(os.path.abspath(target))
    for path in paths:
        if isinstance(path, str) and os.path.normcase(os.path.abspath(path)) == wanted:
            return (f"SAVE_COPY_DESTINATION_OPEN: {target} is the file of a document open in Illustrator. "
                    "save_copy does not replace an open document's file: use action save to save that document, "
                    "or close it first. Nothing was changed.")
    return None


def _output_problem(path, response):
    """Why a reported copy cannot be accepted, or None: a non-empty file with its format's
    signature (PDF, EPS), and an open document still bound to its own file and still saved."""
    from illustrator_mcp.utils.response import require_jsx_payload, JsxPayloadError
    try:
        data = require_jsx_payload(response, context="save copy")
    except JsxPayloadError as exc:
        return "Save copy verification failed: " + str(exc)
    try:
        with open(path, "rb") as handle:
            head = handle.read(16)
    except OSError as exc:
        return f"save_copy reported success but {path} cannot be read: {exc}"
    if not head:
        return f"save_copy reported success but {path} is empty."
    signatures = _SIGNATURES.get(os.path.splitext(path)[1].lower())
    if signatures and not head.startswith(signatures):
        return f"save_copy reported success but {path} does not start with the {os.path.splitext(path)[1]} signature."
    before, after = data.get("sourcePathBefore"), data.get("sourcePath")
    if before and (not after or str(before).lower() != str(after).lower()):
        return (f"The open document is no longer bound to {before} after save_copy (now {after}). "
                "Inspect it before saving.")
    if data.get("sourceSaved") is False:
        return "The open document's saved state changed during save_copy. Inspect it before saving."
    return None

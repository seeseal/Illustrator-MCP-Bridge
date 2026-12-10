"""Editing ownership in the shared service (Q3 of the 2026-11-13 refactor plan).

Several clients may be attached; one owns editing. What a client that is not
the owner may call is decided by the arguments of the call, not the tool name,
from the one table below. A test fails when a tool or an input field has no
entry, so a new option cannot default to allowed.

Ownership rules:

* The first call that needs ownership while nobody owns editing claims it.
* It is released when the owner's MCP session ends, or by the user
  (``illustrator-mcp release``). The user's release is refused while the owner
  has an active or unresolved job.
* A client that held ownership and lost it by release cannot reclaim it
  implicitly, so a delayed call from a former owner is refused.
* While a call holds the execution slot for longer than ``BUSY_AFTER_S``, any
  call that needs the slot is refused at once (the busy reply) and not run.
  Calls needing no host evaluation are answered without waiting.

None of this applies to the embedded single-client mode.
"""
from __future__ import annotations

import threading
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, FrozenSet, Optional

#: Start from VectorCraft's 2 s, as the plan says; adjust once measured.
BUSY_AFTER_S = 2.0

READ = "read"            # allowed to every attached client; may use the host
STATUS = "status"        # allowed to every client; needs no host evaluation
OWNER = "owner"          # editing owner only
JOB_RECOVERY = "job"     # the job's own client session, else the editing owner

_Rule = Callable[[Dict[str, Any]], str]


@dataclass(frozen=True)
class Access:
    rule: _Rule
    #: Every input field of the tool, each considered when writing ``rule``.
    reviewed: FrozenSet[str]
    note: str = ""


def _always(kind: str) -> _Rule:
    return lambda params: kind


def _job_status(params):
    if params.get("finalize_export") or params.get("acknowledge_unknown"):
        return JOB_RECOVERY
    return STATUS


def _observe(params):
    # target_document_token selects the transient mode: it activates another
    # document and restores the outer one, a change of host state. Without it,
    # observe renders the active document and changes nothing.
    return OWNER if params.get("target_document_token") else READ


def _connection_status(params):
    return READ if params.get("probe") else STATUS


def _invoke_tool(params):
    from illustrator_mcp import catalog
    entry = catalog.get(params.get("name") or "")
    # A catalog entry's read_only flag is ours, reviewed with its body; unknown names need ownership.
    return READ if entry is not None and entry.read_only and not entry.lifecycle else OWNER


ACCESS: Dict[str, Access] = {
    "illustrator_search_tools": Access(_always(STATUS), frozenset(
        {"category", "detail", "expected_document_token", "limit", "query", "with_schema"}),
        "reads the in-process catalog; nothing reaches the host"),
    "illustrator_get_tool_schema": Access(_always(STATUS), frozenset(
        {"detail", "expected_document_token", "name"})),
    "illustrator_verify_connection": Access(_always(READ), frozenset(
        {"detail", "expected_document_token", "launch", "wait_seconds"}),
        "may start Illustrator; probes with a read-only script"),
    "illustrator_invoke_tool": Access(_invoke_tool, frozenset(
        {"arguments", "detail", "expected_document_token", "jobId", "name", "timeout"}),
        "read-only catalog operations are READ; every other one needs editing ownership"),
    "illustrator_query_items": Access(_always(READ), frozenset(
        {"debug", "detail", "expected_document_token", "include_handles", "include_trace", "targets"})),
    "illustrator_get_document": Access(_always(READ), frozenset(
        {"detail", "expected_document_token", "layer_index", "layer_name", "max_items", "max_layers", "offset",
         "scope", "symbol_contents", "symbol_name", "target_document_token"}),
        "target_document_token reads by reference (mcpDocReadReference) and activates nothing"),
    "illustrator_connection_status": Access(_connection_status, frozenset(
        {"detail", "expected_document_token", "probe", "timeout"}),
        "probe=true evaluates a read-only script; without it nothing reaches the host"),
    "illustrator_job_status": Access(_job_status, frozenset(
        {"acknowledge_unknown", "detail", "expected_document_token", "finalize_export", "jobId", "wait_seconds"}),
        "finalize_export restores or deletes files; acknowledge_unknown changes retained state"),
    "illustrator_observe": Access(_observe, frozenset(
        {"artboards", "background", "clip_box", "clip_space", "detail", "exact_visible_count",
         "expected_document_token", "include_handles", "include_map", "include_pixels", "map_detail",
         "max_dim", "max_items", "mode",
         "target_document_token", "timeout"})),
    # read_only is a declaration the server cannot verify, so it grants nothing.
    "illustrator_execute_script": Access(_always(OWNER), frozenset(
        {"artboard_index", "auto_assign_ids", "auto_tag_scope", "bounds_scope", "bounds_source", "bounds_type",
         "clip_box", "clip_space", "description", "detail", "expected_document_token", "file_path",
         "final_step", "ignore_hidden", "ignore_locked", "includes", "jobId", "max_auto_tag", "max_ms",
         "max_ops", "params", "params_mode", "preview_format", "preview_max_dim", "preview_max_items",
         "preview_mode", "probe_points", "read_only", "return_preview", "safety", "script", "timeout",
         "validate_bounds", "validation"})),
    "illustrator_execute_task": Access(_always(OWNER), frozenset(
        {"apply_fn", "batch", "clip_box", "collect_fn", "compute_fn", "detail", "expected_document_token",
         "final_step", "includes", "jobId", "payload", "preview_mode", "return_preview"})),
    "illustrator_document": Access(_always(OWNER), frozenset(
        {"action", "color_mode", "copy", "detail", "expected_document_token", "file_path", "height", "jobId",
         "name", "overwrite", "save_before_close", "save_copy", "timeout", "width"}),
        "list and activate change the client's pin; activate changes the active document"),
    "illustrator_export_document": Access(_always(OWNER), frozenset(
        {"artboard_index", "artboard_only", "background", "detail", "expected_document_token", "file_path",
         "format", "jobId", "overwrite", "return_image", "scale"})),
    "illustrator_history": Access(_always(OWNER), frozenset(
        {"action", "count", "detail", "expected_document_token", "jobId", "name"})),
    "illustrator_path_boolean": Access(_always(OWNER), frozenset(
        {"clip", "delete_originals", "detail", "expected_document_token", "flatten_tolerance", "jobId", "layer",
         "max_segments", "name", "operation", "style", "subject"})),
    "illustrator_path_import_svg": Access(_always(OWNER), frozenset(
        {"d", "detail", "expected_document_token", "fill", "id", "jobId", "layer", "name", "stroke", "tag"})),
    "illustrator_place_file": Access(_always(OWNER), frozenset(
        {"detail", "embed_editable", "expand", "expected_document_token", "file_path", "id", "jobId", "linked",
         "trace", "trace_preset", "x", "y"})),
    "illustrator_preflight_check": Access(_always(OWNER), frozenset(
        {"artboard_index", "bounds_source", "bounds_type", "check_converted_artwork", "check_empty_text",
         "check_locked", "check_rasters", "check_zero_size", "detail", "expected_document_token", "policy",
         "publication", "scan_budget_ms", "scan_max_items", "scope"}),
        "not in the plan's allowed list; owner only until qualified"),
    "illustrator_set_reference": Access(_always(OWNER), frozenset(
        {"action", "detail", "expected_document_token", "file_path", "fit", "jobId", "opacity"})),
}


def classify(tool: str, params: Any) -> str:
    """The access class of one call. An unknown tool needs ownership."""
    access = ACCESS.get(tool)
    if access is None:
        return OWNER
    return access.rule(params if isinstance(params, dict) else {})


@dataclass
class EditingOwnership:
    """Who owns editing in one service."""

    owner: Any = None                      # the owner's ClientSession
    barred: set = field(default_factory=set)   # session ids that lost ownership by release
    live: Dict[str, Any] = field(default_factory=dict)  # attached session id -> ClientSession
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)

    # -- sessions ---------------------------------------------------------------
    def attached(self, session) -> None:
        with self._lock:
            self.live[session.session_id] = session

    def detached(self, session) -> None:
        with self._lock:
            self.live.pop(session.session_id, None)
            if self.owner is session:
                self.owner = None

    def owner_id(self) -> Optional[str]:
        owner = self.owner
        return owner.session_id if owner is not None else None

    # -- the gate ---------------------------------------------------------------
    def admit(self, session, tool: str, params: Any, coordinator) -> Optional[dict]:
        """None to run the call, or a refusal (never dispatched)."""
        kind = classify(tool, params)
        if kind == JOB_RECOVERY:
            refusal = self._job_recovery(session, params, coordinator)
            if refusal:
                return refusal
            kind = OWNER if self._job_session_ended(params, coordinator) else READ
        if kind == OWNER:
            refusal = self._ownership(session, tool)
            if refusal:
                return refusal
        if kind != STATUS:
            return self._busy(session, coordinator)
        return None

    def _ownership(self, session, tool) -> Optional[dict]:
        with self._lock:
            if self.owner is session:
                return None
            if self.owner is None and session.session_id not in self.barred:
                self.owner = session
                return None
            owner = self.owner_id()
        if owner is None:
            return _refusal("OWNERSHIP_RELEASED",
                f"{tool} needs editing ownership, which this client lost when it was released; "
                "it cannot be reclaimed implicitly. Reconnect the client to start a new session.",
                owner=None, you=session.session_id)
        return _refusal("OWNERSHIP_REQUIRED",
            f"{tool} needs editing ownership, held by client session {owner}. It is released when that "
            "client disconnects, or by the user with `illustrator-mcp release` once that client has no "
            "active or unresolved job. Reads (query_items, get_document, observe without "
            "target_document_token, connection_status, job_status) remain available.",
            owner=owner, you=session.session_id)

    def _job_record(self, params, coordinator):
        job_id = (params or {}).get("jobId") if isinstance(params, dict) else None
        return coordinator.get(job_id) if job_id else None

    def _job_session_ended(self, params, coordinator) -> bool:
        record = self._job_record(params, coordinator)
        started_by = getattr(record, "client_session", None)
        return bool(started_by) and started_by not in self.live

    def _job_recovery(self, session, params, coordinator) -> Optional[dict]:
        record = self._job_record(params, coordinator)
        started_by = getattr(record, "client_session", None)
        if record is None or not started_by or started_by == session.session_id:
            return None
        if started_by not in self.live:
            return None  # the starting session ended: the editing owner decides (checked next)
        return _refusal("JOB_BELONGS_TO_ANOTHER_CLIENT",
            f"Job {record.job_id} was started by client session {started_by}; only that client may "
            "finalize its export or acknowledge its unknown outcome. Inspecting it is allowed.",
            owner=self.owner_id(), you=session.session_id, jobSession=started_by)

    def _busy(self, session, coordinator) -> Optional[dict]:
        job_id = coordinator.active_job_id
        record = coordinator.get(job_id) if job_id else None
        if record is None or record.started_at is None:
            return None
        running = time.monotonic() - record.started_at
        if running <= BUSY_AFTER_S:
            return None
        return _refusal("HOST_BUSY",
            f"Not run: Illustrator is busy with job {record.job_id} for client session "
            f"{getattr(record, 'client_session', None) or 'unknown'} ({running:.1f} s so far). "
            "Retry when it finishes; illustrator_job_status and illustrator_connection_status answer now.",
            owner=self.owner_id(), you=session.session_id, runningJob=record.job_id,
            runningSession=getattr(record, "client_session", None), runningSeconds=round(running, 1))

    # -- the user's release ------------------------------------------------------
    def release(self, coordinator) -> dict:
        with self._lock:
            owner = self.owner
        if owner is None:
            return {"released": False, "reason": "No client owns editing."}
        busy = [r.get("jobId") for r in coordinator.snapshot().get("records", [])
                if r.get("clientSession") == owner.session_id
                and (r.get("awaitingHost") or r.get("status") in ("queued", "running"))]
        if busy:
            return {"released": False, "owner": owner.session_id, "unresolvedJobs": busy,
                    "reason": "The owner has an active or unresolved job; resolve it first."}
        with self._lock:
            if self.owner is owner:
                self.owner = None
                self.barred.add(owner.session_id)
        return {"released": True, "formerOwner": owner.session_id}


def _refusal(code: str, message: str, **details) -> dict:
    return {"code": code, "message": message, "details": details}

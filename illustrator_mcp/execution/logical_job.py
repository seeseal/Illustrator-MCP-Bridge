"""Bounded logical-job outcome handling shared by mutation producers.

The coordinator owns scheduling; this adapter owns canonical direct outcomes.
A late host reply is only phase evidence and never replays the body.
"""
from __future__ import annotations

from illustrator_mcp.execution import (
    DuplicateJobError, HostUnresolvedError, JobCancelledError, JobConflictError,
    JobStatus, QueueFullError, get_coordinator, request_digest,
)
from illustrator_mcp.results import CanonicalResult, Effects, ExecutionStatus, ToolOutcome, apply_result_rules


#: tool name -> function(params) returning that tool's intent descriptor.
#: Tools register here at composition (P6); execution never imports them.
_INTENT_DESCRIBERS = {}


def register_intent_describer(tool, describe) -> None:
    """Let a tool define what makes two of its requests the same job."""
    _INTENT_DESCRIBERS[tool] = describe


def intent_digest(tool, params):
    """Version the descriptor so existing structured-job digests stay distinct."""
    value = params.model_dump(mode="json", by_alias=True, exclude={"job_id"})
    describe = _INTENT_DESCRIBERS.get(tool)
    if describe is not None:
        value = describe(params)
        value["expected_document_token"] = getattr(params, "expected_document_token", None)
    # Presentation-only options cannot cause a second mutation. Repeats retain
    # the first call's evidence, including content blocks.
    for key in ("return_preview", "preview_mode", "final_step", "clip_box", "return_image", "detail"):
        value.pop(key, None)
    value.pop("description", None)  # Diagnostic label, not execution intent.
    if tool == "illustrator_document":
        # How long to wait is not what to do: repeating an open with a longer
        # wait under the same jobId is the same job, not a conflicting one.
        value.pop("timeout", None)
        if not value.get("save_copy"):
            # Absent and false are one intent, and the digest of every
            # existing document call stays what it was before the field.
            value.pop("save_copy", None)
    if tool == "illustrator_export_document" and value.get("background") is None:
        value.pop("background", None)  # F6: an omitted background keeps the earlier digest
    if value.get("file_path"):
        import hashlib
        from pathlib import Path
        path = Path(value["file_path"]).resolve()
        value["file_path"] = str(path)
        is_source = (tool in {"illustrator_place_file", "illustrator_set_reference", "illustrator_execute_script"}
                     or tool == "illustrator_document" and value.get("action") == "open")
        if is_source:
            existing = get_coordinator().get(getattr(params, "job_id", None))
            snapshot = existing.source_snapshot if existing is not None else None
            if not snapshot or snapshot.get("path") != str(path):
                snapshot = {"path": str(path)}
                try:
                    content = (params._script_source.encode("utf-8")
                               if tool == "illustrator_execute_script" and hasattr(params, "_script_source")
                               else path.read_bytes())
                    snapshot.update(sha256=hashlib.sha256(content).hexdigest(), size=len(content))
                    if tool == "illustrator_execute_script":
                        snapshot["scriptSource"] = getattr(params, "_script_source", content.decode("utf-8"))
                except OSError:
                    snapshot["unavailable"] = True  # The producer reports the file error.
            params._job_source = snapshot
            value["source"] = {k: v for k, v in snapshot.items() if k != "scriptSource"}
    if "includes" in value:
        import hashlib
        from pathlib import Path
        from illustrator_mcp.libraries import LibraryResolver
        resolver = LibraryResolver(Path(__file__).resolve().parents[1] / "resources" / "scripts")
        source, order = resolver.resolve_with_order(value.get("includes") or [])
        value["includes"] = {"order": order, "sha256": hashlib.sha256(source.encode("utf-8")).hexdigest()}
    return request_digest({"version": "logical-intent-v1", "tool": tool, "params": value})


class _Retained:
    """One presentation grant in the call's scope: the retained outcome and the forms shown for it.

    The coordinator consumes a grant only with the very object that was retained. Until the
    tools return outcomes (Q9.3), the registered call sees the MCP form of that outcome; the
    forms listed here are those MCP forms, so the journal can name the retained source.
    """

    __slots__ = ("grant", "source", "forms")

    def __init__(self, grant, source):
        self.grant, self.source, self.forms = grant, source, []


def as_outcome(value, tool) -> ToolOutcome:
    """The outcome a tool body produced. MCP-form values are read through the wire module."""
    from illustrator_mcp.results import outcome_from_value
    outcome = outcome_from_value(value, tool)
    if outcome is not None:
        return outcome
    from illustrator_mcp.mcp_result import finalize_tool_result, outcome_of  # values in MCP form
    return outcome_of(finalize_tool_result(value, tool=tool))


def retain_outcome(outcome: ToolOutcome, lease) -> None:
    """Retain the active lease's direct outcome and keep its grant for the outer journal scope."""
    from illustrator_mcp.execution.journal import active_presentation
    grant = get_coordinator().retain_result(lease, outcome)
    holder = active_presentation.get()
    if holder is not None:
        holder.append(_Retained(grant, outcome))


def presented_as(outcome: ToolOutcome, form) -> None:
    """Record that ``form`` is how the retained ``outcome`` was handed to the registered call."""
    from illustrator_mcp.execution.journal import active_presentation
    for entry in active_presentation.get() or []:
        if entry.source is outcome:
            entry.forms.append(form)


def consume_retained(reduced: ToolOutcome, source) -> None:
    """Replace the retained outcome with the reduced one, under the call's grant."""
    from illustrator_mcp.execution.journal import active_presentation
    holder = active_presentation.get()
    if not holder:
        return
    entry = holder.pop()
    named = entry.source if (source is entry.source or any(form is source for form in entry.forms)) else source
    get_coordinator().consume_presentation(entry.grant, reduced, source_result=named)


def retain_presented_result(result, *, lease=None, source_result=None):
    """Carry an explicit grant from execution to the outer journal scope.

    Compatibility entry for callers holding an MCP-form result (observe): with ``lease`` the
    outcome is retained and ``result`` recorded as its form; with ``source_result`` the reduced
    ``result`` replaces it.
    """
    if lease is not None:
        outcome = result if isinstance(result, ToolOutcome) else as_outcome(result, None)
        retain_outcome(outcome, lease)
        if outcome is not result:
            presented_as(outcome, result)
    elif source_result is not None:
        reduced = result if isinstance(result, ToolOutcome) else as_outcome(result, None)
        consume_retained(reduced, source_result)


async def run_logical_job_outcome(tool, params, body, *, digest=None) -> ToolOutcome:
    """Reserve exactly once, never enter a duplicate body, retain honest outcomes."""
    from illustrator_mcp.proxy_client import mark_reserved_job, clear_reserved_job
    coordinator = get_coordinator()
    caller_id = getattr(params, "job_id", None)
    digest = digest or intent_digest(tool, params)
    from illustrator_mcp.execution import document_intent
    intent_token = document_intent.begin(tool, params)
    try:
        async with coordinator.reserve(job_id=caller_id, digest=digest, label=tool) as lease:
            job = coordinator.get(lease.job_id)
            coordinator.mark_host_request_inactive(job.job_id)
            document_intent.active.get().job = job
            coordinator.attach_source(job.job_id, getattr(params, "_job_source", None))
            token = mark_reserved_job()
            from illustrator_mcp.execution import host_phases
            phase_token = host_phases.begin(job) if tool != "illustrator_execute_task" else None
            try:
                raw = await body(job)
                job = coordinator.get(lease.job_id)
                produced = as_outcome(raw, tool)
                canonical = CanonicalResult.model_validate(apply_result_rules(produced.result).to_structured())
                canonical.job_id = job.job_id
                document_intent.annotate(canonical)
                if (job.status is JobStatus.UNKNOWN or
                        canonical.diagnostics.get("jobOutcomeUnknown")):
                    canonical.execution = ExecutionStatus.UNKNOWN
                    object.__setattr__(canonical, "ok", False)
                if canonical.execution == "unknown":
                    if job.status is not JobStatus.UNKNOWN:
                        coordinator.mark_unknown(job.job_id, "Logical job outcome is unknown; reconcile before retrying.")
                    canonical.effects.complete = False
                # Incrementally recorded effects survive an error in a later phase.
                # A registered handler reduces its journal after this adapter.
                # Do not feed already reduced facts back as the adapter's base:
                # a later callback must be able to replace those facts. Recovered
                # host effects, however, predate the new process's journal.
                if job.journal is None or job.outcome_source == "host_phase_finalizer":
                    for kind in ("created", "modified", "deleted"):
                        values = getattr(canonical.effects, kind)
                        setattr(canonical.effects, kind, list(dict.fromkeys(values + job.effects[kind])))
                outcome = ToolOutcome(result=apply_result_rules(canonical), attachments=list(produced.attachments))
                structured = outcome.result.to_structured()
                if canonical.execution != "unknown":
                    coordinator.complete(job.job_id,
                        JobStatus.SUCCEEDED if canonical.execution == "succeeded" else JobStatus.FAILED,
                        result=structured, effects=canonical.effects.model_dump(),
                        error=canonical.error.message if canonical.error else None,
                        source="direct_response")
                    retain_outcome(outcome, lease)
                else:
                    coordinator.record_effects(job.job_id,
                        **{kind: [v for v in getattr(canonical.effects, kind) if v not in job.effects[kind]]
                           for kind in ("created", "modified", "deleted")}, complete=False)
                return outcome
            finally:
                if phase_token is not None:
                    host_phases.active_phases.reset(phase_token)
                clear_reserved_job(token)
    except DuplicateJobError as exc:
        record = exc.record
        retained = coordinator.retained_result(record.job_id) if record.has_retained_result else None
        attachments = []
        if retained is not None:
            retained = retained if isinstance(retained, ToolOutcome) else as_outcome(retained, tool)
            canonical = CanonicalResult.model_validate(retained.result.to_structured())
            attachments = list(retained.attachments)
        elif isinstance(record.result, dict) and "schemaVersion" in record.result:
            canonical = CanonicalResult.model_validate(record.result)
        else:
            # No canonical result was retained (e.g. the job was settled from the host ledger).
            # Report the job's own settled status, as illustrator_job_status does; only an
            # unsettled or failed job carries an error.
            execution = {JobStatus.SUCCEEDED: "succeeded", JobStatus.UNKNOWN: "unknown"}.get(record.status, "failed")
            canonical = CanonicalResult(tool=tool, jobId=record.job_id, execution=execution,
                effects=Effects.model_validate(record.effects), data=record.result,
                error=None if execution == "succeeded" else
                {"code": "E999", "message": record.error or "Retained job has no complete direct outcome."})
        canonical.diagnostics.update(deduplicated=True, replayed=False, outcomeSource=record.outcome_source)
        return ToolOutcome(result=canonical, attachments=attachments)
    except QueueFullError as exc:
        # Not admitted: nothing ran and nothing was recorded, so a resend with the same job ID
        # is admitted once the queue has room (C1).
        from illustrator_mcp.errors import ErrorCode
        return ToolOutcome(result=CanonicalResult(tool=tool, jobId=caller_id, execution="failed",
            error={"code": ErrorCode.R_BUSY.value,
                   "message": f"{exc} Nothing was dispatched; resend with the same jobId."},
            diagnostics={"dispatched": False, "replayed": False}))
    except HostUnresolvedError as exc:
        return ToolOutcome(result=CanonicalResult(tool=tool, jobId=exc.job_id, execution="unknown",
            error={"code": "R_TIMEOUT", "message": str(exc)}))
    except (JobConflictError, JobCancelledError) as exc:
        return ToolOutcome(result=CanonicalResult(tool=tool, jobId=caller_id, execution="failed",
            error={"code": "E999", "message": str(exc)}, diagnostics={"replayed": False}))
    finally:
        document_intent.active.reset(intent_token)


async def run_logical_job(tool, params, body, *, digest=None):
    """The MCP form of :func:`run_logical_job_outcome`, for tool bodies that return MCP results.

    Kept until the tools return outcomes (Q9.3). The conversion is the only MCP use here and is
    imported at call time, so this module imports no MCP type.
    """
    from illustrator_mcp.mcp_result import to_call_result
    outcome = await run_logical_job_outcome(tool, params, body, digest=digest)
    form = to_call_result(outcome)
    presented_as(outcome, form)
    return form

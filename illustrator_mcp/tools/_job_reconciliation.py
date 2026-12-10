"""Retained-job reconciliation; registered through task_execution."""

from typing import Any, Dict
from illustrator_mcp.operations import operation, outcome_tool
from illustrator_mcp.execution import JobConflictError, JobStatus, get_coordinator
from illustrator_mcp.results import CanonicalResult, ExecutionStatus, ToolOutcome
from illustrator_mcp.tools.base import TOOL_ANNOTATIONS
from illustrator_mcp.tools.task_models import (
    JobStatusInput,
)


_JOB_STATUS_NAME = "illustrator_job_status"


def _outcome(result: CanonicalResult) -> ToolOutcome:
    """Every reply of this operation is a canonical result with no attachment (Q9.5)."""
    return ToolOutcome(result=result)


#: Seconds a job may await Illustrator before job_status calls it blocked (I2).
BLOCKED_AFTER_SECONDS = 60.0


def _note_host_wait(coordinator, job_id, local) -> None:
    """How long a job has waited on Illustrator, and whether that looks blocked (I2)."""
    if not isinstance(local, dict) or not local.get("awaitingHost"):
        return
    import time
    record = coordinator.get(job_id)
    if record is None:
        return
    waited = time.monotonic() - record.created_at
    local["awaitingHostSeconds"] = round(waited, 1)
    if waited >= BLOCKED_AFTER_SECONDS:
        local["blocked"] = True
        local["blockedHint"] = (
            f"Illustrator has not answered for {int(waited)} s. It may show a modal dialog or still "
            "be working. Check Illustrator, then call illustrator_connection_status. Do not repeat the job.")


#: How often a waiting job_status re-reads the local record (F6, 2026-11-19).
WAIT_POLL_SECONDS = 0.1


def _phase_only(host_record: dict) -> Dict[str, Any]:
    """Why a host ledger record does not settle its job, and what it does prove.

    Every tool except a typed batch runs its host work as phases of a logical job, and the
    host finalizes each phase with ``completed: false``: the job also has server-side steps
    (verification, tagging, the result) that the host cannot vouch for (host_runtime.jsx,
    mcpRuntimeCompleteWork). After a service crash the ledger therefore proves that a step ran
    in Illustrator, and with what status, but not that the job finished (W-live, 2026-11-27).
    """
    context = host_record.get("context") if isinstance(host_record.get("context"), dict) else {}
    last = context.get("lastPhase") if isinstance(context.get("lastPhase"), dict) else None
    if last is None:
        return {"reason": "host_record_incomplete",
                "detail": "Illustrator holds a record of this job but no finished step; its outcome is "
                          "unknown. Inspect the document before resending."}
    step = {"index": last.get("index"), "name": last.get("name"), "status": last.get("status")}
    ran = "finished" if last.get("status") == "succeeded" else f"ended with status {last.get('status')!r}"
    return {"reason": "host_phase_only", "lastHostPhase": step,
            "detail": (f"Illustrator {ran} host step {step['index']} ({step['name']}) of this job, but the "
                       "server's later steps did not run (the service stopped), so the job's outcome is "
                       "not settled. Inspect the document; if it is as intended, settle the job with "
                       "acknowledge_unknown instead of resending.")}


def _awaiting(record) -> bool:
    return record is not None and (record.status in (JobStatus.QUEUED, JobStatus.RUNNING) or record.awaiting_host)


async def _wait_for_job(coordinator, job_id, seconds) -> None:
    """Wait until the job leaves the awaiting state or ``seconds`` pass. Local reads only."""
    import asyncio
    import time
    deadline = time.monotonic() + seconds
    while _awaiting(coordinator.get(job_id)) and time.monotonic() < deadline:
        await asyncio.sleep(min(WAIT_POLL_SECONDS, max(0.0, deadline - time.monotonic())))


@operation(name=_JOB_STATUS_NAME, annotations=TOOL_ANNOTATIONS[_JOB_STATUS_NAME])
@outcome_tool
async def illustrator_job_status(params: JobStatusInput) -> ToolOutcome:
    """Inspect a retained job, acknowledge an unknown outcome, or finalize export files.

    CONTRACT: readOnly=False, destructive=True, idempotent=True, openWorld=True

    WHEN TO USE:
      - After illustrator_execute_task returned an unknown/timeout outcome.
      - To inspect a retained job by its jobId before considering a retry.

    RESULT:
      Returns the Python record immediately for queued/running jobs. For an
      unresolved terminal record, queries the bounded host ledger when the CEP
      panel is available and idle, then mirrors a completed outcome locally.

    EXAMPLES:
      Reconcile a job whose reply was lost:
        {"params": {"jobId": "job_7f3a91c2"}}
      Wait up to 10 s for a job still awaiting Illustrator:
        {"params": {"jobId": "job_7f3a91c2", "wait_seconds": 10}}

    NOTES:
      - This tool never re-executes the original request.
      - An open that completed after its call timed out reports the opened
        document under job.openedDocument, with nextStep activate and its token.
      - Default inspection never changes files. finalize_export=true explicitly
        finalizes the selected export's owned backup after known completion.
        This can restore a destination or delete its backup, and is idempotent.
        Unknown completion retains both paths. In-memory ownership is lost on
        process restart; remaining backups then require manual recovery.
      - Explicit finalization succeeds only for verified output or restored
        backup. Conflict, pending completion/cleanup, and failure return failed
        execution with the retained file state; ordinary inspection may still
        successfully report those states.
      - A reset, expired record, missing finalizer, or busy host remains unknown.
      - acknowledge_unknown records an explicit reason only after retained
        evidence proves execution ended. It leaves the job unknown and retains
        results, deduplication, context obligations and export backups. This is
        local acknowledgement, not cancellation or automatic recovery.
      - Transient preview context uses local retained evidence only. A verified,
        correlated late reply may establish restoration at its completion;
        it does not verify the image, current focus, or the whole logical job.
    """
    coordinator = get_coordinator()
    if params.acknowledge_unknown is not None:
        acknowledgement = coordinator.acknowledge_unknown(params.job_id, params.acknowledge_unknown)
        accepted = acknowledgement["status"] == "acknowledged"
        local = coordinator.status_of(params.job_id)
        if params.detail == "summary":
            local.pop("result", None)
        return _outcome(CanonicalResult(
            execution=ExecutionStatus.SUCCEEDED if accepted else ExecutionStatus.FAILED,
            tool=_JOB_STATUS_NAME, jobId=params.job_id,
            data={"job": local, "acknowledgement": acknowledgement, "replayed": False},
            error=None if accepted else {"code": "UNKNOWN_ACKNOWLEDGEMENT_REFUSED",
                "message": "Unknown outcome acknowledgement refused: " + acknowledgement["reason"],
                "nextStep": acknowledgement.get("nextStep", "Inspect the existing acknowledgement; its original reason is retained.")},
        ))
    if params.finalize_export:
        files = coordinator.finalize_export(params.job_id)
        if files is not None:
            # F4b/F4c (2026-11-19): a copy route's temporary file is part of what finalizes.
            copy_state = files.get("temp_copy_state")
            copy_open = copy_state in ("pending", "open_in_host", "unconfirmed")
            finalized = files["state"] in ("verified", "restored") and not copy_open
            pending = []
            if files["state"] not in ("verified", "restored", "failed"):
                pending.append({"kind": "output", "state": files["state"], "path": files.get("output")})
            if copy_open:
                pending.append({"kind": "temporaryCopy", "state": copy_state, "path": files.get("temp_copy")})
            error = None
            if not finalized:
                kind = ("TEMP_COPY_OPEN" if files["state"] in ("verified", "restored") and copy_open else
                        "PENDING" if files["state"].startswith("pending") else
                        "CONFLICT" if files["state"] == "conflict" else "FAILED")
                error = {"code": "EXPORT_FINALIZATION_" + kind,
                         "message": (files.get("temp_copy_detail") if kind == "TEMP_COPY_OPEN" else None)
                         or files.get("detail") or
                         "Export file finalization did not complete: " + files["state"]}
            return _outcome(CanonicalResult(
                execution=ExecutionStatus.SUCCEEDED if finalized else ExecutionStatus.FAILED,
                tool=_JOB_STATUS_NAME, error=error,
                jobId=params.job_id, data={"exportFiles": files, "replayed": False,
                                           "finalized": finalized, "pending": pending},
            ))
        return _outcome(CanonicalResult(execution=ExecutionStatus.FAILED,
            tool=_JOB_STATUS_NAME, jobId=params.job_id,
            error={"code": "E999", "message": "No retained export file owner for this job; no files changed. After restart, inspect backups manually."}))
    if params.wait_seconds:
        await _wait_for_job(coordinator, params.job_id, params.wait_seconds)
    coordinator.reconcile_context_recovery(params.job_id)
    local = coordinator.status_of(params.job_id)
    _note_host_wait(coordinator, params.job_id, local)
    # Control inspection never enters execution admission or evaluates JSX.
    # Keep it alongside the local record even when reconciliation is blocked.
    from illustrator_mcp.runtime import get_runtime
    from illustrator_mcp.host.gateway import gateway_of
    panel_control = await gateway_of(get_runtime()).control_status()
    local["panelControl"] = panel_control
    if params.detail == "summary":
        local.pop("result", None)
    if local.get("probeRetired"):
        from illustrator_mcp.tools.connection import _probe
        from illustrator_mcp.execution.trusted_probe import blocking
        attempt = await _probe(5.0) if coordinator.probe_fence else None
        return _outcome(CanonicalResult(execution=ExecutionStatus.SUCCEEDED,
            tool=_JOB_STATUS_NAME, jobId=params.job_id,
            data={"job": dict(coordinator.status_of(params.job_id), panelControl=panel_control), "readinessAttempt": attempt,
                  "blocking": blocking(coordinator), "replayed": False}))
    local_status = local.get("status")

    if (local_status in (JobStatus.QUEUED.value, JobStatus.RUNNING.value)
            or local.get("outcomeSource") == "late_host_callback"
            or local.get("contextRecovery") is not None):
        return _outcome(CanonicalResult(
            execution=ExecutionStatus.SUCCEEDED,
            tool=_JOB_STATUS_NAME,
            jobId=params.job_id,
            data={
                "job": local,
                "reconciliation": {
                    "status": "not_attempted",
                    "reason": ("late_host_completion_retained"
                               if local.get("outcomeSource") == "late_host_callback"
                               else "host_request_unresolved" if local.get("contextRecovery") is not None and local.get("awaitingHost")
                               else "context_history_retained" if local.get("contextRecovery") is not None
                               else "job_is_still_active_locally"),
                    "replayed": False,
                },
            },
        ))

    # A direct, settled response is already stronger evidence than another
    # host query and can be returned without consuming the Illustrator slot.
    if local_status in (JobStatus.SUCCEEDED.value, JobStatus.FAILED.value) and (local.get("result") is not None or params.detail == "summary"):
        return _outcome(CanonicalResult(
            execution=ExecutionStatus.SUCCEEDED,
            tool=_JOB_STATUS_NAME,
            jobId=params.job_id,
            data={
                "job": local,
                "reconciliation": {
                    "status": "already_settled",
                    "source": local.get("outcomeSource"),
                    "replayed": False,
                },
            },
        ))

    # A live evalScript cannot be preempted to ask the host about itself. The
    # Python record remains readable, but claiming that a host query ran would
    # be false and can tempt an unsafe retry.
    from illustrator_mcp.runtime import get_runtime

    runtime = get_runtime()
    from illustrator_mcp.host.gateway import gateway_of
    gateway = gateway_of(runtime)
    if gateway.started():
        try:
            health = gateway.liveness()
        except Exception:
            health = {}
        if health.get("busy"):
            from illustrator_mcp.connection_helpers import busy_hint
            reconciliation = {
                "status": "unavailable",
                "reason": "host_busy",
                "activeRequestId": health.get("active_request_id"),
                "replayed": False,
            }
            if health.get("busy_for_s") is not None:
                reconciliation["busyForSeconds"] = health["busy_for_s"]
            hint = busy_hint(health)
            if hint:
                reconciliation["detail"] = hint
            return _outcome(CanonicalResult(
                execution=ExecutionStatus.SUCCEEDED,
                tool=_JOB_STATUS_NAME,
                jobId=params.job_id,
                data={"job": local, "reconciliation": reconciliation},
            ))

    from illustrator_mcp.execution.coordinator import HostUnresolvedError
    try:
        coordinator.assert_host_available()
    except HostUnresolvedError as exc:
        return _outcome(CanonicalResult(
            execution=ExecutionStatus.SUCCEEDED, tool=_JOB_STATUS_NAME,
            jobId=params.job_id, data={"job": local, "reconciliation": {
                "status": "unavailable", "reason": "host_request_unresolved",
                "blockingJobId": exc.job_id, "replayed": False,
            }},
        ))

    from illustrator_mcp.host_session import HostSession

    host = await HostSession().job_status(params.job_id)
    host_record = host.get("record") if isinstance(host, dict) else None
    reconciliation: Dict[str, Any]
    if isinstance(host_record, dict):
        try:
            mirrored = coordinator.mirror_host_record(host_record)
            local = mirrored.to_dict()
            local["panelControl"] = panel_control
            reconciliation = {
                "status": "reconciled" if host_record.get("completed") is True else "unknown",
                "source": "host_ledger",
                "replayed": False,
            }
            if host_record.get("completed") is not True:
                reconciliation.update(_phase_only(host_record))
        except (ValueError, JobConflictError) as exc:
            reconciliation = {
                "status": "conflict",
                "detail": str(exc),
                "replayed": False,
            }
    else:
        reconciliation = {
            "status": "unknown",
            "reason": host.get("reason", "host_unavailable") if isinstance(host, dict) else "host_unavailable",
            "detail": host.get("message") if isinstance(host, dict) else None,
            "replayed": False,
        }

    return _outcome(CanonicalResult(
        execution=ExecutionStatus.SUCCEEDED,
        tool=_JOB_STATUS_NAME,
        jobId=params.job_id,
        data={"job": local, "host": host, "reconciliation": reconciliation},
    ))

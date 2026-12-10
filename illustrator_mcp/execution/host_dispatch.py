"""Job policy around one host evaluation (Q4 of the 2026-11-13 refactor plan).

Moved out of ``WebSocketBridge.execute_script_async``, where transport and job
policy were one function. The bridge now sends a frame and awaits the
correlated reply; everything that decides whether a request may be sent and
what its reply means for a logical job is here:

* admission: a panel without file handoff, the probe fence, an unresolved
  host outcome, a busy panel;
* job binding: registering a standalone host request, export ownership,
  attaching the operation journal;
* request evidence for panels that negotiate it;
* settlement of the reply: journal recording, unknown outcomes, export
  completion fingerprints, completing standalone jobs, probe readiness;
* the bridge's lifecycle events: a disconnect rotates the connection
  generation, an uncorrelated completion refines callback evidence, and an
  accepted completion is matched against the probe fence.

The bridge is passed in, never imported: only the CEP layer imports the
bridge (``tests/test_host_gateway.py``). The policy reads the same bridge
attributes the transport maintains (``_panel_busy``, ``_execution_capable``
and so on), which existing tests set directly.

This is a structural move. Behaviour, including the order of every step, is
the same as before the move; see the Q4 record in the plan.
"""
from __future__ import annotations

import asyncio
import logging
import time
import uuid
from typing import Any, Optional

from illustrator_mcp.connection_helpers import create_connection_error, create_panel_outdated_error
from illustrator_mcp.errors import ErrorCode, format_code
from illustrator_mcp.types import CommandMetadata, ExecutionResponse

logger = logging.getLogger("illustrator_mcp.websocket_bridge")

#: Seconds a call waits for a new connection's first heartbeat, which names the panel's
#: capabilities. The panel sends it as its first frame on connect.
FIRST_HEARTBEAT_WAIT = 2.0


class BridgeJobPolicy:
    """Coordinator-facing policy for a CEP bridge. Stateless; one per bridge."""

    # -- bridge lifecycle events --------------------------------------------
    def on_disconnect(self) -> None:
        """T12: a new connection generation. Jobs that were RUNNING become UNKNOWN."""
        from illustrator_mcp.execution import get_coordinator
        get_coordinator().bump_connection_generation()

    def on_uncorrelated_completion(self, data: dict) -> None:
        """A repeated terminal frame for a request the registry no longer holds.

        It can refine callback evidence after the first delivery failed. It
        never restores lost payload data or reruns the logical-job/export
        finalizer.
        """
        from illustrator_mcp.execution import get_coordinator
        coordinator = get_coordinator()
        if coordinator.observe_evaluation(data):
            record = coordinator.get(data["jobId"])
            if record is not None and record.host_request_active is False:
                previous = record.result
                if isinstance(previous, dict) and "hostRequestResult" in previous:
                    previous = previous["hostRequestResult"]
                coordinator.host_request_finished(record.job_id, data["connectionGeneration"],
                    previous, request_token=data["requestToken"])

    def on_completion_accepted(self, request_id: Any, data: dict, msg_type: str, complete_type: str) -> None:
        """Record that the predecessor of a fenced probe completed."""
        from illustrator_mcp.execution import get_coordinator
        fence = get_coordinator().probe_fence
        if (fence and msg_type == complete_type and
                fence["requestId"] == request_id and
                fence["requestToken"] == data.get("requestToken")):
            fence["priorCompletionObserved"] = True

    # -- one evaluation -----------------------------------------------------
    async def dispatch(
        self,
        bridge: Any,
        script: str,
        timeout: float = 30.0,
        command: Optional[CommandMetadata] = None,
        trace_id: Optional[str] = None,
        progress_queue: Optional[asyncio.Queue] = None,
        request_token: Optional[str] = None,
        on_correlated_result=None,
    ) -> ExecutionResponse:
        if not bridge.is_connected():
            return create_connection_error(bridge.port, endpoint=bridge.server.endpoint)
        if not getattr(bridge, "_file_capable", False) and not getattr(bridge, "_last_heartbeat", 0.0):
            # Connected, but this connection's first heartbeat (which names the panel's
            # capabilities) is not handled yet: a call racing a reconnect waits briefly instead
            # of calling a current panel too old.
            deadline = time.monotonic() + FIRST_HEARTBEAT_WAIT
            while (not bridge._last_heartbeat and bridge.is_connected()
                   and time.monotonic() < deadline):
                await asyncio.sleep(0.05)
        if not getattr(bridge, "_file_capable", False):
            if not getattr(bridge, "_last_heartbeat", 0.0) or not bridge.is_connected():
                # Nothing heard from the panel: a connection problem, not an old panel.
                return create_connection_error(bridge.port, endpoint=bridge.server.endpoint)
            # Results arrive only by file handoff (Q5); paging was removed before 4.1.0.
            # A panel that does not advertise it is refused here, before anything is sent.
            return create_panel_outdated_error()

        from illustrator_mcp.execution import get_coordinator
        from illustrator_mcp.execution.coordinator import HostUnresolvedError
        coordinator = get_coordinator()
        from illustrator_mcp.execution.trusted_probe import active as probe_authority
        trusted = probe_authority.get()
        if (trusted and coordinator.probe_fence and
                not coordinator.probe_fence.get("priorCompletionObserved")):
            return {"error": "PROBE_FENCE_UNSUPPORTED: predecessor completion is unproven; no further evaluation dispatched. Lost-callback reload recovery requires measured host support.",
                    "execution": "failed", "dispatched": False,
                    "blocking": dict(coordinator.probe_fence)}
        if coordinator.probe_fence and not trusted:
            return {"error": "PROBE_FENCE_REQUIRED: ordinary host call was not dispatched; inspect the blocking probe with illustrator_job_status.",
                    "execution": "failed", "dispatched": False,
                    "blocking": dict(coordinator.probe_fence)}
        try:
            coordinator.assert_host_available()
        except HostUnresolvedError as exc:
            return {"error": str(exc), "execution": "unknown", "jobId": exc.job_id}
        # busy with no active request can mean a completed response awaiting
        # its ACK. Wait for the panel's idle heartbeat, never guess that an ACK
        # was processed or retry a host phase. This also safely waits for an
        # untracked panel-side evaluation rather than dispatching over it.
        admission_started = time.monotonic()
        if bridge._panel_busy and bridge._panel_active_request is None and not bridge.registry.pending_count:
            bridge._panel_idle.clear()
            try:
                await asyncio.wait_for(bridge._panel_idle.wait(), timeout=timeout)
            except asyncio.TimeoutError:
                return {"error": "Panel did not confirm idle before the admission deadline; no host phase dispatched.",
                        "execution": "unknown", "jobId": coordinator.active_job_id, "dispatched": False}
            coordinator.assert_host_available()
            if not bridge.is_connected():
                return create_connection_error(bridge.port, endpoint=bridge.server.endpoint)
        timeout = max(0.001, timeout - (time.monotonic() - admission_started))
        # Also guard direct bridge callers that do not reserve a logical job.
        if bridge.registry.pending_count:
            return {"error": "Illustrator has an unresolved host request; do not dispatch or retry.",
                    "execution": "unknown", "jobId": coordinator.active_job_id}
        if bridge._panel_busy:
            # The panel runs a script this process has no record of: one an earlier service sent
            # before it stopped (W4), or the panel's own. This call was not sent, so it did not
            # run; saying "unknown" would quarantine this process on a job no host ledger can
            # settle. The old script's completion, when it arrives, releases the panel.
            return {"error": format_code(ErrorCode.R_BUSY,
                                         f"Illustrator is still running request {bridge._panel_active_request}, "
                                         "which this process did not send (an earlier service's, or the "
                                         "panel's own). Nothing was dispatched for this step; once that "
                                         "script has finished, send the call again with a new jobId."),
                    "execution": "failed", "dispatched": False}
        job_id = coordinator.active_job_id
        generation = coordinator.connection_generation
        request_token = request_token or uuid.uuid4().hex
        standalone = job_id is None or bool(trusted and coordinator.get(job_id).label != "connection_probe")
        if standalone:
            job_id = coordinator.register_host_request(request_token).job_id
        if trusted:
            coordinator.mark_trusted_probe(job_id)
        from illustrator_mcp.execution.export_files import OWNED_FILE_COMMANDS, cleanup_record_from
        export_owner = (coordinator.bind_export_request(job_id, request_token)
                        if command and command.command_type in OWNED_FILE_COMMANDS else None)

        # Build command info for message
        command_info = command.to_dict() if command else None
        if command:
            logger.info(f"[{trace_id or 'no-trace'}] Executing {command.command_type}")

        # Register request with trace_id for correlation
        request_id, future = bridge.registry.create_request(
            bridge.loop,
            script,
            command_info,
            trace_id,
            request_token=request_token,
        )
        bridge.registry.get_pending(request_id).progress_queue = progress_queue
        from illustrator_mcp.execution.journal import active_journal
        journal = active_journal.get()
        if journal is not None and coordinator.get(job_id) is not None:
            coordinator.attach_journal(job_id, journal)

        evidence = None
        if bridge._execution_capable and not trusted:
            from illustrator_mcp.execution.request_evidence import RequestEvidence
            evidence = RequestEvidence(job_id, request_id, request_token, generation, bridge._panel_session)

        completion_retained = False

        def retain_completion(done):
            nonlocal completion_retained
            if completion_retained:
                return
            if done.cancelled():
                return
            try:
                result = done.result()
            except Exception:
                return
            completion_retained = True
            if job_id:
                if not coordinator.matches_host_request(job_id, generation, request_token):
                    return
                if on_correlated_result is not None:
                    try:
                        on_correlated_result(request_token, result)
                    except Exception:
                        logger.exception("Correlated result observation failed; host outcome preserved")
                if evidence is not None:
                    accepted = coordinator.observe_evaluation(result)
                    if not accepted or coordinator.get(job_id).host_request_active:
                        result["execution"] = "unknown"
                        result.setdefault("error", "Execution callback evidence is missing or transport evaluations remain outstanding.")
                if journal is not None:
                    result.setdefault("trace_id", trace_id)
                    result.setdefault("jobId", job_id)
                    journal.record_host(result, command=command.command_type if command else "execute_script")
                    coordinator.record_journal_report(journal)
                if isinstance(result, dict) and result.get("execution") == "unknown":
                    if evidence is not None:
                        from illustrator_mcp.execution import JobStatus
                        coordinator.complete(job_id, JobStatus.UNKNOWN, result=result,
                            error=str(result.get("error") or "Payload integrity is unverified"), source="payload_delivery")
                        coordinator.host_request_finished(job_id, generation, result, request_token=request_token)
                    else:
                        coordinator.mark_unknown(job_id, str(result.get("error") or "Payload integrity is unverified"))
                    return
                if not coordinator.host_request_finished(job_id, generation, result,
                                                          request_token=request_token):
                    return
                if command is not None and command.command_type == "open_document":
                    # F1/F2 (2026-11-19): the token from this correlated reply's own binding,
                    # whether the caller still waits or has timed out. The pin is untouched.
                    from illustrator_mcp.execution.document_intent import lifecycle_success_binding
                    opened = lifecycle_success_binding(result)
                    if opened is not None:
                        coordinator.record_opened_document(job_id, opened["token"], opened.get("name"),
                                                           (command.params or {}).get("file_path"))
                if export_owner is not None and export_owner.request_token == request_token:
                    from illustrator_mcp.response_classification import host_reported_success as _response_ok
                    from illustrator_mcp.execution.export_files import fingerprint
                    export_owner.host_finished = True
                    export_owner.host_ok = _response_ok(result)
                    # F4c: the evidence a later finalize_export needs to remove the temporary copy.
                    export_owner.temp_copy_cleanup = cleanup_record_from(result)
                    try:
                        export_owner.completed_output = fingerprint(export_owner.output)
                        export_owner.completion_captured = True
                    except OSError as exc:
                        export_owner.detail = "Completion fingerprint unavailable: " + str(exc)
                        export_owner.host_ok = False
                record = coordinator.get(job_id)
                if standalone and record:
                    from illustrator_mcp.execution import JobStatus
                    from illustrator_mcp.response_classification import classify_response
                    classification = classify_response(result)
                    coordinator.complete(job_id,
                        JobStatus.SUCCEEDED if classification.ok else JobStatus.FAILED,
                        result=result)
        future.add_done_callback(retain_completion)

        message = bridge.request_frame(
            request_id=request_id, script=script, request_token=request_token, job_id=job_id,
            generation=generation, command=command, command_info=command_info, trace_id=trace_id,
            streaming=progress_queue is not None, evidence=evidence is not None)

        try:
            # Use server transport
            coordinator.host_request_started(job_id, generation, request_token, evidence=evidence)
            await bridge.server.send(message)
            logger.debug(f"Sent request {request_id} (trace: {trace_id}) to Illustrator")

            # Wait for future
            response = await asyncio.wait_for(asyncio.shield(future), timeout=timeout)
            # An already-complete future can return before its scheduled done
            # callback. Establish quarantine before exposing an integrity error.
            retain_completion(future)
            if trusted and not response.get("error") and coordinator.probe_fence:
                fence = coordinator.probe_fence
                from illustrator_mcp.utils.response import require_jsx_payload, JsxPayloadError
                try:
                    require_jsx_payload(response, required_keys=("app", "documentCount"))
                    probe_valid = True
                except JsxPayloadError:
                    probe_valid = False
                if (fence.get("priorCompletionObserved") and
                        probe_valid and generation == coordinator.connection_generation):
                    coordinator.probe_readiness = dict(fence)
                    coordinator.probe_fence = None
            return response

        except (asyncio.TimeoutError, asyncio.CancelledError) as exc:
            if job_id:
                coordinator.mark_unknown(job_id, "Client wait ended; Illustrator may still be executing. Reconcile before retrying.")
            # Shield leaves the real completion registered. This callback is
            # tied to its original job/generation, never the current job.
            if future.done():
                retain_completion(future)
            if trusted and not completion_retained:
                coordinator.retire_probe(job_id, request_id, request_token, generation)
                future.remove_done_callback(retain_completion)
                bridge.registry.retire_probe(request_id, request_token)
            if isinstance(exc, asyncio.CancelledError):
                raise
            cmd_ctx = f" [{command.command_type}]" if command else ""
            return {"error": format_code(ErrorCode.R_TIMEOUT,
                f"Client wait timed out after {timeout}s{cmd_ctx}; host outcome unknown"),
                "execution": "unknown", "jobId": job_id,
                "requestToken": request_token}

        except Exception as e:
            # A send exception can occur after bytes reached the panel.
            # Retain the request and fail closed rather than replaying it.
            if job_id:
                coordinator.mark_unknown(job_id, f"Host dispatch/response lost: {e}; reconcile before retrying.")
                if trusted:
                    coordinator.retire_probe(job_id, request_id, request_token, generation)
                    future.remove_done_callback(retain_completion)
                    bridge.registry.retire_probe(request_id, request_token)
            cmd_ctx = f" [{command.command_type}]" if command else ""
            return {"error": format_code(ErrorCode.R_UNKNOWN,
                f"Script execution outcome unknown{cmd_ctx}: {str(e)}"),
                "execution": "unknown", "jobId": job_id}

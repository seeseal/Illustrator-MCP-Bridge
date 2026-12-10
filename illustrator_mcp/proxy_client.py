"""
Script execution for Adobe Illustrator.

This module provides the core execute_script functionality that sends
JavaScript/ExtendScript to Illustrator via the integrated WebSocket bridge.
All specific tools use this as their underlying implementation.

Architecture (simplified):
- MCP server includes an integrated WebSocket server
- CEP panel connects directly to the configured MCP WebSocket endpoint (default port 8081)
- No separate Node.js proxy server needed!
"""

import asyncio
import contextvars
import json
import logging
import time
import uuid
from typing import Any, Dict, List, Optional, TYPE_CHECKING

from illustrator_mcp.config import config
from illustrator_mcp.types import CommandMetadata, ExecutionResponse
from illustrator_mcp.connection_helpers import check_connection_or_error
from illustrator_mcp.errors import ErrorCode, format_code
from illustrator_mcp.log_config import log_command
from illustrator_mcp.logging import log_request as log_request_to_file
from illustrator_mcp.utils.chunking import (
    ChunkConfig,
    chunk_ops,
    merge_chunk_results,
    should_chunk,
    estimate_chunk_count,
)
from illustrator_mcp.utils.response import try_parse_json, unwrap_result

if TYPE_CHECKING:
    from illustrator_mcp.host_reply import OperationOutcome

# Configure logging
logger = logging.getLogger(__name__)

#: Marks the first line of a caller's raw script in the evaluated text (I2), so a thrown error's
#: line can be reported in the caller's script. A block comment: it changes nothing at run time.
#: Never a line comment starting "//@": ExtendScript reads such a line as a preprocessor
#: directive (like //@include) and rejects an unknown one with "Syntax error". The first version,
#: "//@mcp:user-script", broke every raw script in Illustrator; found by the t09 live check
#: (2026-11-17) and pinned by test_the_marker_is_not_an_extendscript_directive.
USER_SCRIPT_MARKER = "/* mcp:user-script */"
#: Lines host.jsx's wrapWithSafetyGuard puts before the script (pinned by a test that runs it).
HOST_PREAMBLE_LINES = 21
#: Where the caller's script starts in the text of the current call, or None.
user_script_layout: "contextvars.ContextVar[Optional[Dict[str, Any]]]" = contextvars.ContextVar(
    "illustrator_mcp_user_script_layout", default=None)


def script_layout(script: str, *, _nested: bool = False) -> Optional[Dict[str, Any]]:
    """First line of the caller's script in the host's evaluation, if it can be known.

    When the marker sits on its own line of the evaluated text, the line counts from the top of
    that text (``basis`` "evaluated"). The job wrapper and the read-only guard carry the
    script inside ``eval("...")``; then the eval's string is decoded and lines count from its
    start (``basis`` "nested_eval"), which assumes ExtendScript numbers an error raised in eval
    code within that code, which the live check confirmed (:data:`NESTED_EVAL_LINES_VERIFIED`).
    """
    newline = chr(10)
    index = script.find(USER_SCRIPT_MARKER + newline)
    if index >= 0 and (index == 0 or script[index - 1] == newline):
        marker_line = script[:index].count(newline) + 1
        preamble = 0 if (_nested or "__mcp_ops" in script) else HOST_PREAMBLE_LINES
        user = script[index + len(USER_SCRIPT_MARKER) + 1:]
        return {"first_line": preamble + marker_line + 1, "lines": user.split(newline),
                "basis": "nested_eval" if _nested else "evaluated"}
    found = script.find(USER_SCRIPT_MARKER)  # the marker has no character a string escapes
    start = script.rfind('eval("', 0, found) if found >= 0 else -1
    if start < 0:
        return None
    try:
        inner, _ = json.JSONDecoder().raw_decode(script, start + 5)
    except ValueError:
        return None
    return script_layout(inner, _nested=True) if isinstance(inner, str) else None


def connection_blocker(code: str, message: str) -> Optional[Dict[str, Any]]:
    """Where a connection failure is blocked and its recovery steps (I2), as connection_status says."""
    from illustrator_mcp.connection_helpers import PANEL_RECOVERY_STEPS, SERVER_RECOVERY_STEPS
    if code == ErrorCode.C_DISCONNECTED.value:
        return {"blockedAt": "panel", "recovery": list(PANEL_RECOVERY_STEPS)}
    if code == ErrorCode.C_BRIDGE_ERROR.value and "Listener startup failed" in (message or ""):
        return {"blockedAt": "server", "recovery": list(SERVER_RECOVERY_STEPS)}
    return None


#: Whether ExtendScript numbers an error inside eval code from that eval text's first line.
#: Verified live 2026-11-17 (tests/live/script_line_check.py, Illustrator with panel 1.0.4): in
#: all four cases (mutating TypeError on lines 1 and 3, a thrown Error on line 2, a read-only
#: script inside two nested evals) the host line equalled the computed one; the marker's own
#: SyntaxError in an earlier run did too. Set False to report only the host's number again.
NESTED_EVAL_LINES_VERIFIED = True


#: True while this task already holds the coordinator's execution slot (T12).
#:
#: A multi-call job takes the slot once via ``coordinator.reserve()`` and then
#: makes several host calls inside it. Without this flag each of those calls
#: would try to acquire the slot the job itself is holding, and deadlock.
#: A ContextVar rather than a global because concurrent tool calls are
#: separate asyncio tasks with independent contexts.
_in_reserved_job: "contextvars.ContextVar[bool]" = contextvars.ContextVar(
    "illustrator_mcp_in_reserved_job", default=False
)


def mark_reserved_job(value: bool = True):
    """Mark the current task as already holding the execution slot.

    Returns the token to pass to :func:`contextvars.ContextVar.reset`.
    Used by callers that wrap several host calls in one
    ``coordinator.reserve()`` block.
    """
    return _in_reserved_job.set(value)


def clear_reserved_job(token) -> None:
    """Undo :func:`mark_reserved_job`."""
    _in_reserved_job.reset(token)


# ==================== Request ID Generation ====================

def generate_trace_id() -> str:
    """Generate a unique trace ID for request tracing.
    
    Format: req_<8-char-hex>
    Example: req_a1b2c3d4
    """
    return f"req_{uuid.uuid4().hex[:8]}"


def _get_bridge():
    """Get the WebSocket bridge instance."""
    from illustrator_mcp.runtime import get_runtime
    return get_runtime().get_bridge()


def _gateway():
    """The host gateway for this call (P7).

    An injected gateway on the runtime wins. Otherwise it is the CEP gateway,
    built over ``_get_bridge`` looked up at call time so a test that patches
    that accessor still reaches its own bridge.
    """
    from illustrator_mcp.runtime import get_runtime
    runtime = get_runtime()
    if runtime.gateway is not None:
        return runtime.gateway
    from illustrator_mcp.host.cep import CepHostGateway
    return CepHostGateway(get_bridge=lambda: _get_bridge(), peek_bridge=lambda: _get_bridge())


class IllustratorProxy:
    """Client for communicating with Illustrator via WebSocket bridge."""

    def __init__(self, timeout: Optional[float] = None):
        self.timeout = timeout or config.timeout

    async def execute_script(self, script: str) -> ExecutionResponse:
        """
        Execute a JavaScript/ExtendScript in Illustrator.

        This is the core method that all tools use internally.
        Uses the integrated WebSocket bridge via the centralized helper.

        Args:
            script: JavaScript code to execute in Illustrator

        Returns:
            Response from Illustrator containing result or error
        """
        return await _execute_via_bridge(script=script, timeout=self.timeout)

    async def check_connection(self) -> dict[str, Any]:
        """Check if Illustrator is connected."""
        return {
            "connected": _gateway().is_connected(),
            "ws_port": config.ws_port
        }


def get_proxy() -> IllustratorProxy:
    """Get the global proxy instance."""
    from illustrator_mcp.runtime import get_runtime
    return get_runtime().get_proxy()


async def _execute_via_bridge(
    script: str,
    timeout: float,
    command: Optional[CommandMetadata] = None,
    trace_id: Optional[str] = None,
    *,
    _request_token=None,
    _on_correlated_result=None,
) -> ExecutionResponse:
    """
    Centralized helper to execute scripts via the WebSocket bridge.
    
    Uses 3-tier error handling:
    - Tier 1 (Connection): C001-C003 codes - Check CEP panel connection
    - Tier 2 (Timeout): Operation took too long - May need to simplify script
    - Tier 3 (Runtime): R001-R008 codes - Script execution errors
    
    Handles:
    - Connection checking (via shared helper)
    - Thread-safe bridging (run_coroutine_threadsafe)
    - Timeout management
    - Error tier separation
    
    Args:
        script: JavaScript code to execute
        timeout: Execution timeout in seconds
        command: Optional CommandMetadata for context
        trace_id: Optional trace ID for request tracing
        
    Returns:
        ExecutionResponse dictionary with result/error
    """
    context = command.command_type if command else "execute_script"
    
    # ===== TIER 1: Connection Check =====
    # Check bridge connection before executing
    gateway = _gateway()
    error_response = gateway.connection_error(context)
    if error_response is not None:
        # Connection errors: C001 (disconnected), C002 (refused), C003 (timeout on connect)
        return error_response

    try:
        return await gateway.evaluate(
            script, timeout=timeout, command=command, trace_id=trace_id,
            request_token=_request_token, on_correlated_result=_on_correlated_result)
        
    except TimeoutError:
        # ===== TIER 2: Script Execution Timeout =====
        # Use panel health to provide differentiated timeout messages
        try:
            health = gateway.liveness()
            if health.get("busy"):
                # Not "increase the timeout": the script is still running and cannot be
                # cancelled, so a second attempt would be refused or run on top of it.
                from illustrator_mcp.connection_helpers import busy_hint
                detail = (
                    f"Illustrator is still executing request {health.get('active_request_id')} "
                    f"after {timeout}s; the wait ended, the script did not. Do not resend it: "
                    "poll illustrator_job_status with the jobId until it settles."
                )
                hint = busy_hint(health)
                if hint:
                    detail += " " + hint
            elif health.get("stale"):
                detail = (
                    f"No heartbeat received — panel may be frozen or crashed. "
                    f"Try reconnecting the CEP panel."
                )
            else:
                detail = (
                    f"Script timed out after {timeout}s despite panel being available. "
                    f"Consider breaking into smaller operations."
                )
        except Exception:
            detail = (
                f"Client wait timed out after {timeout}s; host outcome unknown."
            )
        # Carry the job the same way the bridge's own timeout does. A timeout
        # that names no job leaves the caller with nothing to reconcile
        # against, and the only remaining move is to replay a mutation that
        # may already have applied.
        try:
            from illustrator_mcp.execution import get_coordinator
            job_id = get_coordinator().active_job_id
        except Exception:  # pragma: no cover - diagnostics must not fail here
            job_id = None
        return {
            "error": format_code(ErrorCode.R_TIMEOUT, detail),
            "execution": "unknown",
            "jobId": job_id,
        }
    except ConnectionError as e:
        # ===== TIER 1: Connection Lost During Execution =====
        # C_DISCONNECTED covers: not connected, dropped, network reset
        logger.warning(format_code(ErrorCode.C_DISCONNECTED, f"Connection lost [{context}]: {e}"))
        return {
            "error": format_code(ErrorCode.C_DISCONNECTED,
                f"Connection lost during execution: {str(e)}. "
                "The CEP panel may have disconnected. Try reconnecting.")
        }
    except json.JSONDecodeError as e:
        # ===== TIER 3: Protocol Error =====
        logger.error(format_code(ErrorCode.C_PROTOCOL, f"Invalid JSON [{context}]: {e}"))
        return {
            "error": format_code(ErrorCode.C_PROTOCOL,
                f"Invalid response from Illustrator: {str(e)}. "
                "Check CEP panel logs at http://localhost:8088")
        }
    except Exception as e:
        # ===== TIER 3: Unexpected Runtime Error =====
        logger.exception(format_code(ErrorCode.R_UNKNOWN, f"Unexpected error [{context}]"))
        return {
            "error": format_code(ErrorCode.R_UNKNOWN,
                f"Unexpected error: {str(e)}. See server logs for details.")
        }


async def execute_script(script: str) -> ExecutionResponse:
    """
    Execute a JavaScript script in Illustrator.

    This is the core function that all specific tools use internally.

    Args:
        script: JavaScript/ExtendScript code to execute

    Returns:
        ExecutionResponse with 'result' or 'error' key
    """
    return await get_proxy().execute_script(script)



async def execute_script_with_context(
    script: str,
    command_type: str,
    tool_name: Optional[str] = None,
    params: Optional[dict] = None,
    trace_id: Optional[str] = None,
    timeout: Optional[float] = None,
    includes: Optional[List[str]] = None,
    *,
    _mutation_ticket=None,
) -> ExecutionResponse:
    """Inject libraries and execute under the single host coordinator.

    DEBUG logs contain a request-local timing trace, including early refusals
    and exceptions. Its end-to-end scope is this call, not the enclosing MCP
    tool. Diagnostic failures cannot replace a host outcome or cancellation.
    """
    from illustrator_mcp.execution.timing import ExecutionTiming

    timing = ExecutionTiming(trace_id or generate_trace_id())
    try:
        return await _execute_script_with_context(
            script, command_type, tool_name, params, timing.fields["trace_id"],
            timeout, includes, timing=timing, _mutation_ticket=_mutation_ticket,
        )
    except BaseException as exc:
        timing.fields["exception_type"] = type(exc).__name__
        raise
    finally:
        try:
            trace = timing.finish()
            if logger.isEnabledFor(logging.DEBUG):
                logger.debug("execution_timing %s", json.dumps(trace))
        except Exception:
            pass  # Best-effort diagnostics must never alter execution.


async def _execute_script_with_context(
    script: str,
    command_type: str,
    tool_name: Optional[str] = None,
    params: Optional[dict] = None,
    trace_id: Optional[str] = None,
    timeout: Optional[float] = None,
    includes: Optional[List[str]] = None,
    *,
    timing,
    _mutation_ticket=None,
) -> ExecutionResponse:
    """
    Execute a JavaScript script with command context for hybrid protocol.

    This is the single point of library injection. Tools declare intent via
    ``includes=["geometry", ...]`` and this function handles resolution,
    injection, metadata, and logging.
    
    Delegates to _execute_via_bridge for actual execution.

    Args:
        script: JavaScript/ExtendScript code to execute
        command_type: Type of command (e.g., "draw_rectangle", "create_layer")
        tool_name: Name of the MCP tool (e.g., "illustrator_draw_rectangle")
        params: Parameters passed to the tool (for debugging, not execution)
        trace_id: Optional trace ID for tracing (auto-generated if not provided)
        timeout: Optional timeout override
        includes: Optional list of library names to inject (e.g., ["geometry"])

    Returns:
        ExecutionResponse with 'result' or 'error' key
    """
    from illustrator_mcp.libraries import (
        inject_libraries, get_injection_metadata, INJECTION_SENTINEL
    )

    # Generate trace_id if not provided
    tid = trace_id or generate_trace_id()
    timing.fields["input_script_bytes"] = len(script.encode("utf-8"))
    
    # Build CommandMetadata
    command = CommandMetadata(
        command_type=command_type,
        tool_name=tool_name,
        params=params or {},
        trace_id=tid
    )
    
    from illustrator_mcp.execution.host_phases import active_phases, wrap_phase
    from illustrator_mcp.execution.trusted_probe import readiness
    if _in_reserved_job.get():
        from illustrator_mcp.execution import get_coordinator
        timing.phase("readiness")
        refusal = await readiness(get_coordinator())
        if refusal is not None:
            return refusal
        timing.phase("preparation")
    from illustrator_mcp.execution import document_intent
    intent = document_intent.active.get()
    if intent is not None:
        refusal = await document_intent.prepare()
        if refusal is not None:
            return refusal
        script = document_intent.guard(script)
        includes = list(dict.fromkeys([*(includes or []), "doc_session"]))
    if active_phases.get() is not None:
        script = wrap_phase(script, command_type)
        includes = list(dict.fromkeys([*(includes or []), "host_runtime", "doc_session"]))

    # --- Library injection (centralized) ---
    timing.phase("library_preparation")
    uninjected_bytes = len(script.encode("utf-8"))
    injection_meta = None
    if includes:
        # Sentinel guard: detect already-injected scripts
        if INJECTION_SENTINEL in script:
            logger.warning(
                f"[{tid}] Script already contains injection sentinel — "
                f"skipping double injection (includes={includes})"
            )
        else:
            try:
                # NOTE: Preload disabled — ExtendScript's evalScript does NOT
                # persist function declarations between calls; only $.global
                # properties survive.  Full injection (prepending library code
                # to every script) is the only reliable path.
                script = inject_libraries(script, includes)
                injection_meta = get_injection_metadata(includes)
            except ValueError as e:
                err_msg = str(e)
                # Refined error classification
                if "Unknown library" in err_msg or "not found" in err_msg.lower():
                    code = ErrorCode.V_LIBRARY_NOT_FOUND
                elif "collision" in err_msg.lower() or "conflict" in err_msg.lower():
                    code = ErrorCode.V_LIBRARY_CONFLICT
                else:
                    code = ErrorCode.V_LIBRARY_NOT_FOUND  # default for ValueError
                logger.error(f"[{tid}] Library injection failed: {err_msg}")
                return {
                    "ok": False,
                    "error": format_code(code, err_msg),
                    "trace_id": tid,
                }
            except (OSError, json.JSONDecodeError) as e:
                err_msg = str(e)
                if isinstance(e, json.JSONDecodeError):
                    code = ErrorCode.S_MANIFEST_ERROR
                else:
                    code = ErrorCode.S_LIBRARY_IO
                logger.error(f"[{tid}] Library system error: {err_msg}")
                return {
                    "ok": False,
                    "error": format_code(code, err_msg),
                    "trace_id": tid,
                }
            except Exception as e:
                err_msg = str(e)
                logger.error(f"[{tid}] Unexpected injection failure: {err_msg}")
                return {
                    "ok": False,
                    "error": format_code(ErrorCode.R_INJECTION_FAILED, err_msg),
                    "trace_id": tid,
                }
    
    # I2: where the caller's raw script starts in the text sent, for a thrown error's line.
    if USER_SCRIPT_MARKER in script:
        layout = script_layout(script)
        if layout is not None:
            user_script_layout.set(layout)

    # Note: Connection check is done in _execute_via_bridge, avoiding duplication
    timing.fields["prepared_script_bytes"] = len(script.encode("utf-8"))
    timing.fields["injected_bytes"] = timing.fields["prepared_script_bytes"] - uninjected_bytes
    timing.phase("admission_queue")
    start_time = time.perf_counter()
    log_command(logger, tid, command_type, "starting")

    # T12: every host call is serialised through the process-wide coordinator.
    # Illustrator has one active document and one selection, so two jobs
    # interleaving their calls corrupt each other's assumptions.
    #
    # A caller already holding the slot (a multi-call job inside
    # `coordinator.reserve()`) must NOT try to take it again — that would
    # deadlock the job against itself. `_in_reserved_job` marks those.
    from illustrator_mcp.execution import get_coordinator

    coordinator = get_coordinator()
    already_reserved = _in_reserved_job.get()

    async def _run() -> ExecutionResponse:
        timing.fields["job_id"] = coordinator.active_job_id
        timing.fields["reservation_reused"] = already_reserved
        timing.phase("readiness")
        refusal = await readiness(coordinator)
        if refusal is not None:
            return refusal
        from illustrator_mcp.execution.progress import milestone
        await milestone(f"host phase: {command_type}; duration unknown")
        timing.phase("bridge_wait")
        observation = {}
        if _mutation_ticket is not None:
            from illustrator_mcp.execution import mutation_attribution as _counter
            _counter.bind_dispatch(_mutation_ticket, intent.target_token if intent is not None else None)
            def attribute_reply(request_token, reply):
                identity = _document_identity_from_response(reply, allow_envelope=tool_name != "illustrator_execute_script")
                if identity:
                    _counter.attribute_reply(_mutation_ticket, request_token, identity["token"],
                                             correlated=True, name=identity.get("name"))
            observation = {"_request_token": _mutation_ticket.request_token,
                           "_on_correlated_result": attribute_reply}
        response = await _execute_via_bridge(
            script=script,
            timeout=timeout or config.timeout,
            command=command,
            trace_id=tid,
            **observation,
        )
        timing.phase("response_processing")
        # Use the request's retained identity, never a later connection's
        # generation after a reconnect. Missing wire identities stay null.
        timing.fields["request_token"] = response.get("requestToken")
        if logger.isEnabledFor(logging.DEBUG) and timing.fields["request_token"] is not None:
            # get() prunes retained jobs; pay that cost only when these
            # diagnostics can be emitted, while the reservation is held.
            record = coordinator.get(coordinator.active_job_id)
            timing.fields["connection_generation"] = (
                record.active_request_generation
                if record is not None and record.active_request_token == timing.fields["request_token"]
                else None
            )
        from illustrator_mcp.execution.host_phases import interpret_phase_refusal
        response = interpret_phase_refusal(response)
        response = document_intent.accept_lifecycle(response)
        from illustrator_mcp.execution.journal import active_journal
        journal = active_journal.get()
        if journal is not None:
            response.setdefault("trace_id", tid)
            response.setdefault("jobId", coordinator.active_job_id)
            call = response.get("requestToken") or response.get("trace_id")
            if not any(r["hostCall"] == call for r in journal.snapshot()["records"]):
                journal.record_host(response, command=command_type)
            record = coordinator.get(response["jobId"]) if response.get("jobId") else None
            if record is not None:
                coordinator.attach_journal(record.job_id, journal)
                # Recovered effects predate this process's fresh journal; they
                # are its base account, not replaceable by an empty new fact.
                recovered = record.effects if record.outcome_source == "host_phase_finalizer" else None
                coordinator.record_journal_report(journal, recovered)
        return response

    if already_reserved:
        response = await _run()
    else:
        from illustrator_mcp.execution import QueueFullError
        try:
            async with coordinator.reserve(
                digest=generate_trace_id(),  # single-call jobs are never duplicates
                label=command_type,
            ):
                token = _in_reserved_job.set(True)
                try:
                    response = await _run()
                finally:
                    _in_reserved_job.reset(token)
        except QueueFullError as exc:
            # Not admitted, nothing dispatched (C1): an ordinary failed reply, not an exception.
            response = {"error": format_code(ErrorCode.R_BUSY, f"{exc} Nothing was dispatched."),
                        "execution": "failed", "dispatched": False}

    duration_ms = (time.perf_counter() - start_time) * 1000
    timing.phase("diagnostic_logging")


    # Log success/error with timing
    if response.get("error"):
        log_command(logger, tid, command_type, "error", duration_ms, logging.WARNING)
    else:
        log_command(logger, tid, command_type, "completed", duration_ms)
    
    # Log to persistent file (for debugging/replay)
    try:
        log_request_to_file(
            trace_id=tid,
            script=script,
            includes=includes,
            result=response,
            duration_ms=duration_ms
        )
    except Exception as e:
        logger.debug(f"Request logging failed: {e}")
    
    # Add trace_id and elapsed_ms to response for tracing
    timing.phase("response_bookkeeping")
    response["trace_id"] = tid
    response["elapsed_ms"] = duration_ms
    
    # Attach normalized injection metadata
    if injection_meta:
        response["injection"] = {
            "includes_requested": injection_meta.get("includes_requested", []),
            "includes_resolved": injection_meta.get("includes_resolved", []),
            "prelude_hash": injection_meta.get("prelude_hash", ""),
            "prelude_length": injection_meta.get("prelude_length", 0),
            "library_versions": injection_meta.get("library_versions", {}),
            "manifest_version": injection_meta.get("manifest_version", ""),
        }

    # Learn which document the host was working in.
    #
    # Every wrapped script reports `activeDocument` in its envelope. This is
    # the single point every host call returns through, so noting it here keeps
    # the per-document VLM cadence accurate for every tool without any tool
    # having to ask for the document identity itself.
    _note_active_document(response)

    return response


def _document_from_response(response: Any) -> Optional[str]:
    """The active document name a host envelope reported, if any."""
    if not isinstance(response, dict):
        return None
    raw = response.get("result")
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except (ValueError, TypeError):
            return None
    if not isinstance(raw, dict):
        return None
    name = raw.get("activeDocument")
    return name if isinstance(name, str) and name else None


def _document_identity_from_response(response: Any, *, allow_envelope=True) -> Optional[dict]:
    """Use host-evaluation identity; a descriptive name never establishes it."""
    if not isinstance(response, dict):
        return None
    integrity = response.get("integrity") or {}
    if integrity.get("status") == "failed":
        return None
    descriptor = integrity.get("descriptor") or {}
    token = descriptor.get("documentId") if integrity.get("status") == "verified" else None
    if token == "none":
        token = None
    session = descriptor.get("hostSession") if token else None
    raw = response.get("result")
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except (ValueError, TypeError):
            raw = None
    if not token and allow_envelope and isinstance(raw, dict) and raw.get("operation"):
        token = raw.get("documentToken")
    if not isinstance(token, str) or not token or token == "none":
        return None
    return {"token": token, "name": _document_from_response(response), "hostSession": session}


def _note_active_document(response: Any) -> None:
    """Observe identity without bulk attribution of unresolved mutations."""
    try:
        from illustrator_mcp.execution.mutation_attribution import note_active_document

        identity = _document_identity_from_response(response)
        if identity:
            observed_token = identity["token"]
            raw = response.get("result")
            if isinstance(raw, str):
                try:
                    raw = json.loads(raw)
                except (ValueError, TypeError):
                    raw = None
            if isinstance(raw, dict) and raw.get("operation") and "activeDocumentToken" in raw:
                observed_token = raw["activeDocumentToken"]
            note_active_document(observed_token, identity.get("name"))
            from illustrator_mcp.execution.document_intent import active
            context = active.get()
            if context is not None:
                context.observed_active_token = observed_token
                if identity.get("hostSession"):
                    context.host_session = identity["hostSession"]
    except Exception as exc:  # never let bookkeeping break a tool call
        logger.debug(f"Active-document bookkeeping failed: {exc}")



async def execute_op_batch_chunked(
    ops: List[Dict[str, Any]],
    options: Optional[Dict[str, Any]] = None,
    chunk_config: Optional[ChunkConfig] = None,
    timeout: Optional[float] = None
) -> ExecutionResponse:
    """
    Execute an operation batch with automatic chunking for large batches.
    
    If the batch is small enough, executes directly.
    If chunking is needed, splits the batch and merges results.
    
    .. warning::
        Rollback is per-chunk, not cross-chunk. If chunk N fails in strict
        mode, chunks 1..N-1 have already been committed. The returned
        ``createdIds`` from completed chunks can be used for manual cleanup.
    
    Args:
        ops: List of SOC operations
        options: executeOpBatch options (strict, trace, rollback, etc.)
        chunk_config: Chunking configuration
        timeout: Per-chunk execution timeout
        
    Returns:
        Merged ExecutionResponse with aggregated stats
    """
    chunk_config = chunk_config or ChunkConfig()
    options = options or {}
    timeout = timeout or config.timeout
    
    # If chunking not needed, execute directly
    if not should_chunk(ops, chunk_config):
        script = f"executeOpBatch({json.dumps(ops)}, {json.dumps(options)})"
        return await execute_script_with_context(
            script=script,
            command_type="op_batch",
            params={"op_count": len(ops)},
            timeout=timeout
        )
    
    # Execute in chunks
    chunk_count = estimate_chunk_count(ops, chunk_config)
    logger.info(f"Chunking {len(ops)} ops into {chunk_count} chunks")
    
    results = []
    created_ids = []
    
    for i, chunk in enumerate(chunk_ops(ops, chunk_config)):
        # Add summaryOnly to reduce response size
        chunk_options = {**options, "summaryOnly": chunk_config.use_summary_only}
        
        script = f"executeOpBatch({json.dumps(chunk)}, {json.dumps(chunk_options)})"
        trace_id = f"chunk_{i+1}_{chunk_count}"
        
        response = await execute_script_with_context(
            script=script,
            command_type="op_batch_chunk",
            params={"chunk": i + 1, "total": chunk_count, "ops": len(chunk)},
            trace_id=trace_id,
            timeout=timeout
        )
        
        if response.get("error"):
            # Chunk failed at transport/injection level
            if chunk_config.strict:
                return {
                    "ok": False,
                    "error": f"Chunk {i+1}/{chunk_count} failed: {response['error']}",
                    "chunks_completed": i,
                    "createdIds": created_ids
                }
            results.append({"ok": False, "error": response["error"]})
            continue
        
        # Parse result and accumulate created IDs
        result = unwrap_result(response.get("result", response))
        if isinstance(result, dict):
            chunk_ids = result.get("createdIds", [])
            created_ids.extend(chunk_ids)
            results.append(result)
            # Stop on batch-level failure in strict mode
            if chunk_config.strict and not result.get("ok", True):
                return merge_chunk_results(results, created_ids)
    
    return merge_chunk_results(results, created_ids)


# _try_parse_json and _unwrap_result moved to illustrator_mcp.utils.response (G2)


# ==================== Shared Result Extraction ====================


def _extract_result(response: Dict[str, Any]) -> "ResponseClassification":
    """Parse, unwrap, and classify a response.

    Returns the full ResponseClassification so callers can access
    error_line, error_operation, etc.
    """
    from illustrator_mcp.response_classification import classify_response

    return classify_response(response)


def _host_truncation_notes(raw):
    """The host's own truncation notes, if its envelope carried any.

    ``host.jsx`` sets ``truncation`` alongside ``data`` when it applies a node
    or depth limit, and says so deliberately: "Any limit that was applied is
    disclosed, never applied silently." Everything downstream unwraps to
    ``data``, so the disclosure was dropped on the floor.
    """
    parsed = try_parse_json(raw) if isinstance(raw, str) else raw
    if not isinstance(parsed, dict):
        return None
    notes = parsed.get("truncation")
    collected = list(notes) if isinstance(notes, list) else ([notes] if notes else [])
    # The structured executor applies its own op.data budget before host
    # serialization. Its disclosure lives on the batch, not the host envelope.
    # Read only these protocol locations; never inspect arbitrary user payloads.
    report = parsed.get("data") if isinstance(parsed.get("data"), dict) else parsed
    batch = report.get("batchReport")
    if isinstance(batch, dict) and batch.get("truncation"):
        batch_notes = batch["truncation"]
        for note in batch_notes if isinstance(batch_notes, list) else [batch_notes]:
            if note not in collected:
                collected.append(note)
    return collected or None


def note_host_truncation(diagnostics: dict, response: Any) -> dict:
    """Record any limit the host disclosed, for callers that build their own
    envelope.

    ``build_envelope_dict`` does this for every tool that routes through it.
    The boolean builds its result with ``make_envelope`` instead, so it never
    saw the notes and could report a cut response beside a field claiming
    nothing was truncated. Notes accumulate across the several host calls one
    logical operation makes.
    """
    if not isinstance(response, dict):
        return diagnostics
    for key in ("jobId", "execution", "requestToken", "integrity"):
        if response.get(key) is not None:
            diagnostics[key] = response[key]
    notes = _host_truncation_notes(response.get("result"))
    if notes:
        existing = diagnostics.get("truncation") or []
        if not isinstance(existing, list):
            existing = [existing]
        identity = {key: response[key] for key in ("jobId", "requestToken", "trace_id") if response.get(key)}
        diagnostics["truncation"] = existing + [dict(note, **identity) if isinstance(note, dict) else {"detail": note, **identity} for note in notes]
    return diagnostics


def build_envelope_dict(
    response: Dict[str, Any],
    context: str = "",
    warnings: Optional[List[str]] = None,
    diagnostics: Optional[Dict[str, Any]] = None,
    *,
    outcome: Optional["OperationOutcome"] = None,
) -> dict:
    """Build standardized envelope as a dict.

    Stable internal API used by :func:`format_envelope` and
    ``execute_task``.  Always returns exactly 5 canonical keys:
    ``{ok, warnings, error, diagnostics, result}``.

    - ``error`` is always ``None`` or a dict with ``code``/``message``/``suggestions``
    - ``result`` is already unwrapped (domain data, not transport envelope)
    - ``warnings`` and ``diagnostics`` are always ``list``/``dict``
    """
    from illustrator_mcp.errors import create_structured_error

    warnings = warnings or []
    diagnostics = diagnostics or {}

    # Add trace info to diagnostics if present in response
    if response.get("trace_id"):
        diagnostics["trace_id"] = response["trace_id"]
    if response.get("elapsed_ms"):
        diagnostics["elapsed_ms"] = response["elapsed_ms"]
    for key in ("jobId", "execution", "requestToken"):
        if response.get(key) is not None:
            diagnostics[key] = response[key]

    # The host discloses any limit it applied as a `truncation` sibling of
    # `data` in its own envelope. Unwrapping to `data` dropped that sibling,
    # so an explicit "I omitted some of this" was discarded and the canonical
    # result reported `truncated: false` — a positive claim that nothing was
    # left out. Lift it here, where the untouched host reply is still in hand.
    note_host_truncation(diagnostics, response)

    def _error_dict(error_msg: str, line: int = None, operation: str = None) -> dict:
        structured = create_structured_error(error_msg, context)
        error_info = {
            "code": structured.code,
            "message": structured.message,
            "suggestions": structured.suggestions,
        }
        if line is not None:
            error_info["line"] = line
        if operation:
            error_info["operation"] = operation
        blocked = connection_blocker(structured.code, error_msg)
        if blocked is not None:
            error_info["details"] = blocked
            error_info["nextStep"] = {"tool": "illustrator_connection_status", "params": {}}
        return {
            "ok": False,
            "warnings": warnings,
            "error": error_info,
            "diagnostics": diagnostics,
            "result": None,
        }

    # A raw script's own exception: reported as Illustrator raised it (I2), not classified
    # against server patterns. The server's guards and mcpFail keep the path below.
    from illustrator_mcp.errors import is_script_exception, script_exception_error
    if response.get("error") and is_script_exception(response.get("hostError")):
        return {"ok": False, "warnings": warnings, "diagnostics": diagnostics, "result": None,
                "error": script_exception_error(response["hostError"], user_script_layout.get())}

    # Handle top-level errors (may be string or dict from Phase 2 host.jsx)
    if response.get("error"):
        top_error = response["error"]
        if isinstance(top_error, dict):
            error_msg = top_error.get('message', str(top_error))
            return _error_dict(
                error_msg,
                line=top_error.get('line'),
                operation=top_error.get('operation'),
            )
        return _error_dict(top_error)

    if "_rawScriptValue" in response:
        return {"ok": True, "warnings": warnings, "error": None,
                "diagnostics": diagnostics, "result": response["_rawScriptValue"]}

    # Extract and classify result
    classification = outcome if outcome is not None else _extract_result(response)
    if not classification.ok:
        return _error_dict(
            classification.error_message,
            line=classification.error_line,
            operation=classification.error_operation,
        )
    result = classification.result

    # Success case — reflect batch-level ok:false in the envelope
    envelope_ok = True
    if outcome is None and isinstance(result, dict) and result.get("ok") is False:
        envelope_ok = False
    return {
        "ok": envelope_ok,
        "warnings": warnings,
        "error": None,
        "diagnostics": diagnostics,
        "result": result,
    }


def format_envelope(
    response: Dict[str, Any],
    context: str = "",
    warnings: Optional[List[str]] = None,
    diagnostics: Optional[Dict[str, Any]] = None
) -> str:
    """
    Format response as standardized JSON envelope. ALL tools should use this.

    Returns a JSON string with consistent structure:
    {
        "ok": true/false,
        "warnings": [...],
        "error": null or {code, message, suggestions},
        "diagnostics": {...},
        "result": ...
    }

    Args:
        response: Response dictionary from execute_script_with_context
        context: Optional context for error messages
        warnings: List of warning messages
        diagnostics: Dictionary of diagnostic info (includes, bounds_type, etc.)

    Returns:
        JSON string with standardized envelope
    """
    return json.dumps(
        build_envelope_dict(response, context, warnings, diagnostics)
    )

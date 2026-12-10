"""Structured-task execution workflow; registered through task_execution."""

import json
import logging
from pathlib import Path
from typing import Optional, Union
from illustrator_mcp.results import ImageAttachment, TextAttachment, ToolOutcome
from illustrator_mcp.operations import operation, outcome_tool, strict_arguments
from illustrator_mcp.agent_profile import AgentProfile
from illustrator_mcp.proxy_client import build_envelope_dict, execute_script_with_context
from illustrator_mcp.errors import make_envelope
from illustrator_mcp.schemas.contracts import TASK_PROTOCOL_VERSION
from illustrator_mcp.protocol import TaskReport, format_task_report
from illustrator_mcp.tools import evidence
from illustrator_mcp.tools.base import TOOL_ANNOTATIONS
from illustrator_mcp.tools.cadence import _counter
from illustrator_mcp.tools.preview import _capture_artboard, _annotate_preview, CaptureOptions, capture_frame, _guard_checkpoint, GuardCheckpointResult
from illustrator_mcp.tools.task_models import (
    ExecuteTaskInput,
    _batch_operation_names,
)

logger = logging.getLogger("illustrator_mcp")


def runtime_preamble(host_job_id: str) -> str:
    """The typed batch's host-runtime check: install the runtime when it is absent or differs.

    The protocol version is the one every producer uses (``TASK_PROTOCOL_VERSION``). A
    different version here makes the handshake fail and ``mcpRuntimeInit`` replace the runtime,
    and with it the host job ledger (H5).
    """
    version = json.dumps(TASK_PROTOCOL_VERSION)
    return f"""var _mcpExpectedRuntime = {{protocolVersion: {version}}};
var _mcpRuntimeCheck = mcpRuntimeHandshake(_mcpExpectedRuntime);
if (_mcpRuntimeCheck.status !== "ready") {{
    var _mcpRuntimeInitResult = mcpRuntimeInit({{
        protocolVersion: {version}, runtimeHash: null,
        capabilities: {{hostLedger: "1.0"}}, force: false
    }});
    if (!_mcpRuntimeInitResult.ok) {{
        return JSON.stringify({{
            ok: false,
            stats: {{itemsProcessed: 0, itemsCreated: 0, itemsModified: 0, itemsSkipped: 0}},
            timing: {{total_ms: 0}}, warnings: [],
            errors: [{{code: "R_RUNTIME_BUSY", message: _mcpRuntimeInitResult.message || "Host runtime is unavailable"}}],
            job: {{jobId: {json.dumps(host_job_id)}, hostCompletion: "not_started"}}
        }});
    }}
}}
"""

_TEMPLATES_DIR = Path(__file__).parent.parent / "resources" / "templates"

#: Bytes of per-operation ``op.data`` a single batch report may carry (T11).
#: Identities, statuses and errors are ALWAYS kept and are not counted against
#: this; only the optional per-op payload is budgeted. When it is exceeded the
#: affected ops are marked ``dataOmitted`` and the report carries a
#: ``truncation`` block — detail is never dropped silently.
_OP_DATA_BUDGET_BYTES = 60000


def _taskreport_first_error(report_data: dict, task_name: str) -> dict:
    """Extract first TaskReport error into canonical {code, message, suggestions} shape.

    Handles nested ``{ok, error:{...}}`` shapes from ``makeError()``
    and falls back to :func:`create_structured_error` for unknown formats.
    """
    from illustrator_mcp.errors import create_structured_error

    errors = report_data.get("errors", [])
    if not errors:
        return {"code": "R009", "message": f"Task '{task_name}' failed", "suggestions": []}

    first = errors[0]
    # Unwrap nested {ok, error:{...}} shape from makeError()
    if isinstance(first, dict) and "error" in first and isinstance(first["error"], dict):
        first = first["error"]

    if isinstance(first, dict) and "code" in first and "message" in first:
        out = {
            "code": first["code"],
            "message": first["message"],
            "suggestions": first.get("suggestions", []),
        }
        out["operation"] = first.get("operation", task_name)
        return out

    # Fallback: classify via create_structured_error
    msg = first.get("message", str(first)) if isinstance(first, dict) else str(first)
    s = create_structured_error(msg)
    return {
        "code": s.code, "message": s.message,
        "suggestions": s.suggestions, "operation": task_name,
    }


def _task_report_envelope(*, ok: bool, formatted: str, report_data: dict,
                          warnings: list, diagnostics: dict, error=None) -> str:
    """Retain task evidence on failure without changing generic envelope semantics.

    make_envelope intentionally drops failed result payloads. A completed task
    report is evidence even when required work failed; the canonical adapter
    still owns execution classification and final summary formatting.
    """
    envelope = json.loads(make_envelope(
        ok=ok, error=error, warnings=warnings, diagnostics=diagnostics,
    ))
    envelope["result"] = {"formatted": formatted, "report": report_data}
    return json.dumps(envelope)


def _op_level_warnings(report_data: dict) -> list:
    """Surface per-operation warnings on the top-level result.

    A warning buried in ``batchReport.ops[i].warnings`` is invisible to an
    agent that reads the summary — which is the normal case. The one that
    matters most here is a requested target that matched nothing: without
    lifting it, styling ["S0", "GHOST"] reported success with an empty
    top-level warnings list and no mention of GHOST anywhere a caller looks.
    """
    lifted: list = []
    if not isinstance(report_data, dict):
        return lifted
    batch = report_data.get("batchReport")
    if not isinstance(batch, dict):
        return lifted
    for op in batch.get("ops") or []:
        if not isinstance(op, dict):
            continue
        label = op.get("task") or f"op {op.get('index')}"
        for warning in op.get("warnings") or []:
            lifted.append(f"[{label}] {warning}")
    return lifted


def _dedup_warnings(*warning_lists: list) -> list:
    """Merge warning lists preserving order, removing duplicates."""
    seen: set = set()
    result: list = []
    for wl in warning_lists:
        for w in (wl or []):
            if w not in seen:
                seen.add(w)
                result.append(w)
    return result


_jsx_template_cache: dict[str, tuple[int, str]] = {}  # name → (mtime_ns, content)


def _atomic_batch_report(base: dict):
    """The batch report of a completed atomic batch, or None."""
    result = base.get("result")
    if isinstance(result, str):
        try:
            result = json.loads(result)
        except ValueError:
            return None
        base["result"] = result
    if not isinstance(result, dict):
        return None
    batch = result.get("batchReport")
    return batch if isinstance(batch, dict) else None


async def _recover_atomic_batch(params, base: dict, ticket) -> None:
    """Restore the document after a failed ``batch.atomic`` and record the outcome.

    Recovery is its own host call, after the batch's evaluation has returned:
    an undo issued inside the mutating evaluation also reverts the step before
    it (docs/NATIVE_UNDO_FINDINGS.md). The host function undoes only when the
    document differs from the pre-batch fingerprint and reports ``restored``
    only when the fingerprint afterwards matches. The batch report's
    ``recovery`` field is where the canonical result reads it from.
    """
    options = params.payload.options if params.payload is not None else None
    if options is None or not getattr(options, "atomic", False):
        return
    batch = _atomic_batch_report(base)
    if batch is None or batch.get("ok") is not False or batch.get("mode") == "validate":
        return
    before = ((batch.get("diagnostics") or {}).get("atomic") or {}).get("before")
    if not isinstance(before, dict) or not before.get("hash"):
        # Refused before execution (nothing ran), or no fingerprint: nothing to undo.
        return
    script = ("(function(){return JSON.stringify(mcpAtomicRecover(app.activeDocument,"
              + json.dumps(before) + "));})()")
    try:
        response = await execute_script_with_context(
            # No mutation ticket: a ticket dispatches once, and recovery is
            # not a new edit to be counted or asked for visual evidence.
            script=script, command_type="task:atomic_recovery",
            tool_name="illustrator_execute_task", includes=["recovery", "heap", "handles"])
        from illustrator_mcp.utils.response import require_jsx_payload
        if response.get("error"):
            raise RuntimeError(str(response["error"])[:300])
        recovery = require_jsx_payload(response, context="atomic recovery", required_keys=("status",))
    except Exception as exc:  # the batch outcome stands; recovery is unknown
        recovery = {"requested": "atomic", "scope": "entire structured batch", "status": "unknown",
                    "reason": f"recovery call did not complete: {exc}"}
    batch["recovery"] = recovery


def _load_jsx_template(name: str) -> str:
    """Load a .jsx template from resources/templates/ (mtime-cached).

    Uses st_mtime_ns for cache invalidation so template changes are
    picked up without server restart. One stat() call per load (~0.1ms).
    """
    path = _TEMPLATES_DIR / name
    if not path.exists():
        raise FileNotFoundError(f"JSX template not found: {path}")
    mtime_ns = path.stat().st_mtime_ns
    cached = _jsx_template_cache.get(name)
    if cached and cached[0] == mtime_ns:
        return cached[1]
    content = path.read_text(encoding="utf-8")
    _jsx_template_cache[name] = (mtime_ns, content)
    return content


_TASK_NAME = "illustrator_execute_task"


def _with_operation_index(fn):
    from illustrator_mcp.schemas.contracts import render_operation_index
    fn.__doc__ = fn.__doc__.replace("      {operation_index}", render_operation_index())
    return fn


# ── Agent profile (I6): how ExecuteTaskInput is published ───────────
#: Arguments removed from the public interface in 4.0.0, with their replacement.
REMOVED_TASK_ARGUMENTS = {
    "payload": "Use params.batch.operations; each entry is {task, targets, params}.",
    "collect_fn": "Callback pipelines are removed. Use batch operations, or illustrator_execute_script for arbitrary ExtendScript.",
    "compute_fn": "Callback pipelines are removed. Use batch operations, or illustrator_execute_script for arbitrary ExtendScript.",
    "apply_fn": "Callback pipelines are removed. Use batch operations, or illustrator_execute_script for arbitrary ExtendScript.",
}
REMOVED_BATCH_OPTIONS = (
    "batch.options is removed. Use batch.mode, batch.stopOnError and batch.atomic. "
    "retry, idempotency and timeout were accepted but ignored; rollback, snapshot, recompute and dryRun were rejected.")


def _compact_operations(schema) -> None:
    """Describe a batch operation as {task, targets, params}."""
    import copy
    from illustrator_mcp.agent_profile import COMPACT_SELECTOR
    from illustrator_mcp.tools.examples import batch_operation_names
    batch = schema["$defs"]["StructuredPilotBatch"]
    batch["properties"]["operations"]["items"] = {"$ref": "#/$defs/Operation"}
    schema["$defs"]["Operation"] = {
        "type": "object",
        "additionalProperties": False,
        "required": ["task"],
        "properties": {
            "task": {"enum": batch_operation_names()},
            "targets": {"$ref": "#/$defs/TargetSelector"},
            "params": {"type": "object", "description": (
                "Fields for this task; see illustrator://ops/{task}. Unknown or missing fields are "
                "rejected before dispatch with the valid names.")},
            "id": {"type": "string"},
            "comment": {"type": "string"},
            "when": {"type": "object", "description": "Run only for targets matching this guard."},
            "unless": {"type": "object", "description": "Skip targets matching this guard."},
        },
    }
    schema["$defs"]["TargetSelector"] = copy.deepcopy(COMPACT_SELECTOR)


def _refine_task_schema(schema, mode: str) -> None:
    """The batch is the only route: it is required, and ``compact`` mode shows each operation
    as {task, targets, params} (``typed`` lists one schema per operation, as 3.0.0 did)."""
    from illustrator_mcp.agent_profile import main_model
    model = main_model(schema)
    model["properties"]["batch"] = {"$ref": "#/$defs/StructuredPilotBatch",
                                    "description": "The operations to apply, in order."}
    model["required"] = ["batch"]
    model["properties"]["final_step"]["description"] = "Force an annotated preview after the last batch of a task."
    schema["$defs"]["StructuredPilotBatch"]["properties"].pop("options", None)
    if mode == "compact":
        _compact_operations(schema)


#: The batch route fills ``payload`` internally, so it only counts as the caller's when no batch
#: was given.
TASK_PROFILE = AgentProfile(removed=REMOVED_TASK_ARGUMENTS, removed_unless={"payload": "batch"},
                            removed_nested={("batch", "options"): REMOVED_BATCH_OPTIONS},
                            refine=_refine_task_schema)


@strict_arguments(_TASK_NAME)
@operation(name=_TASK_NAME, annotations=TOOL_ANNOTATIONS[_TASK_NAME], profile=TASK_PROFILE)
@outcome_tool
@_with_operation_index
async def illustrator_execute_task(params: ExecuteTaskInput) -> ToolOutcome:
    """Execute structured SOC operations as a typed batch.

    CONTRACT: readOnly=False, destructive=True, idempotent=False, openWorld=True

    WHEN TO USE:
      - Prefer params.batch for all 48 JSX operations; the nine pilot models retain stronger nested typing.
      {operation_index}
      - params.batch is required. The payload route and callback hooks
        (collect_fn, compute_fn, apply_fn) were removed in 4.0.0 and are
        refused with E_REMOVED_IN_4_0. For arbitrary ExtendScript use
        illustrator_execute_script.

    EXAMPLES:
      Explicit scientific runs (choose installed faces; inspect runVerification.fonts):
        {
          "params": {
            "batch": {
              "operations": [
                {
                  "task": "text_create",
                  "params": {
                    "x": 20,
                    "y": 40,
                    "runs": [
                      {
                        "text": "B",
                        "fontName": "AcuminConcept-Black",
                        "fontSize": 12
                      },
                      {
                        "text": "ex",
                        "fontName": "AcuminConcept-BlackItalic",
                        "fontSize": 8.4,
                        "baselineShift": -3
                      }
                    ]
                  }
                }
              ]
            }
          }
        }
      One structured operation (the preferred form):
        {
          "params": {
            "batch": {
              "operations": [
                {
                  "task": "element_create",
                  "params": {
                    "type": "rect",
                    "x": 40,
                    "y": 40,
                    "width": 200,
                    "height": 120,
                    "fill": {
                      "r": 0,
                      "g": 150,
                      "b": 136
                    }
                  }
                }
              ]
            }
          }
        }
      Several operations, stopping at the first failure:
        {
          "params": {
            "batch": {
              "operations": [
                {
                  "task": "element_create",
                  "params": {
                    "type": "ellipse",
                    "x": 0,
                    "y": 0,
                    "width": 60,
                    "height": 60,
                    "id": "dot"
                  }
                },
                {
                  "task": "element_modify",
                  "targets": {
                    "type": "id",
                    "ids": [
                      "dot"
                    ]
                  },
                  "params": {
                    "x": 120
                  }
                }
              ],
              "stopOnError": true
            }
          }
        }
      Validate a batch without applying it:
        {
          "params": {
            "batch": {
              "operations": [
                {
                  "task": "element_create",
                  "params": {
                    "type": "star",
                    "x": 100,
                    "y": 100,
                    "numPoints": 5,
                    "outerRadius": 40,
                    "innerRadius": 18
                  }
                }
              ],
              "mode": "validate"
            }
          }
        }
      Create a layer:
        {
          "params": {
            "batch": {
              "operations": [
                {
                  "task": "layer_create",
                  "params": {
                    "name": "Background"
                  }
                }
              ]
            }
          }
        }
      Create a layer, then a rectangle on it, in one batch:
        {
          "params": {
            "batch": {
              "operations": [
                {
                  "task": "layer_create",
                  "params": {
                    "name": "Background"
                  }
                },
                {
                  "task": "element_create",
                  "params": {
                    "type": "rect",
                    "x": 0,
                    "y": 0,
                    "width": 800,
                    "height": 600,
                    "layer": "Background"
                  }
                }
              ],
              "stopOnError": true
            }
          }
        }

    TARGET SELECTORS:
      {type: "selection"} — current selection (default)
      {type: "layer", layer: "Layer 1"} — all items on layer
      {type: "query", itemType: "PathItem", pattern: "axis_*"} — pattern match
      {type: "all", recursive: true} — all items in document
      {type: "id", ids: ["A1", "A2"]} — stable MCP ID targeting

    OPTIONS:
      batch.stopOnError and payload.options.stopOnError stop after the first
        failed operation. They preserve earlier edits and do not provide
        transactional rollback.
      payload.options.mode and stopOnError are honored by the default structured
        SOC route. trace is honored by both structured and callback routes.
      payload.options.kind, skipCollect, minCreated, idPolicy, and the deprecated
        assignIds alias are callback-pipeline controls. The default SOC route
        forces kind="creation", resolves per-op targets, and has no apply callback.
      retry, idempotency, and timeout are compatibility fields that still
        validate but are currently ignored by this executor. It does not call
        the retry wrapper or use payload.options.timeout as its host deadline.
      dryRun — NOT SUPPORTED; rejected before execution. It could not
        prevent mutation (batch ops run during compute) and reported
        otherwise. To inspect without changing anything, use query_items,
        preflight_check, or get_document.
      rollback, snapshot, and recompute — NOT SUPPORTED; enabled requests are
        rejected before host dispatch. Explicit false/null disabled forms remain valid.
      Unknown task, payload, batch, operation, option, and nested retry fields
        are rejected. Use stopOnError instead of the internal strict spelling.

    RESULT:
      structuredContent carries the canonical result object: execution status,
      data, effects, verification, recovery, warnings and truncation. isError
      reflects the EXECUTION outcome only — a failed or unavailable visual
      check never turns a successful edit into a tool error.

    NOTES:
      - With the default SOC executor (no custom compute function), the server
        injects payload.options.kind="creation" so outer collection is skipped
        while each operation resolves its own targets. Callers may omit kind.
      - Both SOC routes validate the complete operation tree before dispatch.
        Availability, required fields, broad types, enums and unknown keys are
        checked from the shared contract. Pilot nested models remain stronger.
      - Path handles and mirror modifiers normalize once for single operations,
        batch operations and compound children. Runtime fields and targets stay
        deferred; stopOnError does not promise rollback or successful assertions.
      - Static request limits: 1000 operations, JSON depth 32, selector depth 16,
        10000 expanded items and 100000 expanded geometry points. Dynamic values
        remain subject to host limits when evaluated.
      - For boolean ops use illustrator_path_boolean, not execute_task
      - For raw SVG path data use illustrator_path_import_svg
    """
    # T11: one chokepoint decides what the client is told. It derives isError
    # from the envelope's `ok` and puts the result OBJECT in structuredContent.
    # Previously a result whose own JSON said `ok: false` reached the client as
    # `isError: false`, with structuredContent wrapping a JSON string.
    from illustrator_mcp.execution.logical_job import run_logical_job_outcome
    from illustrator_mcp.execution.logical_job import intent_digest
    digest = intent_digest(_TASK_NAME, params)
    return await run_logical_job_outcome(_TASK_NAME, params,
        lambda job: _execute_task_impl(params, job_id=job.job_id, request_digest_value=digest),
        digest=digest)


async def _execute_task_impl(
    params: ExecuteTaskInput,
    *,
    job_id: Optional[str] = None,
    request_digest_value: Optional[str] = None,
) -> Union[str, list]:
    """Run the task and produce a legacy envelope / content-block list.

    Kept separate from the registered tool so the MCP presentation lives in
    exactly one place (``finalize_tool_result``) rather than in each of this
    function's many return paths.
    """
    if params.uses_removed_route():
        # The registered boundary refuses these first; this keeps a direct
        # caller from reaching the host through a removed route.
        return make_envelope(
            ok=False,
            error=("The payload route and callback hooks (collect_fn, compute_fn, apply_fn) "
                   "were removed in 4.0.0. Use batch.operations, or illustrator_execute_script "
                   "for arbitrary ExtendScript."),
            error_code="E_REMOVED_IN_4_0",
            diagnostics={"jobId": job_id, "dispatched": False},
        )
    payload = params.payload

    # ── T03: reject dry runs BEFORE any host call ───────────────
    # `dryRun` used to mean "skip the apply stage", but in SOC batch mode the
    # mutating operation executor runs during *compute* — so the document was
    # already changed by the time the flag was checked, and the caller was told
    # "no changes applied".  Rejecting here, before the script is even built,
    # is the only way to honour that promise: nothing reaches Illustrator, so
    # artwork, notes, selection, active layer and active artboard are untouched.
    # A real validation-only mode belongs in the unified executor (T15).
    if payload.options is not None and payload.options.dryRun:
        return make_envelope(
            ok=False,
            error=(
                "dryRun (validation-only execution) is not supported by "
                "execute_task. It was previously accepted but did NOT prevent "
                "mutation: batch operations execute during the compute stage, "
                "before the dryRun check. No changes have been made by this "
                "call. Omit dryRun to apply the task, or use a read-only tool "
                "(query_items, preflight_check, get_document) to inspect first."
            ),
            error_code="V011",
            diagnostics={
                "task": payload.task,
                "rejected_option": "dryRun",
                "jobId": job_id,
            },
        )

    # ── SVG d-param removed — redirect to path_import_svg ──────
    if payload.task == "element_create" and "d" in payload.params:
        return make_envelope(
            ok=False,
            error=(
                "SVG 'd' attribute is no longer accepted in element_create. "
                "Use 'path_import_svg' for existing SVG data, or "
                "'drawPathPoints' (in execute_script with includes: ['geometry']) for new paths."
            ),
            diagnostics={"task": payload.task, "jobId": job_id},
        )

    # Build the execution script
    # SOC batch mode: force kind="creation" so pipeline skips collect
    # and doesn't early-return before reaching compute stage.
    payload_data = params.payload.model_dump(mode="json")

    # ── Level 3/4 preprocessing: polar handles + mirror ──────
    # Whole-request normalization already ran at the input boundary.

    # SOC mode always delegates target resolution to executeOpBatch. Running
    # the outer collect stage as well would select one executor for collection
    # and another for apply, and could early-return before an empty query reaches
    # a read-only op. (Custom compute/apply callbacks were removed in Q4 of the
    # 2026-11-13 plan; every request is a SOC batch.)
    if "options" not in payload_data:
        payload_data["options"] = {}
    payload_data["options"]["kind"] = "creation"
    logger.debug(
        "execute_task: injected kind=creation for task=%s (targets=%s)",
        payload.task, payload.targets,
    )
    payload_json = json.dumps(payload_data)

    # SOC batch mode: the compute step is the batch executor, loaded from a
    # .jsx file (IDE-checkable, no inline strings); there is no apply step.
    compute_block = _load_jsx_template("compute_soc_batch.jsx")
    apply_block = "var apply = null;  // SOC batch mode: no apply step"

    host_job_id = job_id or "job_unmanaged"
    host_job_spec = json.dumps({
        "jobId": host_job_id,
        "digest": request_digest_value,
        "context": {"task": payload.task},
    })

    script = f"""
(function() {{
{runtime_preamble(host_job_id)}
var _mcpDocument = mcpDocBind({{label: "execute_task"}});
var _mcpJobSpec = {host_job_spec};
if (typeof __mcpEffectiveDigest === "string") _mcpJobSpec.digest = __mcpEffectiveDigest;
_mcpJobSpec.context.document = _mcpDocument;
var _mcpJobStart = mcpRuntimeBeginWork(_mcpJobSpec);
if (!_mcpJobStart.ok) {{
    if (_mcpJobStart.status === "duplicate_completed" &&
            _mcpJobStart.record && _mcpJobStart.record.result) {{
        var _mcpRetainedReport = JSON.parse(JSON.stringify(_mcpJobStart.record.result));
        _mcpRetainedReport.job = {{
            jobId: _mcpJobSpec.jobId,
            digest: _mcpJobSpec.digest,
            sessionEpoch: _mcpJobStart.record.sessionEpoch,
            status: _mcpJobStart.record.status,
            disposition: "duplicate_completed",
            hostCompletion: "retained",
            deduplicated: true,
            replayed: false
        }};
        return JSON.stringify(_mcpRetainedReport);
    }}
    return JSON.stringify({{
        ok: false,
        stats: {{itemsProcessed: 0, itemsCreated: 0, itemsModified: 0, itemsSkipped: 0}},
        timing: {{total_ms: 0}}, warnings: [],
        errors: [{{
            code: _mcpJobStart.status === "conflict" ? "V_JOB_CONFLICT" : "R_JOB_DUPLICATE",
            message: _mcpJobStart.message || "Host refused the logical job"
        }}],
        job: {{
            jobId: _mcpJobSpec.jobId,
            status: _mcpJobStart.status,
            hostCompletion: _mcpJobStart.record && _mcpJobStart.record.completed === true ? "retained" : "not_started"
        }}
    }});
}}

try {{
// Compute function
{compute_block}

// Apply function
{apply_block}

// Execute task
var payload = {payload_json};
var report = executeTask(
    payload,
    collectTargets,
    compute,
    apply
);

// ── Budget the batchReport at the wire boundary (T11) ──
// The previous version replaced every per-op result with a fixed 5-field
// summary that DISCARDED op.data outright. That is the payload: bounds from
// a measurement, IDs from a creation, style snapshots, layer listings. A
// successful measure_bounds therefore returned no bounds at all.
//
// Response size is still bounded — but by dropping the LEAST valuable detail
// last, and by REPORTING what was dropped instead of silently flattening
// everything. Identities and errors are preserved even when detail is not.
if (report.batchReport) {{
    var _br = report.batchReport;
    var _budget = {_OP_DATA_BUDGET_BYTES};
    var _used = 0;
    var _ops = _br.ops || [];
    var _kept = [];
    var _dataDropped = 0;

    for (var _oi = 0; _oi < _ops.length; _oi++) {{
        __mcp_check();
        var _op = _ops[_oi];
        // Always keep identity, status and error — these are what the agent
        // needs to know what happened and what it may target next.
        var _entry = {{
            index: _op.index,
            task: _op.task,
            ok: _op.ok,
            // Both counts, so "asked for 3, found 2" is visible. Reporting
            // only the resolved count made a partially-satisfied request
            // indistinguishable from a fully satisfied one.
            targets_requested: (typeof _op.targets_requested === "number")
                ? _op.targets_requested : (_op.targets_resolved || 0),
            targets_resolved: _op.targets_resolved || 0,
            id: _op.id || null,
            error: _op.error || null
        }};
        // Bounded execution metadata must survive even when op.data is omitted.
        if (typeof _op.targets_unidentified === "number") {{
            _entry.targets_unidentified = _op.targets_unidentified;
        }}
        if (typeof _op.duration_ms === "number") _entry.duration_ms = _op.duration_ms;
        if (_op.unresolvedIds && _op.unresolvedIds.length) {{
            _entry.unresolvedIds = _op.unresolvedIds;
        }}
        if (_op.skipped) _entry.skipped = true;
        // Targets the op was asked to act on but did not. Survives the data
        // budget: it is the difference between "did all of it" and "did some".
        if (_op.unapplied && _op.unapplied.length) _entry.unapplied = _op.unapplied;
        if (_op.warnings && _op.warnings.length) _entry.warnings = _op.warnings;
        // Recovery is bounded outcome metadata, not optional handler payload.
        // Keep it even when op.data crosses the response budget.
        if (_op.recovery) _entry.recovery = _op.recovery;
        if (_op.effects) _entry.effects = _op.effects;
        if (_op.postcondition) _entry.postcondition = _op.postcondition;

        // Keep op.data while the budget allows.
        if (_op.data !== null && _op.data !== undefined) {{
            var _json = "";
            try {{ _json = JSON.stringify(_op.data); }} catch (_e) {{ _json = ""; }}
            if (_json && (_used + _json.length) <= _budget) {{
                _entry.data = _op.data;
                _used += _json.length;
            }} else {{
                _entry.dataOmitted = true;
                _dataDropped++;
            }}
        }}
        _kept.push(_entry);
    }}

    _br.ops = _kept;
    if (_dataDropped > 0) {{
        _br.truncation = {{
            reason: "op_data_budget",
            opsWithDataOmitted: _dataDropped,
            budgetBytes: _budget,
            note: "Per-op identities, status and errors are complete; " +
                  "op.data was omitted for the listed ops. Re-run a narrower " +
                  "batch to retrieve it."
        }};
    }}
}}

var _mcpEffects = report.batchReport && report.batchReport.effects ?
    report.batchReport.effects : {{created: [], modified: [], deleted: [], complete: false}};
var _mcpHasEffects = (_mcpEffects.created && _mcpEffects.created.length > 0) ||
    (_mcpEffects.modified && _mcpEffects.modified.length > 0) ||
    (_mcpEffects.deleted && _mcpEffects.deleted.length > 0) ||
    (_mcpEffects.unidentified && _mcpEffects.unidentified > 0);
// A batch that skipped requested targets is not a clean success, even when
// every handler returned ok: "succeeded" is defined as "every required
// operation completed its documented postconditions". Targets the executor
// recorded as unapplied did not get theirs, so the status degrades to
// "partial" when something else did change and "failed" when nothing did.
var _mcpUnapplied = (_mcpEffects.unapplied instanceof Array) ? _mcpEffects.unapplied : [];
var _mcpOutcomeStatus = (report.ok && _mcpUnapplied.length === 0) ? "succeeded" :
    (_mcpHasEffects ? "partial" : "failed");
var _mcpCompletion = mcpRuntimeCompleteWork(_mcpJobSpec.jobId, {{
    status: _mcpOutcomeStatus,
    result: report,
    effects: _mcpEffects,
    errors: report.errors || [],
    context: _mcpJobSpec.context
}});
report.job = {{
    jobId: _mcpJobSpec.jobId,
    digest: _mcpJobSpec.digest,
    sessionEpoch: _mcpCompletion.sessionEpoch || null,
    hostCompletion: _mcpCompletion.ok ? "retained" : "unavailable"
}};
if (!_mcpCompletion.ok) {{
    report.warnings = report.warnings || [];
    report.warnings.push("The edit returned directly, but its host completion record could not be retained. Reconciliation may be unavailable.");
}}
return JSON.stringify(report);
}} catch (_mcpJobError) {{
    mcpRuntimeCompleteWork(_mcpJobSpec.jobId, {{
        status: "failed",
        result: null,
        effects: {{created: [], modified: [], deleted: [], complete: false}},
        errors: [{{message: _mcpJobError.message || String(_mcpJobError), line: _mcpJobError.line || null}}],
        context: _mcpJobSpec.context
    }});
    throw _mcpJobError;
}}
}})();
"""

    # ── Auto-includes: inject libraries the generated script requires ──
    # executeTask() needs task_pipeline; SOC batch mode needs ops_core
    # for executeOpBatch(). The ops_* modules register handlers via
    # registerOpHandler(); without them, JSX returns V003 "Unknown op".
    auto = [
        "polyfills", "host_runtime", "doc_session", "task_pipeline", "ops_core",
        "ops_element", "ops_layer", "ops_style", "ops_text",
        "ops_group", "ops_align", "ops_measure", "ops_compound",
    ]

    # Dedup + stable-order: auto includes first, then user includes
    seen = set(auto)
    all_includes = list(auto)
    for inc in (params.includes or []):
        if inc not in seen:
            seen.add(inc)
            all_includes.append(inc)

    # ── VLM QA Cadence: track mutations for execute_task too ──
    is_validation = payload.options is not None and payload.options.mode == "validate"
    from illustrator_mcp.tools.cadence import begin_mutation, evidence_inputs
    ticket = None if is_validation else begin_mutation()
    count = _counter.value if ticket is None else _counter.count_for(ticket)

    # Unlike a raw script, a structured batch says what it did, so the
    # requirement follows the operations rather than a counter. Validation
    # runs mutate nothing and need no evidence.
    evidence_decision = evidence.limit_to_available(
        evidence.decide(
            operations=_batch_operation_names(params),
            **evidence_inputs(ticket),
            final_step=params.final_step,
        ) if not is_validation else evidence.NO_EVIDENCE,
        ("annotated", "raw"),
    )
    is_task_checkpoint = evidence_decision.required

    diagnostics = {
        "task": params.payload.task,
        "includes": all_includes,
        "is_vlm_checkpoint": is_task_checkpoint,
        "evidence": evidence.diagnostics(
            evidence_decision, evidence_supplied=False
        ),
        "jobId": job_id,
        "requestDigest": request_digest_value,
    }

    logger.info(f"execute_task: {params.payload.task}")

    try:
        response = await execute_script_with_context(
            script=script,
            command_type=f"task:{params.payload.task}", _mutation_ticket=ticket,
            tool_name="illustrator_execute_task",
            params=params.payload.model_dump(),
            includes=all_includes
        )

        if ticket is not None:
            after = evidence.decide(operations=_batch_operation_names(params), final_step=params.final_step,
                                    **evidence_inputs(ticket))
            evidence_decision = evidence.limit_to_available(evidence.merge_obligations(evidence_decision, after), ("annotated", "raw"))
            is_task_checkpoint = evidence_decision.required
            diagnostics["evidence"] = evidence.diagnostics(evidence_decision, evidence_supplied=False)
            diagnostics["is_vlm_checkpoint"] = is_task_checkpoint

        context = f"execute_task: {params.payload.task}"

        transport_error = response.get("error") if isinstance(response, dict) else None
        transport_text = str(transport_error or "").lower()
        if (
            "timed out" in transport_text
            or "timeout" in transport_text
            or "connection lost during execution" in transport_text
        ):
            diagnostics["jobOutcomeUnknown"] = True
            diagnostics["reconciliationHint"] = (
                f"Call illustrator_job_status with jobId {job_id!r}; do not replay blindly."
            )

        # ── Phase 1: Canonical unwrap + classify ──
        base = build_envelope_dict(response, context=context, diagnostics=diagnostics)
        if not base["ok"] and (base.get("error") or not isinstance(base.get("result"), dict)):
            return json.dumps(base)  # bridge/injection/JSX error, not a completed failed report

        # ── P4: undo-backed recovery for a failed atomic batch ──
        # Only when the host outcome is known (a completed report came back).
        if not diagnostics.get("jobOutcomeUnknown"):
            await _recover_atomic_batch(params, base, ticket)

        # ── Phase 2: Parse TaskReport from classified result ──
        local_warnings = []
        is_dry_run = params.payload.options.dryRun if params.payload.options else False
        if is_dry_run:
            diagnostics["preview_state"] = "pre_execution"

        # VLM QA Cadence: soft-override for execute_task
        # return_preview tri-state: None=allow, True=force, False=suppress
        evidence_declined = (
            is_task_checkpoint
            and evidence.capture_declined(params.return_preview, final_step=params.final_step)
        )
        if evidence_declined:
            # Capture is suppressed; the requirement is still reported, with
            # evidenceSupplied false, so a skipped check leaves a trace.
            local_warnings.append(
                "Verification required (" +
                ", ".join(evidence_decision.reason_values) +
                ") but evidence was declined with return_preview=False."
            )
            is_task_checkpoint = False

        mode = params.preview_mode or "annotated"
        if mode not in ("annotated", "artboard"):
            local_warnings.append(f"Unknown preview_mode '{mode}', defaulting to 'annotated'")
            mode = "annotated"

        merged_warnings = _dedup_warnings(base.get("warnings", []), local_warnings)
        merged_diag = {**base.get("diagnostics", {}), **diagnostics}
        # Per-op warnings are lifted after the report parses, below.

        _envelope_built = False  # Track if fallback already built the envelope
        report_data = {}  # Initialize before try so except-handler can inspect it

        try:
            raw_result = base.get("result")
            if isinstance(raw_result, str):
                report_data = json.loads(raw_result)
            elif isinstance(raw_result, dict):
                report_data = raw_result
            else:
                report_data = {}
            job_meta = report_data.get("job") if isinstance(report_data, dict) else None
            if isinstance(job_meta, dict):
                if job_meta.get("disposition") == "duplicate_completed":
                    merged_diag["deduplicated"] = True
                    merged_diag["replayed"] = False
                if job_meta.get("status") in ("duplicate_running", "duplicate_unknown"):
                    merged_diag["jobOutcomeUnknown"] = True
                    merged_diag["reconciliationHint"] = (
                        f"Call illustrator_job_status with jobId {job_id!r}; do not replay blindly."
                    )
            report = TaskReport.model_validate(report_data)
            formatted = format_task_report(report, params.payload.task)
        except Exception as exc:
            logger.warning(f"Failed to parse TaskReport: {exc}")
            parse_diag = {**merged_diag, "taskreport_parse": {"type": type(raw_result).__name__}}
            if isinstance(raw_result, str):
                parse_diag["taskreport_parse"]["excerpt"] = raw_result[:200]

            # ── Degraded fallback: JSON parsed but Pydantic validation failed ──
            # Preserve top-level ok/errors/warnings from report_data instead of
            # silently erasing them. Adds fallback_used diagnostic flag.
            if isinstance(report_data, dict) and "ok" in report_data:
                fallback_ok = report_data.get("ok", False)
                fallback_warnings = []
                # Preserve op-level errors/warnings even if types are imperfect
                raw_errors = report_data.get("errors", [])
                raw_warnings_list = report_data.get("warnings", [])
                if isinstance(raw_errors, list):
                    for e in raw_errors[:5]:
                        fallback_warnings.append(f"[op-error] {e}")
                if isinstance(raw_warnings_list, list):
                    for w in raw_warnings_list[:5]:
                        fallback_warnings.append(f"[op-warn] {w}")
                fallback_warnings.append(
                    "TaskReport validation failed; using degraded summary. "
                    "Some op-level errors may be missing."
                )
                parse_diag["taskreport_parse"]["fallback_used"] = True
                stats = report_data.get("stats", {})
                formatted = (
                    f"{'✓' if fallback_ok else '✗'} Task: {params.payload.task}\n"
                    f"  Stats: {stats.get('itemsProcessed', '?')} ops, "
                    f"{stats.get('itemsCreated', '?')} created, "
                    f"{stats.get('itemsModified', '?')} modified"
                )
                # Create minimal report-like object for guard/preview
                report = type('FallbackReport', (), {
                    'ok': fallback_ok,
                    'warnings': [],
                    'errors': [],
                })()
                merged_warnings = _dedup_warnings(merged_warnings, fallback_warnings)
                merged_diag = parse_diag
                envelope = _task_report_envelope(
                    ok=fallback_ok, formatted=formatted, report_data=report_data,
                    error=None if fallback_ok else _taskreport_first_error(report_data, params.payload.task),
                    warnings=merged_warnings,
                    diagnostics=merged_diag,
                )
                _envelope_built = True
            else:
                # Raw string truncated / unparseable — hard fail with R010
                return make_envelope(
                    ok=False,
                    error={"code": "R010",
                           "message": f"Could not parse TaskReport: {exc}",
                           "suggestions": ["Check JSX script output format"]},
                    warnings=merged_warnings,
                    diagnostics=parse_diag,
                )

        # Lift per-op warnings so they reach a caller reading the summary.
        merged_warnings = _dedup_warnings(
            merged_warnings, _op_level_warnings(report_data)
        )

        # ── Phase 3: Final envelope via make_envelope ──
        if not is_dry_run:
            merged_diag["preview_state"] = "post_execution" if report.ok else "error"

        if not _envelope_built:
            if report.ok:
                envelope = _task_report_envelope(
                    ok=True, formatted=formatted, report_data=report_data,
                    warnings=merged_warnings,
                    diagnostics=merged_diag,
                )
            else:
                err = _taskreport_first_error(report_data, params.payload.task)
                stats = report_data.get("stats", {})
                merged_diag["stats"] = {
                    k: stats.get(k, 0)
                    for k in ("itemsProcessed", "itemsCreated", "itemsModified", "itemsSkipped")
                }
                if isinstance(report_data.get("batchReport"), dict):
                    # Keep the existing diagnostic mirror for consumers that
                    # already read failed-batch effects from this location.
                    merged_diag["batchReport"] = report_data["batchReport"]
                envelope = _task_report_envelope(
                    ok=False, formatted=formatted, report_data=report_data,
                    error=err,
                    warnings=merged_warnings,
                    diagnostics=merged_diag,
                )

        # ── Occlusion guard: run AFTER task execution, BEFORE preview ──
        guard_telemetry = {}
        gcp = None
        if is_task_checkpoint:
            gcp = await _guard_checkpoint(
                timeout=30.0,
                checkpoint_label="execute_task",
            )
            guard_telemetry = gcp.guard_telemetry
            merged_diag["guard_status"] = gcp.guard_status

            # Suspicious geometry raises the requirement even when the
            # operations themselves looked cheap.
            evidence_decision = evidence.escalate_for_geometry(
                evidence_decision, guard_telemetry
            )
            is_task_checkpoint = is_task_checkpoint or evidence_decision.required
            merged_diag["evidence"] = evidence.diagnostics(
                evidence_decision, evidence_supplied=False
            )

            if gcp.should_abort:
                merged_diag.update(gcp.diag_extras)
                merged_warnings.append(gcp.abort_message)
                # Rebuild envelope with abort info
                envelope = make_envelope(
                    ok=report.ok if 'report' in dir() else False,
                    result=envelope if isinstance(envelope, str) else None,
                    warnings=merged_warnings,
                    diagnostics=merged_diag,
                )
                # Return abort parts: envelope + evidence + telemetry + checkpoint
                abort_parts = [TextAttachment(text=envelope)]
                try:
                    evidence_png = await _capture_artboard(
                        max_dim=800, timeout=15.0,
                    )
                    from illustrator_mcp.tools.preview import attach_capture_failure
                    abort_parts[0].text = attach_capture_failure(abort_parts[0].text)
                    if evidence_png:
                        import base64 as _b64
                        abort_parts.append(TextAttachment(text="Evidence preview (raw) — guard aborted before annotation.",
                        ))
                        abort_parts.append(ImageAttachment(data=_b64.b64encode(evidence_png).decode('utf-8'), mime_type="image/png"))
                except Exception as e:
                    logger.debug("Evidence preview skipped: %s", e)
                if gcp.telemetry_text:
                    abort_parts.append(TextAttachment(text=gcp.telemetry_text,
                    ))
                if evidence_decision.required:
                    abort_parts.append(TextAttachment(text=evidence.requirement_text(
                            evidence_decision,
                            evidence_supplied=any(
                                getattr(b, "type", None) == "image" for b in abort_parts
                            ),
                        ),
                    ))
                return abort_parts
            else:
                merged_warnings.extend(gcp.warn_messages)
        else:
            merged_diag["guard_status"] = "skipped"

        # ── Auto-Grounding: preview at cadence, manual request, or final_step ──
        should_preview = (
            (is_task_checkpoint or params.return_preview is True)
            and not is_dry_run
            and not is_validation
            and not (gcp and gcp.should_abort)
        )
        if should_preview:
            try:
                import base64 as _b64
                raw_png, annotated_bytes, annotation_result = await capture_frame(
                    CaptureOptions(timeout=30.0, clip_box=params.clip_box),
                    annotate=mode == "annotated", capture=_capture_artboard,
                    annotator=_annotate_preview,
                )
                from illustrator_mcp.tools.preview import attach_capture_failure
                envelope = attach_capture_failure(envelope)
                if raw_png:
                    # The envelope was serialised before this capture, so the
                    # fact that evidence exists has to be stamped onto it here
                    # rather than into the dict it was built from.
                    if is_task_checkpoint:
                        envelope = evidence.stamp_supplied(
                            envelope, evidence_decision, supplied=True
                        )
                    if mode == "annotated":
                        from illustrator_mcp.tools.preview import checkpoint_map_text
                        ann_b64 =_b64.b64encode(annotated_bytes).decode('utf-8')
                        result_parts = [
                            TextAttachment(text=envelope),
                            ImageAttachment(data=ann_b64, mime_type="image/png"),
                            TextAttachment(text=checkpoint_map_text(annotation_result)),
                        ]
                        if params.clip_box:
                            result_parts.append(TextAttachment(text=(
                                    f"\u26a0\ufe0f CLIP BOX ACTIVE: This preview shows a "
                                    f"high-resolution crop of region "
                                    f"{params.clip_box} (screen-space Y-down, points). "
                                    f"All element IDs and coordinates in the annotation "
                                    f"map are in GLOBAL document coordinates. "
                                    f"Use global coordinates for all subsequent edits."
                                ),
                            ))
                    else:
                        raw_b64 = _b64.b64encode(raw_png).decode('utf-8')
                        result_parts = [
                            TextAttachment(text=envelope),
                            ImageAttachment(data=raw_b64, mime_type="image/png"),
                        ]
                    if is_task_checkpoint:
                        # Z-order telemetry (task checkpoints)
                        if gcp and gcp.telemetry_text:
                            result_parts.append(TextAttachment(text=gcp.telemetry_text,
                            ))
                        result_parts.append(TextAttachment(text=evidence.requirement_text(
                                evidence_decision, evidence_supplied=True
                            ),
                        ))
                    return result_parts
            except Exception as e:
                logger.warning(f"Auto-grounding overlay failed (non-fatal): {e}")

        # Fallback: text-only envelope (+ telemetry + checkpoint instruction if cadence)
        if is_task_checkpoint:
            fallback_parts = [TextAttachment(text=envelope)]
            if gcp and gcp.telemetry_text:
                fallback_parts.append(TextAttachment(text=gcp.telemetry_text))
            fallback_parts.append(TextAttachment(text=evidence.requirement_text(
                    evidence_decision, evidence_supplied=False
                ),
            ))
            return fallback_parts
        return envelope

    except Exception as e:
        # B3: Decrement counter so failed tasks don't pollute cadence
        _counter.decrement(ticket)
        logger.error(f"Task execution failed: {str(e)}")
        raise

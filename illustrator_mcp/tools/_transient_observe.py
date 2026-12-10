"""Target capture in one host evaluation, followed by local annotation only."""
import base64
import json
import math
import uuid


from illustrator_mcp.execution import get_coordinator
from illustrator_mcp.proxy_client import execute_script_with_context, mark_reserved_job, clear_reserved_job
from illustrator_mcp.results import CanonicalResult, Recovery, ToolOutcome, apply_result_rules
from illustrator_mcp.tools.base import canonical_jsx_outcome
from illustrator_mcp.tools.preview import capture_artboard_outcome, capture_metadata, composite_background, _annotate_preview
from illustrator_mcp.host_reply import LegacyHostReplyAdapter
from illustrator_mcp.utils.response import try_parse_json
from illustrator_mcp.results import ImageAttachment


def _annotation_snapshot(begin, target_token, max_items):
    """Validate target-local guard evidence before using the shared renderer."""
    if not isinstance(begin, dict) or not isinstance(begin.get("context"), dict):
        raise ValueError("Target annotation context is unavailable")
    context = begin["context"]
    items = begin.get("items")
    def bounds(value):
        return (isinstance(value, list) and len(value) == 4
                and all(type(v) in (int, float) and math.isfinite(v) for v in value)
                and value[2] >= value[0] and value[1] >= value[3])
    artboard = context.get("artboard")
    if (context.get("documentToken") != target_token or not bounds(artboard)
            or artboard[0] == artboard[2] or artboard[1] == artboard[3]
            or not isinstance(items, list) or len(items) > max_items
            or any(not isinstance(item, dict) or not bounds(item.get("bounds")) for item in items)):
        raise ValueError("Target annotation bounds or identity are unavailable")
    return {"artboard": artboard, "items": items}


async def observe_transient(params, lease):
    coordinator = get_coordinator()
    observation_id = "obs_" + uuid.uuid4().hex
    obligation = {"status": "pending", "observationId": observation_id,
        "outerDocumentToken": params.expected_document_token,
        "targetDocumentToken": params.target_document_token,
        "nextStep": "Wait for execution readiness, then inspect the outer document and retained host result. Do not dispatch restoration while execution is unresolved."}
    coordinator.record_context_recovery(lease.job_id, obligation)
    report = None
    transport = None

    async def run_host(**kwargs):
        nonlocal report, transport
        capture_script = kwargs.pop("script")
        options = {"observationId": observation_id, "outerToken": params.expected_document_token,
            "targetToken": params.target_document_token, "maxItems": params.max_items,
            "clipBox": params.clip_box, "clipSpace": params.clip_space,
            "exactVisibleCount": params.exact_visible_count,
            "includeMap": params.include_map or params.mode != "raw"}
        script = "JSON.stringify(mcpTransientObservation(" + json.dumps(options) + ", function(){return JSON.parse(eval(" + json.dumps(capture_script) + "));}))"
        kwargs.update(script=script, includes=["transient_observation"],
                      command_type="observation:transient", tool_name="illustrator_observe")
        transport = await execute_script_with_context(**kwargs)
        if transport.get("error") or transport.get("execution") == "unknown":
            return transport
        try:
            # A capture error is part of this domain report; it must not hide
            # the independent target guard and outer restoration evidence.
            candidate = try_parse_json(LegacyHostReplyAdapter.decode(transport).value)
            required = ("observationId", "outerDocumentToken", "targetDocumentToken", "preservation", "restoration", "capture")
            if not isinstance(candidate, dict) or not all(key in candidate for key in required):
                raise ValueError("Transient observation report unavailable")
            if (candidate["observationId"] != observation_id
                    or candidate["outerDocumentToken"] != params.expected_document_token
                    or candidate["targetDocumentToken"] != params.target_document_token
                    or not isinstance(candidate["restoration"], dict)
                    or candidate["restoration"].get("status") not in {"restored", "partial", "not_requested"}
                    or not isinstance(candidate["preservation"], dict)):
                raise ValueError("Transient observation correlation or context evidence unavailable")
            report = candidate
            coordinator.record_context_recovery(lease.job_id, {
                **obligation, "status": report["restoration"]["status"],
                "restoration": report["restoration"],
                "nextStep": None if report["restoration"]["status"] in {"restored", "not_requested"} else "Inspect outer context before further work; no automatic restoration retry was dispatched."})
            if report.get("error") or not isinstance(report["capture"], dict):
                return {"error": report.get("error") or "Target capture returned no metadata"}
            return {"result": report["capture"]}
        except (ValueError, TypeError) as exc:
            return {"error": str(exc), "execution": "unknown"}

    token = mark_reserved_job()
    try:
        outcome = await capture_artboard_outcome(max_dim=params.max_dim, timeout=params.timeout,
            clip_box=params.clip_box, clip_space=params.clip_space, host_runner=run_host)
    finally:
        clear_reserved_job(token)
    capture_metadata.set(outcome.metadata)

    baseline = CanonicalResult.model_validate(apply_result_rules(canonical_jsx_outcome(
        transport or {"error": "Transient capture did not return host evidence"},
        tool="illustrator_observe", context="transient observation").result).to_structured())
    if report is None:
        from illustrator_mcp.execution.document_intent import active
        intent = active.get()
        guard_refusal = bool(intent and baseline.error and
            "DOCUMENT_MISMATCH[" + intent.guard_nonce + "]: " in baseline.error.message)
        if transport and (transport.get("dispatched") is False or guard_refusal) and transport.get("execution") != "unknown":
            coordinator.record_context_recovery(lease.job_id, {**obligation, "status": "not_requested", "nextStep": None})
            baseline.recovery = Recovery(status="not_requested", scope="outer_document_context")
            return ToolOutcome(result=baseline)
        # Evidence remains attached to the job even after late readiness proof.
        # No missing callback, parse error or cancellation authorizes restoration.
        coordinator.mark_unknown(lease.job_id, "Transient observation context restoration is unverified")
        return ToolOutcome(result=CanonicalResult(tool="illustrator_observe", execution="unknown",
            error={"code": "R_TRANSIENT_OBSERVATION_UNKNOWN", "message": "Target capture or outer restoration is unverified; inspect job status before further host work."},
            diagnostics={**baseline.diagnostics, "contextRecovery": obligation, "captureFailure": outcome.failure},
            truncation=baseline.truncation, warnings=baseline.warnings,
            recovery={"status": "unknown", "scope": "outer_document_context"}))

    restoration = report["restoration"]["status"]
    preservation = report["preservation"].get("status", "unavailable")
    verification = "failed" if restoration == "partial" or preservation == "failed" else "passed" if restoration == "restored" and preservation == "passed" else "unavailable"
    raw_image = None
    annotated_image = None
    annotation_map = None
    annotation_failure = None
    if outcome.image:
        raw_image = composite_background(outcome.image, params.background)
        if params.include_map or params.mode != "raw":
            try:
                snapshot = _annotation_snapshot(report.get("begin"), params.target_document_token, params.max_items)
                annotated_image, annotation_map = await _annotate_preview(
                    raw_image, max_items=params.max_items, clip_box=params.clip_box,
                    clip_space=params.clip_space, strict=True, render=params.mode != "raw", snapshot=snapshot)
                annotation_map["meta"].update({"documentToken": params.target_document_token,
                    "source": "target_observation_begin", "complete": report["begin"].get("mapComplete") is True,
                    "artboard_index": report["begin"]["context"].get("activeArtboardIndex")})
                if params.map_detail == "compact":
                    from illustrator_mcp.tools.observe import compact_map
                    annotation_map = compact_map(annotation_map)
            except Exception as exc:
                annotation_failure = {"message": str(exc), "phase": "local_annotation"}
    failure = outcome.failure or annotation_failure
    if failure and verification == "passed":
        verification = "unavailable"
    execution = "failed" if failure else "partial" if restoration == "partial" else "succeeded"
    images = []
    for image in (raw_image if params.mode in ("raw", "both") else None, annotated_image):
        if image is None:
            continue
        images.append(ImageAttachment(data=base64.b64encode(image).decode("ascii"), mime_type="image/png"))
    return ToolOutcome(result=CanonicalResult(tool="illustrator_observe", execution=execution,
        data={"observationId": observation_id, "targetDocumentToken": params.target_document_token,
            "context": (report.get("begin") or {}).get("context"),
            "preservation": report["preservation"], "outerRestoration": report["restoration"],
            "evidence": {"raw": bool(outcome.image), "annotated": annotated_image is not None,
                "capture": outcome.metadata, "crop": params.clip_box, "crop_space": params.clip_space, "background": params.background},
            "map": annotation_map if params.include_map else None,
            "omissions": (report.get("begin") or {}).get("omissions", []) + ([] if params.include_map else [{"kind": "annotation_map", "reason": "not_requested"}])},
        diagnostics={**baseline.diagnostics, "phase": report.get("phase"),
            **({"captureFailure": outcome.failure} if outcome.failure else {}),
            **({"annotationFailure": annotation_failure} if annotation_failure else {})},
        truncation=baseline.truncation, warnings=baseline.warnings + (annotation_map or {}).get("warnings", []),
        error={"code": "R_TRANSIENT_OBSERVATION_FAILED", "message": failure["message"] if failure else "Outer context restoration could not be verified."} if execution != "succeeded" else None,
        verification={"status": verification, "scope": "target_observation_and_outer_context" if report["preservation"].get("complete") else "target_observed_items_and_outer_context",
            "detail": "Target preservation is checked before restoration; outer focus, selection, layer, artboard and saved state are checked separately. Native behavior remains unqualified."},
        recovery={"status": restoration, "scope": "outer_document_context"}), attachments=images)

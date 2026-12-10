"""Producer adapter for one owned cross-document copy evaluation."""
import json
import uuid

from illustrator_mcp.proxy_client import execute_script_with_context
from illustrator_mcp.tools.base import canonical_jsx_outcome
from illustrator_mcp.utils.response import try_parse_json
from illustrator_mcp.host_reply import LegacyHostReplyAdapter
from illustrator_mcp.results import CanonicalResult, Effects, ToolOutcome, apply_result_rules


def _activation_warnings(report):
    """What the copy's two source windows left different in the destination, if anything.

    The copy makes the source the active document while it reads it and returns to the
    destination. Only a destination that is not active again fails the call (in the host); the
    rest is reported here so a correct copy is not thrown away over a changed selection.
    """
    activation = report.get("activation") if isinstance(report.get("activation"), dict) else {}
    out = []
    if activation.get("destinationActive") is False:
        out.append("The destination document is NOT the active document after this copy: the source was "
                   "activated to read it and the return to the destination could not be confirmed. Activate "
                   "the destination (illustrator_document action activate) before any further edit.")
    differences = [d for d in activation.get("differences") or [] if isinstance(d, str)
                   and not d.endswith("active_document_changed")]
    if differences:
        out.append("Reading the source briefly made it the active document. Afterwards the destination's "
                   "context differed: " + ", ".join(differences) + ". Check the active layer, artboard and "
                   "selection before relying on them.")
    return out


async def copy_artwork(params):
    options = params.copy_spec.model_dump(mode="json")
    options["ids"] = [str(uuid.uuid4()) for _ in options["handles"]]
    # The wait is split in thirds, both limits counted from the start of the call (see
    # document_copy.jsx). The preflight may use the first third: past it nothing has been copied
    # and the call says so. The duplicate loop stops before the next item at two thirds, so it
    # always has at least a third and also whatever the preflight left unused. The last third
    # covers the item in progress, the final source window and the reply. When the two limits
    # were equal, a slow preflight left the loop one item per call (review of 2026-12-05).
    from illustrator_mcp.config import config
    options["preflight_ms"] = int(config.timeout * 1000 / 3)
    options["budget_ms"] = int(config.timeout * 2000 / 3)
    response = await execute_script_with_context(
        script="JSON.stringify({ok:true,data:mcpCopyArtwork(" + json.dumps(options) + ")})",
        command_type="copy_artwork", tool_name="illustrator_document",
        includes=["document_copy"], params=params.model_dump(mode="json"))
    if response.get("error") or response.get("execution") == "unknown":
        return canonical_jsx_outcome(response, tool="illustrator_document", context="copy_artwork", reply_policy="document")
    baseline = CanonicalResult.model_validate(apply_result_rules(canonical_jsx_outcome(
        response, tool="illustrator_document", context="copy_artwork", reply_policy="document").result).to_structured())
    try:
        reply = LegacyHostReplyAdapter.decode(response)
        report = try_parse_json(reply.value)
        if not isinstance(report, dict) or not all(key in report for key in ("success", "copies", "records", "allocationUncertain", "phase")):
            raise ValueError("Missing copy report")
        if not isinstance(report["success"], bool) or not isinstance(report["allocationUncertain"], bool):
            raise ValueError("Invalid copy status")
        if not all(isinstance(report[key], list) and all(isinstance(row, dict) for row in report[key]) for key in ("copies", "records")):
            raise ValueError("Invalid copy records")
    except ValueError:
        # A malformed post-dispatch response cannot prove that no copies exist.
        return ToolOutcome(result=CanonicalResult(tool="illustrator_document", execution="unknown",
            diagnostics=baseline.diagnostics, truncation=baseline.truncation, warnings=baseline.warnings,
            error={"code":"COPY_RESULT_UNAVAILABLE", "message":"Copy result unavailable; inspect the destination before retrying."}))
    records = report["records"]
    surviving = [record["mcpId"] for record in records
                 if record.get("mcpId") and record.get("outcome") in ("committed", "removal_failed")]
    cleanup = report.get("cleanup")
    uncertain = bool(report["allocationUncertain"])
    success = report["success"] is True
    remaining = bool(cleanup and not cleanup.get("ok"))
    left = report.get("remainingHandles") if isinstance(report.get("remainingHandles"), list) else []
    repeated = report.get("alreadyCopied") if isinstance(report.get("alreadyCopied"), list) else []
    spec = params.copy_spec.model_dump(mode="json")
    baseline.warnings = list(baseline.warnings or []) + _activation_warnings(report)
    if not success and not uncertain and not records and "COPY_PREFLIGHT_TIMEOUT" in str(report.get("error") or ""):
        # The source could not be read in time. Nothing was allocated.
        timing = report.get("copyTiming") if isinstance(report.get("copyTiming"), dict) else {}
        return ToolOutcome(result=CanonicalResult(
            tool="illustrator_document", execution="failed",
            diagnostics=baseline.diagnostics, truncation=baseline.truncation, data=report,
            effects=Effects(complete=True),
            verification={"status": "not_requested", "scope": "copy_geometry_and_root_identity",
                "detail": "Stopped before copying; nothing was changed."},
            error={"code": "COPY_PREFLIGHT_TIMEOUT",
                "message": (f"Reading the {len(spec['handles'])} source item(s) took longer than "
                            f"{timing.get('preflightBudgetMs', options['preflight_ms'])} ms, so the copy stopped "
                            "before copying anything. Nothing was changed."),
                "nextStep": "Send fewer handles per call, or copy a group's handle instead of its members. "
                            "The handles are still valid for 5 minutes from when they were issued."},
            warnings=baseline.warnings))
    if not success and not uncertain and repeated and not records:
        # Refused before anything was allocated: these handles already have a copy in place.
        done = {row.get("sourceHandle") for row in repeated if isinstance(row, dict)}
        fresh = [handle for handle in spec["handles"] if handle not in done]
        return ToolOutcome(result=CanonicalResult(
            tool="illustrator_document", execution="failed",
            diagnostics=baseline.diagnostics, truncation=baseline.truncation, data=report,
            effects=Effects(complete=True),
            verification={"status": "not_requested", "scope": "copy_geometry_and_root_identity",
                "detail": "Refused before copying; nothing was changed."},
            error={"code": "COPY_ALREADY_DONE",
                "message": (f"{len(repeated)} of {len(spec['handles'])} source handle(s) were already copied to this "
                            "destination with the same artboards and offset, and those copies are still in "
                            "place (data.alreadyCopied names them). Nothing was copied, so no duplicates were made."),
                "nextStep": ({"tool": "illustrator_document", "params": {"action": "copy", "copy": {**spec, "handles": fresh}},
                              "detail": "The handles not copied yet. Pass allow_repeat: true only if a second, "
                                        "overlapping copy is intended."} if fresh else
                             "Every handle is already copied; nothing is left to do. Pass allow_repeat: true only if "
                             "a second, overlapping copy is intended.")},
            warnings=baseline.warnings))
    if success and not uncertain and left:
        # Out of time, not failed: what was copied is committed and verified; the rest was not attempted.
        timing = report.get("copyTiming") if isinstance(report.get("copyTiming"), dict) else {}
        done = len(report["copies"])
        return ToolOutcome(result=CanonicalResult(
            tool="illustrator_document", execution="partial",
            diagnostics=baseline.diagnostics, truncation=baseline.truncation, data=report,
            effects=Effects(created=surviving, complete=all(row.get("subtreeNodes") == 1 for row in report["copies"])),
            verification={"status": "passed", "scope": "copy_geometry_and_root_identity",
                "detail": "Covers the copies made; the remaining handles were not attempted."},
            recovery={"status": "not_requested", "scope": "owned_destination_copies", "detail": None},
            error={"code": "COPY_TIME_BUDGET",
                "message": (f"Copied {done} of {done + len(left)} items in {timing.get('elapsedMs', '?')} ms "
                            f"(slowest single item {timing.get('slowestDuplicateMs', '?')} ms), then stopped so the "
                            "call returns instead of blocking Illustrator. The copies made are kept."),
                "nextStep": {"tool": "illustrator_document",
                             "params": {"action": "copy", "copy": {**spec, "handles": left}},
                             "detail": "The same copy with only the handles not attempted. Resending the finished "
                                       "handles is refused (COPY_ALREADY_DONE), so a retry cannot duplicate them. If "
                                       "single items take seconds, group them in the source document and copy the "
                                       "group's handle instead."}},
            warnings=baseline.warnings))
    return ToolOutcome(result=CanonicalResult(
        tool="illustrator_document", execution="unknown" if uncertain else "succeeded" if success else "partial" if remaining else "failed",
        diagnostics=baseline.diagnostics, truncation=baseline.truncation,
        data=report, effects=Effects(created=surviving, complete=not uncertain and not remaining and all(row.get("subtreeNodes") == 1 for row in report["copies"])),
        verification={"status":"passed" if success else "unavailable", "scope":"copy_geometry_and_root_identity",
            "detail":"Checks destination bounds, source root bounds/notes and fresh handles; rendered appearance is not verified."},
        recovery={"status":"unknown" if uncertain else "partial" if remaining else "restored" if cleanup else "not_requested",
            "scope":"owned_destination_copies", "detail":"See data.cleanup; cleanup covers returned, owned objects only." if cleanup else None},
        error=None if success else {"code":"COPY_FAILED", "message":report.get("error", "Copy failed"),
            "nextStep":"Inspect destination copies and cleanup records before retrying."},
        warnings=baseline.warnings + (["Native duplication threw or returned no usable new object; unreturned allocations cannot be excluded."] if uncertain else []),
    ))

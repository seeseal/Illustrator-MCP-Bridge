"""Interpret retained transient context evidence; never execution authority."""
from copy import deepcopy

from illustrator_mcp.host_reply import LegacyHostReplyAdapter
from illustrator_mcp.utils.response import try_parse_json


def retained_context_report(obligation, response, *, job_id, request_token, generation):
    """Return a correlated restoration update, or None for insufficient evidence.

    The coordinator separately establishes that this is an ended, retained late
    request. Payload integrity and domain correlation are additional conditions,
    not substitutes for execution readiness.
    """
    if not isinstance(obligation, dict) or obligation.get("status") != "pending" or not isinstance(response, dict):
        return None
    if response.get("error") or response.get("execution") == "unknown":
        return None
    integrity = response.get("integrity")
    if not isinstance(integrity, dict) or integrity.get("status") != "verified":
        return None
    descriptor = integrity.get("descriptor")
    if (not request_token or not isinstance(descriptor, dict)
            or descriptor.get("jobId") != job_id or descriptor.get("requestToken") != request_token):
        return None
    reply = LegacyHostReplyAdapter.decode(response)
    if reply.error or isinstance(reply.value, str) and len(reply.value) > 131072:
        return None
    report = try_parse_json(reply.value)
    if not isinstance(report, dict) or report.get("ok") is not True:
        return None
    for key in ("observationId", "outerDocumentToken", "targetDocumentToken"):
        if not isinstance(obligation.get(key), str) or not obligation[key] or report.get(key) != obligation[key]:
            return None
    restoration = report.get("restoration")
    preservation = report.get("preservation")
    if (not isinstance(restoration, dict) or not isinstance(preservation, dict)
            or not isinstance(preservation.get("status"), str)
            or preservation["status"] not in {"passed", "failed", "unavailable"}):
        return None
    status = restoration.get("status")
    if not isinstance(status, str):
        return None
    differences = restoration.get("differences")
    error = restoration.get("error")
    if status in {"restored", "partial"}:
        if (not isinstance(differences, list) or len(differences) > 32
                or any(not isinstance(value, str) or len(value) > 256 for value in differences)
                or error is not None and (not isinstance(error, str) or not error or len(error) > 4096)):
            return None
        if status == "restored" and (differences or error or descriptor.get("documentId") != obligation["outerDocumentToken"]):
            return None
        if status == "partial" and not differences and not error:
            return None
    elif status == "not_requested":
        if (report.get("phase") != "preflight" or report.get("begin") is not None
                or report.get("capture") is not None or not isinstance(report.get("error"), str)
                or not report["error"]):
            return None
    else:
        return None
    evidence = {"status": status}
    if status != "not_requested":
        evidence["differences"] = list(differences)
        if error:
            evidence["error"] = error
    return {**deepcopy(obligation), "status": status, "restoration": evidence,
        "targetPreservationStatus": preservation["status"],
        "evidenceSource": {"kind": "retained_host_completion", "requestToken": request_token,
            "connectionGeneration": generation, "hostSession": descriptor.get("hostSession")},
        "nextStep": "Inspect outer context before further work; no restoration retry was dispatched." if status == "partial" else None}

"""The compact projection of a canonical result (P2; front-neutral since I6, 2026-11-18).

This module owns one step: project the full canonical result to the compact object. It never
decides an outcome, never counts effects and never touches the retained job; the full record
stays intact internally. It imports no MCP code, so every front can use it: the MCP front
presents it by default (``presentation``), and the Python SDK (``ToolOutcome.compact()``) and the
HTTP interface (``"detail": "compact"`` on ``/v0/invoke``) return it on request.

The compact object always carries:

* execution status and a one-line summary;
* the requested data (query rows, measurements, handles), verbatim for raw
  scripts;
* created, modified and deleted IDs, with the coverage flag when the lists are
  not exhaustive;
* warnings, and whether effects are partial;
* on ``unknown``: the job ID and the exact next call;
* on failure: code, message, failing operation index and one suggestion.

Omitted by default: request tokens, digests, trace IDs, integrity blocks,
journal summaries, document-intent and editing-scope diagnostics, include
lists, and empty recovery and verification blocks.
"""
from __future__ import annotations

import json
from typing import Any, Dict, List, Optional

#: Version of the compact object. The full canonical result keeps its own
#: ``schemaVersion`` (see ``results.RESULT_SCHEMA_VERSION``).
COMPACT_SCHEMA_VERSION = "2.0"

#: Published with ``illustrator://schema/result``. Every key except the first
#: four is present only when it has something to say.
COMPACT_RESULT_SCHEMA = {
    "title": "CompactResult",
    "description": "Default public result. Request detail='full', or call illustrator_job_status with detail='full', for the complete canonical result.",
    "type": "object",
    "required": ["schemaVersion", "tool", "execution", "ok"],
    "properties": {
        "schemaVersion": {"const": COMPACT_SCHEMA_VERSION},
        "tool": {"type": "string"},
        "execution": {"enum": ["succeeded", "failed", "partial", "unknown"]},
        "ok": {"type": "boolean", "description": "True only when execution is succeeded."},
        "summary": {"type": "string", "description": "One line: outcome and effect counts."},
        "jobId": {"type": "string", "description": "Present for mutating tools (not on a successful illustrator_observe) and for every failed or unknown outcome."},
        "data": {"description": "Requested data. Raw-script values are verbatim. Structured batches list data.operations[] with index, task, id, data, error and warnings per operation."},
        "effects": {"type": "object", "description": "created, modified and deleted ID lists (non-empty only), unidentified (changed items without an ID, counted) and coverage when the lists are not exhaustive. Raw scripts with a snapshot add items: [{change, mcp_id?, name?, type}] for up to 20 changed items, with itemsOmitted counting the rest; a name is a label, not checked for uniqueness. A raw script's ID lists keep their first 50 IDs, with idsOmitted counting the rest per kind (detail='full' has them all)."},
        "partialEffects": {"const": True, "description": "The document changed although the call did not succeed."},
        "effectsReverted": {"const": True, "description": "The listed effects were applied and then undone by verified recovery (batch.atomic); the document is as it was before the call."},
        "warnings": {"type": "array", "items": {"type": "string"}},
        "verification": {"type": "object", "description": "Present when a check was made or required."},
        "recovery": {"type": "object", "description": "Present when recovery was attempted or refused."},
        "error": {"type": "object", "description": "code, message, retry (safe | inspect_first | reconcile), operationIndex (failing batch operation), suggestion, nextStep, line, details."},
        "next": {"type": "object", "description": "On unknown: the exact reconciliation call, {tool, params}."},
        "truncation": {"type": "object"},
        "deduplicated": {"const": True, "description": "A retained outcome was returned; nothing ran again."},
        "fullResult": {"type": "object", "description": "On a non-successful or truncated retained job: the call that returns the full result."},
    },
}

DETAIL_COMPACT = "compact"
DETAIL_FULL = "full"
DETAIL_SUMMARY = "summary"  # legacy projection of the full object, kept for 3.x callers

#: Warnings that are diagnostics about the server's own observation, repeated
#: on every call. They stay in the full result.
_DIAGNOSTIC_WARNING_PREFIXES = ("EDITING_SCOPE_UNKNOWN:",)

#: Report keys that are bookkeeping, not requested data.
_DATA_BOOKKEEPING = frozenset({"timing", "trace", "runtime", "changeHints", "formatted"})

#: Tools whose ``data`` is the caller's own value and must never be rewritten.
_VERBATIM_DATA_TOOLS = frozenset({"illustrator_execute_script"})

_MAX_ERROR_DETAILS_CHARS = 600


def _size(value: Any) -> int:
    return len(json.dumps(value, separators=(",", ":"), default=str))


def _prune(value: Any) -> Any:
    """Drop ``None`` and empty containers. Keeps ``0``, ``False`` and ``""``."""
    if isinstance(value, dict):
        out = {}
        for key, item in value.items():
            item = _prune(item)
            if item is None or item == [] or item == {}:
                continue
            out[key] = item
        return out
    if isinstance(value, list):
        return [_prune(item) for item in value]
    return value


def _batch_report(data: Any, diagnostics: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    if isinstance(diagnostics.get("batchReport"), dict):
        return diagnostics["batchReport"]
    if not isinstance(data, dict):
        return None
    if isinstance(data.get("batchReport"), dict):
        return data["batchReport"]
    report = data.get("report")
    if isinstance(report, dict) and isinstance(report.get("batchReport"), dict):
        return report["batchReport"]
    return None


def _compact_operation(op: Dict[str, Any], position: int) -> Dict[str, Any]:
    row: Dict[str, Any] = {"index": op.get("index", position), "task": op.get("task")}
    if op.get("ok") is not True:
        row["ok"] = bool(op.get("ok"))
    if op.get("skipped"):
        row["skipped"] = True
    if op.get("id") is not None:
        row["id"] = op["id"]
    data = _prune(op.get("data"))
    if data not in (None, {}, []):
        row["data"] = data
    for key in ("error", "warnings", "unresolvedIds", "unapplied", "postcondition", "recovery"):
        value = _prune(op.get(key))
        if value not in (None, {}, []):
            row[key] = value
    if op.get("dataOmitted"):
        row["dataOmitted"] = True
    return row


def _compact_task_data(data: Any, diagnostics: Dict[str, Any]) -> Any:
    batch = _batch_report(data, diagnostics)
    if not isinstance(batch, dict) or not isinstance(batch.get("ops"), list):
        return _compact_generic_data(data)
    out: Dict[str, Any] = {
        "operations": [_compact_operation(op, i) for i, op in enumerate(batch["ops"]) if isinstance(op, dict)]}
    effects = batch.get("effects") if isinstance(batch.get("effects"), dict) else {}
    if effects.get("unidentified"):
        out["unidentifiedEffects"] = effects["unidentified"]
    report = data.get("report") if isinstance(data, dict) else None
    if isinstance(report, dict) and isinstance(report.get("stats"), dict):
        skipped = report["stats"].get("itemsSkipped")
        if skipped:
            out["operationsSkipped"] = skipped
    if isinstance(data, dict):
        # Anything a handler put beside the report (query artifacts, previews).
        for key, value in data.items():
            if key in ("report", "batchReport") or key in _DATA_BOOKKEEPING:
                continue
            value = _prune(value)
            if value not in (None, {}, []):
                out[key] = value
    return out


def _compact_generic_data(data: Any) -> Any:
    if isinstance(data, dict):
        return _prune({key: value for key, value in data.items() if key not in _DATA_BOOKKEEPING})
    if isinstance(data, list):
        return _prune(data)
    return data


def _compact_job_data(data: Any) -> Any:
    """``illustrator_job_status``: keep the job facts, compact the nested result."""
    if not isinstance(data, dict) or not isinstance(data.get("job"), dict):
        return _compact_generic_data(data)
    job = dict(data["job"])
    nested = job.pop("result", None)
    for key in ("digest", "requestToken", "requestConnectionGeneration", "connectionGeneration",
                "hostSessionEpoch", "evaluationEvidence", "journal", "trustedProbe", "probeRetired"):
        job.pop(key, None)
    if isinstance(job.get("effects"), dict):
        job["effects"] = _compact_effects(job["effects"], read_only=False)
    out = {key: value for key, value in data.items() if key != "job"}
    out["job"] = job
    # Prune only the server's own job facts. The retained result is attached
    # afterwards: compact_structured already decided what to keep of it, and a
    # raw script's nulls and empty containers are its data (audit 2026-11-13,
    # finding 2), so retrieval must return what the original call returned.
    out = _prune(out)
    if isinstance(nested, dict) and "schemaVersion" in nested and "execution" in nested:
        out.setdefault("job", {})["result"] = compact_structured(nested, retained=False)
    elif nested is not None:
        out.setdefault("job", {})["result"] = nested
    return out


def _compact_effects(effects: Dict[str, Any], *, read_only: bool) -> Optional[Dict[str, Any]]:
    out: Dict[str, Any] = {kind: effects[kind] for kind in ("created", "modified", "deleted") if effects.get(kind)}
    if effects.get("unidentified"):
        out["unidentified"] = effects["unidentified"]
    coverage = effects.get("coverage") or ("exhaustive" if effects.get("complete") else "untracked")
    if coverage != "exhaustive" and not (read_only and not out):
        out["coverage"] = coverage
    return out or None


#: Rows of ``effects.items`` in a compact result; the rest are counted.
EFFECT_ITEMS_CAP = 20

#: G4a (schematic feedback plan 2026-11-26, D2): IDs kept per list in the compact result of a
#: raw script, where the IDs are tags the server assigned. illustrator_execute_task lists are
#: the caller's declared output and are never capped; the full result and the job record
#: (illustrator_job_status job.effects) keep every ID.
SCRIPT_EFFECT_IDS_CAP = 50
SCRIPT_IDS_OMITTED_NOTE = (
    "effects lists the first {cap} IDs of each kind; effects.idsOmitted counts the rest. "
    "detail: \"full\" returns every ID. A script that redraws a whole layer can set "
    "safety.auto_assign_ids: \"off\".")


def _cap_script_effect_ids(effects: Dict[str, Any]) -> Optional[str]:
    """Shorten long created/modified/deleted lists in place; the note to add, or None.

    Only lists that are already declared not exhaustive are capped (D8): a capped list never
    appears without ``coverage`` beside it.
    """
    if "coverage" not in effects:
        return None
    omitted: Dict[str, int] = {}
    for kind in ("created", "modified", "deleted"):
        ids = effects.get(kind)
        if isinstance(ids, list) and len(ids) > SCRIPT_EFFECT_IDS_CAP:
            omitted[kind] = len(ids) - SCRIPT_EFFECT_IDS_CAP
            effects[kind] = ids[:SCRIPT_EFFECT_IDS_CAP]
    if not omitted:
        return None
    effects["idsOmitted"] = omitted
    return SCRIPT_IDS_OMITTED_NOTE.format(cap=SCRIPT_EFFECT_IDS_CAP)


def _effect_items(diagnostics: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """Name and type of each item a raw script changed, from the Q6 host snapshot report.

    The canonical ``effects`` lists only items with an ``mcp_id`` and counts the rest as
    unidentified, so a script that edited ``title_b`` by name was told "unidentified: 1".
    The host report (``diagnostics.hostEffects``, kept whole in the full result) already
    names every changed item; this lists them. ``name`` is a label, not checked for
    uniqueness; ``mcp_id`` is the identifier where there is one. ``PageItem.uuid`` is not
    published (it is lost on reopen and repeats across documents).
    """
    host = diagnostics.get("hostEffects")
    if not isinstance(host, dict) or host.get("coverage") != "partial":
        return None
    # I3b after-state (experimental): the host described the changed items on request.
    described = isinstance(host.get("rowsDescribed"), int) and host["rowsDescribed"] > 0
    rows: List[Dict[str, Any]] = []
    total = 0
    counts = host.get("counts") if isinstance(host.get("counts"), dict) else {}
    for change in ("created", "modified", "deleted"):
        listed = [row for row in (host.get(change) or []) if isinstance(row, dict)]
        reported = counts.get(change)
        total += reported if isinstance(reported, int) and reported >= len(listed) else len(listed)
        for row in listed:
            item: Dict[str, Any] = {"change": change}
            for key, target in (("id", "mcp_id"), ("name", "name"), ("type", "type")):
                if row.get(key):
                    item[target] = row[key]
            if described:
                item.update(_after_state_fields(row))
            rows.append(item)
    if not rows:
        return None
    if described:
        from illustrator_mcp.experimental import AFTER_STATE_ROWS
        cap = AFTER_STATE_ROWS
    else:
        cap = EFFECT_ITEMS_CAP
    out: Dict[str, Any] = {"items": rows[:cap]}
    if described:
        out["itemsTotal"] = total
    if total > len(out["items"]):
        out["itemsOmitted"] = total - len(out["items"])
    if described:
        if host.get("nameScope"):
            out["nameScope"] = host["nameScope"]
        out["_warnings"] = _after_state_warnings(out["items"], host.get("artboards"))
        out["_experimental"] = "after_state"
    return out


#: Fields an after-state row carries beside change, references and type (plan, I3b schema).
_AFTER_STATE_KEYS = ("nameCount", "handle", "handleExpiresAt", "bounds", "fill", "stroke", "strokeWidth", "pointCount", "contents",
                     "contentsTruncated", "hidden", "locked", "opacity", "changed", "unreadable", "source")


def _after_state_fields(row: Dict[str, Any]) -> Dict[str, Any]:
    out = {key: row[key] for key in _AFTER_STATE_KEYS if key in row}
    if row.get("id"):
        # Tagged after it was described: the mcp_id identifies it, the handle is redundant.
        out.pop("handle", None)
        out.pop("handleExpiresAt", None)
    if "bounds" in out:
        out["bounds"] = _nums(out["bounds"])
    return out


def _after_state_warnings(items: List[Dict[str, Any]], artboards: Any) -> List[str]:
    """Problems with an item this call created or modified: off every artboard, empty text, zero size."""
    boards = [b for b in (artboards or []) if isinstance(b, list) and len(b) == 4]
    warnings = []
    for item in items:
        if item.get("change") == "deleted" or not isinstance(item.get("bounds"), list) or len(item["bounds"]) != 4:
            continue
        left, top, right, bottom = item["bounds"]
        label = item.get("name") or item.get("mcp_id") or item.get("type", "item")
        if boards and not any(left <= b[2] and right >= b[0] and bottom <= b[1] and top >= b[3] for b in boards):
            warnings.append(f"{label} ({item['change']}) is outside every artboard.")
        if item.get("type") == "TextFrame" and item.get("contents") == "":
            warnings.append(f"{label} ({item['change']}) is an empty text frame.")
        if right - left == 0 and top - bottom == 0:
            warnings.append(f"{label} ({item['change']}) has zero size.")
    return warnings


def _failing_operation_index(data: Any, diagnostics: Dict[str, Any]) -> Optional[int]:
    batch = _batch_report(data, diagnostics)
    if not isinstance(batch, dict):
        return None
    for position, op in enumerate(batch.get("ops") or []):
        if isinstance(op, dict) and op.get("ok") is False and not op.get("skipped"):
            return op.get("index", position)
    return None


def _compact_error(error: Dict[str, Any], data: Any, diagnostics: Dict[str, Any]) -> Dict[str, Any]:
    out: Dict[str, Any] = {"code": error.get("code"), "message": error.get("message")}
    index = _failing_operation_index(data, diagnostics)
    if index is not None:
        out["operationIndex"] = index
    suggestions = error.get("suggestions") or []
    if suggestions:
        out["suggestion"] = suggestions[0]
    if error.get("nextStep") is not None:
        out["nextStep"] = error["nextStep"]
    if error.get("line") is not None:
        out["line"] = error["line"]
    details = error.get("details")
    if details is None and isinstance(diagnostics.get("documentMismatch"), dict):
        details = {"documentMismatch": diagnostics["documentMismatch"]}
    if details is not None:
        if _size(details) <= _MAX_ERROR_DETAILS_CHARS:
            out["details"] = details
        else:
            out["detailsOmitted"] = True
    return out


def retry_advice(structured: Dict[str, Any], tool: str) -> str:
    """Advice to the caller on repeating a failed call (I2). Presentation only.

    Nothing in execution reads this value: admission, deduplication, unknown-outcome handling
    and dispatch are decided elsewhere and are unchanged by it. "Repeat" means a new call; a
    repeated jobId returns the retained result (deduplication) and does not run again.

    ``reconcile``: the outcome is unknown, so ask illustrator_job_status before anything else.
    This takes precedence over every other rule: an unknown outcome is never ``safe``.
    ``safe``: proven not to have changed the document: refused before dispatch, refused by the
    document guard before the script in the first host phase, a server-authored read tool, or
    effects observed as complete and empty. ``inspect_first``: everything else, including a raw
    script declared read_only (the declaration is the caller's and is not enforced).
    """
    execution = structured.get("execution")
    if execution not in ("failed", "partial", "succeeded"):
        return "reconcile"  # unknown, or a status this rule does not know: never "safe"
    if execution == "partial":
        return "inspect_first"  # some requested effects occurred
    diagnostics = structured.get("diagnostics") or {}
    if (diagnostics.get("dispatched") is False or diagnostics.get("refusedBeforeScript") is True
            or _is_read_only_tool(tool)):
        return "safe"
    effects = structured.get("effects") or {}
    if any(effects.get(kind) for kind in ("created", "modified", "deleted")):
        return "inspect_first"
    if effects.get("complete") is True:
        return "safe"
    return "inspect_first"


def _is_read_only_tool(tool: str) -> bool:
    try:
        from illustrator_mcp.tools.base import TOOL_ANNOTATIONS
    except Exception:  # presentation must never fail a call
        return False
    return bool((TOOL_ANNOTATIONS.get(tool) or {}).get("readOnlyHint"))


def reconciliation_call(structured: Dict[str, Any]) -> Dict[str, Any]:
    """The exact next call for an ``unknown`` outcome."""
    error = structured.get("error") or {}
    if isinstance(error.get("nextStep"), dict) and error["nextStep"].get("tool"):
        return error["nextStep"]
    job_id = structured.get("jobId")
    if job_id:
        return {"tool": "illustrator_job_status", "params": {"jobId": job_id}}
    # No job was admitted, so there is nothing to reconcile by ID; find out
    # whether the host is reachable and what it is waiting for.
    return {"tool": "illustrator_connection_status", "params": {"probe": True}}


# ── I3a: bounded structural reads (MCP interface plan 2026-11-16) ─────────────
#
# Observation and document reads are the largest default results. Their compact form keeps
# what identifies, locates and recovers an item and drops what repeats or describes the
# capture. Only the compact projection changes: the operation, the retained job and
# ``detail='full'`` are untouched, so the occlusion guard, the evidence policy and the overlay
# renderer still read the internal map with pixel boxes and cover ratios.

_OBSERVE = "illustrator_observe"
_GET_DOCUMENT = "illustrator_get_document"
#: Tools whose compact data the server builds (never a caller's verbatim value).
_STRUCTURAL_TOOLS = frozenset({_OBSERVE, _GET_DOCUMENT, "illustrator_document"})


def _experimental(feature: str) -> bool:
    try:
        from illustrator_mcp.experimental import enabled
        return enabled(feature)
    except Exception:  # presentation must never fail a call; the requesting path raises instead
        return False


def _class_size(bounds: Any) -> Optional[List[float]]:
    if isinstance(bounds, dict):
        bounds = [bounds.get("left"), bounds.get("top"), bounds.get("right"), bounds.get("bottom")]
    if not isinstance(bounds, list) or len(bounds) != 4 or not all(isinstance(v, (int, float)) for v in bounds):
        return None
    return [round(abs(bounds[2] - bounds[0]), 1), round(abs(bounds[1] - bounds[3]), 1)]


def _region(bounds_list: List[List[float]]) -> List[float]:
    return _nums([min(b[0] for b in bounds_list), max(b[1] for b in bounds_list),
                  max(b[2] for b in bounds_list), min(b[3] for b in bounds_list)])


def _as_box(bounds: Any) -> Optional[List[float]]:
    if isinstance(bounds, dict):
        bounds = [bounds.get("left"), bounds.get("top"), bounds.get("right"), bounds.get("bottom")]
    return bounds if isinstance(bounds, list) and len(bounds) == 4 else None


def summarize_rows(rows: List[Dict[str, Any]], *, collapsible, key_fields, describe, min_count: int):
    """I3b repetition summaries (experimental): collapse repeated rows into lossy classes.

    ``collapsible(row)`` says whether a row may be summarized (never a named or identified
    item). Rows with the same ``key_fields`` values and size to 0.1 pt form a class when there
    are at least ``min_count``. Returns the rows in their original order, each class in place
    of its first member, and the number of rows the classes stand for.
    """
    groups: Dict[Any, List[int]] = {}
    for index, row in enumerate(rows):
        size = _class_size(row.get("bounds"))
        if size is None or not collapsible(row):
            continue
        key = tuple(json.dumps(row.get(field), sort_keys=True) for field in key_fields) + tuple(size)
        groups.setdefault(key, []).append(index)
    classes = {indices[0]: indices for indices in groups.values() if len(indices) >= min_count}
    members = {i for indices in classes.values() for i in indices}
    out: List[Dict[str, Any]] = []
    for index, row in enumerate(rows):
        if index in classes:
            group = [rows[i] for i in classes[index]]
            entry: Dict[str, Any] = {"summary": True, "count": len(group), "type": row.get("type")}
            for field in key_fields:
                if field != "type" and row.get(field) is not None:
                    entry[field] = row[field]
            entry["size"] = _class_size(row.get("bounds"))
            entry["region"] = _region([_as_box(member["bounds"]) for member in group])
            entry.update(describe(row, group))
            entry["_indices"] = list(classes[index])
            out.append(entry)
        elif index not in members:
            out.append({**row, "_indices": [index]})
    return out, len(members)


def _row_size(row: Dict[str, Any]) -> int:
    """Characters a row will take in the result (the internal member positions are not sent)."""
    return _size({key: value for key, value in row.items() if key != "_indices"} if "_indices" in row else row)


def _strip_indices(rows: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    return [{key: value for key, value in row.items() if key != "_indices"} for row in rows]

#: How the bounds in a compact observation map are to be read (plan, I3 rule 3).
_MAP_COORDINATES = {"units": "pt", "order": "left,top,right,bottom", "space": "document, y up",
                    "bounds": "visible"}

#: Characters of a label kept in a compact row; the rest is cut with ``nameTruncated``.
_MAX_LABEL_CHARS = 200

_OBSERVE_CONTEXT_KEYS = ("documentName", "documentToken", "activeArtboardIndex", "artboard", "activeLayer")
#: Observation data keys handled explicitly below; anything else is kept as it is.
_OBSERVE_HANDLED = frozenset({"observationId", "context", "preservation", "evidence", "map", "omissions"})


def _num(value: Any) -> Any:
    """A coordinate at two decimals; whole numbers as integers."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return value
    rounded = round(float(value), 2)
    return int(rounded) if rounded.is_integer() else rounded


def _nums(value: Any) -> Any:
    if isinstance(value, list):
        return [_nums(item) for item in value]
    if isinstance(value, dict):
        return {key: _nums(item) for key, item in value.items()}
    return _num(value)


def _flag(request: Any, name: str) -> bool:
    return getattr(request, name, False) is True


def _budget(name: str, default: int) -> int:
    try:
        from illustrator_mcp.config import config
        return int(getattr(config, name))
    except Exception:  # presentation must never fail a call
        return default


def _cover_threshold() -> float:
    try:
        from illustrator_mcp.occlusion_guard import SUSPICION_THRESHOLD
        return float(SUSPICION_THRESHOLD)
    except Exception:
        return 0.70


def _compact_observation_map(mapping: Dict[str, Any], request: Any) -> Dict[str, Any]:
    """Lean, size-bounded map rows.

    A row keeps its label, the item's references, its type and its bounds at two decimals.
    ``name`` is a label: ``nameCount`` counts it among this map's rows only (stated in
    ``meta.nameScope``), and the map is a partial view (crop, visibility, ``max_items``), so a
    name unique here may not be unique in the document. Every row without an ``mcp_id``
    therefore keeps its handle (audit 2026-11-17, finding 1).
    """
    from collections import Counter
    rows = [row for row in (mapping.get("annotations") or []) if isinstance(row, dict)]
    meta = mapping.get("meta") if isinstance(mapping.get("meta"), dict) else {}
    include_handles = _flag(request, "include_handles")
    include_pixels = _flag(request, "include_pixels")
    def real_name(row):
        # The collectors report an unnamed item's type in place of a name (``it.name ||
        # it.typename``). That is not a name: treating it as one would make a lone unnamed
        # text frame look uniquely named "TextFrame" and drop the handle it needs.
        name = row.get("name")
        return name if name and name != row.get("type") else None

    names = Counter(real_name(row) for row in rows if real_name(row))
    threshold = _cover_threshold()

    lean: List[Dict[str, Any]] = []
    expiries: List[Any] = []
    for row in rows:
        name = real_name(row)
        item: Dict[str, Any] = {"label": row.get("label")}
        if name:
            if len(name) > _MAX_LABEL_CHARS:
                # A label is shortened, never dropped; the handle still identifies the row.
                item["name"] = name[:_MAX_LABEL_CHARS]
                item["nameTruncated"] = True
            else:
                item["name"] = name
            if names[name] > 1:
                item["nameCount"] = names[name]
        if row.get("type"):
            item["type"] = row["type"]
        if row.get("mcp_id"):
            item["mcp_id"] = row["mcp_id"]
        bounds = row.get("bounds_pt", row.get("bounds"))
        if bounds is not None:
            item["bounds"] = _nums(bounds)
        needs_handle = not row.get("mcp_id")
        if row.get("handle") and (include_handles or needs_handle):
            item["handle"] = row["handle"]
            expiries.append(row.get("handleExpiresAt", meta.get("handleExpiresAt")))
        cover = row.get("coverRatio")
        if include_pixels:
            if row.get("bounds_px") is not None:
                item["bounds_px"] = row["bounds_px"]
            if cover is not None:
                item["coverRatio"] = cover
        elif isinstance(cover, (int, float)) and cover >= threshold:
            # Kept where it matters: an item covering most of the view.
            item["coverRatio"] = cover
        lean.append(item)

    common = expiries[0] if expiries and all(value == expiries[0] for value in expiries) else None
    if common is None:
        for item, row in zip(lean, rows):
            if "handle" in item:
                expiry = row.get("handleExpiresAt", meta.get("handleExpiresAt"))
                if expiry is not None:
                    item["handleExpiresAt"] = expiry

    budget = _budget("observe_budget_chars", 6000)
    summarized = 0
    # An explicit request for handles or pixel boxes gets individual rows, never a class
    # (audit finding 2): the class's members hint points here.
    if (_experimental("summaries") and not include_handles and not include_pixels
            and sum(_size(item) + 1 for item in lean) > budget):
        # I3b (experimental): repeated unnamed, unidentified rows become lossy classes. The
        # map's rows carry visible bounds and type only, so that is what a class is keyed on.
        from illustrator_mcp.experimental import SUMMARY_MIN_COUNT

        def describe(first, group):
            handles = [member["handle"] for member in group if member.get("handle")]
            return {"examples": handles[:3], "members": (
                f"unnamed {first.get('type')} rows of this map with no mcp_id and visible size "
                f"{_class_size(first.get('bounds'))} pt (rounded to 0.1 pt); select them by script with the "
                "same test, or pass include_handles=true for their handles")}

        summarized_rows, summarized = summarize_rows(
            lean, collapsible=lambda row: not row.get("name") and not row.get("mcp_id"),
            key_fields=("type",), describe=describe, min_count=SUMMARY_MIN_COUNT)
        if summarized:
            lean = summarized_rows
    kept: List[Dict[str, Any]] = []
    used = 0
    for item in lean:
        size = _row_size(item) + 1
        if kept and used + size > budget:
            break
        kept.append(item)
        used += size

    out_meta: Dict[str, Any] = {"coordinates": dict(_MAP_COORDINATES), "nameScope": "rows of this map"}
    counts = {"listed": len(kept), "mapped": len(rows)}
    represented = sum(item["count"] if item.get("summary") else 1 for item in kept)
    if summarized:
        # Classes are lossy: one listed entry stands for `count` items of the map.
        counts["summarizedItems"] = sum(item["count"] for item in kept if item.get("summary"))
        counts["itemsListedOrSummarized"] = represented
    for source, target in (("input_count", "collected"), ("filtered_count", "filtered")):
        if isinstance(meta.get(source), int):
            counts[target] = meta[source]
    out_meta["counts"] = counts
    if meta.get("clip_box") is not None:
        out_meta["clip_box"] = meta["clip_box"]
    if common is not None:
        out_meta["handleExpiresAt"] = common
    if include_pixels:
        for key in ("png_px", "bounds_px_space"):
            if meta.get(key) is not None:
                out_meta[key] = meta[key]
    for key in ("documentToken", "source", "complete", "artboard_index"):
        if key in meta:  # transient observation: which document the rows belong to
            out_meta[key] = meta[key]

    out: Dict[str, Any] = {"meta": out_meta, "annotations": _strip_indices(kept) if summarized else kept}
    if summarized:
        out["_experimental"] = ["summaries"]
    if len(kept) < len(lean):
        out["omitted"] = {
            "rows": len(lean) - len(kept),
            "reason": f"default result size budget ({budget} characters)",
            "get": ("Narrow with clip_box (a region) to list the rest; detail='full' returns every "
                    "row but is not size-bounded and can exceed what a client accepts."),
        }
        if summarized:
            out["omitted"]["items"] = len(rows) - represented
    return out


def _compact_observe_data(data: Any, request: Any) -> Any:
    if not isinstance(data, dict):
        return data
    out: Dict[str, Any] = {}
    context = data.get("context")
    if isinstance(context, dict):
        out["context"] = _nums({key: context[key] for key in _OBSERVE_CONTEXT_KEYS if key in context})
    preservation = data.get("preservation")
    if isinstance(preservation, dict) and preservation.get("status") != "passed":
        # The normal case is not repeated; anything else always is.
        out["preservation"] = {key: preservation[key] for key in
                               ("status", "complete", "differences", "message") if key in preservation}
    evidence = data.get("evidence")
    if isinstance(evidence, dict):
        kept = {key: evidence[key] for key in ("raw", "annotated") if key in evidence}
        if evidence.get("crop") is not None:
            kept["crop"] = evidence["crop"]
            kept["crop_space"] = evidence.get("crop_space")
        if evidence.get("contactSheet") is not None:
            kept["contactSheet"] = evidence["contactSheet"]
        if evidence.get("background") not in (None, "white"):
            kept["background"] = evidence["background"]
        out["evidence"] = kept
    if isinstance(data.get("map"), dict):
        out["map"] = _compact_observation_map(data["map"], request)
        if out["map"].get("_experimental"):
            out["_experimental"] = out["map"].pop("_experimental")
    if data.get("omissions"):
        out["omissions"] = data["omissions"]
    for key, value in data.items():
        if key not in _OBSERVE_HANDLED:
            out[key] = value
    return out


def _compact_document_data(data: Any) -> Any:
    """``illustrator_get_document``: coordinates at two decimals, items within the budget."""
    if not isinstance(data, dict):
        return data
    budget = _budget("document_budget_chars", 12000)
    document = data.get("document")
    if isinstance(document, dict) and isinstance(document.get("artboards"), list):
        for board in document["artboards"]:
            if isinstance(board, dict) and "bounds" in board:
                board["bounds"] = _nums(board["bounds"])
    layers = data.get("layers")
    if isinstance(layers, list):
        layer_items = []
        for layer in layers:
            items = layer.get("items") if isinstance(layer, dict) else None
            if isinstance(items, list):
                for item in items:
                    if isinstance(item, dict):
                        for key in ("position", "bounds"):
                            if key in item:
                                item[key] = _nums(item[key])
            layer_items.append(items if isinstance(items, list) else None)
        for layer, items in zip(layers, layer_items):
            if items is not None:
                layer["items"] = []
        # Room for the omission notes added below, so they cannot push the result over.
        limit = budget - 260 - 40 * len(layers)
        summarized_layers = 0
        if _experimental("summaries") and _size(data) + sum(
                _size(item) + 1 for items in layer_items if items for item in items) > limit:
            # I3b (experimental): repeated unnamed items of a layer become lossy classes, keyed on
            # type, appearance and geometric size (the template reads the appearance when on).
            from illustrator_mcp.experimental import SUMMARY_MIN_COUNT
            for position, (layer, items) in enumerate(zip(layers, layer_items)):
                if not items:
                    continue

                def describe(first, group, layer=layer):
                    return {"members": (
                        f"unnamed {first.get('type')} items of layer {layer.get('name')!r} among those read "
                        f"(offset {layer.get('offset') or 0}, {len(items)} items) with this type, fill, stroke, "
                        "strokeWidth, points and geometric size rounded to 0.1 pt; page with layer_name and "
                        "offset, or select them by script with the same test")}

                summarized_rows, represented = summarize_rows(
                    items, collapsible=lambda row: (row.get("named") is False and not row.get("mcpId")
                                                    and not row.get("mcpIdUnreadable")),
                    key_fields=("type", "fill", "stroke", "strokeWidth", "points"), describe=describe,
                    min_count=SUMMARY_MIN_COUNT)
                if represented:
                    layer["summarizedItems"] = represented
                    summarized_layers += 1
                    layer_items[position] = summarized_rows
        used = _size(data)
        omitted = 0
        for layer, items in zip(layers, layer_items):
            if items is None:
                continue
            kept = []
            for item in items:
                size = _row_size(item) + 1
                if used + size > limit:
                    break
                kept.append(item)
                used += size
            if summarized_layers and any("_indices" in item for item in items):
                # Entries may stand for several items; count and page in items.
                read = sum(len(item["_indices"]) for item in items)
                listed = sorted(i for item in kept for i in item["_indices"])
                layer["items"] = _strip_indices(kept)
                if len(kept) < len(items):
                    first_missing = next((i for i in range(read) if i not in set(listed)), read)
                    omitted += read - len(listed)
                    layer["omittedItems"] = read - len(listed)
                    layer["nextOffset"] = (layer.get("offset") or 0) + first_missing
                continue
            layer["items"] = kept
            if len(kept) < len(items):
                omitted += len(items) - len(kept)
                layer["omittedItems"] = len(items) - len(kept)
                layer["nextOffset"] = (layer.get("offset") or 0) + len(kept)
        if omitted:
            data["omitted"] = {
                "items": omitted,
                "reason": f"default result size budget ({budget} characters)",
                "get": ("Page one layer with layer_name and offset set to that layer's nextOffset, "
                        "or pass detail='full' (not size-bounded)."),
            }
        if summarized_layers:
            data["_experimental"] = ["summaries"]
    size = _size(data)
    if size > budget:
        out: Dict[str, Any] = {}
        if isinstance(document, dict) and _size(document) <= budget // 2:
            out["document"] = document
        out["omitted"] = {
            "chars": size,
            "reason": f"default result size budget ({budget} characters)",
            "get": ("Narrow the request (layer_name, max_items, max_layers, symbol_name, "
                    "symbol_contents=false), or pass detail='full' (not size-bounded)."),
        }
        return out
    return data


def _compact_read_envelope(out: Dict[str, Any]) -> None:
    """A successful observation or document read: no job or effect bookkeeping, no passed check."""
    if out.get("execution") != "succeeded":
        return
    if out.get("summary"):
        out["summary"] = out["summary"].replace(" (effects untracked)", "")
    if out.get("tool") != _OBSERVE:
        return
    out.pop("jobId", None)
    if out.get("effects") == {"coverage": "untracked"}:
        out.pop("effects")
    if (out.get("verification") or {}).get("status") == "passed":
        out.pop("verification")


def compact_structured(structured: Dict[str, Any], *, summary: Optional[str] = None,
                       retained: bool = False, request: Any = None) -> Dict[str, Any]:
    """Project a full canonical result dictionary to the compact public object.

    ``request`` is the caller's input model, when known; observation reads its
    ``include_handles`` and ``include_pixels`` flags from it.
    """
    tool = structured.get("tool")
    execution = structured.get("execution")
    data = structured.get("data")
    diagnostics = structured.get("diagnostics") or {}
    effects = structured.get("effects") or {}
    read_only = _is_read_only_tool(tool)

    out: Dict[str, Any] = {"schemaVersion": COMPACT_SCHEMA_VERSION, "tool": tool,
                           "execution": execution, "ok": bool(structured.get("ok"))}
    if summary:
        out["summary"] = summary
    if structured.get("jobId") and not read_only:
        out["jobId"] = structured["jobId"]

    if tool in _VERBATIM_DATA_TOOLS:
        compact_data = data
    elif tool == "illustrator_execute_task":
        compact_data = _compact_task_data(data, diagnostics)
    elif tool == "illustrator_job_status":
        compact_data = _compact_job_data(data)
    else:
        compact_data = _compact_generic_data(data)
    if tool == _OBSERVE:
        compact_data = _compact_observe_data(compact_data, request)
    elif tool == _GET_DOCUMENT:
        compact_data = _compact_document_data(compact_data)
    if compact_data not in (None, {}, []) or tool in _VERBATIM_DATA_TOOLS:
        out["data"] = compact_data

    compact_effects = _compact_effects(effects, read_only=read_only)
    experimental_used: List[str] = []
    extra_warnings: List[str] = []
    if tool == "illustrator_execute_script":
        if compact_effects:
            note = _cap_script_effect_ids(compact_effects)
            if note:
                extra_warnings.append(note)
        named = _effect_items(diagnostics)
        if named:
            extra_warnings += named.pop("_warnings", [])
            if named.pop("_experimental", None):
                experimental_used.append("after_state")
            compact_effects = {**(compact_effects or {}), **named}
    if compact_effects:
        out["effects"] = compact_effects
    has_effects = any(effects.get(kind) for kind in ("created", "modified", "deleted", "unidentified"))
    restored = (structured.get("recovery") or {}).get("status") == "restored"
    if restored and has_effects:
        # The listed effects were applied and then reverted by verified recovery.
        out["effectsReverted"] = True
    elif execution == "partial" or (execution in ("failed", "unknown") and has_effects):
        out["partialEffects"] = True

    warnings = [w for w in (structured.get("warnings") or [])
                if not (isinstance(w, str) and w.startswith(_DIAGNOSTIC_WARNING_PREFIXES))]
    warnings += extra_warnings
    if warnings:
        out["warnings"] = warnings

    verification = structured.get("verification") or {}
    if verification.get("status") not in (None, "not_requested"):
        out["verification"] = _prune(verification)
    recovery = structured.get("recovery") or {}
    if recovery.get("status") not in (None, "not_requested", "not_needed"):
        out["recovery"] = _prune({key: recovery.get(key) for key in ("status", "scope", "detail")})

    error = structured.get("error")
    if isinstance(error, dict):
        out["error"] = _compact_error(error, data, diagnostics)
        out["error"]["retry"] = retry_advice(structured, tool)
    if execution == "unknown":
        out["jobId"] = structured.get("jobId")
        out["next"] = reconciliation_call(structured)

    truncation = structured.get("truncation") or {}
    if truncation.get("truncated"):
        out["truncation"] = _prune({"truncated": True, "notes": len(truncation.get("notes") or []),
                                    "retrieval_hint": truncation.get("retrieval_hint")})
    if diagnostics.get("deduplicated"):
        out["deduplicated"] = True
    if retained and structured.get("jobId") and (execution != "succeeded" or truncation.get("truncated")):
        out["fullResult"] = {"tool": "illustrator_job_status",
                             "params": {"jobId": structured["jobId"], "detail": DETAIL_FULL}}
    if tool in (_OBSERVE, _GET_DOCUMENT):
        _compact_read_envelope(out)
    if tool in _STRUCTURAL_TOOLS and isinstance(out.get("data"), dict) and out["data"].get("_experimental"):
        experimental_used += out["data"].pop("_experimental")
    if experimental_used:
        # I3b: this result was shaped by experimental fields (ILLUSTRATOR_MCP_EXPERIMENTAL).
        out["experimental"] = sorted(set(experimental_used))
    return out


def compact(result: Any, *, retained: bool = False, request: Any = None) -> Dict[str, Any]:
    """The compact object for a ``CanonicalResult`` or a ``ToolOutcome``: what the MCP front
    shows by default, with the same summary line (``CanonicalResult.summary_line``)."""
    canonical = getattr(result, "result", result)
    return compact_structured(canonical.to_structured(), summary=canonical.summary_line(),
                              retained=retained, request=request)

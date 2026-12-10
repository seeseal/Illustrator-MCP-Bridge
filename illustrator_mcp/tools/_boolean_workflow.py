"""Python-assisted path boolean workflow; registered through task_execution."""

import json
import logging
import uuid
from typing import Any, Dict, List, Optional
from illustrator_mcp.operations import operation, outcome_tool
from illustrator_mcp.execution import get_coordinator
from illustrator_mcp.proxy_client import note_host_truncation, execute_script_with_context
from illustrator_mcp.errors import make_envelope
from illustrator_mcp.results import CanonicalResult, Effects, ToolOutcome
from illustrator_mcp.protocol import TargetSelector
from illustrator_mcp.utils.response import describe_truncation
from illustrator_mcp.tools.base import TOOL_ANNOTATIONS, declare_effects
from illustrator_mcp.tools.cadence import _counter
from illustrator_mcp.tools.task_models import (
    PathBooleanInput,
)


logger = logging.getLogger("illustrator_mcp")


def _host_payload(response: Any, step: str) -> tuple[Optional[dict], Optional[str]]:
    """Validate a bridge response and return the JSX payload it carries.

    Returns ``(payload, None)`` **only** when the host demonstrably returned a
    well-formed, successful result for *step*.  Every other case — transport
    error, timeout, missing ``result`` key, null result, unparseable JSON,
    non-object payload, or an in-band ``error`` flag — returns
    ``(None, message)``.

    T01: a missing or unparseable response is an *uncertain* outcome, never
    proof of success.  Callers must not perform destructive follow-up work
    (deleting originals) on anything but a ``(payload, None)`` return.
    """
    if not isinstance(response, dict):
        return None, (
            f"{step}: malformed transport response "
            f"({type(response).__name__}) — outcome unknown"
        )

    # Transport / injection / bridge-level failure (includes R_TIMEOUT).
    top_error = response.get("error")
    if top_error:
        msg = top_error.get("message", str(top_error)) if isinstance(top_error, dict) else str(top_error)
        return None, f"{step}: {msg}"

    # A response with no 'result' key tells us nothing about what the host did.
    if "result" not in response:
        return None, f"{step}: host returned no result — outcome unknown"

    raw = response["result"]
    if raw is None:
        return None, f"{step}: host returned a null result — outcome unknown"

    # Unwrap until stable.
    #
    # The host envelope can arrive at any depth of encoding: the bridge may
    # hand back the {ok, data} envelope already parsed, or as a JSON *string*,
    # and `data` itself is frequently another JSON string because the JSX
    # helper returned JSON.stringify(...). A single pass only handles one of
    # those shapes — it skipped the envelope unwrap whenever `result` arrived
    # as a string, and returned {"ok": true, "data": "{...}"} as though it
    # were the payload. Loop instead, with a bound so a pathological value
    # cannot spin.
    for _ in range(6):
        if isinstance(raw, str):
            stripped = raw.strip()
            if not stripped:
                return None, f"{step}: host returned an empty result — outcome unknown"
            # `"` is allowed because a JSON-encoded JSON string is itself
            # valid JSON; the loop simply unwraps one more layer.
            if stripped[0] not in '[{"':
                return None, (
                    f"{step}: host result is not JSON: {stripped[:200]}"
                )
            try:
                raw = json.loads(stripped)
            except json.JSONDecodeError as exc:
                # Ask the shared decoder first. This is the path the large
                # boolean geometry extraction takes, and it was reporting a
                # cut transfer as a script syntax error long after the
                # decoder existed, because nothing here called it.
                cut = describe_truncation(stripped)
                if cut:
                    return None, f"{step}: {cut}"
                return None, (
                    f"{step}: could not parse host result ({exc}): "
                    f"{stripped[:200]}"
                )
            continue

        if isinstance(raw, dict):
            # A host envelope, not the payload — step inside it.
            if "ok" in raw and "data" in raw:
                if raw.get("ok") is False:
                    inner = raw.get("error")
                    msg = (
                        inner.get("message", str(inner))
                        if isinstance(inner, dict)
                        else str(inner or "unknown host error")
                    )
                    return None, f"{step}: {msg}"
                raw = raw.get("data")
                continue
            if raw.get("ok") is False:
                inner = raw.get("error")
                msg = (
                    inner.get("message", str(inner))
                    if isinstance(inner, dict)
                    else str(inner or "unknown host error")
                )
                return None, f"{step}: {msg}"
        break

    if not isinstance(raw, dict):
        return None, (
            f"{step}: host result is {type(raw).__name__}, expected an object "
            f"— outcome unknown"
        )

    # In-band error flag emitted by geo_boolean.jsx helpers.
    if raw.get("error"):
        msg = raw.get("message", "host reported an error")
        code = raw.get("errorCode")
        detail = f"[{code}] {msg}" if code else msg
        return None, f"{step}: {detail}"

    return raw, None


_ORIGINALS_PRESERVED = (
    "Original paths were NOT deleted — the boolean result could not be verified"
)
_ORIGINALS_UNCERTAIN = (
    "Boolean commit outcome is unknown; original paths may or may not have been "
    "deleted. Inspect the document before retrying."
)


async def _delete_boolean_originals(all_ids: List[str]) -> tuple[dict, List[str]]:
    """Delete boolean input paths and report exactly what happened.

    T01: deletion is a mutation whose result must be validated like any other.
    Returns ``(originals, warnings)`` where ``originals.status`` is one of:

    ``deleted``  — every requested ID was removed
    ``partial``  — some IDs removed, others failed or were absent
    ``retained`` — nothing was removed
    ``unknown``  — the host response could not establish what happened
    """
    originals: Dict[str, Any] = {
        "requested": all_ids,
        "deleteRequested": True,
        "status": "unknown",
        "deletedIds": [],
    }
    warnings: List[str] = []

    delete_script = f"deleteByMcpIds({json.dumps(all_ids)})"
    try:
        delete_response = await execute_script_with_context(
            script=delete_script,
            command_type="path_boolean:delete",
            tool_name="illustrator_path_boolean",
            includes=["geo_boolean", "doc_session"],
        )
    except Exception as e:
        warnings.append(
            f"Deletion of originals failed: {e}. Original paths may still exist."
        )
        return originals, warnings

    del_data, del_error = _host_payload(delete_response, "Deletion of originals")
    if del_error:
        warnings.append(
            f"{del_error}. Whether the original paths were removed is unknown."
        )
        return originals, warnings

    warnings.extend(del_data.get("warnings", []))

    deleted_ids = del_data.get("deletedIds")
    if isinstance(deleted_ids, list):
        originals["deletedIds"] = [i for i in deleted_ids if isinstance(i, str)]
    for key in ("failedIds", "notFoundIds", "ambiguousIds"):
        value = del_data.get(key)
        if isinstance(value, list) and value:
            originals[key] = value

    # Prefer the explicit ID list; fall back to the numeric count for hosts
    # that predate the richer return shape.
    if isinstance(deleted_ids, list):
        removed = len(originals["deletedIds"])
    elif isinstance(del_data.get("deleted"), int):
        removed = del_data["deleted"]
    else:
        warnings.append(
            "Deletion result did not report what was removed — "
            "original paths may still exist."
        )
        return originals, warnings

    if removed == len(all_ids):
        originals["status"] = "deleted"
    elif removed == 0:
        originals["status"] = "retained"
        warnings.append(
            f"None of the {len(all_ids)} original path(s) were deleted."
        )
    else:
        originals["status"] = "partial"
        warnings.append(
            f"Only {removed} of {len(all_ids)} original path(s) were deleted."
        )
    return originals, warnings


_BOOL_NAME = "illustrator_path_boolean"


@operation(name=_BOOL_NAME, annotations=TOOL_ANNOTATIONS[_BOOL_NAME])
@outcome_tool
async def illustrator_path_boolean(params: PathBooleanInput) -> ToolOutcome:
    """Perform boolean operations (subtract, unite, intersect, xor) on paths.

    CONTRACT: readOnly=False, destructive=True, idempotent=False, openWorld=False

    WHEN TO USE:
      - Combining shapes (unite), cutting holes (subtract), finding overlaps (intersect)
      - Any shape sculpting that needs boolean geometry

    PIPELINE:
      1. Extract geometry from Illustrator paths (ExtendScript)
      2. Flatten Bezier curves if present (Python)
      3. Run boolean operation via Clipper (Python)
      4. Reconstruct result as PathItem or CompoundPathItem (ExtendScript)
      5. Delete originals on success (if delete_originals=True)

    EXAMPLES:
      Unite:
        {"params": {"operation": "unite", "subject": "body_id", "clip": ["wing_id"]}}
      Subtract a hole:
        {"params": {"operation": "subtract", "subject": "plate_id", "clip": ["hole_id"]}}

    NOTES:
      - Operates on fill geometry only — strokes are ignored (warning emitted)
      - Simple results produce PathItem; shapes with holes produce CompoundPathItem
      - Each operand is an MCP ID or a selector resolving exactly one path.
      - Untagged paths use handle selectors from illustrator_observe or
        illustrator_query_items; notes are not stamped.
      - Duplicate/overlapping operands and stale handles are refused before commit.
    """
    # ── Track mutation cadence before any early return ──────────
    # B3: Decremented in except block if execution fails

    from illustrator_mcp.execution.logical_job import run_logical_job_outcome
    from illustrator_mcp.tools.cadence import begin_mutation
    ticket = None
    async def body(job):
        nonlocal ticket
        ticket = begin_mutation()
        return await _path_boolean_impl(params, job=job, mutation_ticket=ticket)
    try:
        return await run_logical_job_outcome(_BOOL_NAME, params, body)
    except Exception:
        _counter.decrement(ticket)
        raise


async def _path_boolean_impl(params: PathBooleanInput, job=None, *, mutation_ticket=None) -> "str | ToolOutcome":
    """Inner implementation of path_boolean, extracted for B18 counter safety.

    Args:
        params: Tool input.
        job: Optional :class:`~illustrator_mcp.execution.JobRecord` for the
            reservation held across this whole multi-call sequence (T12).
            Effects are recorded on it as they occur, so a failure part-way
            through still reports what had already changed.
    """

    # ── Step 0: Import guard ────────────────────────────────────
    try:
        from illustrator_mcp.geometry import (
            path_boolean_compound, flatten_path, Region,
        )
        # Verify pyclipper is actually available (not cached as None)
        from illustrator_mcp.geometry import pyclipper as _pc_check
        if _pc_check is None:
            raise ImportError("pyclipper cached as None — force reload")
    except ImportError:
        # Module may have been cached before pyclipper was installed.
        # Force-reload geometry to pick up newly installed pyclipper.
        try:
            import importlib
            import illustrator_mcp.geometry as _geo_mod
            importlib.reload(_geo_mod)
            path_boolean_compound = _geo_mod.path_boolean_compound
            flatten_path = _geo_mod.flatten_path
            Region = _geo_mod.Region
        except ImportError as e:
            return make_envelope(
                ok=False,
                error=str(e),
                diagnostics={"tool": "path_boolean", "hint": "pip install pyclipper"},
            )

    context = f"path_boolean: {params.operation}"
    diagnostics: Dict[str, Any] = {"operation": params.operation, "tool": "path_boolean"}

    # Normalize clip to list
    clip_ids = params.clip if isinstance(params.clip, list) else [params.clip]
    all_ids = [v.model_dump(mode="json", exclude_none=True) if isinstance(v, TargetSelector) else v
               for v in [params.subject] + clip_ids]
    selector_route = any(isinstance(v, dict) for v in all_ids)
    diagnostics["subject"] = all_ids[0]
    diagnostics["clips"] = all_ids[1:]

    # ── Step 1: Extract geometry via ExtendScript ───────────────
    extract_script = f"extractPathGeometry({json.dumps(all_ids)})"
    try:
        extract_response = await execute_script_with_context(
            script=extract_script,
            command_type="path_boolean:extract",
            tool_name="illustrator_path_boolean",
            includes=["geo_boolean", "doc_session"],
        )
    except Exception as e:
        return make_envelope(
            ok=False,
            error=f"Geometry extraction failed: {e}",
            diagnostics=diagnostics,
        )

    # Parse extraction result.  Bridge response may come as:
    #   {result: '{"paths":...}'}            — direct string
    #   {result: {ok:true, data:'...'}}       — host.jsx envelope
    #   {result: {paths:[...]}}              — already parsed dict
    logger.debug(
        "path_boolean extract_response keys=%s",
        list(extract_response.keys()) if isinstance(extract_response, dict) else "n/a",
    )
    note_host_truncation(diagnostics, extract_response)
    geo_data, extract_error = _host_payload(extract_response, "Geometry extraction")
    if extract_error:
        return make_envelope(
            ok=False,
            error=extract_error,
            diagnostics=diagnostics,
        )

    integrity = extract_response.get("integrity") or {}
    if integrity.get("status") != "verified":
        # Only a verified file handoff (file-handoff-v1) can authorize a
        # dependent commit. No reconstruction/deletion has been dispatched.
        return make_envelope(
            ok=False,
            error="[C014] Geometry integrity is unverified; install the current CEP panel (file-handoff-v1) before running Boolean operations.",
            warnings=["Original paths were NOT deleted; no Boolean commit was dispatched."],
            diagnostics={**diagnostics, "integrity":integrity or {"status":"unknown"},
                         "effects":declare_effects(complete=True)},
        )

    warnings = list(geo_data.get("warnings", []))
    paths = geo_data.get("paths", [])
    operand_handles = geo_data.get("operandHandles") if selector_route else None
    if selector_route:
        if (not isinstance(operand_handles, list) or len(operand_handles) != len(all_ids)
                or any(not isinstance(h, str) or not h.startswith("mcp_h_") for h in operand_handles)
                or len(set(operand_handles)) != len(operand_handles)):
            return make_envelope(ok=False, error="Boolean extraction did not return exact operand handles; no commit dispatched", diagnostics=diagnostics)
        all_ids = operand_handles

    if len(paths) < 2:
        return make_envelope(
            ok=False,
            error=f"Need at least 2 paths (subject + clip), got {len(paths)}",
            diagnostics=diagnostics,
        )

    # ── Step 2: Flatten Bézier curves if needed ─────────────────
    from illustrator_mcp.execution.progress import milestone
    await milestone("boolean: compute; duration unknown")
    subject_geo = paths[0]
    clip_geos = paths[1:]
    subject_style = subject_geo.get("style", {})

    def _to_contour(path_data):
        """Convert extracted path data to a flat contour for Clipper.

        Expects canonical per-point format (mcp.geometry.v1):
            points: [{anchor, left, right, pointType}, ...]
        """
        pts = path_data["points"]
        points = [tuple(p["anchor"]) for p in pts]
        if path_data.get("hasHandles"):
            # Default missing left/right to anchor (corner points)
            in_handles = [tuple(p.get("left", p["anchor"])) for p in pts]
            out_handles = [tuple(p.get("right", p["anchor"])) for p in pts]
            points = flatten_path(
                anchors=points,
                left_handles=in_handles,
                right_handles=out_handles,
                closed=path_data.get("closed", True),
                tolerance=params.flatten_tolerance,
                max_segments=params.max_segments,
            )
            warnings.append(
                f"Path '{path_data.get('name', path_data.get('mcpId', '?'))}' "
                f"had curves — flattened to {len(points)} points (tolerance={params.flatten_tolerance}pt)"
            )
        return points

    try:
        def _all_contours(path_data):
            raw_contours = path_data.get("contours") or [path_data]
            return [_to_contour(contour) for contour in raw_contours]

        subject_contours = _all_contours(subject_geo)
        clip_contours = [
            contour
            for clip_geo in clip_geos
            for contour in _all_contours(clip_geo)
        ]
    except ValueError as e:
        return make_envelope(
            ok=False,
            error=str(e),
            diagnostics=diagnostics,
        )

    # ── Step 3: Run Clipper boolean ─────────────────────────────
    try:
        clip_fill_rules = {cg.get("fillRule", "nonzero") for cg in clip_geos}
        if len(clip_fill_rules) > 1:
            raise ValueError(
                "Clip compound paths use mixed fill rules; split the boolean into supported steps"
            )
        regions: list[Region] = path_boolean_compound(
            subject_contours=subject_contours,
            clip_contours=clip_contours,
            operation=params.operation,
            subject_fill_rule=subject_geo.get("fillRule", "nonzero"),
            clip_fill_rule=next(iter(clip_fill_rules), "nonzero"),
        )
    except Exception as e:
        return make_envelope(
            ok=False,
            error=f"Boolean operation failed: {e}",
            diagnostics=diagnostics,
        )

    # ── Step 4: Guarded reconstruction + deletion commit ────────
    # Convert Region objects to JSON-serializable dicts
    regions_data = []
    for r in regions:
        rd = {
            "id": f"mcp_bool_{uuid.uuid4().hex}",
            "outer": [list(pt) for pt in r.outer],
        }
        if r.holes:
            rd["holes"] = [[list(pt) for pt in h] for h in r.holes]
        regions_data.append(rd)

    # Determine style to apply
    style_def = {}
    if params.style == "subject":
        style_def = subject_style
    # "none" → empty style_def (Illustrator defaults)

    commit_params = {
        "regions": regions_data,
        "style": style_def,
        "fillRule": subject_geo.get("fillRule", "nonzero"),
        "originalIds": all_ids,
        "preconditions": geo_data.get("preconditions") or [
            p.get("precondition") for p in paths
        ],
        "context": geo_data.get("context") or {},
        "deleteOriginals": params.delete_originals,
    }
    if params.layer:
        commit_params["layer"] = params.layer
    if operand_handles is not None:
        commit_params["operandHandles"] = operand_handles
    if params.name:
        commit_params["name"] = params.name

    commit_script = f"commitBooleanRegions({json.dumps(commit_params)})"
    try:
        commit_response = await execute_script_with_context(
            script=commit_script,
            command_type="path_boolean:commit", _mutation_ticket=mutation_ticket,
            tool_name="illustrator_path_boolean",
            params={"transportDocumentId": (geo_data.get("context") or {}).get("documentToken")},
            includes=["geo_boolean", "doc_session"],
        )
    except Exception as e:
        return make_envelope(
            ok=False,
            error=f"Boolean commit failed: {e}",
            # The call crossed the commit boundary before it failed. Without a
            # structured host result, a completed commit and a rejected commit
            # are indistinguishable to Python.
            warnings=warnings + [_ORIGINALS_UNCERTAIN],
            diagnostics=diagnostics,
        )

    note_host_truncation(diagnostics, commit_response)
    raw_commit = commit_response.get("result") if isinstance(commit_response, dict) else None
    if isinstance(raw_commit, dict) and "ok" in raw_commit:
        if raw_commit.get("ok") is False:
            inner = raw_commit.get("error") or {}
            return make_envelope(
                ok=False,
                error=inner.get("message", str(inner)) if isinstance(inner, dict) else str(inner),
                warnings=warnings + [_ORIGINALS_UNCERTAIN],
                diagnostics=diagnostics,
            )
        raw_commit = raw_commit.get("data")
    if isinstance(raw_commit, str):
        try:
            commit_data = json.loads(raw_commit)
        except json.JSONDecodeError:
            commit_data = None
    else:
        commit_data = raw_commit
    if not isinstance(commit_data, dict):
        return make_envelope(
            ok=False,
            error="Boolean commit returned no usable result; its outcome is unknown",
            warnings=warnings + [_ORIGINALS_UNCERTAIN],
            diagnostics={**diagnostics, "effectsComplete": False},
        )

    commit_effects = commit_data.get("effects") or {
        "created": [], "modified": [], "deleted": [], "complete": False
    }
    created_ids = list(commit_effects.get("created") or commit_data.get("ids") or [])
    deleted_ids = list(commit_effects.get("deleted") or [])
    if job is not None:
        get_coordinator().record_effects(
            job.job_id,
            created=created_ids,
            deleted=deleted_ids,
            complete=bool(commit_effects.get("complete")),
        )

    if commit_data.get("error"):
        diagnostics["booleanCommit"] = commit_data
        originals = commit_data.get("originals") or {}
        if commit_data.get("phase") == "delete":
            # Deletion is required work. Preserve the verified replacements and
            # survivor evidence while classifying the whole request explicitly.
            return ToolOutcome(result=CanonicalResult(
                tool=_BOOL_NAME,
                execution="partial" if created_ids or deleted_ids else "failed",
                data=commit_data,
                error={"code": commit_data.get("errorCode", "BOOLEAN_DELETE_INCOMPLETE"),
                       "message": commit_data.get("message", "Required original deletion was incomplete")},
                warnings=warnings + list(originals.get("warnings") or []) + [
                    "Required original deletion was incomplete; verified replacements were retained"
                ],
                diagnostics=diagnostics,
                effects=Effects(created=created_ids, deleted=deleted_ids,
                                complete=bool(commit_effects.get("complete"))),
            ))
        if deleted_ids:
            preserved_warning = (
                "Some originals were deleted; verified replacements were retained"
            )
        elif (
            originals.get("status") == "retained"
            and originals.get("deletedIds", []) == []
        ):
            # A structured host result that explicitly accounts for the
            # originals is positive evidence that the guarded commit stopped
            # before deleting its inputs. Other effects can still be incomplete
            # when reconstruction rollback leaves unidentified artwork.
            preserved_warning = _ORIGINALS_PRESERVED
        else:
            preserved_warning = _ORIGINALS_UNCERTAIN
        commit_warnings = warnings + [preserved_warning]
        rollback_failures = commit_data.get("cleanupFailures") or []
        if rollback_failures:
            diagnostics["rollbackFailures"] = rollback_failures
            stranded = [entry for region in rollback_failures
                        for entry in region.get("failed", [])]
            anonymous = sum(not entry.get("mcpId") for entry in stranded)
            warning = (
                f"Rollback left artwork on the page for "
                f"{len(rollback_failures)} region(s)."
            )
            if anonymous:
                warning += f" {anonymous} object(s) carry no MCP id; inspect them before retrying."
            if any(entry.get("mcpId") for entry in stranded):
                warning += " Tagged survivors are listed in the created effects."
            commit_warnings.append(warning)
        # A failed reconstruction can leave real artwork behind. State partial
        # execution here, where the host evidence is known, instead of asking
        # the general legacy adapter to infer it from an error envelope.
        if created_ids or deleted_ids or commit_effects.get("unidentified") or rollback_failures:
            return ToolOutcome(result=CanonicalResult(
                tool=_BOOL_NAME, execution="partial", data=commit_data,
                error={"code": commit_data.get("errorCode", "R_APPLY_FAILED"),
                       "message": commit_data.get("message", "Boolean commit failed")},
                warnings=commit_warnings, diagnostics=diagnostics,
                effects=Effects(created=created_ids, deleted=deleted_ids,
                                complete=False),
            ))
        return make_envelope(
            ok=False,
            error={
                "code": commit_data.get("errorCode", "R_APPLY_FAILED"),
                "message": commit_data.get("message", "Boolean commit failed"),
            },
            warnings=commit_warnings,
            diagnostics={
                **diagnostics,
                # A failed commit still changed things, and saying so is the
                # difference between a safe retry and a duplicate.
                "effects": declare_effects(
                    created=created_ids,
                    deleted=deleted_ids,
                    complete=bool(commit_effects.get("complete")),
                ),
            },
        )

    originals = commit_data.get("originals") or {}
    warnings.extend(originals.get("warnings") or [])
    if originals.get("status") == "partial":
        warnings.append(
            "Original deletion was partial; all verified boolean replacements were retained."
        )
    result = dict(commit_data)
    if not regions:
        result["message"] = "Boolean result is empty"
    # The ids were already known here and handed to the coordinator; they just
    # never reached the field a client is told to read. The host's own report
    # stays nested in `result` as detail.
    return make_envelope(
        ok=True,
        result=result,
        warnings=warnings,
        diagnostics={
            **diagnostics,
            "effects": declare_effects(
                created=created_ids,
                deleted=deleted_ids,
                complete=bool(commit_effects.get("complete")),
            ),
        },
    )

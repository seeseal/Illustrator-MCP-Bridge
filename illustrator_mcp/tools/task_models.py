"""Structured-task, reconciliation and boolean inputs and normalization."""

import json
from typing import Annotated, Any, Dict, List, Literal, Optional, Union, get_args
from illustrator_mcp.tools.base import MutationInputBase
from illustrator_mcp.protocol import TaskOptions
from pydantic import BaseModel, ConfigDict, Field, create_model, model_validator
from illustrator_mcp.schemas.jobs import JOB_ID_PATTERN
from illustrator_mcp.protocol import TaskPayload, TargetSelector
from illustrator_mcp.tools.base import ToolInputBase
from illustrator_mcp.tools.preview import CaptureOptions

def _batch_operation_names(params) -> list:
    """The operations this call will run, for the evidence policy.

    A structured batch carries them under ``params.ops``; the compatibility
    payload names a single task. Both forms end up in the same place, so the
    policy sees the same operations regardless of which the caller used.
    """
    payload = getattr(params, "payload", None)
    if payload is None:
        return []
    ops = (payload.params or {}).get("ops")
    if isinstance(ops, list):
        names = [op.get("task") for op in ops if isinstance(op, dict)]
        found = [n for n in names if isinstance(n, str)]
        if found:
            return found
    return [payload.task] if isinstance(payload.task, str) else []


def _uncontracted_params(task: str, params) -> list:
    """Parameter names the contract SSOT does not define for *task*.

    Audited empty catalogues accept no parameter keys.
    """
    from illustrator_mcp.schemas.contracts import get_op_schema

    schema = get_op_schema(task)
    if schema is None:
        return []
    return sorted(name for name in params if name not in schema.params)


def _unknown_param_error(task: str, unknown: list) -> str:
    """Explain unknown parameters, suggesting the name that was probably meant.

    An agent that gets "unknown parameter" alone tends to retry with another
    guess.  Naming the near miss usually ends the exchange in one turn.
    """
    from illustrator_mcp.schemas.contracts import unknown_param_message

    return unknown_param_message(task, unknown)


class _CreatePilotParams(BaseModel):
    """Typed pilot surface; extra fields are checked against the contract SSOT.

    ``extra="allow"`` keeps the ~25 catalogued element_create parameters this
    model does not spell out (star and polygon geometry, smoothing, mirroring,
    text, clipTo) reachable without duplicating the catalogue here.  The
    validator below is what makes that safe: an extra the contract does not
    define is rejected rather than passed through.  It used to be passed
    through on the claim that the SSOT checked it, and the SSOT did not.
    """

    model_config = ConfigDict(extra="allow")
    type: Literal[
        "rect", "ellipse", "line", "path", "polyline", "polygon", "star",
        "roundedRect", "text",
    ]
    id: Optional[str] = None
    x: Optional[float] = None
    y: Optional[float] = None
    width: Optional[float] = None
    height: Optional[float] = None
    points: Optional[List[Any]] = None
    geometry: Optional[Dict[str, Any]] = None
    closed: Optional[bool] = None
    layer: Optional[str] = None
    name: Optional[str] = None
    fill: Optional[Any] = None
    stroke: Optional[Any] = None
    opacity: Optional[float] = Field(None, ge=0, le=100)

    @model_validator(mode="after")
    def _reject_uncontracted_params(self):
        unknown = _uncontracted_params("element_create", self.__pydantic_extra__ or {})
        if unknown:
            raise ValueError(_unknown_param_error("element_create", unknown))
        return self

    @model_validator(mode="after")
    def _validate_path_geometry(self):
        if self.type in ("path", "polyline") and self.points is None and self.geometry is None:
            raise ValueError("path and polyline creation require points or geometry")
        return self


class _OpacityPilotParams(BaseModel):
    model_config = ConfigDict(extra="forbid")
    opacity: float = Field(..., ge=0, le=100)


class _NoParams(BaseModel):
    model_config = ConfigDict(extra="forbid")


class _CreateMultiParams(BaseModel):
    model_config = ConfigDict(extra="forbid")
    geometry: Dict[str, Any]
    layer: Optional[str] = None
    name: Optional[str] = None
    fill: Optional[Any] = None
    stroke: Optional[Any] = None
    styles: Optional[List[Dict[str, Any]]] = None
    styleScalars: Optional[List[float]] = None
    palette: Optional[Dict[str, Any]] = None
    offset: int = Field(0, ge=0)
    limit: Optional[int] = Field(None, gt=0)


class _CreateMultiByRefParams(BaseModel):
    model_config = ConfigDict(extra="forbid")
    irKey: str = Field(..., min_length=1)
    offset: int = Field(0, ge=0)
    limit: Optional[int] = Field(None, gt=0)
    layer: Optional[str] = None
    name: Optional[str] = None
    fill: Optional[Any] = None
    stroke: Optional[Any] = None
    styles: Optional[List[Dict[str, Any]]] = None
    styleScalars: Optional[List[float]] = None
    palette: Optional[Dict[str, Any]] = None


#: Exactly what each reader in ops_element.jsx looks at, per shape. These are
#: transcribed from the reader, not from the docstring: the first version of
#: this was derived from a grep and got three of them wrong, which broke input
#: that had been working.
#:
#: Item shapes (the heterogeneous `items` list).
_BATCH_ITEM_COMMON = frozenset({"type", "style"})
_BATCH_ITEM_KEYS_BY_TYPE = {
    "rect": frozenset({"x", "y", "w", "h"}),
    "ellipse": frozenset({"cx", "cy", "r", "rx", "ry"}),
    "line": frozenset({"points", "closed"}),
    "path": frozenset({"points", "closed"}),
    "polyline": frozenset({"points", "closed"}),
}
_BATCH_ITEM_KEYS = _BATCH_ITEM_COMMON.union(*_BATCH_ITEM_KEYS_BY_TYPE.values())

#: Template shapes. A template supports polygon and star, which items do not,
#: and its polygon branch reads ``radius`` — so the ellipse-only alias from
#: ``radius`` to ``r`` must never reach it.
_BATCH_TEMPLATE_COMMON = frozenset({
    "type", "fill", "stroke", "opacity", "noFill", "noStroke",
})
_BATCH_TEMPLATE_KEYS_BY_TYPE = {
    "rect": frozenset({"w", "h"}),
    "ellipse": frozenset({"r", "rx", "ry"}),
    "line": frozenset({"points"}),
    "path": frozenset({"points", "closed"}),
    "polyline": frozenset({"points", "closed"}),
    "polygon": frozenset({"sides", "radius"}),
    "star": frozenset({"numPoints", "points", "outerRadius", "innerRadius"}),
}
_BATCH_TEMPLATE_KEYS = _BATCH_TEMPLATE_COMMON.union(
    *_BATCH_TEMPLATE_KEYS_BY_TYPE.values()
)

#: Per-instance overrides the template reader honours. It reads scale, fill,
#: stroke and opacity as well as position; allowing only x and y rejected four
#: working overrides.
_BATCH_INSTANCE_KEYS = frozenset({"x", "y", "scale", "fill", "stroke", "opacity"})
_BATCH_ARRAY_KEYS = frozenset({
    "count", "cols", "startX", "startY", "spacingX", "spacingY",
})

#: The reader's own default radius for an ellipse, needed to convert a
#: top-left position when no size was given.
_ELLIPSE_DEFAULT_RADIUS = 5


def _rename(out: dict, source: str, target: str, label: str, halve=False) -> None:
    """Move one field onto its batch spelling, refusing a contradiction."""
    if source not in out:
        return
    if target in out:
        raise ValueError(
            f"{label} sets both {source!r} and {target!r}; they mean the same "
            f"thing, so pass only one"
        )
    value = out.pop(source)
    if halve:
        try:
            value = value / 2
        except TypeError:
            raise ValueError(
                f"{label}: {source!r} must be a number to convert to {target!r}"
            ) from None
    out[target] = value


def _ellipse_to_centre(out: dict, label: str) -> None:
    """Convert a top-left x/y into the centre the ellipse reader expects.

    Single-element creation positions an ellipse by its top-left corner, and
    the batch reader positions it by its centre: it computes the left edge as
    ``cx - rx``. Renaming x to cx therefore moved the shape by one radius,
    which is how ``x=100, width=40`` landed at 80. The two conventions have to
    be reconciled by arithmetic, not by spelling.
    """
    # No early return when both are absent. Single creation defaults the
    # corner to zero and puts the top-left edge at zero; leaving cx and cy
    # unset let the reader default the *centre* to zero, which puts that edge
    # at minus the radius. Omitting both coordinates has to mean the same
    # place in either API, so the default is converted like any other value.
    rx = out.get("rx", out.get("r", _ELLIPSE_DEFAULT_RADIUS))
    ry = out.get("ry", out.get("r", _ELLIPSE_DEFAULT_RADIUS))
    # Each axis is settled on its own, so a half-given position behaves like a
    # full one and an omitted one lands where single creation puts it.
    for axis, radius, target in (("x", rx, "cx"), ("y", ry, "cy")):
        if target in out:
            # The caller used centre semantics for this axis; leave it alone.
            if axis in out:
                raise ValueError(
                    f"{label} sets both {axis!r} and {target!r}. {axis!r} is "
                    f"the top-left corner and {target!r} is the centre, so "
                    f"pass only one"
                )
            continue
        try:
            out[target] = out.pop(axis, 0) + radius
        except TypeError:
            raise ValueError(
                f"{label}: {axis!r} and the radius must be numbers"
            ) from None


def _normalise_batch_spec(spec: dict, allowed: frozenset, label: str) -> dict:
    """Map the single-element spellings onto batch ones, then reject leftovers.

    Rejecting matters more than aliasing: the batch reader resolves each field
    with a fallback chain, so an unknown key silently becomes a default. The
    batch then reports success and the artwork is quietly wrong, which is far
    harder to notice than an error.

    Aliasing is per shape because the readers differ. A polygon template reads
    ``radius`` directly, so mapping it to ``r`` there breaks a working input
    rather than fixing one.
    """
    out = dict(spec)
    shape = str(out.get("type", "")).lower()
    is_template = allowed is _BATCH_TEMPLATE_KEYS

    if shape in ("ellipse", "circle"):
        _rename(out, "radius", "r", label)
        _rename(out, "width", "rx", label, halve=True)
        _rename(out, "height", "ry", label, halve=True)
        if not is_template:
            # Only items carry a position; a template is positioned by its
            # instances or its array.
            _ellipse_to_centre(out, label)
    elif shape in ("polygon", "star"):
        # These read `radius`, `outerRadius` and `innerRadius` as they are.
        pass
    else:
        _rename(out, "width", "w", label)
        _rename(out, "height", "h", label)

    by_type = (
        _BATCH_TEMPLATE_KEYS_BY_TYPE if is_template else _BATCH_ITEM_KEYS_BY_TYPE
    )
    common = _BATCH_TEMPLATE_COMMON if is_template else _BATCH_ITEM_COMMON
    if shape in by_type and allowed in (_BATCH_ITEM_KEYS, _BATCH_TEMPLATE_KEYS):
        allowed = common | by_type[shape]

    unknown = sorted(k for k in out if k not in allowed)
    if unknown:
        from difflib import get_close_matches

        # Suggest against what a caller may legitimately type, which includes
        # the single-element spellings normalised above. Offering only the
        # post-alias names meant "hieght" matched nothing at all.
        spellings = set(allowed) | {"width", "height", "radius"}
        parts = []
        for name in unknown:
            near = get_close_matches(name, sorted(spellings), n=1, cutoff=0.7)
            parts.append(f"{name!r} (did you mean {near[0]!r}?)" if near else repr(name))
        raise ValueError(
            f"Unknown field(s) in {label}: {', '.join(parts)}. "
            f"Allowed: {', '.join(sorted(allowed))}"
        )
    return out


class _CreateBatchParams(BaseModel):
    model_config = ConfigDict(extra="forbid")
    template: Optional[Dict[str, Any]] = None
    instances: Optional[List[Dict[str, Any]]] = None
    items: Optional[List[Dict[str, Any]]] = None
    array: Optional[Dict[str, Any]] = None
    defaultStyle: Optional[Dict[str, Any]] = None
    layer: Optional[str] = None
    name: Optional[str] = None

    @model_validator(mode="after")
    def _check_nested_specs(self):
        if self.items is not None:
            self.items = [
                _normalise_batch_spec(item, _BATCH_ITEM_KEYS, f"items[{n}]")
                for n, item in enumerate(self.items)
            ]
        if self.template is not None:
            self.template = _normalise_batch_spec(
                self.template, _BATCH_TEMPLATE_KEYS, "template"
            )
        if self.instances is not None:
            self.instances = [
                _normalise_batch_spec(inst, _BATCH_INSTANCE_KEYS, f"instances[{n}]")
                for n, inst in enumerate(self.instances)
            ]
        if self.array is not None:
            self.array = _normalise_batch_spec(
                self.array, _BATCH_ARRAY_KEYS, "array"
            )
        return self

    @model_validator(mode="after")
    def _one_batch_shape(self):
        template_mode = self.template is not None and (self.instances is not None or self.array is not None)
        items_mode = self.items is not None
        if template_mode == items_mode:
            raise ValueError("Use either items, or template with instances/array")
        return self


class _ElementModifyParams(BaseModel):
    model_config = ConfigDict(extra="forbid")
    x: Optional[float] = None
    y: Optional[float] = None
    width: Optional[float] = Field(None, gt=0)
    height: Optional[float] = Field(None, gt=0)
    rotation: Optional[float] = None
    scale: Optional[float] = Field(None, gt=0)
    scaleX: Optional[float] = Field(None, gt=0)
    scaleY: Optional[float] = Field(None, gt=0)
    name: Optional[str] = None
    fill: Optional[Any] = None
    stroke: Optional[Any] = None
    opacity: Optional[float] = Field(None, ge=0, le=100)
    layer: Optional[str] = None


class _ElementReplaceParams(_CreatePilotParams):
    inheritPosition: bool = True


class _PilotOperationBase(BaseModel):
    model_config = ConfigDict(extra="forbid")

    targets: Optional[TargetSelector] = None
    id: Optional[str] = None
    comment: Optional[str] = None
    when: Optional[Dict[str, Any]] = None
    unless: Optional[Dict[str, Any]] = None


class CreatePilotOperation(_PilotOperationBase):
    task: Literal["element_create"]
    params: _CreatePilotParams


class OpacityPilotOperation(_PilotOperationBase):
    task: Literal["style_set_opacity"]
    targets: TargetSelector
    params: _OpacityPilotParams


class MeasurePilotOperation(_PilotOperationBase):
    task: Literal["measure_bounds"]
    targets: TargetSelector
    params: _NoParams = Field(default_factory=_NoParams)


class DeletePilotOperation(_PilotOperationBase):
    task: Literal["element_delete"]
    targets: TargetSelector
    params: _NoParams = Field(default_factory=_NoParams)


class CreateMultiOperation(_PilotOperationBase):
    task: Literal["element_create_multi"]
    params: _CreateMultiParams


class CreateMultiByRefOperation(_PilotOperationBase):
    task: Literal["element_create_multi_by_ref"]
    params: _CreateMultiByRefParams


class CreateBatchOperation(_PilotOperationBase):
    task: Literal["element_create_batch"]
    params: _CreateBatchParams


class ElementModifyOperation(_PilotOperationBase):
    task: Literal["element_modify"]
    targets: TargetSelector
    params: _ElementModifyParams


class ElementReplaceOperation(_PilotOperationBase):
    task: Literal["element_replace"]
    targets: TargetSelector
    params: _ElementReplaceParams


class _ContractOperation(_PilotOperationBase):
    """SSOT broad parameter validation; nested values retain handler contracts."""

    params: Dict[str, Any] = Field(default_factory=dict)

    @model_validator(mode="after")
    def validate_contract(self):
        from illustrator_mcp.schemas.contracts import validate_op_params

        result = validate_op_params(self.task, self.params)
        if not result["ok"]:
            raise ValueError("; ".join(error["message"] for error in result["errors"]))
        return self


def _batch_operation_models():
    """Derive the vocabulary from the SSOT, retaining stronger pilot models."""
    from illustrator_mcp.schemas.contracts import OP_SCHEMAS

    pilots = [CreatePilotOperation, OpacityPilotOperation, MeasurePilotOperation,
              DeletePilotOperation, CreateMultiOperation, CreateMultiByRefOperation,
              CreateBatchOperation, ElementModifyOperation, ElementReplaceOperation]
    by_name = {get_args(model.model_fields["task"].annotation)[0]: model for model in pilots}
    models = []
    for schema in OP_SCHEMAS:
        if schema.backend != "jsx":
            continue
        model = by_name.get(schema.name)
        if model is None:
            fields = {"task": (Literal[schema.name], ...)}
            if schema.requires_targets:
                fields["targets"] = (TargetSelector, ...)
            model = create_model(
                "".join(word.title() for word in schema.name.split("_")) + "Operation",
                __base__=_ContractOperation, __module__=__name__, **fields,
            )
        models.append(model)
    return tuple(models)


# Retain the old import name for consumers; it now describes every JSX op.
PilotOperation = Annotated[Union[_batch_operation_models()], Field(discriminator="task")]


class StructuredPilotBatch(BaseModel):
    """Versioned batch contract for the full JSX operation vocabulary."""
    model_config = ConfigDict(extra="forbid")

    version: Literal["1.0"] = "1.0"
    operations: List[PilotOperation] = Field(..., min_length=1)
    mode: Literal["apply", "validate"] = "apply"
    stopOnError: bool = False
    atomic: bool = Field(default=False, description=(
        "All or nothing. If any operation fails, the document is restored to its state before the batch "
        "(one verified undo) and the result reports recovery.status. Implies stopOnError. Refused before "
        "dispatch when an operation has no verified recovery; see recovery in illustrator://ops/{name}."))
    options: Optional[TaskOptions] = Field(default=None, description="Additional Task Protocol options retained during migration. mode and stopOnError must agree with explicitly supplied top-level values.")


class ExecuteTaskInput(ToolInputBase):
    """Input for executing a structured task (Task Protocol v2.1)."""
    model_config = ConfigDict(extra="forbid")

    detail: Literal["compact", "summary", "full"] = Field(
        "compact", description="Result detail. compact (default): per-operation outcomes, requested data, effect IDs, warnings and errors. full: the complete report with tokens, integrity, journal and diagnostics, also retrievable with illustrator_job_status while the job is retained. summary: legacy projection of the full report."
    )

    @model_validator(mode="before")
    @classmethod
    def bound_request(cls, value):
        _check_request_limits(value)
        return value

    payload: Optional[TaskPayload] = Field(
        default=None,
        description=(
            "Internal: the Task Protocol form a batch is converted to before "
            "dispatch. Not accepted as input since 4.0.0; use batch."
        ),
    )
    batch: Optional[StructuredPilotBatch] = Field(
        default=None,
        description=(
            "Preferred route for all 48 JSX operations "
            "listed in the tool description. Operations are discriminated by "
            "task and validated before any host call. Provide exactly one of "
            "batch or payload."
        ),
    )
    job_id: Optional[str] = Field(
        default=None,
        alias="jobId",
        pattern=JOB_ID_PATTERN,
        description=(
            "Optional stable logical-job ID. Reusing it with the same request "
            "returns the retained outcome without replay; different content "
            "under the same ID is rejected. The generated ID is returned when omitted."
        ),
    )

    includes: List[str] = Field(
        default_factory=list,
        description="Additional library includes (e.g. ['ops_core', 'ops_element']). polyfills is always included."
    )

    # The callback pipeline (collect_fn, compute_fn, apply_fn) and the
    # ``payload`` input were removed from the public interface in 4.0.0, and
    # the code behind them in Q4 of the 2026-11-13 plan. The three callback
    # fields are kept only so the registered boundary (public_surface) can
    # name them in its E_REMOVED_IN_4_0 refusal; nothing reads them. ``payload``
    # is also the internal form a batch is converted to before dispatch.
    collect_fn: Optional[str] = Field(default=None, description="Removed in 4.0.0 and refused.")
    compute_fn: Optional[str] = Field(default=None, description="Removed in 4.0.0 and refused.")
    apply_fn: Optional[str] = Field(default=None, description="Removed in 4.0.0 and refused.")

    def uses_removed_route(self) -> bool:
        """True when the caller sent a removed input instead of a batch."""
        return self.batch is None or bool(
            self.model_fields_set & {"collect_fn", "compute_fn", "apply_fn"})

    @model_validator(mode="after")
    def _check_fn_consistency(self):
        self.clip_box = CaptureOptions(clip_box=self.clip_box).clip_box
        if self.batch is None:
            if self.payload is None:
                raise ValueError("Provide exactly one of payload or batch")
            # A payload-only request is still statically validated, through the
            # same validator a batch uses, so an invalid one is reported as
            # before. It is then refused by the registered boundary and by the
            # handler, and never dispatched.
            if not self.model_fields_set & {"collect_fn", "compute_fn", "apply_fn"}:
                self.payload = _normalize_operation_payload(self.payload, typed=False)
            return self
        if self.payload is not None and "payload" in self.model_fields_set:
            raise ValueError("Provide exactly one of payload or batch")
        if self.model_fields_set & {"collect_fn", "compute_fn", "apply_fn"}:
            raise ValueError("batch uses the structured executor; custom functions are not allowed")
        if self.batch is not None:
            options = self.batch.options.model_copy(deep=True) if self.batch.options else TaskOptions(kind="creation")
            for key in ("mode", "stopOnError"):
                if self.batch.options and key in self.batch.model_fields_set and getattr(options, key) != getattr(self.batch, key):
                    raise ValueError(f"batch.{key} conflicts with batch.options.{key}")
                if key in self.batch.model_fields_set or self.batch.options is None:
                    setattr(options, key, getattr(self.batch, key))
            if self.batch.atomic:
                from illustrator_mcp.schemas.contracts import atomic_blockers
                blockers = atomic_blockers(
                    [op.model_dump(mode="json", exclude_none=True) for op in self.batch.operations])
                if blockers:
                    raise ValueError(
                        "batch.atomic refused before dispatch; these operations have no verified recovery: "
                        + ", ".join(f"operations[{b['index']}] {b['task']}" for b in blockers)
                        + ". Remove atomic, or move them to a separate batch.")
                options.atomic = True
                options.stopOnError = True
            self.payload = TaskPayload(
                task="structured_pilot_v1",
                params={
                    "ops": [
                        op.model_dump(mode="json", exclude_none=True)
                        for op in self.batch.operations
                    ]
                },
                options=options,
            )
        self.payload = _normalize_operation_payload(self.payload, typed=True)
        return self

    return_preview: Optional[bool] = Field(
        default=None,
        description="Request a visual preview. Leave unset to use VLM QA cadence."
    )
    preview_mode: Literal["artboard", "annotated"] = Field(
        default="annotated",
        description="'artboard': raw preview. 'annotated': numbered bounding boxes + annotation map."
    )
    final_step: bool = Field(
        default=False,
        description="Force annotated preview on last SOC task, regardless of cadence. Does NOT override dryRun."
    )

    clip_box: Optional[List[float]] = Field(
        default=None,
        description=(
            "Optional high-resolution crop region: [xmin, ymin, xmax, ymax] in "
            "screen-space Y-down points.  See illustrator_execute_script for details."
        ),
    )


# ── Level 3/4 preprocessing helper ──────────────────────────────

def _preprocess_element_create(payload_data: dict) -> None:
    """Preprocess polar handles and mirror modifiers (mutates in-place).

    Pipeline order:
      1. Validate guards (type, mutual exclusion)
      2. If 'handles': resolve polar/relative → absolute triplets
      3. If 'mirror': mirror resolved points (including handles) + dedup seam
      4. Strip preprocess-only keys (handles, mirror, mirrorOrigin)
    """
    params = payload_data.get("params", {})

    if params.get("handles") or params.get("mirror"):
        pending = [params.get(key) for key in ("type", "points", "handles", "mirror", "mirrorOrigin")]
        while pending:
            value = pending.pop()
            if _is_field(value):
                raise ValueError("Path handles/mirror preprocessing requires static values; resolve field values first")
            if isinstance(value, dict):
                pending.extend(value.values())
            elif isinstance(value, list):
                pending.extend(value)

    # Guard: only for path type with points
    ptype = params.get("type")
    if ptype != "path":
        # Clean up orphan preprocess keys on non-path types
        params.pop("handles", None)
        params.pop("mirror", None)
        params.pop("mirrorOrigin", None)
        return
    if "points" not in params:
        return

    # Mutual exclusion: handles + smooth
    if params.get("handles") and params.get("smooth"):
        raise ValueError(
            "handles and smooth are mutually exclusive. "
            "Use handles for explicit Bézier control, or smooth for auto Catmull-Rom."
        )

    # Orphan mirrorOrigin without mirror
    if params.get("mirrorOrigin") is not None and not params.get("mirror"):
        params.pop("mirrorOrigin", None)

    from illustrator_mcp.curves import resolve_polar_handles, mirror_points

    # Step 1: Resolve polar/relative handles → absolute triplets
    if params.get("handles"):
        params["points"] = resolve_polar_handles(params["points"], params["handles"])
        del params["handles"]

    # Step 2: Mirror resolved points (including handles) + dedup seam
    if params.get("mirror"):
        params["points"] = mirror_points(
            params["points"], params["mirror"], params.get("mirrorOrigin")
        )
        params["closed"] = True  # mirrored paths are always closed
        del params["mirror"]
        params.pop("mirrorOrigin", None)


# Bounds are whole-request limits, not per-op allowances. Array creation's
# existing host cap is 10,000; explicit geometry is also bounded before mirror
# expansion. Referenced stash contents and dynamic fields remain runtime data.
MAX_REQUEST_OPERATIONS = 1000
MAX_REQUEST_ITEMS = 10000
MAX_REQUEST_POINTS = 100000
MAX_REQUEST_DEPTH = 32


def _check_request_limits(value):
    import math

    stack = [(value, 0)]
    nodes = 0
    while stack:
        current, depth = stack.pop()
        nodes += 1
        if depth > MAX_REQUEST_DEPTH or nodes > 1_000_000:
            raise ValueError("Request exceeds depth 32 or 1000000 JSON-value limit")
        if isinstance(current, float) and not math.isfinite(current):
            raise ValueError("Request numbers must be finite")
        if isinstance(current, dict):
            stack.extend((v, depth + 1) for v in current.values())
        elif isinstance(current, (list, tuple)):
            if len(current) > MAX_REQUEST_POINTS:
                raise ValueError("Request array exceeds 100000 entries")
            stack.extend((v, depth + 1) for v in current)


def _validate_guard(guard, label):
    if not isinstance(guard, dict) or not isinstance(guard.get("property"), str) or not guard["property"]:
        raise ValueError(f"{label}: guard requires a property string")
    allowed_properties = {"width", "height", "left", "top", "opacity", "name", "locked", "typename"}
    if guard["property"] not in allowed_properties:
        raise ValueError(f"{label}: unknown guard property; allowed: {', '.join(sorted(allowed_properties))}")
    comparators = set(guard) - {"property"}
    if len(comparators) != 1 or not comparators <= {"eq", "neq", "gt", "gte", "lt", "lte", "contains", "matches"}:
        raise ValueError(f"{label}: guard requires exactly one comparator: eq,neq,gt,gte,lt,lte,contains,matches")
    comparator = next(iter(comparators))
    expected = guard[comparator]
    if comparator in {"gt", "gte", "lt", "lte"} and (isinstance(expected, bool) or not isinstance(expected, (int, float))):
        raise ValueError(f"{label}.{comparator}: expected number")
    if comparator in {"matches", "contains"} and not isinstance(expected, str):
        raise ValueError(f"{label}.{comparator}: expected string")
    if comparator in {"matches", "contains"} and guard["property"] not in {"name", "typename"}:
        raise ValueError(f"{label}.{comparator}: requires a string property")
    if comparator == "matches":
        import re
        try:
            re.compile(expected)
        except re.error as exc:
            raise ValueError(f"{label}.matches: invalid regular expression: {exc}") from exc


def _point_count(points, label):
    def pair(p):
        return isinstance(p, list) and len(p) == 2 and all(
            _is_field(n) or (isinstance(n, (int, float)) and not isinstance(n, bool)) for n in p)

    if not isinstance(points, list) or len(points) < 2:
        raise ValueError(f"{label}: expected at least two points")
    for point in points:
        valid = pair(point)
        if isinstance(point, list) and len(point) == 3:
            valid = all(pair(p) for p in point)
        elif isinstance(point, dict):
            valid = (set(point) <= {"anchor", "left", "right"} and pair(point.get("anchor"))
                     and all(pair(point[k]) for k in ("left", "right") if k in point))
        if not valid:
            raise ValueError(f"{label}: expected XY pairs, handle triplets, or anchor/left/right point objects")
    return len(points)


def _is_field(value):
    return isinstance(value, dict) and isinstance(value.get("$field"), str)


def _generated_vertex_count(spec, label):
    """Count polygon/star anchors using the factory's defaults and star alias."""
    shape = spec.get("type")
    if shape == "polygon":
        value, field, multiplier = spec.get("sides") or 6, "sides", 1
    elif shape == "star":
        value, field, multiplier = spec.get("numPoints") or spec.get("points") or 5, "numPoints/points", 2
    else:
        return 0
    if _is_field(value):
        return 0  # Dynamic values remain runtime data.
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value < 1 or value % 1:
        raise ValueError(f"{label}.{field}: expected a positive integer vertex count")
    return int(value) * multiplier


def _normalize_operation_payload(payload, *, typed=False):
    """Copy, validate and lower an entire SOC request once, before dispatch."""
    from copy import deepcopy
    from illustrator_mcp.schemas.contracts import validate_op_params

    data = payload.model_dump(mode="json", exclude_none=True)
    _check_request_limits(data)
    explicit = "ops" in data["params"] and data["task"] != "compound"
    operations = data["params"]["ops"] if explicit else [
        {"task": data["task"], "params": data["params"], **({"targets": data["targets"]} if "targets" in data else {})}
    ]
    operations = deepcopy(operations)
    counts = {"ops": 0, "items": 0, "points": 0}
    preprocess = []

    def geometry_count(geometry, label):
        import math

        def ir_pair(point, field):
            # IR anchors are XY arrays, not the legacy raw-point objects or
            # handle triplets accepted by _point_count. Extra coordinates are
            # ignored by the host validator. Scalar fields resolve at runtime.
            if not isinstance(point, list) or len(point) < 2 or any(
                not _is_field(value) and (
                    isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value)
                ) for value in point[:2]
            ):
                raise ValueError(f"{field}: expected [finite number, finite number] IR coordinates")

        if _is_field(geometry):
            return 0, 0  # Runtime geometry cannot be expanded or counted here.
        if not isinstance(geometry, dict) or geometry.get("ir") not in ("path", "multi"):
            raise ValueError(f"{label}: expected path or multi geometry IR")
        if type(geometry.get("v", 1)) not in (int, float) or geometry.get("v", 1) != 1:
            raise ValueError(f"{label}: unsupported geometry IR version")
        if geometry["ir"] == "multi":
            paths = geometry.get("paths")
            if not isinstance(paths, list) or not paths:
                raise ValueError(f"{label}: multi geometry requires nonempty paths")
            result = [geometry_count(path, f"{label}.paths[{i}]") for i, path in enumerate(paths)]
            return sum(n for n, _ in result), sum(n for _, n in result)
        points = geometry.get("points")
        if not isinstance(points, list) or len(points) < 2:
            raise ValueError(f"{label}.points: expected at least two IR points")
        count = len(points)
        for i, point in enumerate(points):
            ir_pair(point, f"{label}.points[{i}]")
        if "closed" in geometry and not _is_field(geometry["closed"]) and type(geometry["closed"]) is not bool:
            raise ValueError(f"{label}.closed: expected boolean")
        if geometry.get("kind", "polyline") not in ("polyline", "bezier"):
            raise ValueError(f"{label}: unsupported geometry kind")
        if geometry.get("kind") == "bezier":
            handles = geometry.get("handles")
            if not isinstance(handles, list) or len(handles) != count:
                raise ValueError(f"{label}: Bezier handles must parallel points")
            for i, handle in enumerate(handles):
                if not isinstance(handle, dict) or not {"in", "out"} <= handle.keys():
                    raise ValueError(f"{label}: Bezier handle requires in and out")
                for key in ("in", "out"):
                    if handle[key] is not None:
                        ir_pair(handle[key], f"{label}.handles[{i}].{key}")
            if geometry.get("handleSpace", "absolute") != "absolute":
                raise ValueError(f"{label}.handleSpace: v1 requires 'absolute'")
            if geometry.get("closed") is True:
                if count < 3:
                    raise ValueError(f"{label}.points: closed bezier requires at least three points")
                if not any(_is_field(v) for point in (points[0], points[-1]) for v in point[:2]) and all(
                    abs(points[0][axis] - points[-1][axis]) < 1e-10 for axis in (0, 1)
                ):
                    raise ValueError(f"{label}.points: closed bezier must not duplicate first/last anchor")
        return 1, count

    def visit(ops, nested=False):
        if not isinstance(ops, list) or not ops:
            raise ValueError("ops must be a nonempty array")
        counts["ops"] += len(ops)
        if counts["ops"] > MAX_REQUEST_OPERATIONS:
            raise ValueError("Request exceeds 1000 total operations")
        for index, op in enumerate(ops):
            label = f"{'compound.' if nested else ''}ops[{index}]"
            if not isinstance(op, dict) or not isinstance(op.get("task"), str):
                raise ValueError(f"{label}: expected operation object with task string")
            unknown = set(op) - {"task", "params", "targets", "id", "comment", "when", "unless"}
            if unknown:
                raise ValueError(f"{label}: unknown operation fields {sorted(unknown)}")
            task = op["task"]
            result = validate_op_params(task, op.get("params"))
            if not result["ok"]:
                raise ValueError(label + ": " + "; ".join(e["message"] for e in result["errors"]))
            params = op.setdefault("params", {})
            if params is None:
                params = op["params"] = {}
            if params.get("geometry") is not None:
                required_ir = "multi" if task == "element_create_multi" else (
                    "path" if task == "element_create" and params.get("type") in ("path", "polyline") else None
                )
                if required_ir and not _is_field(params["geometry"]) and (
                    not isinstance(params["geometry"], dict) or params["geometry"].get("ir") != required_ir
                ):
                    raise ValueError(f"{label}: {task}.geometry requires ir:'{required_ir}'")
                nitems, npoints = geometry_count(params["geometry"], f"{label}.{task}.geometry")
                counts["points"] += npoints
                if task == "element_create_multi":
                    counts["items"] += nitems
            for guard in ("when", "unless"):
                if guard in op:
                    _validate_guard(op[guard], label + "." + guard)
            for field in ("id", "comment"):
                if field in op and not isinstance(op[field], str):
                    raise ValueError(f"{label}.{field}: expected string")
            if op.get("targets") is not None:
                op["targets"] = TargetSelector.model_validate(op["targets"]).model_dump(mode="json", exclude_none=True)
                has_prev = any(token in json.dumps(op["targets"]) for token in ('"$prev"', '"$prevAll"'))
                target = op["targets"]["target"]
                if has_prev and (not nested or target["type"] != "id"):
                    raise ValueError(f"{label}: $prev/$prevAll require direct ID targets in compound sub-operations")
                if target["type"] == "id" and any(v.startswith("$") and v not in {"$prev", "$prevAll"} for v in target["ids"]):
                    raise ValueError(f"{label}: unknown previous-result token")
            if task == "compound":
                if nested:
                    raise ValueError(f"{label}: compound operations cannot be nested")
                if params.get("atomic"):
                    raise ValueError(f"{label}: compound atomic recovery is not supported")
                visit(params.get("ops"), True)
            if task == "element_create_batch":
                if not typed or nested:
                    params = op["params"] = _CreateBatchParams.model_validate(params).model_dump(exclude_none=True)
                template = params.get("template")
                items = params.get("items")
                instances = params.get("instances")
                array = params.get("array")
                if instances is not None and array is not None:
                    raise ValueError(f"{label}: instances and array are mutually exclusive")
                count = len(items) if items is not None else len(instances) if instances is not None else (array or {}).get("count")
                if _is_field(count):
                    count = 0  # Runtime array count remains subject to host cap.
                elif isinstance(count, bool) or not isinstance(count, int) or count < 0:
                    raise ValueError(f"{label}: array.count must be a nonnegative integer")
                if count == 0 and array is None:
                    raise ValueError(f"{label}: items/instances must be nonempty (array.count=0 is supported)")
                if array is not None and "cols" in array and not _is_field(array["cols"]) and (type(array["cols"]) is not int or array["cols"] < 1):
                    raise ValueError(f"{label}: array.cols must be a positive integer")
                counts["items"] += count
                for spec in ([template] if template is not None else items or []):
                    shape = spec.get("type")
                    supported = _BATCH_TEMPLATE_KEYS_BY_TYPE if template is not None else _BATCH_ITEM_KEYS_BY_TYPE
                    if not _is_field(shape) and shape not in supported:
                        raise ValueError(f"{label}: unsupported {'template' if template else 'item'} type {shape!r}")
                    for key in {"x", "y", "cx", "cy", "w", "h", "r", "rx", "ry", "radius", "sides", "numPoints", "outerRadius", "innerRadius", "opacity"} & spec.keys():
                        value = spec[key]
                        if not _is_field(value) and (isinstance(value, bool) or not isinstance(value, (int, float))):
                            raise ValueError(f"{label}.{key}: expected number")
                    if isinstance(shape, str) and shape in {"path", "polyline", "line"}:
                        counts["points"] += _point_count(spec.get("points"), label) * (count if template is not None else 1)
                    counts["points"] += _generated_vertex_count(spec, label) * (count if template is not None else 1)
                for inst in instances or []:
                    for key in ("x", "y", "scale", "opacity"):
                        if key in inst and not _is_field(inst[key]) and (isinstance(inst[key], bool) or not isinstance(inst[key], (int, float))):
                            raise ValueError(f"{label}.instances.{key}: expected number")
                for key, value in (array or {}).items():
                    if not _is_field(value) and (isinstance(value, bool) or not isinstance(value, (int, float))):
                        raise ValueError(f"{label}.array.{key}: expected number")
            elif task in {"element_create", "element_replace"}:
                counts["items"] += 1
                counts["points"] += _generated_vertex_count(params, label)
                if isinstance(params.get("type"), str) and params["type"] in {"path", "polyline", "line"} and "points" in params and not _is_field(params["points"]):
                    count = _point_count(params["points"], label)
                    counts["points"] += count * (2 if params.get("mirror") else 1)
                if counts["points"] > MAX_REQUEST_POINTS:
                    raise ValueError("Request exceeds 100000 expanded geometry points")
                preprocess.append(op)
            if counts["items"] > MAX_REQUEST_ITEMS or counts["points"] > MAX_REQUEST_POINTS:
                raise ValueError("Request exceeds 10000 expanded items or 100000 expanded geometry points")

    visit(operations)
    # All budgets and static branches are checked before the first expansion.
    for op in preprocess:
        _preprocess_element_create(op)
    if explicit:
        data["params"]["ops"] = operations
    else:
        data["params"] = operations[0]["params"]
        if "targets" in operations[0]:
            data["targets"] = operations[0]["targets"]
    return TaskPayload.model_validate(data)


class JobStatusInput(ToolInputBase):
    """Input for retained logical-job reconciliation."""

    detail: Literal["compact", "summary", "full"] = Field("compact", description="compact (default): job facts and the compact form of its result. full: the complete retained result and evidence. summary: job facts without the result.")

    finalize_export: bool = Field(default=False, description="Explicitly verify/restore/delete files owned by this retained export job after known completion. Default status inspection never changes files. Never replays an export; ownership is lost on process restart.")
    acknowledge_unknown: Optional[str] = Field(default=None, min_length=1, max_length=2000,
        description="Explicit reason for acknowledging a retained unknown outcome after execution has ended. Records evidence locally; never cancels, releases a fence, replays work or changes export files. Cannot be combined with finalize_export.")
    wait_seconds: float = Field(default=0, ge=0, le=20,
        description="Wait up to this many seconds (0-20) for a queued, running or host-awaiting job to leave that state, then report it; returns as soon as it does. 0 (default) reports at once. Reads only local records while waiting; never dispatches to Illustrator.")

    @model_validator(mode="after")
    def _validate_acknowledgement(self):
        if self.wait_seconds and (self.finalize_export or self.acknowledge_unknown is not None):
            raise ValueError("wait_seconds applies to inspection only, not to finalize_export or acknowledge_unknown")
        if self.acknowledge_unknown is not None:
            if not self.acknowledge_unknown.strip():
                raise ValueError("acknowledge_unknown requires a nonblank reason")
            if self.finalize_export:
                raise ValueError("acknowledge_unknown and finalize_export must be separate requests")
        return self

    job_id: str = Field(
        ...,
        alias="jobId",
        pattern=JOB_ID_PATTERN,
        description="Retained logical job ID returned by a mutation or connection-status blocking report.",
    )


class _BooleanSelector(TargetSelector):
    """A selector with one exact match. Use the canonical {target: {...}} form."""

    @classmethod
    def __get_pydantic_json_schema__(cls, core_schema, handler):
        # Preserve shared validation; publish the canonical wrapped form.
        # Flattening recursive variants during union/list reuse encounters
        # incomplete Pydantic definitions, before refs have been registered.
        return handler(core_schema)


class PathBooleanInput(MutationInputBase):
    """Input for path boolean operations via Python Clipper engine."""
    operation: Literal["subtract", "unite", "intersect", "xor"] = Field(
        ..., description="Boolean operation type"
    )
    subject: Union[str, _BooleanSelector] = Field(
        ..., description="Subject MCP ID or selector resolving exactly one PathItem/CompoundPathItem."
    )
    clip: Union[str, _BooleanSelector, List[Union[str, _BooleanSelector]]] = Field(
        ..., description="One clip operand or an ordered list of 1–100 clips. Each MCP ID or selector must resolve exactly one distinct path; handle selectors support untagged artwork."
    )
    # T05: a non-positive, NaN, or infinite tolerance makes the adaptive
    # subdivision termination test unsatisfiable — the engine would subdivide
    # without bound.  Constrain it here so it is rejected during input
    # validation, before any Illustrator call.
    flatten_tolerance: float = Field(
        default=0.5,
        gt=0.0,
        le=100.0,
        allow_inf_nan=False,
        description=(
            "Bézier flatten precision in points (default 0.5pt). "
            "Must be > 0 and finite; larger values flatten more coarsely."
        ),
    )
    max_segments: int = Field(
        default=500,
        gt=0,
        le=100_000,
        description="Max polyline segments per curve (safety cap)"
    )
    delete_originals: bool = Field(
        default=True,
        description="Remove input paths after successful boolean"
    )
    style: str = Field(
        default="subject",
        description="Style transfer: 'subject' (copy from subject), 'none' (no fill/stroke)"
    )
    layer: Optional[str] = Field(
        default=None,
        description="Target layer for result path"
    )
    name: Optional[str] = Field(
        default=None,
        description="Name for result item(s)"
    )

    @model_validator(mode="after")
    def _operand_bounds(self):
        clips = self.clip if isinstance(self.clip, list) else [self.clip]
        if not clips or len(clips) > 100:
            raise ValueError("Boolean requires between 1 and 100 clip operands")
        if any(isinstance(v, str) and not v.strip() for v in [self.subject, *clips]):
            raise ValueError("Boolean MCP IDs must not be empty")
        return self


# P6: structured-task job intent is registered with the execution layer by
# tools.migration. Importing it here means the registration exists wherever an
# ExecuteTaskInput can be constructed.
from illustrator_mcp.tools import migration as _migration  # noqa: E402,F401

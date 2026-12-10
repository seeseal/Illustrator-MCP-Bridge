"""Agent profiles: how an operation's input model is shown to an agent (I6, 2026-11-18).

A profile is declared beside the operation's input model, in its tool module, and held by the
registry (``operations.operation(..., profile=...)``). It says which fields are published and with
what one-line description, which flat fields were folded into a group object, which arguments were
removed in 4.0.0, and any edit only that operation needs. One generic publisher applies it, so the
listing is derived from the model the server validates with: a published field that the model
lacks fails at publication, and tests check every profile against its model.

This module is front-neutral: nothing here imports MCP. The MCP listing (``public_surface``) and
the dispatcher (``dispatch``) both read it; the SDK and HTTP fronts validate against the input
models directly and get the same removed-argument refusal through ``dispatch``.
"""
from __future__ import annotations

import copy
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, Mapping, Optional, Tuple


@dataclass(frozen=True)
class AgentProfile:
    #: Published fields, in order, each with its description (None keeps the model's). None
    #: publishes every field of the model.
    published: Optional[Mapping[str, Optional[str]]] = None
    #: Group object -> the flat fields it replaced (they are no longer published and are refused).
    groups: Mapping[str, Tuple[str, ...]] = field(default_factory=dict)
    group_descriptions: Mapping[str, str] = field(default_factory=dict)
    #: Field removed in 4.0.0 -> what to use instead. Not published, refused when given.
    removed: Mapping[str, str] = field(default_factory=dict)
    #: Removed field -> a field whose presence means the server filled the removed one itself.
    removed_unless: Mapping[str, str] = field(default_factory=dict)
    #: (field, nested field) removed in 4.0.0 -> the refusal message.
    removed_nested: Mapping[Tuple[str, str], str] = field(default_factory=dict)
    #: ``$defs`` model name -> {field: description} for nested published models.
    nested_descriptions: Mapping[str, Mapping[str, str]] = field(default_factory=dict)
    #: Further edits only this operation needs: ``refine(schema, mode)``, in place.
    refine: Optional[Callable[[Dict[str, Any], str], None]] = None
    #: Publish ``anyOf [X, null]`` with a null default as X (the model still accepts null).
    drop_null_branches: bool = False

    def fields(self) -> set:
        """Every model field this profile names (for the drift test)."""
        named = set(self.published or {}) | set(self.removed) | set(self.groups)
        for names in self.groups.values():
            named |= set(names)
        named |= {outer for outer, _ in self.removed_nested}
        return named


def profile_of(name: str) -> Optional[AgentProfile]:
    from illustrator_mcp import operations
    op = operations.get(name)
    if op is None:
        operations.load()
        op = operations.get(name)
    return op.profile if op is not None else None


# ── publishing ─────────────────────────────────────────────────────────
#: The loosely typed selector the compact form shows wherever a tool takes one.
COMPACT_SELECTOR = {
    "type": "object",
    "description": (
        "Target selector. One of {type:'id',ids:[...]}, {type:'selection'}, {type:'layer',layer}, "
        "{type:'all',recursive?}, {type:'query',itemType?,pattern?,contents?,layer?}, "
        "{type:'handle',handles:[...]}, {type:'spatial',within?|outside?|nearTo?}, {type:'grid',cell}, "
        "{type:'compound',anyOf:[...]}. Optional on any: orderBy, exclude, expect:{count}, maxScan."),
    "properties": {"type": {"enum": ["id", "selection", "layer", "all", "query", "handle", "spatial", "grid", "compound"]}},
    "required": ["type"],
    "additionalProperties": True,
}


def main_model(schema: Dict[str, Any]) -> Dict[str, Any]:
    """The input model's definition inside a tool schema of the form ``{params: {$ref}}``."""
    return schema["$defs"][schema["properties"]["params"]["$ref"].rsplit("/", 1)[1]]


def apply_profile(schema: Dict[str, Any], profile: AgentProfile, mode: str) -> Dict[str, Any]:
    """The schema as the profile publishes it (``schema`` is a copy the caller owns)."""
    model = main_model(schema)
    for name in profile.removed:
        model["properties"].pop(name, None)
    for group, names in profile.groups.items():
        for name in names:
            model["properties"].pop(name, None)
        # The group itself is a declared field of the input model, so its definition is
        # already in $defs; only the description is set here.
        model["properties"][group] = {**model["properties"][group],
                                      "description": profile.group_descriptions[group]}
    if profile.published is not None:
        properties = model["properties"]
        missing = [name for name in profile.published if name not in properties]
        if missing:
            raise RuntimeError(f"published parameters missing from the model: {missing}")
        published = {}
        for name, description in profile.published.items():
            prop = dict(properties[name])
            if description is not None:
                prop["description"] = description
            published[name] = prop
        model["properties"] = published
    for definition, descriptions in profile.nested_descriptions.items():
        nested = schema.get("$defs", {}).get(definition, {}).get("properties", {})
        for name, description in descriptions.items():
            if name in nested:
                nested[name] = {**nested[name], "description": description}
    if profile.refine is not None:
        profile.refine(schema, mode)
    return without_null_branches(schema) if profile.drop_null_branches else schema


def project(name: str, parameters: Dict[str, Any], mode: str) -> Dict[str, Any]:
    """The published input schema of operation ``name`` (``compact`` or ``typed`` mode)."""
    schema = copy.deepcopy(parameters)
    profile = profile_of(name)
    if profile is not None:
        schema = apply_profile(schema, profile, mode)
    if mode == "compact":
        # The same loosely typed selector wherever a tool takes one.
        for selector in ("TargetSelector", "_BooleanSelector"):
            if selector in schema.get("$defs", {}):
                schema["$defs"][selector] = copy.deepcopy(COMPACT_SELECTOR)
    return prune_definitions(strip_titles(schema))


def strip_titles(node: Any) -> Any:
    """Remove generated ``title`` annotations; they repeat the property name."""
    if isinstance(node, dict):
        return {key: strip_titles(value) for key, value in node.items()
                if not (key == "title" and isinstance(value, str))}
    if isinstance(node, list):
        return [strip_titles(item) for item in node]
    return node


def _references(node: Any, found: set) -> None:
    if isinstance(node, dict):
        ref = node.get("$ref")
        if isinstance(ref, str) and ref.startswith("#/$defs/"):
            found.add(ref[len("#/$defs/"):])
        mapping = (node.get("discriminator") or {}).get("mapping") if isinstance(node.get("discriminator"), dict) else None
        for target in (mapping or {}).values():
            if isinstance(target, str) and target.startswith("#/$defs/"):
                found.add(target[len("#/$defs/"):])
        for value in node.values():
            _references(value, found)
    elif isinstance(node, list):
        for item in node:
            _references(item, found)


def prune_definitions(schema: Dict[str, Any]) -> Dict[str, Any]:
    """Drop ``$defs`` entries nothing refers to any more."""
    definitions = schema.get("$defs")
    if not isinstance(definitions, dict):
        return schema
    reachable: set = set()
    _references({key: value for key, value in schema.items() if key != "$defs"}, reachable)
    pending = list(reachable)
    while pending:
        name = pending.pop()
        inner: set = set()
        _references(definitions.get(name), inner)
        for other in inner - reachable:
            reachable.add(other)
            pending.append(other)
    schema["$defs"] = {name: value for name, value in definitions.items() if name in reachable}
    return schema


def without_null_branches(node: Any) -> Any:
    """``{"anyOf": [X, {"type": "null"}], "default": null}`` published as X.

    Leaving a property out of ``required`` already says it is optional; the null branch repeats
    it. The server's validation is the input model and is unchanged: an explicit null is still
    accepted. Published form only.
    """
    if isinstance(node, list):
        return [without_null_branches(item) for item in node]
    if not isinstance(node, dict):
        return node
    node = {key: without_null_branches(value) for key, value in node.items()}
    branches = node.get("anyOf")
    if (isinstance(branches, list) and len(branches) == 2 and {"type": "null"} in branches
            and node.get("default", None) is None):
        other = next(branch for branch in branches if branch != {"type": "null"})
        rest = {key: value for key, value in node.items() if key not in ("anyOf", "default")}
        if "$ref" in other:
            return {**rest, "allOf": [other]} if rest else other
        return {**other, **rest}
    return node


# ── refusing removed arguments (every front, through dispatch or the MCP boundary) ──
def removed_argument_error(name: str, params: Any) -> Optional[str]:
    """Why this call uses an argument its profile marks removed in 4.0.0, or None."""
    profile = profile_of(name)
    if profile is None:
        return None
    fields = getattr(params, "model_fields_set", set())
    for field_name, replacement in profile.removed.items():
        exempt = profile.removed_unless.get(field_name)
        if field_name in fields and not (exempt and exempt in fields):
            return f"'{field_name}' was removed in 4.0.0. {replacement}"
    for (outer, inner), message in profile.removed_nested.items():
        value = getattr(params, outer, None)
        if value is not None and inner in getattr(value, "model_fields_set", set()):
            return message
    for group, names in profile.groups.items():
        grouped = getattr(getattr(params, group, None), "model_fields_set", set())
        flat = [field_name for field_name in names if field_name in fields and field_name not in grouped]
        if flat:
            return (f"{', '.join(repr(f) for f in flat)} moved into the '{group}' object in 4.0.0, "
                    f"for example {{\"{group}\": {{\"{flat[0]}\": ...}}}}.")
    return None

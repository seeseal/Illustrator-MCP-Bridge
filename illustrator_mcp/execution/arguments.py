"""Argument checks before dispatch, the same for every front (I2, MCP interface plan 2026-11-16).

Before this, the MCP front let FastMCP validate: unknown keys were silently dropped on 13 of 14
tools (a misspelt ``readonly`` turned a read into a mutation), and a validation failure reached
the agent as raw Pydantic text with a documentation link. The HTTP front refused unknown keys
with ``E_INVALID_PARAMS``. Now every front runs :func:`check`:

* ``params`` sent as a JSON string that decodes to an object is accepted, with a warning
  (agents did this in recorded runs and lost a call each time);
* an unknown key, at the outer level, in ``params`` or in a nested option group, is refused
  with the valid names and the closest match (``ARGUMENT_STRICTNESS=warn`` drops it and warns
  instead, for one release);
* a validation failure is refused as ``E_INVALID_PARAMS`` with one short line per problem.

Nothing is dispatched on a refusal.
"""
from __future__ import annotations

import difflib
import json
import typing
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

from pydantic import BaseModel, ValidationError


#: Arguments whose loss changes what a call does to the document, which document it acts on,
#: or how an unresolved job is handled. A key that is, or closely resembles, one of these is
#: refused even under ARGUMENT_STRICTNESS=warn: dropping a misspelt ``read_only`` would run a
#: script as a mutation.
SAFETY_SENSITIVE = frozenset({
    "read_only", "expected_document_token", "target_document_token", "jobId", "job_id",
    "timeout", "max_ops", "max_ms", "safety", "auto_assign_ids", "acknowledge_unknown",
    "finalize_export", "action", "final_step",
})


def _normal(name: str) -> str:
    return "".join(ch for ch in str(name).lower() if ch.isalnum())


_SAFETY_NORMAL = {_normal(name) for name in SAFETY_SENSITIVE}


def is_safety_sensitive(entry: Dict[str, Any]) -> bool:
    """Whether an unknown key is, or resembles, an argument that changes execution semantics."""
    if entry.get("closest") in SAFETY_SENSITIVE or _normal(entry["key"]) in _SAFETY_NORMAL:
        return True
    close = difflib.get_close_matches(_normal(entry["key"]), list(_SAFETY_NORMAL), n=1, cutoff=0.75)
    return bool(close)


@dataclass
class Checked:
    arguments: Optional[Dict[str, Any]]
    refusal: Optional[Dict[str, Any]] = None
    warnings: List[str] = field(default_factory=list)


def _models_in(annotation: Any) -> List[type]:
    """The BaseModel classes an annotation can hold (directly, Optional, or as list items)."""
    found = []
    if isinstance(annotation, type) and issubclass(annotation, BaseModel):
        return [annotation]
    for arg in typing.get_args(annotation):
        found.extend(_models_in(arg))
    return found


def _names(model: type) -> List[str]:
    names = []
    for name, info in model.model_fields.items():
        names.append(name)
        if info.alias:
            names.append(info.alias)
    return names


def _before_validated(model: type, data: Any) -> Any:
    """``data`` as the model's own before-validators reshape it (aliases, flat forms, folding).

    Keys these validators consume or rename are accepted input, not unknown keys: for example
    a flat selector ``{"type": "query", "pattern": ...}`` becomes ``{"target": {...}}``.
    """
    decorators = getattr(model, "__pydantic_decorators__", None)
    for decorator in (decorators.model_validators.values() if decorators else ()):
        if getattr(decorator.info, "mode", None) != "before":
            continue
        try:
            data = decorator.func(data)
        except TypeError:
            try:
                data = decorator.func(data, None)
            except Exception:
                return None
        except Exception:
            return None  # the model's own validation reports the problem
    return data


def unknown_keys(model: type, data: Any, path: str) -> List[Dict[str, Any]]:
    """Keys of ``data`` the model would silently ignore, recursing into unambiguous nested models.

    Only models that ignore extra keys (pydantic's default) can drop a key silently. A model with
    ``extra="forbid"`` refuses its own unknown keys in validation, and ``extra="allow"`` keeps
    them, so neither is reported here; nested models below them are still checked.
    """
    if not isinstance(data, dict):
        return []
    data = _before_validated(model, data)
    if not isinstance(data, dict):
        return []
    extra = model.model_config.get("extra")
    valid = _names(model)
    out = []
    for key, value in data.items():
        if key not in valid:
            if extra in ("forbid", "allow"):
                continue
            close = difflib.get_close_matches(str(key), valid, n=1, cutoff=0.6)
            out.append({"path": f"{path}.{key}", "key": key, "valid": sorted(set(valid)),
                        "closest": close[0] if close else None})
            continue
        name = key if key in model.model_fields else next(
            (n for n, i in model.model_fields.items() if i.alias == key), key)
        nested = _models_in(model.model_fields[name].annotation)
        if len(nested) != 1:
            continue  # a union of models (selectors, operations): its own validation decides
        if isinstance(value, dict):
            out.extend(unknown_keys(nested[0], value, f"{path}.{key}"))
        elif isinstance(value, list):
            for index, item in enumerate(value):
                out.extend(unknown_keys(nested[0], item, f"{path}.{key}[{index}]"))
    return out


def _unknown_message(tool: str, unknown: List[Dict[str, Any]]) -> str:
    outer = [entry["key"] for entry in unknown if "." not in entry["path"]]
    if outer:
        return (f"{tool} takes one argument, 'params'; got {', '.join(repr(k) for k in outer)} beside it. "
                f"Send {{\"params\": {{\"{outer[0]}\": ...}}}}.")
    parts = []
    for entry in unknown[:5]:
        hint = f" Did you mean '{entry['closest']}'?" if entry["closest"] else ""
        parts.append(f"Unknown parameter '{entry['path']}'.{hint}")
    first = unknown[0]
    valid = ", ".join(first["valid"][:40])
    return f"{' '.join(parts)} Valid at {first['path'].rsplit('.', 1)[0]}: {valid}."


def _validation_message(exc: ValidationError) -> List[str]:
    lines = []
    for error in exc.errors(include_url=False)[:8]:
        location = ".".join(str(part) for part in ("params", *error.get("loc", ())))
        lines.append(f"{location}: {error.get('msg')}")
    return lines


def _object_with_one_stray_brace(text: str) -> Optional[Dict[str, Any]]:
    """The object of ``{...}}``: one complete JSON object followed by exactly one ``}``.

    The one repair accepted (owner's decision, 2026-11-17). Every recorded string ``params``
    (11, all Sonnet, all illustrator_execute_script) had this shape: a whole, valid
    ``{script, read_only}`` object and one stray closing brace, a client or model serialisation
    defect. The object is complete, so nothing is guessed. Anything else after the object (a
    second key, another value) is not repaired and is refused as before.
    """
    try:
        decoded, end = json.JSONDecoder().raw_decode(text.lstrip())
    except ValueError:
        return None
    rest = text.lstrip()[end:]
    if isinstance(decoded, dict) and rest.strip() == "}":
        return decoded
    return None


def check(name: str, arguments: Optional[Dict[str, Any]]) -> Checked:
    """Normalize and check one call's arguments against the operation's input model."""
    from illustrator_mcp.config import config
    from illustrator_mcp.dispatch import find, input_model
    op = find(name)
    if op is None or not isinstance(arguments, (dict, type(None))):
        return Checked(arguments)
    arguments = dict(arguments or {})
    warnings: List[str] = []
    params = arguments.get("params")
    if isinstance(params, str):
        try:
            decoded, problem = json.loads(params), None
        except ValueError as exc:
            decoded, problem = None, str(exc)
        stray = None if decoded is not None else _object_with_one_stray_brace(params)
        if isinstance(decoded, dict):
            arguments["params"] = params = decoded
            warnings.append("params arrived as a JSON string and was decoded; send it as an object.")
        elif stray is not None:
            arguments["params"] = params = stray
            warnings.append("params arrived as a JSON string with one extra '}' after a complete object; "
                            "the object was used as it stands. Send params as an object.")
        else:
            # Not repaired: a guess at the caller's intent could run the wrong script.
            reason = f"it is not valid JSON ({problem})" if problem else "it does not decode to an object"
            return Checked(arguments, {"code": "E_INVALID_PARAMS", "message": (
                f"params arrived as a string and {reason}. Send params as an object, not a string."),
                "details": {"suggestion": 'Send {"params": {...}} with the fields as keys.'}})
    model = input_model(op.fn)
    strict = getattr(config, "argument_strictness", "refuse") != "warn"

    outer = [key for key in arguments if key != "params"]
    unknown = [{"path": key, "key": key, "valid": ["params"], "closest": "params" if key.lower().startswith("param") else None}
               for key in outer]
    if params is None:
        params = {}
        if "params" not in arguments:
            arguments["params"] = params
    if not isinstance(params, dict):
        return Checked(arguments, {"code": "E_INVALID_PARAMS", "message": (
            f"params must be an object, got {type(params).__name__}."), "details": {"suggestion": (
            'Send {"params": {...}} with the fields as keys.')}})
    unknown += unknown_keys(model, params, "params")
    if unknown:
        sensitive = [u for u in unknown if is_safety_sensitive(u)]
        if strict or sensitive:
            message = _unknown_message(name, unknown)
            if not strict:
                message += (" Refused although ARGUMENT_STRICTNESS=warn: "
                            + ", ".join(u["path"] for u in sensitive)
                            + " resembles an argument that changes what the call does.")
            return Checked(arguments, {"code": "E_UNKNOWN_PARAMETER", "message": message,
                                       "details": {"unknown": [u["path"] for u in unknown],
                                                   "closest": {u["path"]: u["closest"] for u in unknown if u["closest"]}}})
        for entry in unknown:
            _drop(arguments, entry["path"])
        warnings.append("Ignored unknown parameter(s): " + ", ".join(u["path"] for u in unknown)
                        + ". ARGUMENT_STRICTNESS=warn is a transitional compatibility setting and will "
                        "be removed; correct the call.")
        params = arguments.get("params") or {}
    try:
        model.model_validate(params)
    except ValidationError as exc:
        lines = _validation_message(exc)
        return Checked(arguments, {"code": "E_INVALID_PARAMS", "message": "; ".join(lines),
                                   "details": {"errors": lines}})
    return Checked(arguments, None, warnings)


def _drop(arguments: Dict[str, Any], path: str) -> None:
    parts = path.split(".")
    target: Any = arguments
    for part in parts[:-1]:
        if "[" in part:
            name, index = part[:-1].split("[")
            target = target.get(name, [])[int(index)]
        else:
            target = target.get(part, {})
    if isinstance(target, dict):
        target.pop(parts[-1], None)


def add_warnings(result: Any, warnings: List[str]) -> Any:
    """Attach the check's warnings to whatever the front returned (outcome or MCP result)."""
    if not warnings:
        return result
    inner = getattr(result, "result", None)
    if inner is not None and hasattr(inner, "warnings"):
        inner.warnings = list(inner.warnings or []) + warnings
        return result
    structured = getattr(result, "structuredContent", None)
    if isinstance(structured, dict):
        old_text = json.dumps(structured, separators=(",", ":"), default=str)
        structured["warnings"] = list(structured.get("warnings") or []) + warnings
        new_text = json.dumps(structured, separators=(",", ":"), default=str)
        for block in getattr(result, "content", None) or []:
            if getattr(block, "type", None) == "text" and block.text == old_text:
                block.text = new_text
    return result

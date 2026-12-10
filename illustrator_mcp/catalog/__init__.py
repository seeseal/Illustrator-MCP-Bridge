"""The tool catalog: many small Illustrator operations behind one front door.

Modelled on the Premiere MCP bridge: an agent sees four tools (``illustrator_search_tools``,
``illustrator_get_tool_schema``, ``illustrator_invoke_tool``, ``illustrator_verify_connection``)
instead of a hundred, finds the operation it needs by search, reads its schema, and invokes
it. Each catalog entry is a JSON schema plus an ExtendScript body; ``invoke`` validates the
arguments, wraps the body with the catalog runtime (``runtime.jsx``) and runs it through the
same job, journal and document-intent pipeline as every other tool.

A body receives ``args`` (validated, defaults applied) and returns a JSON-serialisable value.
It fails by calling ``CAT.fail(code, message)``. See ``runtime.jsx`` for the conventions
(artboard-relative y-down points, item references, colour specs).
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional

_RUNTIME_PATH = Path(__file__).with_name("runtime.jsx")


@dataclass(frozen=True)
class CatalogTool:
    name: str
    category: str
    summary: str
    properties: Dict[str, Any]
    required: List[str]
    body: str
    read_only: bool = False
    #: Arguments the live test runs with (tests/live/test_catalog_live.py); None skips it.
    test: Optional[Dict[str, Any]] = None
    #: Catalog tools to invoke first in the live test, as (name, args) pairs.
    setup: tuple = ()
    notes: str = ""
    #: Document lifecycle kind ("create", "open", "activate", "list"): the call may change the
    #: active document, so it is not checked against the document pin, and a successful
    #: create/open/activate moves the pin to the document it leaves active.
    lifecycle: Optional[str] = None

    @property
    def schema(self) -> Dict[str, Any]:
        return {"type": "object", "properties": self.properties, "required": list(self.required),
                "additionalProperties": False}

    def describe(self, full: bool = False) -> Dict[str, Any]:
        out = {"name": self.name, "category": self.category, "summary": self.summary,
               "readOnly": self.read_only}
        if full:
            out["inputSchema"] = self.schema
            if self.notes:
                out["notes"] = self.notes
            if self.test is not None:
                out["example"] = {"name": self.name, "arguments": self.test}
        return out


_TOOLS: Dict[str, CatalogTool] = {}


def tool(name: str, category: str, summary: str, body: str, *, props: Optional[Dict[str, Any]] = None,
         required: Optional[List[str]] = None, read_only: bool = False, test: Optional[Dict[str, Any]] = None,
         setup: tuple = (), notes: str = "", lifecycle: Optional[str] = None) -> CatalogTool:
    if name in _TOOLS:
        raise ValueError(f"duplicate catalog tool {name}")
    entry = CatalogTool(name, category, summary, dict(props or {}), list(required or []), body.strip(),
                        read_only, test, tuple(setup), notes, lifecycle)
    _TOOLS[name] = entry
    return entry


def load() -> Dict[str, CatalogTool]:
    if not _TOOLS:
        from illustrator_mcp.catalog import specs  # noqa: F401  (registers on import)
    return _TOOLS


def get(name: str) -> Optional[CatalogTool]:
    return load().get(name)


def categories() -> Dict[str, int]:
    counts: Dict[str, int] = {}
    for entry in load().values():
        counts[entry.category] = counts.get(entry.category, 0) + 1
    return dict(sorted(counts.items()))


def search(query: str = "", category: Optional[str] = None, limit: int = 8) -> List[CatalogTool]:
    """Rank catalog tools by how many query words appear in name, category and summary."""
    entries = [e for e in load().values() if category is None or e.category == category]
    words = [w for w in re.split(r"[^a-z0-9]+", query.lower()) if w]
    if not words:
        return sorted(entries, key=lambda e: (e.category, e.name))[:limit]
    scored = []
    for e in entries:
        name = e.name.lower()
        text = f"{e.category} {e.summary} {e.notes}".lower()
        score = 0.0
        for w in words:
            stem = w[:-1] if len(w) > 4 and w.endswith("s") else w
            if stem in name:
                score += 3
            if stem in text:
                score += 1
        if score:
            scored.append((score, e))
    scored.sort(key=lambda pair: (-pair[0], pair[1].name))
    return [e for _, e in scored[:limit]]


def runtime_source() -> str:
    return _RUNTIME_PATH.read_text(encoding="utf-8")


def with_defaults(entry: CatalogTool, arguments: Dict[str, Any]) -> Dict[str, Any]:
    out = dict(arguments)
    for key, prop in entry.properties.items():
        if key not in out and isinstance(prop, dict) and "default" in prop:
            out[key] = prop["default"]
    return out


def validate(entry: CatalogTool, arguments: Dict[str, Any]) -> Optional[str]:
    """None when ``arguments`` match the schema, else a message naming every problem."""
    import jsonschema
    validator = jsonschema.Draft202012Validator(entry.schema)
    errors = sorted(validator.iter_errors(arguments), key=lambda e: list(e.path))
    if not errors:
        return None
    parts = []
    for err in errors[:6]:
        where = "/".join(str(p) for p in err.path) or "arguments"
        parts.append(f"{where}: {err.message}")
    return "; ".join(parts)


def build_script(entry: CatalogTool, arguments: Dict[str, Any]) -> str:
    """The ExtendScript for one invocation. The value is a JSON string (the polyfill's JSON)."""
    payload = json.dumps(with_defaults(entry, arguments), ensure_ascii=True)
    call = "(function (args) {\n" + entry.body + "\n})(" + payload + ")"
    if entry.lifecycle:
        # The lifecycle wrapper moves the document pin only for a result reporting ok: true.
        call = "{ok: true, data: " + call + "}"
    return runtime_source() + "\nJSON.stringify(" + call + ");"

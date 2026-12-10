"""I3b overview (experimental): a bounded picture of a document, returned with open and activate.

One host walk at open or activate, bounded by the Q6 snapshot item budget, collects artboards,
layers, items to depth 2 and every item's name. This module turns that into an overview that
fits ``OVERVIEW_BUDGET_CHARS``: named items with their type, ``nameCount`` where a name repeats
in the document, unnamed items counted by type. Coordinates follow the plan's rule 3.

A later ``activate`` of a document whose layers and item count are unchanged since the overview
was returned to the same client session gets one line instead of the overview again. The record
lives on the client session, so it ends with that session; closing a document clears it from all.
"""
from __future__ import annotations

import json
import threading
from collections import Counter
from typing import Any, Dict, List, Optional

from illustrator_mcp.experimental import OVERVIEW_BUDGET_CHARS

COORDINATES = {"units": "pt", "order": "left,top,right,bottom", "space": "document, y up", "bounds": "geometric"}
MAX_DEPTH = 2

_SCRIPT = """(function () {
    var budget = %(budget)d, maxDepth = %(depth)d;
    var doc = app.activeDocument, bound = null;
    try { bound = mcpDocBind(); } catch (eB) { bound = null; }
    var out = {doc: doc.name, token: bound && bound.token ? bound.token : null, artboards: [], layers: [],
               items: [], names: {}, count: 0, total: -1, bounded: false};
    for (var a = 0; a < doc.artboards.length; a++) out.artboards.push(doc.artboards[a].artboardRect);
    try { out.total = doc.pageItems.length; } catch (eT) { out.total = -1; }
    if (out.total > budget) out.bounded = true;
    function visit(collection, path, depth) {
        for (var i = 0; i < collection.length; i++) {
            if (out.count >= budget) { out.bounded = true; return; }
            var item = collection[i], name = "";
            out.count++;
            try { name = item.name || ""; } catch (eN) { name = ""; }
            if (name) { var key = "n:" + name; out.names[key] = (out.names[key] || 0) + 1; }
            var here = path + "/" + i;
            if (depth <= maxDepth) {
                var row = {path: here, name: name, type: item.typename, depth: depth};
                if (item.typename === "GroupItem") { try { row.children = item.pageItems.length; } catch (eC) { } }
                out.items.push(row);
            }
            if (item.typename === "GroupItem") visit(item.pageItems, here, depth + 1);
        }
    }
    function walk(layer, path) {
        visit(layer.pageItems, path, 0);
        for (var s = 0; s < layer.layers.length && !out.bounded; s++) walk(layer.layers[s], path + ".s" + s);
    }
    for (var l = 0; l < doc.layers.length; l++) {
        var layer = doc.layers[l];
        out.layers.push({name: layer.name, visible: layer.visible, locked: layer.locked, items: layer.pageItems.length});
        if (!out.bounded) walk(layer, "L" + l);
    }
    return JSON.stringify({ok: true, data: out});
})()"""


def overview_script(item_budget: int) -> str:
    return _SCRIPT % {"budget": int(item_budget), "depth": MAX_DEPTH}


def _num(value: Any) -> Any:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return value
    rounded = round(float(value), 2)
    return int(rounded) if rounded.is_integer() else rounded


def _size(value: Any) -> int:
    return len(json.dumps(value, separators=(",", ":"), default=str))


def _layer_of(path: str) -> Optional[int]:
    head = path.split("/", 1)[0].split(".", 1)[0]
    try:
        return int(head[1:]) if head.startswith("L") else None
    except ValueError:
        return None


def _assemble(payload: Dict[str, Any], depth: int, with_named: bool) -> Dict[str, Any]:
    complete = not payload.get("bounded")
    names = {key[2:]: count for key, count in (payload.get("names") or {}).items() if key.startswith("n:")}
    items = [row for row in (payload.get("items") or []) if isinstance(row, dict)]
    by_path = {row.get("path"): row for row in items}
    layers: List[Dict[str, Any]] = []
    named_total = named_listed = 0
    for index, layer in enumerate(payload.get("layers") or []):
        entry: Dict[str, Any] = {"name": layer.get("name"), "items": layer.get("items")}
        if layer.get("locked"):
            entry["locked"] = True
        if layer.get("visible") is False:
            entry["hidden"] = True
        named: List[Dict[str, Any]] = []
        unnamed: Counter = Counter()
        for row in items:
            if _layer_of(row.get("path", "")) != index:
                continue
            if row.get("name"):
                named_total += 1
                if not with_named or row.get("depth", 0) > depth:
                    continue
                out: Dict[str, Any] = {"name": row["name"], "type": row.get("type")}
                if complete and names.get(row["name"], 0) > 1:
                    out["nameCount"] = names[row["name"]]
                if row.get("children") is not None:
                    out["children"] = row["children"]
                parent = by_path.get(row["path"].rsplit("/", 1)[0])
                if parent and parent.get("name"):
                    out["in"] = parent["name"]
                named.append(out)
            elif row.get("depth", 0) <= depth:
                unnamed[row.get("type")] += 1
        named_listed += len(named)
        if named:
            entry["named"] = named
        if unnamed:
            entry["unnamed"] = dict(unnamed)
        layers.append(entry)
    overview: Dict[str, Any] = {
        "doc": payload.get("doc"),
        "coordinates": COORDINATES,
        "artboards": [{"index": i, "rect": [_num(v) for v in rect]}
                      for i, rect in enumerate(payload.get("artboards") or []) if isinstance(rect, list)],
        "itemsTotal": payload.get("total"),
        "depth": depth,
        "layers": layers,
        "namedListed": named_listed,
        # Every named item the walk saw, at any depth (audit: items below the listed depth
        # were not counted); only the collected rows when the walk was cut short.
        "namedTotal": sum(names.values()) if complete and names else named_total,
        "nameScope": "document" if complete else "not checked: the document is over the walk budget",
    }
    if not complete:
        overview["walk"] = {"bounded": True, "itemsWalked": payload.get("count"),
                            "reason": "more items than the snapshot budget; counts per layer only"}
    return overview


#: Entries of the artboard and layer lists kept when even the counts-only form is too large.
_LIST_CAP = 10


def build_overview(payload: Dict[str, Any], budget_chars: int = OVERVIEW_BUDGET_CHARS) -> Dict[str, Any]:
    """The largest overview that fits, its omission note included.

    Named items to depth 2, then 1, then 0; then counts only; then counts with the artboard
    and layer lists cut to their first entries; then a minimal form. Every step is checked
    against the budget after the note is added (audit 2026-11-17, finding 6).
    """
    get = "illustrator_get_document lists every item"
    for depth in range(MAX_DEPTH, -1, -1):
        overview = _assemble(payload, depth, with_named=True)
        if overview["namedListed"] < overview["namedTotal"]:
            overview["omitted"] = {"named": overview["namedTotal"] - overview["namedListed"],
                                   "reason": f"named items below depth {depth} or beyond the size budget",
                                   "get": get}
        if _size(overview) <= budget_chars:
            return overview
    overview = _assemble(payload, 0, with_named=False)
    overview["omitted"] = {"named": overview["namedTotal"],
                           "reason": f"overview size budget ({budget_chars} characters)", "get": get}
    if _size(overview) <= budget_chars:
        return overview
    for key in ("artboards", "layers"):
        entries = overview[key]
        if len(entries) > _LIST_CAP:
            overview[key] = entries[:_LIST_CAP]
            overview["omitted"][key] = len(entries) - _LIST_CAP
    if _size(overview) <= budget_chars:
        return overview
    return {"doc": payload.get("doc"), "coordinates": COORDINATES, "itemsTotal": payload.get("total"),
            "artboardsTotal": len(payload.get("artboards") or []), "layersTotal": len(payload.get("layers") or []),
            "omitted": {"reason": f"overview size budget ({budget_chars} characters)", "get": get}}


# ── what each client session was already sent ─────────────────────────────
_lock = threading.Lock()


def _sent() -> Dict[str, Any]:
    from illustrator_mcp.execution.client_session import current_session
    return current_session().overviews_sent


def signature(payload: Dict[str, Any]) -> Any:
    return (payload.get("total"), tuple((layer.get("name"), layer.get("items")) for layer in payload.get("layers") or []))


def for_result(payload: Dict[str, Any], action: str) -> Dict[str, Any]:
    """The overview for an open or activate result, or one line when activate repeats it."""
    key = payload.get("token") or payload.get("doc")
    sig = signature(payload)
    with _lock:
        sent = _sent()
        repeat = action == "activate" and key in sent and sent[key] == sig
        sent[key] = sig
    if repeat:
        return {"doc": payload.get("doc"), "unchanged": True, "itemsTotal": payload.get("total"),
                "note": ("Layers and item count are unchanged since the overview this client received "
                         "earlier; illustrator_get_document lists the structure.")}
    return build_overview(payload)


def forget(token: Optional[str]) -> None:
    """A closed document: no client has a current overview of it any more."""
    from illustrator_mcp.execution.client_session import _live
    with _lock:
        if token:
            for session in list(_live):
                session.overviews_sent.pop(token, None)


def reset() -> None:
    from illustrator_mcp.execution.client_session import _live
    with _lock:
        for session in list(_live):
            session.overviews_sent.clear()

"""Effects of a raw script by snapshot (Q6): the host report as canonical effects.

The host (cep-extension/jsx/effects.jsx) compares a bounded structure snapshot
taken before and after the script and reports created, modified and deleted
items by Illustrator uuid, with the item's MCP ID when it carries one. This
module turns that report into the ``diagnostics.effects`` declaration that
``results._declared_effects`` lifts into the canonical ``effects`` field.

Only items with an MCP ID are listed, because only those can be addressed by a
later call; the rest are counted as ``unidentified``. The lists are never
exhaustive (``complete`` is false): the snapshot compares a fixed set of
properties, named in the report's ``observed`` and ``notObserved``.
"""
from __future__ import annotations

from typing import Any, Dict, Optional

KINDS = ("created", "modified", "deleted")

#: Added when the host wrote @mcp:id notes after the script. Illustrator may
#: record those writes as their own undo step (q6-targeted, 2026-11-15: one
#: undo after a tagged script removed only the notes). Conditional wording on
#: purpose: undo granularity depends on what the script did.
TAGGING_UNDO_NOTE = (
    "Created items received @mcp:id notes after the script; Illustrator may record that as a "
    "separate undo step, so one undo may not reverse this whole call. Check the document after "
    "undoing. To remove only what this call created, delete the effects.created IDs; that does "
    "not revert modifications or deletions."
)


def declared_effects(host: Any) -> Optional[Dict[str, Any]]:
    """The effects declaration for a ``partial`` host report, else None.

    An ``untracked`` report (over the budget, the active document changed, no
    document) declares nothing, so the result keeps its untracked default and
    the reason stays in ``diagnostics.hostEffects``.
    """
    if not isinstance(host, dict) or host.get("coverage") != "partial":
        return None
    out: Dict[str, Any] = {"complete": False, "observedBy": "snapshot"}
    counts = host.get("counts") if isinstance(host.get("counts"), dict) else {}
    unidentified = 0
    for kind in KINDS:
        rows = [row for row in (host.get(kind) or []) if isinstance(row, dict)]
        ids = []
        for row in rows:
            ident = row.get("id")
            if isinstance(ident, str) and ident and ident not in ids:
                ids.append(ident)
        out[kind] = ids
        total = counts.get(kind)
        total = total if isinstance(total, int) and not isinstance(total, bool) and total >= len(rows) else len(rows)
        unidentified += total - len(ids)
    out["unidentified"] = unidentified
    return out


def tagging_result(host: Any, cap: int) -> Optional[Dict[str, Any]]:
    """The ``diagnostics.auto_assign_ids`` record for host-side tagging, if it ran."""
    if not isinstance(host, dict) or not isinstance(host.get("tagging"), dict):
        return None
    tagging = host["tagging"]
    tagged = tagging.get("tagged") if isinstance(tagging.get("tagged"), int) else 0
    assigned = [row["id"] for row in (host.get("created") or [])
                if isinstance(row, dict) and isinstance(row.get("id"), str)]
    out = {
        "tagged": tagged,
        "cap_hit": bool(tagging.get("capHit")),
        "skipped": tagging.get("skipped", 0),
        "assigned": assigned,
        "errors": [tagging["error"]] if tagging.get("error") else [],
        "complete": False,
        "basis": "snapshot: items the before/after comparison saw created",
        "covers": "created items the snapshot observed; see diagnostics.hostEffects for its coverage",
        "cap": cap,
    }
    return out

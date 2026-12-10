"""
VLM QA Cadence — mutation counter and checkpoint constants.

Tracks the number of mutating tool calls. The count is one input to the
evidence policy in ``tools/evidence.py``, which decides what verification an
edit requires; it is no longer a trigger in its own right.

This module is the SINGLE SOURCE OF TRUTH for cadence state.
Other tool modules import from here (never the reverse).
"""

import threading
import uuid
from dataclasses import dataclass
from collections import Counter

from illustrator_mcp.occlusion_guard import (
    COVER_THRESHOLD, SUSPICION_THRESHOLD,
)

# ── VLM QA Cadence ──────────────────────────────────────────────────
# Auto-inject annotated preview every N execute_script calls.
# The counter is module-level and resets on server restart.
VLM_QA_CADENCE: int = 5

# Names are descriptive only. Unknown identity retains its own obligation.
_UNKNOWN_DOCUMENT: str = "<unknown document>"
_DEFAULT_DOCUMENT = object()


@dataclass(frozen=True, eq=False)
class MutationTicket:
    """One mutation attempt, correlated to exactly one host request."""

    request_token: str
    target_token: str | None
    count_at_increment: int


@dataclass
class _MutationEntry:
    ticket: MutationTicket
    document_token: str | None
    dispatched: bool = False


class _MutationCounter:
    """Per-mutation attribution; no name-based merging or bulk reassignment.

    Counts remain cumulative until failure or document close. Verification is
    observational and never removes an entry, including unresolved mutations.
    """

    def __init__(self) -> None:
        self._entries: dict[str, _MutationEntry] = {}
        self._active: str = _UNKNOWN_DOCUMENT
        self._names: dict[str, str] = {}
        self._lock = threading.Lock()

    def _counts(self) -> dict:
        return dict(Counter(entry.document_token or _UNKNOWN_DOCUMENT for entry in self._entries.values()))

    def set_active_document(self, token, name=None) -> None:
        with self._lock:
            self._active = token or _UNKNOWN_DOCUMENT
            if token and name:
                self._names[token] = name

    @property
    def active_document(self) -> str:
        with self._lock:
            return self._active

    def increment(self, document=_DEFAULT_DOCUMENT, *, request_token=None) -> MutationTicket:
        with self._lock:
            token = self._active if document is _DEFAULT_DOCUMENT else document
            token = None if token == _UNKNOWN_DOCUMENT else token
            request_token = request_token or uuid.uuid4().hex
            if request_token in self._entries:
                raise ValueError("Mutation request token is already registered")
            count = self._counts().get(token or _UNKNOWN_DOCUMENT, 0) + 1
            ticket = MutationTicket(request_token, token, count)
            self._entries[request_token] = _MutationEntry(ticket, token)
            return ticket

    def bind_dispatch(self, ticket, target_token) -> None:
        """Capture an identity established before this request's guarded dispatch."""
        with self._lock:
            entry = self._entry(ticket)
            if entry is None:
                raise ValueError("Mutation ticket is no longer active")
            if entry.dispatched:
                raise ValueError("A mutation ticket cannot dispatch twice")
            if entry.document_token and target_token and entry.document_token != target_token:
                raise ValueError("Mutation dispatch target differs from submitted intent")
            if target_token:
                entry.document_token = target_token
            entry.dispatched = True

    def attribute_reply(self, ticket, request_token, document_token, *, correlated=False, name=None) -> bool:
        """Only a registry-correlated reply may resolve its own unknown entry."""
        if not correlated or not document_token or document_token == 'none':
            return False
        with self._lock:
            entry = self._entry(ticket)
            if entry is None or not entry.dispatched or request_token != ticket.request_token:
                return False
            if entry.document_token is None:
                entry.document_token = document_token
            if entry.document_token != document_token:
                return False
            if name:
                self._names[document_token] = name
            return True

    def _entry(self, ticket):
        entry = self._entries.get(ticket.request_token) if isinstance(ticket, MutationTicket) else None
        return entry if entry is not None and entry.ticket is ticket else None

    def decrement(self, ticket) -> None:
        """Remove this attempt, even if focus changed or its reply arrived late."""
        with self._lock:
            if self._entry(ticket) is not None:
                self._entries.pop(ticket.request_token)

    def count_for(self, ticket) -> int:
        with self._lock:
            entry = self._entry(ticket)
            return self._counts().get(entry.document_token or _UNKNOWN_DOCUMENT, 0) if entry else 0

    def attribution(self, ticket) -> dict:
        with self._lock:
            entry = self._entry(ticket)
            token = entry.document_token if entry else None
            return {"status": "attributed" if token else "unresolved", "documentToken": token,
                    "documentName": self._names.get(token), "requestToken": ticket.request_token}

    def forget(self, token) -> None:
        """Close drops only this token's entries, never unresolved obligations."""
        if not token or token == _UNKNOWN_DOCUMENT:
            return
        with self._lock:
            self._entries = {key: entry for key, entry in self._entries.items() if entry.document_token != token}
            self._names.pop(token, None)
            if self._active == token:
                self._active = _UNKNOWN_DOCUMENT

    @property
    def value(self) -> int:
        with self._lock:
            return self._counts().get(self._active, 0)

    def value_for(self, document) -> int:
        with self._lock:
            return self._counts().get(document or _UNKNOWN_DOCUMENT, 0)

    def snapshot(self) -> dict:
        with self._lock:
            return self._counts()

    def reset(self) -> None:
        with self._lock:
            self._entries.clear()
            self._names.clear()
            self._active = _UNKNOWN_DOCUMENT


_counter_lock = threading.Lock()


class _CounterProxy:
    """The counter of the current runtime.

    Every runtime owns its counter (``RuntimeContext.cadence``), the process
    default included; there is no module-level counter (Q4 of the 2026-11-13
    plan). Two runtimes in one process therefore never share mutation counts.
    The counter is created here, on first use, because the runtime module may
    not import this policy module.
    """

    def _target(self) -> _MutationCounter:
        from illustrator_mcp.runtime import state_owner
        runtime = state_owner()
        if runtime.cadence is None:
            with _counter_lock:
                if runtime.cadence is None:
                    runtime.cadence = _MutationCounter()
        return runtime.cadence

    def __getattr__(self, name):
        return getattr(self._target(), name)


_counter = _CounterProxy()

# P6: the host-call layer reaches this policy through an interface it owns.
from illustrator_mcp.execution import mutation_attribution as _attribution  # noqa: E402
_attribution.install(_counter)


def begin_mutation() -> MutationTicket:
    """Capture this call's submitted target; never infer it from last seen focus."""
    from illustrator_mcp.execution.document_intent import active
    context = active.get()
    return _counter.increment(context.target_token if context is not None else None)


def evidence_inputs(ticket) -> dict:
    """Keep unresolved backlog separate; it cannot be cleared by another document."""
    return {"mutation_count": _counter.count_for(ticket),
            "unresolved_mutation_count": _counter.value_for(None),
            "attribution_unresolved": _counter.attribution(ticket)["status"] == "unresolved"}

def format_z_telemetry(telemetry: dict) -> str:
    """Format z-order telemetry as compact text for VLM checkpoint.

    Designed for maximum information density in minimal tokens.
    Two-tier cover markers:
      🚨  cover ≥ COVER_THRESHOLD      (abort-class / extreme)
      ⚡  cover ≥ SUSPICION_THRESHOLD  (high suspicion)

    Args:
        telemetry: Raw telemetry dict from z_telemetry.jsx
            {layers, topLayerItems, artboardRect, totalItemCount}

    Returns:
        Compact multi-line text string.
    """
    lines = ["Z-ORDER TELEMETRY"]

    # Layers
    layers = telemetry.get("layers", [])
    lines.append(f"Layers ({len(layers)} total, 0=top):")
    for lyr in layers[:8]:  # Cap display at 8
        vis = "1" if lyr.get("visible") else "0"
        lock = "1" if lyr.get("locked") else "0"
        items = lyr.get("itemCount", 0)
        lines.append(
            f"  {lyr.get('index', '?')} {lyr.get('name', '?')} "
            f"vis={vis} lock={lock} items={items}"
        )

    # Top items
    top_items = telemetry.get("topLayerItems", [])
    lines.append(f"Top items ({len(top_items)}, topmost visible layers):")
    for i, item in enumerate(top_items[:10]):  # Cap at 10
        name = item.get("name", "?")
        tn = item.get("typename", "?")
        layer = item.get("layerName", "?")
        op = item.get("opacity", 100)
        blend = item.get("blendingMode", "Normal")
        cover = item.get("coverRatio", 0)
        fill_hex = item.get("fillColorHex", "none")

        flag = "  ← 🚨" if cover >= COVER_THRESHOLD else (
            "  ← ⚡" if cover >= SUSPICION_THRESHOLD else ""
        )
        lines.append(
            f"  #{i+1} \"{name}\" {tn} L={layer} op={op} "
            f"blend={blend} fill={fill_hex} cover={cover}{flag}"
        )

    # Ghosts: items that exist but have no artboard overlap (Fix 10)
    ghosts = [
        item for item in top_items
        if item.get("coverRatio", 0) == 0
        and not item.get("hidden", False)
    ]
    if ghosts:
        lines.append(f"Ghosts ({len(ghosts)}, cover=0, bounds outside artboard):")
        for item in ghosts[:5]:  # Cap at 5
            name = item.get("name", "?")
            tn = item.get("typename", "?")
            layer = item.get("layerName", "?")
            op = item.get("opacity", 100)
            lines.append(
                f"  👻 \"{name}\" {tn} L={layer} op={op}"
                " — no artboard overlap"
            )

    # Total
    total = telemetry.get("totalItemCount", "?")
    lines.append(f"Total items: {total}")

    return "\n".join(lines)


def get_mutation_count(document=None) -> int:
    """Return the mutation count for a document (default: the active one)."""
    if document is None:
        return _counter.value
    return _counter.value_for(document)


def reset_mutation_count() -> None:
    """Reset every document's mutation counter to 0."""
    _counter.reset()


def set_active_document(token, name=None) -> None:
    """Record observed identity; a descriptive name never becomes a key."""
    _counter.set_active_document(token, name)


def note_active_document(token, name=None) -> None:
    """Observe focus without attributing another request's unresolved mutation."""
    _counter.set_active_document(token, name)


def forget_document(token) -> None:
    """Drop only the closed token's attributed entries."""
    _counter.forget(token)


def get_active_cadence_document() -> str:
    """The document mutations are currently attributed to."""
    return _counter.active_document


def mutation_counts() -> dict:
    """All per-document counts, for diagnostics."""
    return _counter.snapshot()

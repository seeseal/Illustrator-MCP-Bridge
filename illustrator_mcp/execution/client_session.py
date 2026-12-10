"""Client sessions: state that belongs to one attached client (Q3 gate 1).

The 2026-11-13 plan's Q3 lets several clients attach to one service. Some
state belongs to a client, not to the service: today that is the document
pin, the default target of every implicit document-bound call. If it were
shared, client B activating a document would silently retarget client A's
next implicit mutation, and the document fence would pass.

So the pin lives on a :class:`ClientSession`. The session in effect is chosen
by a context variable, set with :func:`use_session` by whatever serves a
client's request (the shared service, later). Outside any such scope the
runtime's default session is used: that is the embedded single-client mode,
where behaviour is unchanged.

Per-document state (evidence cadence, bindings, handles) stays on the
runtime, keyed by document token. Per-request state (journal, document
intent, progress, host phases, reservation) is created per request and never
stored here.
"""
from __future__ import annotations

import itertools
import time
import weakref
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Any, Optional

_ids = itertools.count(1)


@dataclass
class ClientSession:
    """One attached client's own state."""

    session_id: str = field(default_factory=lambda: f"session-{next(_ids)}")
    #: Default target of implicit document-bound calls from this client.
    document_pin: Optional[str] = None
    started_at: float = field(default_factory=time.time)
    #: I3b overview (experimental): document token -> signature of the overview sent to this
    #: client, so a repeated activate is abbreviated for this client only.
    overviews_sent: dict = field(default_factory=dict)
    #: Process ID of the stdio relay that carries this session, when it reported one. A relay
    #: that was killed cannot close its session; the service's idle stop reads this to tell.
    relay_pid: Optional[int] = None
    #: What the client reported of its own policy (service_settings.py, D4): its file roots,
    #: enforced on its calls on top of the service's, and its compared settings.
    client_policy: Optional[dict] = None
    #: Whether this client was told that its settings differ from the service's (once).
    policy_warned: bool = False

    def __post_init__(self):
        _live.add(self)

    def __hash__(self):
        return id(self)


#: Every session still referenced somewhere; a closed document is forgotten by all of them.
_live: "weakref.WeakSet[ClientSession]" = weakref.WeakSet()


def forget_pin(document_token: str) -> None:
    """Clear the pin of every session that pinned ``document_token`` (it was closed)."""
    for session in list(_live):
        if session.document_pin == document_token:
            session.document_pin = None


_current: "ContextVar[Optional[ClientSession]]" = ContextVar("illustrator_mcp_client_session", default=None)

_client_ids = itertools.count(1)

#: The relay process ID named by the request being served (set by the service's guard). The
#: task that serves a new MCP session starts from that request, so it inherits the value.
request_relay_pid: "ContextVar[Optional[int]]" = ContextVar("illustrator_mcp_relay_pid", default=None)
#: The client policy named by the request being served (set by the service's guard; D4).
request_client_policy: "ContextVar[Optional[dict]]" = ContextVar("illustrator_mcp_client_policy", default=None)


@contextmanager
def attach_client(runtime: Any):
    """One attached MCP session of the shared service (Q3), for its lifetime.

    Entered by the per-session server lifespan, in the task that serves the
    session, so every call on it runs as this client. On exit the session is
    detached; if it owned editing, ownership is released.
    """
    session = ClientSession(session_id=f"client-{next(_client_ids)}", relay_pid=request_relay_pid.get(),
                            client_policy=request_client_policy.get())
    editing = runtime.own_editing()
    editing.attached(session)
    token = _current.set(session)
    try:
        yield session
    finally:
        editing.detached(session)
        try:
            _current.reset(token)
        except ValueError:  # finalized from another context; nothing to restore there
            pass


def attached_sessions() -> int:
    from illustrator_mcp.runtime import get_runtime
    editing = get_runtime().editing
    return len(editing.live) if editing is not None else 0


def current_session() -> ClientSession:
    """The session of the client being served, or the runtime's default session."""
    from illustrator_mcp.runtime import state_owner
    return state_owner().client_session()


@contextmanager
def use_session(session: ClientSession):
    """Serve the enclosed work as ``session``; follows the task, never leaks to others."""
    token = _current.set(session)
    try:
        yield session
    finally:
        _current.reset(token)

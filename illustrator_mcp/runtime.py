"""
Bridge/proxy lifecycle and access to the process-wide execution coordinator.

Library caches, request logging, and evidence cadence retain module-local state.
"""

import threading
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Any, Optional, TYPE_CHECKING

if TYPE_CHECKING:
    from illustrator_mcp.execution import ExecutionCoordinator
    from illustrator_mcp.host.gateway import HostGateway
    from illustrator_mcp.proxy_client import IllustratorProxy


@dataclass
class RuntimeContext:
    """Centralized runtime state management."""
    #: The CEP transport object, owned by the CEP gateway. Typed loosely on
    #: purpose: only illustrator_mcp.host.cep knows what it is.
    bridge: Optional[Any] = None
    proxy: Optional['IllustratorProxy'] = None
    coordinator: Optional['ExecutionCoordinator'] = None
    #: Per-runtime mutation counter; created on first use inside ``use_runtime``.
    cadence: Optional[Any] = None
    #: Host gateway (P7). ``None`` means the CEP gateway over this runtime's bridge.
    gateway: Optional[Any] = None
    _lock: threading.Lock = field(default_factory=threading.Lock, init=False, repr=False)
    _coordinator_lock: threading.Lock = field(default_factory=threading.Lock, init=False, repr=False)
    #: The session used when no client session is in effect: the embedded,
    #: single-client mode (Q3 gate 1, execution/client_session.py).
    default_session: Any = field(default=None, repr=False)
    #: True under ``illustrator-mcp serve`` (Q3 gate 2): the service owns the
    #: bridge, and each attached MCP session gets its own client session.
    service_owned: bool = False
    #: Editing ownership among attached clients (execution/editing.py); service only.
    editing: Optional[Any] = field(default=None, repr=False)

    def own_editing(self) -> Any:
        if self.editing is None:
            from illustrator_mcp.execution.editing import EditingOwnership
            self.editing = EditingOwnership()
        return self.editing

    def __post_init__(self):
        if self.default_session is None:
            from illustrator_mcp.execution.client_session import ClientSession
            self.default_session = ClientSession(session_id="embedded")

    def client_session(self) -> Any:
        """The client session in effect, or this runtime's default session."""
        from illustrator_mcp.execution.client_session import _current
        return _current.get() or self.default_session

    @property
    def document_pin(self) -> Optional[str]:
        """The pin of the client session in effect (kept for existing callers)."""
        return self.client_session().document_pin

    @document_pin.setter
    def document_pin(self, value: Optional[str]) -> None:
        self.client_session().document_pin = value

    def own_coordinator(self) -> 'ExecutionCoordinator':
        """This runtime's coordinator, created on first use.

        Every runtime owns its coordinator, the process default included; there
        is no module-level instance (Q4 of the 2026-11-13 plan).

        Not under ``_lock``: ``shutdown`` holds that lock while the bridge
        thread finishes, and completion callbacks on that thread reach the
        coordinator. A separate creation lock, and no lock once it exists,
        keeps that path free as the former module-level accessor was.
        """
        coordinator = self.coordinator
        if coordinator is not None:
            return coordinator
        with self._coordinator_lock:
            if self.coordinator is None:
                from illustrator_mcp.execution.coordinator import ExecutionCoordinator
                self.coordinator = ExecutionCoordinator()
            return self.coordinator

    def get_coordinator(self) -> 'ExecutionCoordinator':
        """This runtime's execution coordinator (T12).

        Illustrator is a single shared application, so every job that touches
        it is serialised through this one object — raw scripts, structured
        batches and legacy tools alike.
        """
        return self.own_coordinator()

    def get_gateway(self) -> 'HostGateway':
        """The host gateway of this runtime (P7).

        An injected gateway (a fake in tests, another host later) is returned
        as is. Otherwise it is the CEP gateway over this runtime's bridge.
        """
        if self.gateway is not None:
            return self.gateway
        from illustrator_mcp.host.cep import CepHostGateway
        return CepHostGateway(get_bridge=self.get_bridge, peek_bridge=lambda: self.bridge)

    def get_bridge(self) -> Any:
        """Get or create the WebSocketBridge singleton.

        Uses lock consistently (no unlocked outer read) so this is safe
        under free-threaded Python (--disable-gil) and PyPy.
        """
        with self._lock:
            if self.bridge is None:
                # The CEP gateway module is the only one that constructs it.
                from illustrator_mcp.host.cep import create_bridge
                self.bridge = create_bridge()
                # Auto-start bridge when accessed via runtime
                self.bridge.start()
            elif not self.bridge.is_running():
                raise RuntimeError(
                    "Cached bridge is not listening; restart through the owning MCP client"
                ) from self.bridge.server._start_error
            return self.bridge
    
    def get_proxy(self) -> 'IllustratorProxy':
        """Get or create the IllustratorProxy singleton."""
        with self._lock:
            if self.proxy is None:
                from illustrator_mcp.proxy_client import IllustratorProxy
                self.proxy = IllustratorProxy()
            return self.proxy

    def shutdown(self) -> None:
        """Stop the bridge (if running) and clear all references.

        I8: Explicit cleanup instead of relying on garbage collection.
        Safe to call multiple times.
        """
        with self._lock:
            if self.bridge is not None:
                self.bridge.stop()
                self.bridge = None
            self.proxy = None
            # The coordinator (and its records) is intentionally kept: shutting
            # the bridge down does not tell us what Illustrator did with jobs
            # that were in flight. Dropping them would turn "unknown" into
            # "never happened". Before Q4 a module-level instance kept the
            # records while this reference was cleared; the runtime now owns
            # the only instance, so it keeps the reference.


def default_bridge_policy() -> Any:
    """The job policy a CEP bridge reports to (Q4).

    Composed here so that the transport never imports the execution layer:
    the bridge asks the composition root, which knows both.
    """
    from illustrator_mcp.execution.host_dispatch import BridgeJobPolicy
    return BridgeJobPolicy()


# The default runtime: what a served MCP process uses.
_runtime = RuntimeContext()

# A runtime entered with use_runtime(); None outside of one.
_scoped: "ContextVar[Optional[RuntimeContext]]" = ContextVar("illustrator_mcp_runtime", default=None)


def scoped_runtime() -> Optional[RuntimeContext]:
    """The runtime entered with :func:`use_runtime`, or None for the default."""
    return _scoped.get()


def get_runtime() -> RuntimeContext:
    """The current runtime: the scoped one if any, else the process default."""
    return _scoped.get() or _runtime


def state_owner() -> RuntimeContext:
    """The runtime that owns the current coordinator and mutation counter.

    The same selection as :func:`get_runtime`, but a separate function on
    purpose: callers (and tests) that substitute ``get_runtime`` to reach a
    different bridge must not also replace where job records live. Before Q4
    the coordinator lived in a module global and was reached this way too.
    """
    return _scoped.get() or _runtime


@contextmanager
def use_runtime(runtime: RuntimeContext):
    """Make ``runtime`` the current one for this context (P6).

    Inside the block, ``get_runtime()``, ``get_coordinator()``, the document
    pin and the mutation counter all belong to ``runtime``. Two runtimes can
    therefore coexist in one process without sharing job records, pins or
    counts. A context variable carries the selection, so it follows the
    current task and does not leak into others.
    """
    token = _scoped.set(runtime)
    try:
        yield runtime
    finally:
        _scoped.reset(token)

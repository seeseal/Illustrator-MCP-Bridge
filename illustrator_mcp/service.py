"""One shared service (Q3 gate 2 of the 2026-11-13 refactor plan).

``illustrator-mcp serve`` runs the FastMCP application over streamable HTTP on
loopback, outside any client's process tree. It owns the bridge, the
coordinator and the job records, so several MCP clients can attach at once
and switching between them no longer means stopping one.

``illustrator-mcp`` (stdio, what every existing registration runs) looks for a
running service and relays to it (illustrator_mcp/relay.py). With no service
it runs embedded, exactly as before.

Security, for a single user on one machine:

* A per-user bearer secret, created on first use in user-restricted storage
  (``%LOCALAPPDATA%\\illustrator-mcp`` on Windows, ``~/.local/state`` with mode
  0600 elsewhere). Every HTTP request must carry it; it is compared in constant
  time.
* Host must name the loopback listener, and a request carrying any Origin is
  refused. MCP clients and the relay send none; a browser always does, which
  closes DNS rebinding and cross-site requests.
* One OS-backed lock per user, held for the service lifetime, so a second
  service cannot start against the same state.

Shutdown is explicit (``illustrator-mcp stop``) and refused while a job is
active or unresolved.

Idle stop (docs/plans/SINGLE_RUNTIME_LINE_PLAN_2026-11-19.md, L2): a service
may also stop itself after a period with no attached client and no active or
unresolved job. It is on (300 s) for a service the stdio command started, and
off for ``illustrator-mcp serve`` unless ``SERVICE_IDLE_SECONDS`` is set.
"""
from __future__ import annotations

import hmac
import json
import logging
import os
import secrets
import socket
import sys
import threading
import time
from pathlib import Path
from typing import Any, Callable, Optional

logger = logging.getLogger(__name__)

#: Environment override for the service state directory (tests).
STATE_ENV = "ILLUSTRATOR_MCP_STATE_DIR"
MCP_PATH = "/mcp"
CONTROL_SHUTDOWN = "/control/shutdown"
CONTROL_STATUS = "/control/status"
CONTROL_RELEASE = "/control/release"
#: Sent by the stdio relay on every request: its process ID (lower case, as ASGI gives it).
RELAY_PID_HEADER = "illustrator-relay-pid"
#: Idle stop of a service the stdio command started, when no period is set.
AUTO_STARTED_IDLE_SECONDS = 300.0


class ServiceError(RuntimeError):
    """The service cannot start, or a control request could not be made."""


# -- per-user state ---------------------------------------------------------------

def state_dir() -> Path:
    override = os.environ.get(STATE_ENV)
    if override:
        return Path(override)
    if sys.platform == "win32":
        base = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
        return Path(base) / "illustrator-mcp"
    return Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local" / "state") / "illustrator-mcp"


def _private_dir() -> Path:
    path = state_dir()
    path.mkdir(parents=True, exist_ok=True)
    if sys.platform != "win32":
        os.chmod(path, 0o700)
    return path


def secret_path() -> Path:
    return state_dir() / "service-secret"


def record_path() -> Path:
    return state_dir() / "service.json"


def read_secret() -> Optional[str]:
    try:
        value = secret_path().read_text(encoding="utf-8").strip()
    except OSError:
        return None
    return value or None


def load_or_create_secret() -> str:
    """The per-user secret, created on first use and readable only by this user."""
    existing = read_secret()
    if existing:
        return existing
    path = _private_dir() / "service-secret"
    value = secrets.token_urlsafe(32)
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0)
    try:
        fd = os.open(path, flags, 0o600)
    except FileExistsError:  # another process created it first
        return read_secret() or value
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        handle.write(value)
    return value


class SingletonLock:
    """An OS-backed exclusive lock on a file in the state directory.

    Released by the OS when the process exits, however it exits.
    """

    def __init__(self, path: Optional[Path] = None):
        self.path = path or (_private_dir() / "service.lock")
        self._handle = None

    def acquire(self) -> "SingletonLock":
        handle = open(self.path, "a+b")
        try:
            if sys.platform == "win32":
                import msvcrt
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            handle.close()
            raise ServiceError(f"Another Illustrator MCP service already holds {self.path}") from exc
        self._handle = handle
        return self

    def release(self) -> None:
        if self._handle is None:
            return
        try:
            if sys.platform == "win32":
                import msvcrt
                self._handle.seek(0)
                msvcrt.locking(self._handle.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl
                fcntl.flock(self._handle.fileno(), fcntl.LOCK_UN)
        except OSError:
            pass
        finally:
            self._handle.close()
            self._handle = None

    def __enter__(self):
        return self.acquire()

    def __exit__(self, *exc):
        self.release()


def write_record(port: int) -> None:
    record = {"pid": os.getpid(), "port": port, "url": f"http://127.0.0.1:{port}{MCP_PATH}",
              "started": time.time()}
    (_private_dir() / "service.json").write_text(json.dumps(record), encoding="utf-8")


def read_record() -> Optional[dict]:
    try:
        return json.loads(record_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def remove_record() -> None:
    record = read_record()
    if record and record.get("pid") == os.getpid():
        try:
            record_path().unlink()
        except OSError:
            pass


def _port_answers(port: int, timeout: float = 0.3) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.settimeout(timeout)
        return probe.connect_ex(("127.0.0.1", port)) == 0


def discover() -> Optional[dict]:
    """The running service to attach to: ``{"url", "port", "secret", "pid"}``, or None.

    A stale record (the service exited without removing it) is ignored: the
    port must answer. The secret must be readable, or there is nothing to
    attach with. ``pid`` is None when the record does not name one; the relay
    uses it to notice that the service process has ended.
    """
    record = read_record()
    secret = read_secret()
    if not record or not secret or not isinstance(record.get("port"), int):
        return None
    if not _port_answers(record["port"]):
        return None
    pid = record.get("pid")
    return {"url": record.get("url") or f"http://127.0.0.1:{record['port']}{MCP_PATH}",
            "port": record["port"], "secret": secret,
            "pid": pid if isinstance(pid, int) and not isinstance(pid, bool) else None}


# -- the HTTP guard -----------------------------------------------------------------

def release_editing() -> dict:
    """The user's release of editing ownership (the panel's role in the plan)."""
    from illustrator_mcp.runtime import get_runtime
    runtime = get_runtime()
    return runtime.own_editing().release(runtime.get_coordinator())


def shutdown_refusal() -> Optional[dict]:
    """Why the service must not stop now, or None when it may."""
    from illustrator_mcp.execution import get_coordinator
    snapshot = get_coordinator().snapshot()
    unresolved = [r.get("jobId") for r in snapshot.get("records", []) if r.get("awaitingHost")]
    if snapshot.get("activeJob") or unresolved:
        return {"refused": True, "activeJob": snapshot.get("activeJob"), "unresolvedJobs": unresolved,
                "reason": "A job is active or unresolved; resolve it with illustrator_job_status first."}
    return None


# -- idle stop ----------------------------------------------------------------------

def idle_period(setting: Optional[float], auto_started: bool) -> Optional[float]:
    """The idle period in seconds, or None when the service does not stop itself."""
    if setting is None:
        return AUTO_STARTED_IDLE_SECONDS if auto_started else None
    return float(setting) if setting > 0 else None


def pid_alive(pid: int) -> bool:
    """Whether a process with this ID exists. True when that cannot be told."""
    if pid <= 0:
        return False
    if sys.platform == "win32":
        # Not os.kill(pid, 0): on Windows that terminates the process.
        import ctypes
        from ctypes import wintypes
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.OpenProcess.restype = wintypes.HANDLE
        kernel32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
        kernel32.GetExitCodeProcess.argtypes = (wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD))
        kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)
        handle = kernel32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not handle:
            return ctypes.get_last_error() == 5  # access denied: it exists; otherwise no such process
        try:
            code = wintypes.DWORD()
            if not kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
                return True
            return code.value == 259  # STILL_ACTIVE
        finally:
            kernel32.CloseHandle(handle)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except OSError:
        return True
    # A zombie still accepts signal 0 although it has exited: it only waits for its parent (a
    # client that started the service and never collected it) to reap it. Linux tells it apart.
    try:
        with open(f"/proc/{pid}/stat", "rb") as stat:
            if stat.read().rsplit(b")", 1)[1].split()[0] == b"Z":
                return False
    except (OSError, IndexError):
        pass
    return True


def idle_blockers() -> list:
    """Why the service is not idle now; empty when it is.

    An attached session counts, MCP or HTTP, except an MCP session whose relay process has
    ended: a killed relay cannot close its session, and the session would otherwise hold the
    service for ever. An HTTP session that is never closed still counts (no expiry, S28).
    """
    from illustrator_mcp.runtime import get_runtime
    editing = get_runtime().editing
    sessions = list(editing.live.values()) if editing is not None else []
    attached = [s for s in sessions
                if getattr(s, "relay_pid", None) is None or pid_alive(s.relay_pid)]
    blockers = []
    if attached:
        blockers.append(f"{len(attached)} client session(s) attached")
    if shutdown_refusal():
        blockers.append("a job is active or unresolved")
    return blockers


class IdleStop:
    """Calls ``on_idle`` once, after ``period`` seconds in which ``blockers`` stayed empty."""

    def __init__(self, period: float, *, blockers: Callable[[], list], on_idle: Callable[[], None],
                 clock: Callable[[], float] = time.monotonic):
        self.period = period
        self.blockers = blockers
        self.on_idle = on_idle
        self.clock = clock
        self.fired = False
        self._idle_since: Optional[float] = None

    def idle_for(self) -> Optional[float]:
        since = self._idle_since
        return None if since is None else max(0.0, self.clock() - since)

    def poll(self) -> bool:
        """One check. True once the stop has been requested."""
        if self.fired:
            return True
        try:
            busy = bool(self.blockers())
        except Exception:  # noqa: BLE001 - when it cannot tell, the service keeps running
            logger.exception("Idle stop: could not read the service state; not stopping")
            busy = True
        if busy:
            self._idle_since = None
            return False
        now = self.clock()
        if self._idle_since is None:
            self._idle_since = now
        if now - self._idle_since < self.period:
            return False
        self.fired = True
        self.on_idle()
        return True

    def run(self, halted: threading.Event) -> None:
        """Poll until the stop is requested or ``halted`` is set."""
        interval = min(5.0, max(0.2, self.period / 4))
        while not halted.wait(interval):
            if self.poll():
                return


class Guard:
    """ASGI wrapper: secret, Host and Origin on every request, plus the control routes."""

    def __init__(self, app: Any, *, secret: str, port: int,
                 on_shutdown: Callable[[], None], status: Optional[Callable[[], dict]] = None):
        self.app = app
        self.secret = secret
        self.hosts = {f"127.0.0.1:{port}", f"localhost:{port}"}
        self.on_shutdown = on_shutdown
        self.describe = status or (lambda: {"pid": os.getpid()})

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)  # lifespan
        headers = {k.decode("latin-1").lower(): v.decode("latin-1") for k, v in scope.get("headers", [])}
        if headers.get("host", "").lower() not in self.hosts:
            return await _reply(send, 421, {"error": "Host is not this loopback service"})
        if "origin" in headers:
            return await _reply(send, 403, {"error": "Requests with an Origin are refused"})
        supplied = headers.get("authorization", "")
        if not hmac.compare_digest(supplied.encode("utf-8"), f"Bearer {self.secret}".encode("utf-8")):
            return await _reply(send, 401, {"error": "Missing or wrong service secret"})
        path, method = scope.get("path", ""), scope.get("method", "GET")
        if path == CONTROL_STATUS and method == "GET":
            return await _reply(send, 200, self.describe())
        if path == CONTROL_RELEASE and method == "POST":
            outcome = release_editing()
            return await _reply(send, 200 if outcome.get("released") else 409, outcome)
        if path == CONTROL_SHUTDOWN and method == "POST":
            refusal = shutdown_refusal()
            if refusal:
                return await _reply(send, 409, refusal)
            await _reply(send, 202, {"stopping": True})
            self.on_shutdown()
            return None
        # A new MCP session is served by a task started from this request; it reads the value.
        from illustrator_mcp.execution.client_session import request_client_policy, request_relay_pid
        from illustrator_mcp.service_settings import CLIENT_POLICY_HEADER, decode
        relay_pid = headers.get(RELAY_PID_HEADER, "")
        request_relay_pid.set(int(relay_pid) if relay_pid.isdigit() else None)
        request_client_policy.set(decode(headers.get(CLIENT_POLICY_HEADER)))
        return await self.app(scope, receive, send)


async def _reply(send, status: int, body: dict) -> None:
    payload = json.dumps(body).encode("utf-8")
    await send({"type": "http.response.start", "status": status,
                "headers": [(b"content-type", b"application/json"),
                            (b"content-length", str(len(payload)).encode())]})
    await send({"type": "http.response.body", "body": payload})


# -- commands ------------------------------------------------------------------------

def build_app(*, secret: str, port: int, on_shutdown: Callable[[], None],
              lifetime: Optional[Callable[[], dict]] = None):
    """The guarded application: the FastMCP server at ``/mcp`` and the HTTP adapter at ``/v0/``.

    ``lifetime`` adds how the service was started and its idle stop to the status.
    """
    from illustrator_mcp.http_adapter import mount
    from illustrator_mcp.server import mcp  # registers the tools
    mcp.settings.streamable_http_path = MCP_PATH
    status = lambda: {"pid": os.getpid(), "port": port, "mode": "service",  # noqa: E731
                      "sessions": _session_count(), "editingOwner": _editing_owner(), **_bridge_state(),
                      **(lifetime() if lifetime else {})}
    return Guard(mount(mcp.streamable_http_app()), secret=secret, port=port, on_shutdown=on_shutdown, status=status)


def _editing_owner() -> Optional[str]:
    from illustrator_mcp.runtime import get_runtime
    editing = get_runtime().editing
    return editing.owner_id() if editing is not None else None


def _bridge_state() -> dict:
    """Whether the service's bridge has a panel connected (for ``status`` and ``doctor``)."""
    from illustrator_mcp.__version__ import __version__
    from illustrator_mcp.runtime import get_runtime
    bridge = get_runtime().bridge
    if bridge is None:
        return {"version": __version__, "panelConnected": False, "bridge": None}
    return {"version": __version__, "panelConnected": bool(bridge.is_connected()),
            "bridge": str(getattr(getattr(bridge, "server", None), "endpoint", "") or "")}


def _session_count() -> int:
    from illustrator_mcp.execution.client_session import attached_sessions
    return attached_sessions()


def serve(port: Optional[int] = None, *, auto_started: bool = False) -> int:
    """Run the shared service until ``illustrator-mcp stop``, or until it has been idle.

    ``auto_started`` marks a service the stdio command started (illustrator_mcp/autostart.py);
    it stops itself when idle unless the setting says otherwise.
    """
    import uvicorn
    from illustrator_mcp.config import config
    from illustrator_mcp.runtime import get_runtime
    port = port or config.service_port
    period = idle_period(config.service_idle_seconds, auto_started)
    halted = threading.Event()
    lock = SingletonLock()
    try:
        lock.acquire()
    except ServiceError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2
    try:
        if _port_answers(port):
            print(f"ERROR: port {port} is already in use", file=sys.stderr)
            return 2
        secret = load_or_create_secret()
        runtime = get_runtime()
        runtime.service_owned = True
        bridge = runtime.get_bridge()  # the service owns the bridge, not a client session
        if not bridge.is_running():
            print(f"ERROR: the Illustrator bridge did not start: {bridge.server._start_error}", file=sys.stderr)
            return 2
        server: Optional[uvicorn.Server] = None

        def stop():
            if server is not None:
                server.should_exit = True

        def stop_idle():
            print(f"Illustrator MCP service: idle for {period:g} s with no client attached; stopping.",
                  file=sys.stderr)
            stop()

        idle = IdleStop(period, blockers=idle_blockers, on_idle=stop_idle) if period else None

        def lifetime() -> dict:
            return {"autoStarted": auto_started, "idleStopSeconds": period,
                    "idleFor": idle.idle_for() if idle else None}

        app = build_app(secret=secret, port=port, on_shutdown=stop, lifetime=lifetime)
        server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning",
                                               lifespan="on"))
        write_record(port)
        print(f"Illustrator MCP service on http://127.0.0.1:{port}{MCP_PATH}; "
              f"bridge {bridge.server.endpoint}. Stop with: illustrator-mcp stop"
              + (f" (stops itself after {period:g} s idle)" if period else ""), file=sys.stderr)
        if idle:
            threading.Thread(target=idle.run, args=(halted,), name="idle-stop", daemon=True).start()
        server.run()
        return 0
    finally:
        halted.set()
        try:
            get_runtime().shutdown()
        finally:
            remove_record()
            lock.release()


def _control(method: str, path: str) -> tuple[int, dict]:
    import httpx
    found = discover()
    if not found:
        raise ServiceError("No Illustrator MCP service is running")
    # trust_env=False: loopback never goes through an environment proxy, which would also be
    # sent the secret (K2.3).
    response = httpx.request(method, f"http://127.0.0.1:{found['port']}{path}",
                             headers={"Authorization": f"Bearer {found['secret']}"}, timeout=10,
                             trust_env=False)
    try:
        body = response.json()
    except ValueError:
        body = {"text": response.text}
    return response.status_code, body


def stop() -> int:
    try:
        status, body = _control("POST", CONTROL_SHUTDOWN)
    except ServiceError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    print(json.dumps(body), file=sys.stderr)
    return 0 if status == 202 else 1


def release() -> int:
    try:
        code, body = _control("POST", CONTROL_RELEASE)
    except ServiceError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    print(json.dumps(body))
    return 0 if code == 200 else 1


def status() -> int:
    try:
        code, body = _control("GET", CONTROL_STATUS)
    except ServiceError as exc:
        print(str(exc))
        return 1
    print(json.dumps(body))
    return 0 if code == 200 else 1

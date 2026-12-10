"""Starting the shared service from the stdio command (single runtime line plan, L3).

With ``START_MODE=auto-service`` and no service running, ``illustrator-mcp`` starts
``illustrator-mcp serve`` as its own process, waits until it answers, and relays to it.
Without that setting nothing here runs.

* One start at a time: a lock in the state directory, so two clients starting together
  produce one service.
* The service is started by a short-lived launcher process (``python -m
  illustrator_mcp.autostart``) that exits at once. The service is then no descendant of the
  client's process, so a client that ends its process tree does not end the service that
  other clients use.
* A service that does not come up is an error. This never falls back to embedded mode: two
  clients doing that would compete for the bridge port.
* The service stops itself when idle (illustrator_mcp/service.py, ``IdleStop``).
"""
from __future__ import annotations

import os
import subprocess
import sys
import time
from pathlib import Path
from typing import Callable, Optional

from illustrator_mcp import service
from illustrator_mcp.service import ServiceError

#: Seconds the stdio command waits for a service it started. A first start after installing,
#: before Python has compiled the package, measured about 30 s on Windows (2026-11-27: 13 s to
#: import the package in a fresh environment, twice: once in the stdio command, once in the
#: service), so 20 s failed a start that would have succeeded. A client whose own startup
#: timeout is shorter reports that timeout on such a start; the service keeps starting, and the
#: next start of the client attaches to it.
START_TIMEOUT = 60.0
#: Seconds to keep looking after the started process ended: another service may be the
#: reason it ended (it held the lock) and be about to answer.
EXIT_GRACE = 2.0
#: How many times one stdio command starts ``serve``: again when the first one ended because a
#: previous service was still shutting down (it held the service lock).
MAX_SPAWNS = 3
SERVE_COMMAND = "from illustrator_mcp.server import main; main(['serve', '--auto-started'])"


def log_path() -> Path:
    """Where an auto-started service writes what ``serve`` prints."""
    return service.state_dir() / "service.log"


def launch() -> int:
    """Start the service detached from this process and return its process ID."""
    path = log_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    # -c, not -m illustrator_mcp.server: as __main__ the module would be imported a second
    # time under its own name and register every tool twice.
    command = [sys.executable, "-c", SERVE_COMMAND]
    with open(path, "ab") as log:
        # D4 (K2.1): the per-user settings file sets the service's policy, not this client's
        # environment, and the service runs in the state folder, not in this client's project.
        options = dict(stdin=subprocess.DEVNULL, stdout=log, stderr=log, close_fds=True,
                       env=service_process_environment(), cwd=str(service.state_dir()))
        if sys.platform != "win32":
            return subprocess.Popen(command, start_new_session=True, **options).pid
        flags = subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW
        try:
            # Leave the client's job object when it allows that, so closing the job does not
            # end the service.
            return subprocess.Popen(command, creationflags=flags | subprocess.CREATE_BREAKAWAY_FROM_JOB,
                                    **options).pid
        except OSError as exc:
            # K2.10 (open): a client that runs its servers in a kill-on-close job without
            # breakaway (the Python MCP SDK's stdio client on Windows does) ends this service
            # when it exits, and with it every other client's relay. Say so where doctor and
            # the next start's error look.
            log.write((f"Illustrator MCP launcher: the starting client's job object refused breakaway "
                       f"({exc}); this service will end when that client ends.\n").encode("utf-8"))
            log.flush()
            return subprocess.Popen(command, creationflags=flags, **options).pid


def service_process_environment() -> dict:
    """The auto-started service's environment (service_settings.py). The folder that holds this
    package goes first on PYTHONPATH: the service no longer starts in the client's directory,
    which an uninstalled source checkout relied on to be importable."""
    from illustrator_mcp import service_settings
    env = service_settings.service_environment(os.environ)
    package_parent = str(Path(__file__).resolve().parent.parent)
    env["PYTHONPATH"] = os.pathsep.join([package_parent] + [p for p in env.get("PYTHONPATH", "").split(os.pathsep)
                                                            if p and p != package_parent])
    return env


def spawn_service() -> Optional[int]:
    """Run the launcher; the service's process ID, or None when the launcher did not report one."""
    try:
        done = subprocess.run([sys.executable, "-m", "illustrator_mcp.autostart"], stdin=subprocess.DEVNULL,
                              capture_output=True, text=True, timeout=START_TIMEOUT)
    except (subprocess.TimeoutExpired, OSError) as exc:
        raise ServiceError(_failure(f"launcher could not be run ({type(exc).__name__}: {exc})")) from exc
    last = (done.stdout or "").strip().splitlines()[-1:] or [""]
    if done.returncode != 0 or not last[0].isdigit():
        raise ServiceError(f"The service launcher failed (exit {done.returncode}): "
                           f"{(done.stderr or '').strip()[-400:] or 'no output'}")
    return int(last[0])


def _log_tail(lines: int = 6) -> str:
    try:
        text = log_path().read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""
    return " | ".join(line.strip() for line in text.splitlines()[-lines:] if line.strip())


def _failure(what: str) -> str:
    from illustrator_mcp.config import config
    parts = [f"The Illustrator MCP service {what}."]
    if service._port_answers(config.ws_port) and not service.read_record():
        from illustrator_mcp.port_owner import describe_owner
        parts.append(f"The bridge port {config.ws_port} is in use by another process, likely another MCP "
                     f"client's embedded server ({describe_owner(config.ws_port)}); stop that client's "
                     "Illustrator integration first.")
    tail = _log_tail()
    if tail:
        parts.append(f"Last lines of {log_path()}: {tail}")
    parts.append("Run `illustrator-mcp doctor` to see what is running. This command does not fall back to "
                 "embedded mode; `illustrator-mcp --embedded` runs it explicitly.")
    return " ".join(parts)


def _start_lock(deadline: float, clock: Callable[[], float], sleep: Callable[[float], None]):
    lock = service.SingletonLock(service._private_dir() / "service-start.lock")
    while True:
        try:
            return lock.acquire()
        except ServiceError:
            if clock() >= deadline:
                raise ServiceError(_failure("is being started by another client and did not answer in time"))
            sleep(0.1)


def ensure_service(timeout: float = START_TIMEOUT, *, spawn: Optional[Callable[[], Optional[int]]] = None,
                   clock: Callable[[], float] = time.monotonic,
                   sleep: Callable[[float], None] = time.sleep) -> dict:
    """The running service to attach to, started here when there is none.

    Returns what :func:`service.discover` returns. Raises :class:`ServiceError` when no service
    answers within ``timeout`` seconds.
    """
    found = service.discover()
    if found:
        return found
    deadline = clock() + timeout
    lock = _start_lock(deadline, clock, sleep)
    try:
        found = service.discover()  # another client may have started it while this one waited
        if found:
            return found
        start = spawn or spawn_service
        pid = start()
        spawns = 1
        exited_at: Optional[float] = None
        while clock() < deadline:
            found = service.discover()
            if found:
                return found
            if pid is not None and exited_at is None and not service.pid_alive(pid):
                exited_at = clock()
            if exited_at is not None and clock() - exited_at >= EXIT_GRACE:
                # The service it started ended. A previous service that is still shutting down
                # holds the service lock and makes a new one exit at once: wait for it to go,
                # then start again (K2.7). With the lock free, the start itself failed.
                if service_lock_held() and spawns < MAX_SPAWNS:
                    while service_lock_held() and clock() < deadline:
                        sleep(0.2)
                    if clock() >= deadline:
                        break
                    pid, exited_at, spawns = start(), None, spawns + 1
                    continue
                raise ServiceError(_failure("ended before it was ready"))
            sleep(0.2)
        raise ServiceError(_failure(f"did not answer within {timeout:g} s"))
    finally:
        lock.release()


def service_lock_held() -> bool:
    """Whether a service process holds the service lock (a running or a stopping service)."""
    try:
        service.SingletonLock().acquire().release()
    except ServiceError:
        return True
    except OSError:
        return False
    return False


if __name__ == "__main__":
    print(launch(), flush=True)
    os._exit(0)  # at once: this process must not outlive its one job

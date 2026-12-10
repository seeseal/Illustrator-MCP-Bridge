"""Optional read and write roots for typed file tools (Q3 of the 2026-11-13 plan).

With roots configured, every path a typed tool reads (open, place, set a
reference) must lie inside a read root, and every path it writes (save as,
export) inside a write root. Without roots nothing changes.

A path is made absolute and its links are followed; for a path that does not
exist yet, the links of its nearest existing folder are followed and the rest
appended. It is then compared with each root by whole folder names, ignoring
case on Windows, so ``C:\\data-old`` is not inside ``C:\\data``. Device names
(``CON``, ``NUL``, ``COM1`` ...) and a ``:`` after the drive (an alternate data
stream) are refused outright.

The roots do not confine ``illustrator_execute_script``: ExtendScript can
write any file the user can.

Configuration: ``READ_ROOTS`` and ``WRITE_ROOTS`` (``os.pathsep``-separated),
or ``illustrator-mcp serve --read-root DIR --write-root DIR`` (repeatable).
"""
from __future__ import annotations

import os
import re
import sys
from pathlib import Path, PurePath
from typing import Any, Dict, List, Optional, Sequence

READ, WRITE = "read", "write"
_DEVICE = re.compile(r"^(con|prn|aux|nul|com[0-9¹²³]|lpt[0-9¹²³]|conin\$|conout\$)[ .]*(\..*)?$", re.IGNORECASE)
_WINDOWS = sys.platform == "win32"

#: Set by ``illustrator-mcp serve`` flags; otherwise read from the environment.
_configured: Dict[str, Optional[List[str]]] = {READ: None, WRITE: None}


def configure(read: Sequence[str] = (), write: Sequence[str] = ()) -> None:
    _configured[READ] = [str(r) for r in read] or None
    _configured[WRITE] = [str(w) for w in write] or None


def roots(kind: str) -> List[Path]:
    values = _configured[kind]
    if values is None:
        raw = os.environ.get("READ_ROOTS" if kind == READ else "WRITE_ROOTS", "")
        values = [v for v in raw.split(os.pathsep) if v.strip()]
    return [resolve(v) for v in values]


def resolve(path: str) -> Path:
    """Absolute, with links followed as far as the path exists."""
    absolute = Path(os.path.abspath(os.path.expanduser(str(path))))
    existing, rest = absolute, []
    while not existing.exists() and existing.parent != existing:
        rest.insert(0, existing.name)
        existing = existing.parent
    return existing.resolve().joinpath(*rest) if rest else existing.resolve()


def _parts(path: PurePath) -> List[str]:
    parts = list(path.parts)
    return [p.lower() for p in parts] if _WINDOWS else parts


def inside(path: Path, root: Path) -> bool:
    child, parent = _parts(path), _parts(root)
    return len(child) >= len(parent) and child[:len(parent)] == parent


def malformed(path: str) -> Optional[str]:
    """Why a path is refused regardless of roots, or None."""
    text = str(path)
    drive, tail = os.path.splitdrive(text)
    if ":" in tail:
        return "a ':' after the drive (an alternate data stream) is not allowed"
    for part in re.split(r"[\\/]+", tail):
        if part and _DEVICE.match(part.rstrip(" .")):
            return f"'{part}' is a device name"
    return None


def check(path: str, kind: str, allowed: Optional[List[Path]] = None, whose: str = "configured") -> Optional[str]:
    """None if ``path`` may be used for ``kind``; otherwise the refusal message. ``allowed``
    defaults to this process's roots; a shared service also passes a client's (D4)."""
    allowed = roots(kind) if allowed is None else allowed
    if not allowed:
        return None
    problem = malformed(path)
    if problem:
        return f"{path}: {problem}."
    target = resolve(path)
    if any(inside(target, root) for root in allowed):
        return None
    label = "read roots" if kind == READ else "write roots"
    return (f"{path} resolves to {target}, which is outside the {whose} {label}: "
            + ", ".join(str(r) for r in allowed) + ".")


def client_refusal(tool: str, params: Any, policy: Optional[dict]) -> Optional[dict]:
    """A shared service's refusal of a path outside the roots its client reported (D4): the
    stricter of the client's and the service's roots applies to that client's calls."""
    from illustrator_mcp.service_settings import client_roots
    for path, kind in paths_of_call(tool, params):
        allowed = client_roots(policy, kind)
        message = check(path, kind, allowed, whose="client's") if allowed else None
        if message:
            return {"code": "PATH_OUTSIDE_ROOTS",
                    "message": message + " (This client's own roots apply on the shared service too.)",
                    "details": {"path": str(path), "access": kind, "scope": "client",
                                "roots": [str(r) for r in allowed]}}
    return None


def paths_of_call(tool: str, params: Any) -> List[tuple]:
    """The (path, kind) pairs a typed tool call would read or write."""
    if not isinstance(params, dict):
        return []
    path = params.get("file_path")
    if not path:
        return []
    action = params.get("action")
    if tool == "illustrator_document":
        if action == "open":
            return [(path, READ)]
        if action == "save":
            return [(path, WRITE)]
        return []
    if tool == "illustrator_export_document":
        return [(path, WRITE)]
    if tool == "illustrator_place_file":
        return [(path, READ)]
    if tool == "illustrator_set_reference" and action in (None, "set"):
        return [(path, READ)]
    if tool == "illustrator_execute_script":
        # G1: for consistency only. A raw script can open any file itself.
        return [(path, READ)]
    return []


def relative_refusal(tool: str, params: Any) -> Optional[dict]:
    """The refusal of a relative path, for a shared service (K2.2).

    A relative path means the caller's working directory, which only an embedded server shares.
    A shared service would resolve it against its own: another client's project, or the state
    folder, so the call would read a file the agent did not mean or write where it would not
    look. ``~`` is allowed: the service runs as the same user.
    """
    for path, kind in paths_of_call(tool, params):
        if not os.path.isabs(os.path.expanduser(str(path))):
            return {"code": "PATH_NOT_ABSOLUTE",
                    "message": (f"{path} is a relative path. The shared Illustrator MCP service does not "
                                "share your working directory; give the absolute path."),
                    "details": {"path": str(path), "access": kind}}
    return None


def refusal_for_call(tool: str, params: Any) -> Optional[dict]:
    for path, kind in paths_of_call(tool, params):
        message = check(path, kind)
        if message:
            return {"code": "PATH_OUTSIDE_ROOTS", "message": message,
                    "details": {"path": str(path), "access": kind,
                                "roots": [str(r) for r in roots(kind)]}}
    return None

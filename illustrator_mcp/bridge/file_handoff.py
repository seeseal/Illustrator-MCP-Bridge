"""File handoff for host results (Q5 of the 2026-11-13 refactor plan).

The host writes a result to a request-owned file and the completion frame
carries only its length and correlation. It is the only route for host
results: it replaced ``payload-v1`` paging (removed before 4.1.0), which a UXP
host would otherwise have had to reimplement (paging, digests, replay). A panel
that does not advertise ``file-handoff-v1`` is refused before dispatch
(``execution/host_dispatch.py``).

Integrity design
================

What the rename guarantees
    The host writes ``<name>.tmp``, closes it, and only then renames it to
    ``<name>``. A file under the final name was therefore completely written
    and closed by the host. ExtendScript's ``File.rename`` never replaces an
    existing file on Windows (checkpoint C4): it fails, leaving the old file and
    the temporary one. The host also refuses before running the script when the
    final name exists. So a final name is published at most once.

What the name guarantees
    The name is ``r-`` plus 40 hex digits of SHA-256 over the request token,
    computed by this process and sent with the request. A completion frame
    cannot point this process at an arbitrary path: the name is recomputed
    from the frame's request token and must match exactly.

What the length and correlation checks catch
    The frame states the byte length the host saw after closing the file.
    A file that is missing, still being written, truncated, or replaced by
    another of a different length fails. The frame's job ID, request ID,
    request token, bridge session, host session and document ID must equal
    what this process sent.
    A completion meant for another request, another bridge session or an
    earlier Illustrator session is refused.

Why there is no digest
    The removed paging route needed SHA-256 because bytes crossed a frame
    boundary in pages that could be lost, duplicated or reordered. Here the bytes never leave one
    file in a per-user temporary directory that only this user's Illustrator
    and this server touch. The remaining threat a digest would address is a
    same-length rewrite by another process running as this user, and such a
    process could equally write a script into Illustrator. A digest would
    also cost the host a pure-ES3 SHA-256 over up to 128 MB. Neither is worth it.

A delivery failure never establishes that the script did not run, so it
settles the job as ``unknown`` and never re-runs it. Files that no live request owns are quarantined, never read as a
result, and never deleted on age alone.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import tempfile
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional

from illustrator_mcp.bridge.transport_constants import FILE_MAX_BYTES, FILE_VERSION

logger = logging.getLogger(__name__)


class PayloadError(ValueError):
    """A result delivery that cannot be applied. Its code is one of C005, C010-C014."""

    def __init__(self, code: str, reason: str, **observed: Any):
        self.code, self.reason, self.observed = code, reason, observed
        super().__init__(f"[{code}] {reason}; host execution is not established by delivery failure; do not replay")

    def response(self, expected: dict) -> dict:
        return {"error": str(self), "execution": "unknown", "jobId": expected["jobId"],
                "requestToken": expected["requestToken"],
                "integrity": {"status": "failed", "reason": self.reason, "code": self.code,
                              **self.observed}}


def _integral_number(value):
    """Preserve invalid types for validation; normalize JSON's integral numbers."""
    return int(value) if type(value) is float and value.is_integer() else value

#: Environment override for the handoff root (tests, or a non-default temp).
ROOT_ENV = "ILLUSTRATOR_MCP_HANDOFF_DIR"
FIELDS = ("version", "jobId", "requestId", "requestToken", "sessionId", "hostSession",
          "documentId", "fileName", "byteLength")
CORRELATION = ("jobId", "requestId", "requestToken", "sessionId", "hostSession", "documentId", "fileName")


def file_name(request_token: str) -> str:
    """The only file name a request may publish under."""
    return "r-" + hashlib.sha256(request_token.encode("utf-8")).hexdigest()[:40] + ".json"


def default_root() -> Path:
    override = os.environ.get(ROOT_ENV)
    return Path(override) if override else Path(tempfile.gettempdir()) / "illustrator-mcp-handoff"


def _host_error_code(error: str) -> str:
    if error in {"stale_host_session", "handoff_file_exists"}:
        return "C013"
    return "C014"


@dataclass
class FileReceiver:
    """One request's expected handoff file. Holds no result bytes in memory."""

    expected: dict
    directory: Path
    failure: Optional[PayloadError] = None

    @property
    def path(self) -> Path:
        return self.directory / self.expected["fileName"]

    def expire(self) -> None:
        """Nothing is buffered here; the file is removed by :meth:`discard`."""

    def finish(self, frame: dict) -> tuple[Any, dict]:
        """Read and check the published file. Raises :class:`PayloadError`."""
        host_error = frame.get("payloadError")
        if host_error:
            raise PayloadError(_host_error_code(str(host_error)), str(host_error))
        handoff = frame.get("fileHandoff")
        if not isinstance(handoff, dict) or set(handoff) != set(FIELDS):
            raise PayloadError("C014", "invalid_file_handoff")
        handoff = {key: _integral_number(value) for key, value in handoff.items()}
        if type(handoff["version"]) is not int or handoff["version"] != FILE_VERSION:
            raise PayloadError("C014", "unsupported_file_handoff")
        length = handoff["byteLength"]
        if type(length) is not int or not 0 <= length <= FILE_MAX_BYTES:
            raise PayloadError("C014", "payload_size_limit", declaredBytes=length)
        for name in CORRELATION:
            wanted = self.expected.get(name)
            if wanted is not None and handoff[name] != wanted:
                raise PayloadError("C013", "identity_mismatch", field=name, expected=wanted, received=handoff[name])
        path = self.path
        try:
            raw = path.read_bytes()
        except FileNotFoundError:
            raise PayloadError("C010", "handoff_file_missing", expectedBytes=length) from None
        except OSError as exc:
            raise PayloadError("C010", "handoff_file_unreadable", detail=str(exc)[:200]) from exc
        if len(raw) != length:
            raise PayloadError("C010", "handoff_length_mismatch", expectedBytes=length, receivedBytes=len(raw))
        try:
            # An unpaired surrogate is read as U+FFFD (the host's UTF-8 writer
            # cannot encode one), the behaviour paging had before it.
            payload = json.loads(raw.decode("utf-8", errors="replace"))
        except ValueError as exc:
            raise PayloadError("C005", "verified_bytes_invalid_json", byteLength=len(raw)) from exc
        return payload, {"status": "verified", "method": "file", "descriptor": handoff, "receivedBytes": len(raw)}

    def discard(self) -> None:
        """Delete the published file and any temporary one; missing is fine."""
        for path in (self.path, self.path.with_name(self.path.name + ".tmp")):
            try:
                path.unlink()
            except FileNotFoundError:
                pass
            except OSError as exc:  # pragma: no cover - reported, never fatal
                logger.warning("Could not delete handoff file %s: %s", path, exc)


@dataclass
class HandoffStore:
    """The handoff directory of one bridge: results and quarantine."""

    root: Path = field(default_factory=default_root)
    unreconciled: list = field(default_factory=list)
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)

    @classmethod
    def for_port(cls, port: int) -> "HandoffStore":
        """The store of the server bound to ``port``.

        Only the process that owns a port may sweep its directory, so a second
        server on another port (a test, an ephemeral bridge) never quarantines
        the files of the live one. Port 0 gets a directory of its own process.
        """
        name = f"port-{port}" if port else f"ephemeral-{os.getpid()}"
        return cls(default_root() / name)

    @property
    def results(self) -> Path:
        return self.root / "results"

    @property
    def quarantine(self) -> Path:
        return self.root / "quarantine"

    def prepare(self) -> Path:
        self.results.mkdir(parents=True, exist_ok=True)
        self.quarantine.mkdir(parents=True, exist_ok=True)
        return self.results

    def receiver(self, expected: dict) -> FileReceiver:
        return FileReceiver(expected, self.prepare())

    def sweep(self) -> int:
        """Quarantine every file a previous process left in the results directory.

        Called once this process owns the bridge port. No live request of this
        process can own those files: they were all dispatched by another.
        """
        if not self.results.is_dir():
            return 0
        self.prepare()
        moved = 0
        for path in self.results.iterdir():
            if path.is_file():
                try:
                    os.replace(path, self.quarantine / path.name)
                    moved += 1
                except OSError as exc:
                    logger.warning("Could not quarantine leftover handoff file %s: %s", path, exc)
        if moved:
            logger.warning("Quarantined %d handoff file(s) left by a previous server process", moved)
        return moved

    def quarantine_completion(self, frame: dict, *, owned: bool = False) -> Optional[dict]:
        """A file completion this process cannot settle: keep it, never apply it.

        ``owned`` means this process dispatched the request, so the file under
        the name derived from its token is moved even when the frame claims
        another name. Otherwise a claimed name that does not match the token is
        recorded and nothing on disk is touched.

        Returns the record written beside the quarantined file, or None when
        the frame is not a file completion.
        """
        handoff = frame.get("fileHandoff")
        token = frame.get("requestToken")
        if not isinstance(handoff, dict) or not isinstance(token, str) or not token:
            return None
        name = file_name(token)
        record = {key: handoff.get(key) for key in FIELDS}
        record.update({"requestToken": token, "jobId": frame.get("jobId"),
                       "connectionGeneration": frame.get("connectionGeneration"),
                       "receivedAt": time.time()})
        if frame.get("integrity", {}).get("status") == "failed":
            record["deliveryFailure"] = frame["integrity"].get("reason")
        self.prepare()
        if handoff.get("fileName") != name and not owned:
            record["file"] = "name_mismatch"
        else:
            source, target = self.results / name, self.quarantine / name
            if source.exists():
                try:
                    os.replace(source, target)
                    record["file"] = "quarantined"
                except OSError as exc:
                    record["file"] = "left_in_place"
                    record["detail"] = str(exc)[:200]
            elif target.exists():
                record["file"] = "quarantined"  # moved by the start sweep
            else:
                record["file"] = "missing"
            tmp = self.results / (name + ".tmp")
            if tmp.exists():
                try:
                    os.replace(tmp, self.quarantine / tmp.name)
                except OSError:
                    pass
        try:
            (self.quarantine / (name + ".completion.json")).write_text(
                json.dumps(record, ensure_ascii=False, indent=1), encoding="utf-8")
        except OSError as exc:  # pragma: no cover - the in-memory record remains
            logger.warning("Could not write quarantine record for %s: %s", name, exc)
        with self._lock:
            self.unreconciled.append(record)
            del self.unreconciled[:-100]
        logger.warning("Quarantined an uncorrelated file completion (%s, file %s)", name, record["file"])
        return record

    def status(self, limit: int = 20) -> dict:
        """Quarantine summary for ``illustrator_connection_status``."""
        entries = []
        now = time.time()
        if self.quarantine.is_dir():
            for path in sorted(self.quarantine.iterdir()):
                if not path.is_file() or path.name.endswith(".completion.json"):
                    continue
                sidecar = self.quarantine / (path.name.removesuffix(".tmp") + ".completion.json")
                correlation = None
                if sidecar.is_file():
                    try:
                        correlation = json.loads(sidecar.read_text(encoding="utf-8"))
                    except (OSError, ValueError):
                        correlation = None
                stat = path.stat()
                entries.append({"name": path.name, "bytes": stat.st_size,
                                "ageSeconds": round(now - stat.st_mtime, 1),
                                "correlation": correlation})
        with self._lock:
            without_file = [r for r in self.unreconciled if r.get("file") != "quarantined"]
        return {"directory": str(self.quarantine), "count": len(entries),
                "oldestAgeSeconds": max((e["ageSeconds"] for e in entries), default=None),
                "entries": entries[:limit], "unreconciledWithoutFile": without_file[-limit:],
                "removal": ("Nothing reads or deletes these automatically. Inspect them, then clear them with "
                            "`illustrator-mcp quarantine clear --older-than 24h` (or --all).")}

    def clear(self, older_than_s: Optional[float] = None) -> dict:
        """Delete quarantined files on the user's explicit request; never called by the server.

        ``older_than_s`` keeps anything modified more recently; None removes every file. A
        correlation sidecar goes with its file, and a sidecar whose file is already gone is
        judged by its own age. Only the quarantine directory is touched: files in ``results``
        may belong to a running request.
        """
        removed, kept, errors = [], [], []
        now = time.time()
        if not self.quarantine.is_dir():
            return {"directory": str(self.quarantine), "removed": removed, "kept": kept, "errors": errors}
        suffix = ".completion.json"
        paths = sorted(p for p in self.quarantine.iterdir() if p.is_file())
        had_payload = {p.name.removesuffix(".tmp") for p in paths if not p.name.endswith(suffix)}

        def consider(path: Path, *, whatever_its_age: bool = False) -> None:
            try:
                if not whatever_its_age and older_than_s is not None and now - path.stat().st_mtime < older_than_s:
                    kept.append(path.name)
                    return
                path.unlink()
                removed.append(path.name)
            except FileNotFoundError:
                pass
            except OSError as exc:
                errors.append({"name": path.name, "error": str(exc)[:200]})

        for path in paths:
            if not path.name.endswith(suffix):
                consider(path)
        for path in paths:
            if not path.name.endswith(suffix):
                continue
            base = path.name[:-len(suffix)]
            if (self.quarantine / base).exists() or (self.quarantine / (base + ".tmp")).exists():
                kept.append(path.name)  # describes a file that is still here
            else:
                consider(path, whatever_its_age=base in had_payload)
        return {"directory": str(self.quarantine), "removed": removed, "kept": kept, "errors": errors}

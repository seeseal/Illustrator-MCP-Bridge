"""The Python SDK: call the service's operations from Python (experimental until 1.0).

    import asyncio
    from illustrator_mcp.sdk import connect

    async def main():
        async with connect() as ai:              # attached if a service runs, else embedded
            outcome = await ai.call("illustrator_execute_script",
                                    {"script": "app.documents.length;", "read_only": True})
            print(outcome.result.execution, outcome.result.data)

    asyncio.run(main())

Two modes with one API (``open``/``close``/``async with``, ``call``, ``job_status``,
``operations``), documented in ``docs/SDK.md``:

* :class:`Illustrator`, embedded: this process owns the bridge to the CEP panel and the
  coordinator, through the process runtime, exactly as the MCP server does when a client starts
  it. If the bridge port is owned by another process (a running ``illustrator-mcp serve`` or an
  MCP client's server), it refuses with :class:`SDKUnavailable`; it never shares the port.
* :class:`AttachedIllustrator`: a running shared service (``illustrator-mcp serve``) runs the
  calls; this client opens a session on its HTTP interface and only encodes and decodes.

Both reach the same entry point (``invoke``: file roots, editing admission) and the front-neutral
dispatch in ``illustrator_mcp.dispatch``: the same argument model, journal, logical job,
deduplication and recovery. A call returns the full outcome (a ``ToolOutcome``). An operation
that fails is a failed outcome, never an exception; exceptions (:class:`IllustratorSDKError`)
mean the call could not be made. Importing this module and calling any operation imports no
``mcp`` code (``tests/test_contract_layers.py``).
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional, Union

from illustrator_mcp import operations
from illustrator_mcp.dispatch import dispatch
from illustrator_mcp.results import ToolOutcome

__all__ = ["AttachedIllustrator", "Illustrator", "IllustratorSDKError", "SDKError", "SDKUnavailable",
           "SDKUnknownOutcome", "ToolOutcome", "connect", "decode_outcome"]

JOB_STATUS = "illustrator_job_status"


class IllustratorSDKError(RuntimeError):
    """A call could not be made. Operation failures are outcomes, not this."""


class SDKUnavailable(IllustratorSDKError):
    """Illustrator or the service cannot be reached: the bridge port is owned elsewhere, no panel
    connected, no service running, or the service stopped or became unreachable during a call.

    After an unreachable service during a call, the call's outcome is unknown: ask
    ``job_status`` (with the same ``jobId``) once the service is back before resending.
    """


class SDKError(IllustratorSDKError):
    """The HTTP interface refused a request before it reached an operation (a protocol error)."""

    def __init__(self, status: int, code: str, message: str):
        self.http_status, self.code = status, code
        super().__init__(f"{status} {code}: {message}")


class SDKUnknownOutcome(IllustratorSDKError):
    """An operation call was sent, but its reply cannot be read as a result: the operation may
    have run. Never treat this as success or failure. Ask ``job_status`` with
    ``submitted_job_id`` (when there is one) before resending.

    ``cause`` uses the Rust client's names: ``Timeout`` and ``ConnectionLost`` (the request was
    sent but no full reply arrived), ``ServerError`` (a 5xx), ``UndecodableReply`` (not JSON, or
    no readable ``result``), ``UnexpectedStatus`` (a status an operation call does not answer
    with), ``MissingSchemaVersion``, ``IncompatibleSchema`` (a ``schemaVersion`` this SDK does
    not read) and ``UnrecognizedExecution`` (an ``execution`` value it does not know).

    ``submitted_job_id`` is the ``jobId`` the call itself sent, or ``None``. ``reported_job_id``
    is ``result.jobId`` of a decoded reply; it may name another job (for example the one that
    blocked this call), so recovery never asks about it in place of the submitted ID. ``body``
    is the reply as parsed JSON, or its text, or ``None`` when no reply arrived.
    """

    def __init__(self, cause: str, message: str, *, http_status: Optional[int] = None,
                 submitted_job_id: Optional[str] = None, reported_job_id: Optional[str] = None,
                 body: Any = None):
        self.cause, self.http_status, self.body = cause, http_status, body
        self.submitted_job_id, self.reported_job_id = submitted_job_id, reported_job_id
        hint = (f"ask job_status({submitted_job_id!r}) before resending" if submitted_job_id
                else "the call carried no jobId: inspect the document before resending")
        super().__init__(f"outcome unknown ({cause}): {message}; {hint}")


def _not_sent():
    """httpx errors raised before the request left this process: nothing reached the service."""
    import httpx
    return (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout, httpx.UnsupportedProtocol,
            httpx.ProxyError, httpx.LocalProtocolError)


#: The ``result.schemaVersion`` values this SDK reads.
SUPPORTED_RESULT_SCHEMA_VERSIONS = ("1.1", "1.2")


def _job_status_params(job_id: str, options: Dict[str, Any]) -> Dict[str, Any]:
    return {"jobId": job_id, **options}


class Illustrator:
    """An embedded session with Illustrator: this process owns the bridge.

    ``runtime`` lets a caller supply its own runtime context (for example a fake host in tests);
    without it the process runtime is used and :meth:`open` starts its bridge.
    """

    mode = "embedded"

    def __init__(self, *, runtime: Any = None, panel_timeout: float = 30.0, require_panel: bool = True):
        self._runtime = runtime
        self.panel_timeout = panel_timeout
        self.require_panel = require_panel
        self._owns_bridge = False

    # -- lifecycle ------------------------------------------------------------
    async def open(self) -> "Illustrator":
        operations.load()
        if self._runtime is not None:
            return self
        import asyncio
        import socket
        import time
        from illustrator_mcp.config import config
        from illustrator_mcp.runtime import get_runtime
        runtime = get_runtime()
        owned_here = runtime.bridge is not None and runtime.bridge.is_running()
        if not owned_here:
            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
                probe.settimeout(0.5)
                if probe.connect_ex(("127.0.0.1", config.ws_port)) == 0:
                    raise SDKUnavailable(
                        f"port {config.ws_port} is owned by another process (a running illustrator-mcp "
                        "service or an MCP client's server); the embedded SDK does not share the bridge. "
                        "Use AttachedIllustrator (or connect()) to use a running service, or stop that owner.")
        bridge = runtime.get_bridge()
        self._owns_bridge = not owned_here
        if self.require_panel:
            deadline = time.monotonic() + self.panel_timeout
            while not bridge.is_connected():
                if time.monotonic() >= deadline:
                    await self.close()
                    raise SDKUnavailable("no CEP panel connected; open Illustrator and Window > Extensions > MCP Control")
                await asyncio.sleep(0.25)
        return self

    async def close(self) -> None:
        if self._owns_bridge:
            from illustrator_mcp.runtime import get_runtime
            get_runtime().shutdown()
            self._owns_bridge = False

    async def __aenter__(self) -> "Illustrator":
        return await self.open()

    async def __aexit__(self, *exc_info) -> None:
        await self.close()

    # -- calls ----------------------------------------------------------------
    async def call(self, name: str, params: Optional[Dict[str, Any]] = None, *, session: Any = None) -> ToolOutcome:
        """Run one operation and return its outcome. ``session`` is the caller identity for
        editing ownership (tests and the conformance runner); omit it."""
        from illustrator_mcp.invoke import invoke
        arguments = {"params": dict(params or {})}
        if self._runtime is None:
            return await invoke(name, arguments, dispatch=dispatch, session=session)
        from illustrator_mcp.runtime import use_runtime
        with use_runtime(self._runtime):
            return await invoke(name, arguments, dispatch=dispatch, session=session)

    async def job_status(self, job_id: str, **options: Any) -> ToolOutcome:
        """The status of job ``job_id`` (``illustrator_job_status``); ``options`` are its other
        parameters, for example ``acknowledge_unknown``."""
        return await self.call(JOB_STATUS, _job_status_params(job_id, options))

    @staticmethod
    def operations() -> List[str]:
        """The names of every operation, typed batches included."""
        return [op.name for op in operations.load()]


def decode_outcome(body: Dict[str, Any], *, submitted_job_id: Optional[str] = None) -> ToolOutcome:
    """A ``ToolOutcome`` from the HTTP interface's invoke reply (docs/HTTP_API.md).

    Raises :class:`SDKUnknownOutcome` when the reply is not a result this SDK can read: no
    ``result`` object, a missing or unsupported ``schemaVersion``, an unfamiliar ``execution``,
    or a result that does not validate. ``submitted_job_id`` is the ``jobId`` the call sent, if
    any; ``result.jobId`` is kept separately as the exception's ``reported_job_id``.
    """
    from pydantic import ValidationError

    from illustrator_mcp.results import CanonicalResult, ExecutionStatus, ImageAttachment, TextAttachment
    result = body.get("result") if isinstance(body, dict) else None
    if not isinstance(result, dict):
        raise SDKUnknownOutcome("UndecodableReply", "the reply has no result object",
                                submitted_job_id=submitted_job_id, body=body)
    ids = {"submitted_job_id": submitted_job_id,
           "reported_job_id": result.get("jobId") if isinstance(result.get("jobId"), str) else None}
    if "schemaVersion" not in result:
        raise SDKUnknownOutcome("MissingSchemaVersion", "the result has no schemaVersion", body=body, **ids)
    if result["schemaVersion"] not in SUPPORTED_RESULT_SCHEMA_VERSIONS:
        raise SDKUnknownOutcome("IncompatibleSchema", f"result schemaVersion {result['schemaVersion']!r} is not one "
                                f"this SDK reads {SUPPORTED_RESULT_SCHEMA_VERSIONS}", body=body, **ids)
    # An unfamiliar string; a missing or non-string execution fails validation below instead.
    if isinstance(result.get("execution"), str) and result["execution"] not in {s.value for s in ExecutionStatus}:
        raise SDKUnknownOutcome("UnrecognizedExecution", f"execution {result.get('execution')!r} is not one this SDK "
                                "knows", body=body, **ids)
    try:
        decoded = CanonicalResult.model_validate(result)
        attachments = [ImageAttachment(data=a["data"], mime_type=a["mimeType"]) if a.get("type") == "image"
                       else TextAttachment(text=a["text"]) for a in body.get("attachments") or []]
    except (ValidationError, KeyError, TypeError, AttributeError) as exc:
        raise SDKUnknownOutcome("UndecodableReply", f"the result does not validate ({type(exc).__name__})",
                                body=body, **ids) from exc
    return ToolOutcome(result=decoded, attachments=attachments)


class AttachedIllustrator:
    """The SDK attached to a running shared service (``illustrator-mcp serve``) over its HTTP
    interface.

        async with AttachedIllustrator() as ai:          # finds the service and its secret
            outcome = await ai.call("illustrator_execute_script", {"script": "1;", "read_only": True})

    The service runs the call; this client only encodes and decodes. ``open`` starts a client
    session and ``close`` ends it, which frees editing ownership if this session held it.

    A call to an operation that takes an optional ``jobId`` and was given none is sent with a
    generated one (``py-`` and 32 hex digits), as the Rust client does, so that a lost reply can
    still be reconciled with ``job_status``: it is the exception's ``submitted_job_id`` and the
    result's ``jobId``. ``assign_job_ids=False`` turns that off.
    """

    mode = "attached"

    def __init__(self, url: Optional[str] = None, secret: Optional[str] = None, *, transport: Any = None,
                 timeout: float = 600.0, assign_job_ids: bool = True):
        self.url, self.secret, self.transport, self.timeout = url, secret, transport, timeout
        self.assign_job_ids = assign_job_ids
        self.session_id: Optional[str] = None
        self._client = None
        self._meta: Optional[Dict[str, Any]] = None

    async def open(self) -> "AttachedIllustrator":
        import httpx
        if self.url is None or self.secret is None:
            from illustrator_mcp.service import discover
            found = discover()
            if not found:
                raise SDKUnavailable("no Illustrator MCP service is running (start it with: illustrator-mcp serve)")
            self.url = self.url or f"http://127.0.0.1:{found['port']}"
            self.secret = self.secret or found["secret"]
        # trust_env=False: the service is on loopback; an environment proxy would get the requests
        # and the secret (K2.3), as the Rust client's .no_proxy() prevents.
        from illustrator_mcp import service_settings
        # The policy header: this process's own file roots apply to its calls too (D4).
        headers = {"Authorization": f"Bearer {self.secret}",
                   service_settings.CLIENT_POLICY_HEADER: service_settings.encode(service_settings.client_policy())}
        self._client = httpx.AsyncClient(base_url=self.url, transport=self.transport, timeout=self.timeout,
                                         headers=headers, trust_env=False)
        try:
            self._meta = await self._request("GET", "/v0/meta")
            self.session_id = (await self._request("POST", "/v0/sessions"))["sessionId"]
        except BaseException:
            await self._client.aclose()
            self._client = None
            raise
        return self

    async def close(self) -> None:
        if self._client is None:
            return
        try:
            if self.session_id is not None:
                await self._request("DELETE", f"/v0/sessions/{self.session_id}")
        except SDKUnavailable:
            pass  # the service is gone, and its sessions with it
        except SDKError as exc:
            # A restarted service does not know this session: it is closed already. Raising here
            # would replace the exception of the body of `async with` (K2.6).
            if exc.code != "UNKNOWN_SESSION":
                raise
        finally:
            self.session_id = None
            await self._client.aclose()
            self._client = None

    async def __aenter__(self) -> "AttachedIllustrator":
        return await self.open()

    async def __aexit__(self, *exc_info) -> None:
        await self.close()

    async def call(self, name: str, params: Optional[Dict[str, Any]] = None) -> ToolOutcome:
        """Run one operation in the service and return its outcome. A reply that cannot be read
        as a result raises :class:`SDKUnknownOutcome`: the operation may have run."""
        params = dict(params or {})
        sent = None
        if name != JOB_STATUS:  # a status call's jobId is its target, not a submission
            # The service accepts both spellings and uses jobId when both are present.
            for key in ("jobId", "job_id"):
                if isinstance(params.get(key), str):
                    sent = params[key]
                    break
            if sent is None and self.assign_job_ids and self._takes_optional_job_id(name):
                import secrets
                sent = params["jobId"] = "py-" + secrets.token_hex(16)
        body = await self._request("POST", "/v0/invoke", {"operation": name, "params": params},
                                   submitted_job_id=sent)
        return decode_outcome(body, submitted_job_id=sent)

    def _takes_optional_job_id(self, name: str) -> bool:
        """Whether the service's metadata gives ``name`` an optional ``jobId`` (an operation it
        does not list gets no generated ID, as in the Rust client)."""
        for op in (self._meta or {}).get("operations") or []:
            if isinstance(op, dict) and op.get("name") == name:
                schema = op.get("inputSchema") if isinstance(op.get("inputSchema"), dict) else {}
                properties = schema.get("properties") if isinstance(schema.get("properties"), dict) else {}
                return "jobId" in properties and "jobId" not in (schema.get("required") or [])
        return False

    async def job_status(self, job_id: str, **options: Any) -> ToolOutcome:
        """The status of job ``job_id``; ``options`` as for :meth:`Illustrator.job_status`.

        A status read that gets no full reply raises :class:`SDKUnavailable`: reading a status
        changes nothing, so the answer is to ask again once the service is back (K2.6)."""
        if options:
            return await self.call(JOB_STATUS, _job_status_params(job_id, options))
        try:
            body = await self._request("GET", f"/v0/jobs/{job_id}")
        except SDKUnknownOutcome as exc:
            if exc.cause in ("Timeout", "ConnectionLost"):
                raise SDKUnavailable(f"no full reply to the status read of job {job_id!r} ({exc.cause}); "
                                     f"reading a status changes nothing: ask job_status({job_id!r}) again "
                                     "once the service is back") from exc
            raise
        return decode_outcome(body)

    def operations(self) -> List[str]:
        """The names of every operation the service offers (read when the session opened)."""
        if self._meta is None:
            raise SDKUnavailable("not open; use `async with AttachedIllustrator() as ai` or `await ai.open()`")
        return [op["name"] for op in self._meta.get("operations", [])]

    async def metadata(self) -> Dict[str, Any]:
        """The service's ``GET /v0/meta``: versions and each operation's input schema."""
        return await self._request("GET", "/v0/meta")

    async def _request(self, method: str, path: str, body: Optional[Dict[str, Any]] = None, *,
                       submitted_job_id: Optional[str] = None) -> Dict[str, Any]:
        """One request. For an operation call (``POST /v0/invoke``, ``GET /v0/jobs/...``) a reply
        that is neither a ``200`` JSON object nor a refusal (a ``/v0/`` problem or a guard
        refusal) raises :class:`SDKUnknownOutcome`; for other requests it raises
        :class:`SDKError`."""
        import httpx
        _NOT_SENT = _not_sent()
        operation = path == "/v0/invoke" or path.startswith("/v0/jobs/")
        if self._client is None:
            raise SDKUnavailable("not open; use `async with AttachedIllustrator() as ai` or `await ai.open()`")
        headers = {"Illustrator-Session": self.session_id} if self.session_id else {}
        try:
            response = await self._client.request(method, path, json=body, headers=headers)
        except _NOT_SENT as exc:
            raise SDKUnavailable(f"the service at {self.url} could not be reached during {method} {path} "
                                 f"({type(exc).__name__}: {exc}). If this was an operation call, its outcome "
                                 "is unknown: once the service is back, ask job_status with its jobId "
                                 "before resending.") from exc
        except httpx.TransportError as exc:
            # The request may have reached the service: the reply was cut off, timed out or lost.
            if not operation:
                raise SDKUnavailable(f"the service at {self.url} stopped answering during {method} {path} "
                                     f"({type(exc).__name__}: {exc})") from exc
            cause = "Timeout" if isinstance(exc, httpx.TimeoutException) else "ConnectionLost"
            raise SDKUnknownOutcome(cause, f"no full reply to {method} {path} ({type(exc).__name__}: {exc})",
                                    submitted_job_id=submitted_job_id) from exc
        status = response.status_code
        try:
            payload = response.json()
        except ValueError:
            payload = None
        raw = payload if payload is not None else response.text
        if operation and status >= 500:
            raise SDKUnknownOutcome("ServerError", f"the service answered {method} {path} with {status}",
                                    http_status=status, submitted_job_id=submitted_job_id, body=raw)
        error = payload.get("error") if isinstance(payload, dict) else None
        refusal = 400 <= status < 500 and (isinstance(error, dict) or (status in (401, 403, 421)
                                                                        and isinstance(error, str)))
        if operation and not refusal and (status != 200 or not isinstance(payload, dict)):
            cause = "UndecodableReply" if status == 200 else "UnexpectedStatus"
            raise SDKUnknownOutcome(cause, f"the service answered {method} {path} with {status}",
                                    http_status=status, submitted_job_id=submitted_job_id, body=raw)
        if payload is None:
            raise SDKError(status, "BAD_RESPONSE", f"the service answered {method} {path} with non-JSON content")
        if response.status_code >= 400:
            error = payload.get("error") if isinstance(payload.get("error"), dict) else \
                {"code": "HTTP_" + str(response.status_code), "message": str(payload.get("error", payload))}
            raise SDKError(response.status_code, error.get("code", "?"), error.get("message", ""))
        return payload


Client = Union[Illustrator, AttachedIllustrator]


def connect(mode: str = "auto", **options: Any) -> Client:
    """An unopened client: use it with ``async with``.

    ``mode`` is ``"attached"`` (a running ``illustrator-mcp serve``), ``"embedded"`` (this process
    owns the bridge) or ``"auto"``: attached when a service is running, embedded otherwise.
    ``options`` go to the chosen class.
    """
    if mode == "auto":
        from illustrator_mcp.service import discover
        mode = "attached" if discover() else "embedded"
    if mode == "attached":
        return AttachedIllustrator(**options)
    if mode == "embedded":
        return Illustrator(**options)
    raise ValueError(f"mode must be 'auto', 'attached' or 'embedded', not {mode!r}")

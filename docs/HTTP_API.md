# HTTP interface (experimental, contract 0.1)

A local JSON interface to the shared Illustrator service. It is the entry point for clients
that are not MCP clients and not Python: the Rust client in `rust/illustrator-client`, scripts, other tools. It is a front
like the MCP server and the Python SDK. Every call runs through the same entry point, coordinator,
bridge and job ledger, and returns the same canonical result
(SERVICE_CONTRACT.md S1 to S5, S27 to S33).

**Experimental.** The paths are under `/v0/` and every reply carries `contractVersion` (`0.1`).
A `0.x` version may change incompatibly. A client should check `contractVersion` and the
result's `schemaVersion`, and nothing else. `schemaVersion` is `1.2` since 4.1.0 (it added the verification status `review_required`); refuse a version you do not know.

## Connecting

The interface exists only in the shared service: the one an MCP client starts by default since
4.1.0, or one started with `illustrator-mcp serve`. An MCP client's own embedded server
(`START_MODE=embedded`) does not offer it.

| What | Where |
| --- | --- |
| Address | `http://127.0.0.1:<port>`; port 8091 by default (setting `SERVICE_PORT`), also in the service record (`illustrator-mcp status`) |
| Secret | The per-user service secret: `service-secret` in the state directory (`%LOCALAPPDATA%\illustrator-mcp` on Windows, `$XDG_STATE_HOME/illustrator-mcp` or `~/.local/state/illustrator-mcp` elsewhere) |
| Every request | `Authorization: Bearer <secret>`; `Host` must be `127.0.0.1:<port>` or `localhost:<port>`; no `Origin` header |
| Refused otherwise | `401` (no or wrong secret), `421` (another Host), `403` (any Origin) |

The Python SDK finds the address and secret itself (`AttachedIllustrator()`).

### Discovery files

Both are written by `illustrator-mcp serve` in the state directory. `ILLUSTRATOR_MCP_STATE_DIR`
overrides the directory.

| File | Content |
| --- | --- |
| `service.json` | `{"pid", "port", "url", "started"}`. Use `port`. `url` is the **MCP** endpoint (`http://127.0.0.1:<port>/mcp`), not the base of these routes. A stale record (the service exited without removing it) points at a port nothing answers. |
| `service-secret` | The secret as text; surrounding whitespace is not part of it. |

### Guard refusals

The guard answers before any route, so its refusals are not `/v0/` protocol errors. Their body
is `{"error": "<message>"}`: a string, with no `code` and no `contractVersion`.

| Status | Body |
| --- | --- |
| 401 | `{"error": "Missing or wrong service secret"}` |
| 403 | `{"error": "Requests with an Origin are refused"}` |
| 421 | `{"error": "Host is not this loopback service"}` |

A client tells the two shapes apart by status: 401, 403 and 421 come only from the guard. Neither
reached an operation.

## Routes

All bodies are JSON (`application/json`, UTF-8).

| Method and path | Request | Reply |
| --- | --- | --- |
| `GET /v0/meta` | | `200 {"contractVersion", "resultSchemaVersion", "serviceVersion", "sessionHeader", "operations": [{"name", "description", "annotations", "inputSchema"}]}` |
| `POST /v0/sessions` | | `201 {"contractVersion", "sessionId"}` |
| `DELETE /v0/sessions/{sessionId}` | | `200 {"contractVersion", "closed"}`, or `404` |
| `POST /v0/invoke` | header `Illustrator-Session`; body `{"operation": "<name>", "params": {...}, "detail"?: "full" \| "compact"}` | `200 {"contractVersion", "result", "attachments"}`; with `"detail": "compact"`, `result` is the compact object and the reply adds `"detail": "compact"` |
| `GET /v0/jobs/{jobId}` | header `Illustrator-Session` | `200 {"contractVersion", "result", "attachments"}`: the `illustrator_job_status` operation for that job |

`inputSchema` is the JSON Schema of `params` for that operation. `illustrator_execute_task`
(typed batches) is listed, whether or not the MCP listing shows it.

### Replies

**A call that reaches an operation always answers `200`**, whatever its outcome:

```json
{"contractVersion": "0.1",
 "result": {"schemaVersion": "1.2", "tool": "illustrator_execute_script", "jobId": "job_3f2a…",
            "execution": "succeeded", "ok": true, "data": 1,
            "effects": {"created": [], "modified": [], "deleted": [], "complete": false, …},
            "error": null, "warnings": [], "diagnostics": {…}},
 "attachments": [{"type": "image", "mimeType": "image/png", "data": "<base64>"},
                 {"type": "text", "text": "…"}]}
```

`result` validates against
[schemas/canonical_result.schema.json](../illustrator_mcp/schemas/canonical_result.schema.json).
Read `result.execution`: `succeeded`, `partial`, `failed` or `unknown`. A call refused before
anything ran (file roots, editing ownership, a full queue, an undeclared argument, a job ID
outside the pattern) is `failed` with `diagnostics.dispatched: false`.

**A protocol error answers `4xx`** and reached no operation:

```json
{"contractVersion": "0.1", "error": {"code": "SESSION_REQUIRED", "message": "…"}}
```

| Status | `error.code` | When |
| --- | --- | --- |
| 400 | `BAD_REQUEST` | The body is not `{"operation": <string>, "params": <object>}` |
| 400 | `SESSION_REQUIRED` | No `Illustrator-Session` header |
| 404 | `UNKNOWN_SESSION` | The session is not open |
| 404 | `NO_ROUTE` | No such route |
| 413 | `TOO_LARGE` | The body is over 8 MB |

## Sessions and editing ownership

A session is one client: it has its own document pin, and it is the unit of editing ownership.

- **Open one** before calling, and send its ID in `Illustrator-Session` on every call.
- **Close it** when done (`DELETE /v0/sessions/{id}`). Closing frees editing ownership if the
  session held it, as an MCP client disconnecting does. Jobs it started are kept; their status
  stays readable.
- **No expiry.** A session stays open until it is closed or the service stops.
- **One editing owner** across all clients of the service, MCP or HTTP. The first client to
  mutate becomes the owner. Another client's mutations are refused with `OWNERSHIP_REQUIRED`,
  `dispatched: false`. Reads still run.

**Recovering from an abandoned owner.** A client that stops without closing its session keeps
editing ownership. To free it:

1. See who owns editing: `illustrator-mcp status` shows `editingOwner`.
2. Release it: `illustrator-mcp release` (or `POST /control/release` with the secret). This is
   refused while that owner has a job that is active or `unknown` awaiting Illustrator; resolve
   that job first with `GET /v0/jobs/{jobId}` (or `illustrator_job_status`).
3. The released session cannot take ownership back implicitly (`OWNERSHIP_RELEASED`). The next
   client to mutate becomes the owner.

## Jobs, retries and unknown outcomes

The same rules as every front (SERVICE_CONTRACT S13 to S19):

- Send your own `jobId` in `params` to make a call safe to resend. If a response is lost, send
  the same request with the same `jobId`. You get the retained outcome
  (`diagnostics.deduplicated: true`, `replayed: false`), and the operation does not run again.
  A changed request under the same `jobId` is refused.
- A call refused before it started (`diagnostics.dispatched: false`) may be resent with the
  same `jobId` and runs.
- `execution: "unknown"` means the effect is not known. **Do not retry it.** Read
  `GET /v0/jobs/{jobId}`. A late completion leaves the job `unknown`: it proves only that one
  Illustrator evaluation ended. The job is settled from Illustrator's job ledger when the
  service has no late completion for it, in practice after a restart (EXECUTION_MODEL E6).
- Deduplication lasts 900 s (at most 500 jobs) in the service and 900 s (at most 100) in
  Illustrator. It is not exactly-once.

## Differences from the MCP front

| | MCP | HTTP |
| --- | --- | --- |
| An argument the operation does not declare | Refused since I2 (2026-11-17), with the valid names | Refused: `E_INVALID_PARAMS`, `dispatched: false`, `diagnostics.undeclaredArguments` |
| Result | Compact by default (`detail`) | Full by default; `"detail": "compact"` on `/v0/invoke` returns the same compact object (since I6, 2026-11-19) |
| Typed batches (`illustrator_execute_task`) | Listed only with `ILLUSTRATOR_MCP_ENABLE_EXECUTE_TASK` | Always available |
| Progress notifications | Yes | No |

The argument check only refuses; a call it accepts runs exactly as through any other front. The full
table of differences between the three fronts is in SERVICE_CONTRACT.md, "Differences between fronts". Both
fronts refuse undeclared arguments since I2.

## Job status data

The `data` of an `illustrator_job_status` reply is described by
[schemas/job_status_data.schema.json](../illustrator_mcp/schemas/job_status_data.schema.json):
a job record with its reconciliation, an acknowledgement, an export finalisation (no job
record), or a retired probe.

## Not offered

No streaming or progress, cancellation, pagination, generated clients, or remote access: the
service listens on loopback only. Long calls block until done (the SDK's default HTTP timeout is
600 s).

## Example

```sh
SECRET=$(cat ~/.local/state/illustrator-mcp/service-secret); BASE=http://127.0.0.1:8091
SID=$(curl -s -X POST -H "Authorization: Bearer $SECRET" $BASE/v0/sessions | jq -r .sessionId)
curl -s -X POST -H "Authorization: Bearer $SECRET" -H "Illustrator-Session: $SID" \
     -H 'content-type: application/json' $BASE/v0/invoke \
     -d '{"operation":"illustrator_execute_script","params":{"script":"app.documents.length;","read_only":true,"jobId":"docs-count-1"}}'
curl -s -X DELETE -H "Authorization: Bearer $SECRET" $BASE/v0/sessions/$SID
```

# Python SDK

Call Illustrator's operations from Python, without an MCP client. Experimental until 1.0: the
names below may still change, and changes are recorded in the release notes.

- [Install and check](#install-and-check)
- [Two modes](#two-modes)
- [API](#api)
- [Results and errors](#results-and-errors)
- [Jobs, retries and unknown outcomes](#jobs-retries-and-unknown-outcomes)
- [Editing ownership and sessions](#editing-ownership-and-sessions)
- [Limits](#limits)
- [Troubleshooting](#troubleshooting)

Runnable examples are in [`examples/`](../examples/README.md).

## Install and check

The SDK is part of the `illustrator-mcp` package; the CEP panel (MCP Control) is installed
separately, once. Both steps are in the [installation guide](INSTALL.md). Then:

```text
illustrator-mcp doctor
```

reports the package version, whether the panel is installed, whether a service is running,
who holds the bridge port, and whether the panel is connected. It changes nothing.

## Two modes

| Mode | Class | Who owns the bridge (port 8081) | Use it when |
| --- | --- | --- | --- |
| Embedded | `Illustrator` | This Python process | A script is the only client of Illustrator |
| Attached | `AttachedIllustrator` | The running shared service | Other clients (an MCP client, another script) use Illustrator too |

`connect()` picks for you: attached when a service is running, embedded otherwise.

```python
import asyncio
from illustrator_mcp.sdk import connect

async def main():
    async with connect() as ai:
        outcome = await ai.call("illustrator_execute_script",
                                {"script": "app.documents.length;", "read_only": True})
        print(ai.mode, outcome.result.execution, outcome.result.data)

asyncio.run(main())
```

Both modes run every call through the same code: file roots, editing ownership, argument
validation, the job coordinator, deduplication, the journal and recovery. Their results are the
same canonical result an MCP client receives.

- **Embedded** refuses to open when port 8081 is already owned (a running service, or an MCP
  client's server). It waits up to `panel_timeout` seconds (default 30) for the panel to connect;
  `require_panel=False` skips the wait.
- **Attached** finds the service and its secret on this machine
  (`%LOCALAPPDATA%\illustrator-mcp` on Windows, `~/.local/state/illustrator-mcp` elsewhere). Since 4.1 an
  MCP client starts the service by default, so it is usually running; otherwise start it with
  `illustrator-mcp serve` and stop it with `illustrator-mcp stop`. Pass `url=` and `secret=` to
  connect explicitly. Your process's own `READ_ROOTS` and `WRITE_ROOTS` confine its calls on
  the service too, and paths must be absolute there.

## API

Both classes have the same methods.

| Member | Does |
| --- | --- |
| `async with client as ai` / `await ai.open()`, `await ai.close()` | Open and close. Attached, `open` starts a session and `close` ends it. Embedded, `close` stops the bridge this client started. |
| `await ai.call(name, params)` | Run one operation; returns a `ToolOutcome`. |
| `await ai.job_status(job_id, **options)` | `illustrator_job_status` for that job; `options` are its other parameters, such as `acknowledge_unknown`. |
| `ai.operations()` | The operation names. |
| `ai.mode` | `"embedded"` or `"attached"`. |
| `connect(mode="auto", **options)` | An unopened client: `"auto"`, `"embedded"` or `"attached"`; `options` go to the class. |
| `AttachedIllustrator.metadata()` | The service's `GET /v0/meta`: versions and each operation's input schema. |

The operations and their parameters are the MCP tools' (listed in the README).
`AttachedIllustrator.metadata()` returns each operation's JSON input schema, and the typed-batch
tasks are described by the `illustrator://ops` resources of the MCP server.
`illustrator_execute_task` (typed batches) is always available through the SDK.

Parameters use the tools' names (`jobId`, `read_only`, `return_preview` ...). Set
`"return_preview": False` on a mutation when you do not want a preview image attached.

## Results and errors

A call returns `ToolOutcome`:

- `outcome.result`: the canonical result (`illustrator_mcp.results.CanonicalResult`, JSON Schema
  in `illustrator_mcp/schemas/canonical_result.schema.json`). The fields a caller usually reads:

  | Field | Meaning |
  | --- | --- |
  | `execution` | `succeeded`, `partial`, `failed`, `unknown` (also `queued`, `running` in job status) |
  | `error.code`, `error.message` | Why it failed |
  | `data` | What the operation returned (a raw script: its last expression) |
  | `effects.created` / `modified` / `deleted`, `effects.complete` | What changed; `complete` says whether the lists are the whole story (never for a raw script) |
  | `verification`, `recovery` | What was checked; what was restored after a failure. `verification.status` is `not_requested`, `passed`, `failed`, `unavailable` (a check was wanted but could not be performed, or its evidence is incomplete) or `review_required` (the check completed and found places that need visual inspection; neither a pass nor a failure). Treat any value you do not know as not passed. |
  | `jobId` (`result.job_id`) | The job, for `job_status` |
  | `diagnostics.dispatched` | `False`: nothing reached Illustrator |
  | `diagnostics.deduplicated` | `True`: an earlier identical call's result, not a new run |

- `outcome.attachments`: images (`ImageAttachment`, base64 PNG) and text notes, in order.

**An operation that fails is an outcome, never an exception.** That includes an unknown
argument (`E_UNKNOWN_PARAMETER`, with the closest valid name; over HTTP the earlier
`E_INVALID_PARAMS` with `undeclaredArguments`), invalid arguments (`E_INVALID_PARAMS`), an
unknown operation (`E_UNKNOWN_OPERATION`), a path outside the configured file roots
(`PATH_OUTSIDE_ROOTS`), a mutation without editing ownership (`OWNERSHIP_REQUIRED`), a call
aimed at a document that is not active (`DOCUMENT_MISMATCH`, with the `activate` call in
`error.nextStep`), and a script that throws (`S005` to `S008` by error type, otherwise
`SCRIPT_EXCEPTION`, with Illustrator's message and `error.line` in your script). Arguments are
checked before anything is dispatched, in both modes; see the
migration note, section 9.

**Exceptions mean the call could not be made, or its reply could not be read.** All derive
from `IllustratorSDKError`:

| Exception | When |
| --- | --- |
| `SDKUnavailable` | No panel connected (embedded), port 8081 owned elsewhere (embedded), no service running (attached), or the service could not be reached when a call started (attached). |
| `SDKError` | The HTTP interface refused the request (attached): `http_status` and `code`, for example `UNKNOWN_SESSION`. |
| `SDKUnknownOutcome` | Attached: the call was sent, but no readable result came back. Examples: a reply that timed out or was cut off, a 5xx, a body that is not JSON, no `result`, a missing or unsupported `schemaVersion`, an unfamiliar `execution`. The operation may have run: treat it like an `unknown` outcome. Attributes: `cause`; `http_status`; `submitted_job_id`, the `jobId` your call sent (ask `job_status` with it before resending); `reported_job_id`, the reply's `jobId`, which may name another job, such as one that blocked yours; and `body`. Since 4.1 this replaces `SDKUnavailable` and `SDKError` for these cases, which said the call had not run; it is a sibling of both, so catch it by name or as `IllustratorSDKError` (MIGRATION_4.1.md, section 3). A `job_status` read that gets no reply raises `SDKUnavailable` instead: reading changes nothing, so ask again. |

## Jobs, retries and unknown outcomes

Give each mutation a `jobId` you choose: up to 128 characters, starting with a letter or digit,
then letters, digits, `.`, `_`, `:` or `-`. Attached, a call to an operation that takes a
`jobId` and was given none is sent with a generated one (`py-` and 32 hex digits): it is the
result's `jobId` and an `SDKUnknownOutcome`'s `submitted_job_id`, so even such a call can be
reconciled. `AttachedIllustrator(assign_job_ids=False)` turns that off.

- Resending the **same** request under the same `jobId` does not run it again: the result says
  `diagnostics.deduplicated: true`.
- A **different** request under a used `jobId` is refused.
- An **`unknown`** outcome (a timeout, a lost connection, a service that went away) may or may
  not have run. Never resend it blindly: ask `job_status(jobId)`.
  - While the job is `awaitingHost: true`, Illustrator has not answered; the service refuses
    every new job until it does.
  - Once the reply has arrived late (`awaitingHost: false`, `outcomeSource:
    late_host_callback`), the service accepts new work, and the host's result is retained in
    the status. The job itself stays `unknown` for good: the server does not claim the logical
    job succeeded, and the same `jobId` returns that retained outcome instead of running again.
  - Inspect the document before redoing any of the work. `job_status(jobId,
    acknowledge_unknown="<your reason>")` records that you checked; it is a record, not a
    condition for new work.
- A call refused before dispatch (`diagnostics.dispatched: false`) may be sent again.

Deduplication is bounded: records last 15 minutes, at most 500, and a service restart loses
them. There is no exactly-once execution (the execution model gives the rules).

## Editing ownership and sessions

One client owns editing at a time; others may read through the read operations
(`illustrator_query_items`, `illustrator_get_document`, `illustrator_observe` ...). A raw script
always needs ownership, even with `read_only`, because raw code cannot be confined to reading.

- The first client to mutate takes ownership when nobody holds it.
- Closing an attached client ends its session and frees ownership.
- A client that dies without closing keeps ownership. Free it with `illustrator-mcp release`
  (check the owner first with `illustrator-mcp status`). Release is refused while that client
  has an unresolved job; resolve it with `job_status` first.
- Sessions do not expire.

Embedded, the SDK process is the only client, and ownership does not come into play.

## Limits

- Experimental API, contract version `0.1` on the HTTP side.
- Deduplication is bounded and not durable; no exactly-once execution.
- A typed batch is not a transaction unless `atomic` is admitted.
- A late completion does not settle an `unknown` job in the same service process.
- One Illustrator, one panel, one owner of port 8081 per machine user.
- The SDK is asynchronous (`asyncio`); there is no synchronous wrapper.
- Python 3.10 to 3.12; Windows is the tested platform.

In the development repository, each limit is tied to a numbered, tested rule of the
service contract.

## Troubleshooting

Start with `illustrator-mcp doctor`.

| Symptom | Cause and fix |
| --- | --- |
| `SDKUnavailable: port 8081 is owned by another process` | A service or an MCP client's server runs. Use attached mode (`connect()` does), or stop the other owner. |
| `SDKUnavailable: no CEP panel connected` | Open Illustrator and **Window > Extensions > MCP Control**. Check the panel's address is `ws://127.0.0.1:8081`. |
| `SDKUnavailable: no Illustrator MCP service is running` | Start any MCP client that uses Illustrator (it starts the service), or `illustrator-mcp serve`, or use embedded mode. |
| `OWNERSHIP_REQUIRED` in results | Another client owns editing. Close it, or `illustrator-mcp release` if it is gone. |
| `OWNERSHIP_RELEASED` | This session's ownership was released by the user; open a new client. |
| `execution: unknown` | See [jobs and retries](#jobs-retries-and-unknown-outcomes). Do not resend blindly. |
| The panel shows busy and calls time out | A lost callback inside Illustrator; reload the panel (close and reopen MCP Control) once no job is running. |
| `illustrator-mcp stop` is refused | A job is active or unresolved; resolve it with `job_status`. |

"""Errors and cleanup: what fails as an outcome, what raises, and how sessions end.

    python examples/05_errors_and_cleanup.py [--mode auto|embedded|attached]

* An operation that fails returns a *failed outcome*: ``result.execution`` is ``failed`` and
  ``result.error`` says why. Read ``diagnostics.dispatched``: ``False`` means nothing reached
  Illustrator, so the same call can be sent again after fixing it. Refusals of this kind
  include a file path outside configured roots (``PATH_OUTSIDE_ROOTS``) and a mutation by a
  client that does not own editing (``OWNERSHIP_REQUIRED``).
* An ``unknown`` outcome means the call may or may not have run: ask ``job_status`` first.
* Exceptions (``IllustratorSDKError``) mean the call could not be made at all:
  ``SDKUnavailable`` (no panel, no service, port owned elsewhere, the service went away) or
  ``SDKError`` (the HTTP interface refused the request).
* Leaving the ``async with`` block closes the client. Attached, that closes its session and
  frees editing ownership if it held it. A client that dies without closing keeps ownership
  until the user runs ``illustrator-mcp release``.
"""
import sys

from _common import client_from_args, run, scratch_document, show

from illustrator_mcp.sdk import IllustratorSDKError


async def main():
    async with client_from_args(__doc__) as ai:
        print(f"mode: {ai.mode}")
        async with scratch_document(ai, "example_errors"):
            failed = show("script that throws", await ai.call("illustrator_execute_script", {
                "script": "throw new Error('example failure');", "return_preview": False}))
            print(f"  dispatched to Illustrator: {failed.result.diagnostics.get('dispatched', True)}")

            invalid = show("invalid arguments", await ai.call("illustrator_execute_script", {"script": 42}))
            print(f"  dispatched to Illustrator: {invalid.result.diagnostics.get('dispatched')}")

            unknown = show("no such operation", await ai.call("illustrator_draw_unicorn", {}))
            print(f"  dispatched to Illustrator: {unknown.result.diagnostics.get('dispatched')}")

    print("client closed (attached: its session ended and editing ownership was freed; "
          "embedded: the bridge this process started is stopped)")

    try:
        async with client_from_args(__doc__, ["--mode", "attached"]) as ai:
            print(f"a second, attached client opened (mode {ai.mode})")
    except IllustratorSDKError as exc:
        print(f"an attached client could not open, as an exception: {type(exc).__name__}: {exc}")


if __name__ == "__main__":
    sys.exit(run(main))

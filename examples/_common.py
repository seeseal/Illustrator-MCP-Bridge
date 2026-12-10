"""Shared by the examples: the command line, a scratch document, and printing outcomes.

Every example runs in either SDK mode:

    python examples/01_create_and_edit.py                 # attached if a service runs, else embedded
    python examples/01_create_and_edit.py --mode embedded # this process owns the bridge (port 8081)
    python examples/01_create_and_edit.py --mode attached # use a running `illustrator-mcp serve`

Each example creates its own document and closes it unsaved, and refuses to start when a
document is already open, so it never touches existing artwork.
"""
from __future__ import annotations

import argparse
import contextlib
import json
import sys
from pathlib import Path
from typing import Any, AsyncIterator, Dict, Optional

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:  # run from a source checkout without installing
    sys.path.insert(0, str(ROOT))

from illustrator_mcp.sdk import ToolOutcome, connect  # noqa: E402


def client_from_args(description: str, argv: Optional[list] = None):
    """The SDK client the command line asks for (unopened; use it with ``async with``)."""
    parser = argparse.ArgumentParser(description=description)
    parser.add_argument("--mode", choices=("auto", "embedded", "attached"), default="auto",
                        help="SDK mode (default: attached if a service runs, else embedded)")
    args = parser.parse_args(argv)
    return connect(args.mode)


def show(label: str, outcome: ToolOutcome) -> ToolOutcome:
    """Print the parts of an outcome a caller usually decides on."""
    result = outcome.result
    line: Dict[str, Any] = {"execution": str(result.execution.value if hasattr(result.execution, "value")
                                             else result.execution)}
    if result.job_id:
        line["jobId"] = result.job_id
    if result.error:
        line["error"] = {"code": result.error.code, "message": result.error.message[:160]}
    effects = result.effects
    if effects.created or effects.modified or effects.deleted:
        line["effects"] = {"created": effects.created, "modified": effects.modified,
                           "deleted": effects.deleted, "complete": effects.complete}
    if result.diagnostics.get("deduplicated"):
        line["deduplicated"] = True
    print(f"{label}: {json.dumps(line, default=str)}")
    return outcome


def data(outcome: ToolOutcome) -> Any:
    """The operation's data; a raw script's JSON string result is decoded."""
    value = outcome.result.data
    if isinstance(value, str):
        try:
            return json.loads(value)
        except ValueError:
            return value
    return value


class ExampleError(RuntimeError):
    """The example cannot continue (its message says why); nothing was left behind."""


def succeeded(outcome: ToolOutcome) -> bool:
    return str(getattr(outcome.result.execution, "value", outcome.result.execution)) == "succeeded"


@contextlib.asynccontextmanager
async def scratch_document(ai, name: str = "sdk_example") -> AsyncIterator[ToolOutcome]:
    """Create a document for the example and close it unsaved afterwards.

    Refuses when any document is open, so the example cannot change existing artwork.
    """
    count = await ai.call("illustrator_execute_script",
                          {"script": "app.documents.length;", "read_only": True, "return_preview": False})
    if not succeeded(count):
        raise ExampleError(f"cannot read the open documents: {count.result.error}")
    if data(count):
        raise ExampleError(f"{data(count)} document(s) open; close them first (the examples never touch "
                           "existing artwork)")
    created = await ai.call("illustrator_document", {"action": "create", "width": 400, "height": 300,
                                                     "name": name})
    if not succeeded(created):
        raise ExampleError(f"could not create the scratch document: {created.result.error}")
    try:
        yield created
    finally:
        closed = await ai.call("illustrator_document", {"action": "close", "save_before_close": False})
        if not succeeded(closed):
            print(f"warning: the scratch document {name!r} was not closed ({closed.result.error}); "
                  "close it by hand without saving", file=sys.stderr)


def run(main) -> int:
    """Run an example's ``main()``; an ``ExampleError`` or SDK error is a clean exit 1."""
    import asyncio
    from illustrator_mcp.sdk import IllustratorSDKError
    try:
        asyncio.run(main())
    except (ExampleError, IllustratorSDKError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    return 0

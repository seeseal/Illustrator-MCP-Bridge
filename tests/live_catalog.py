"""Run every catalog tool against a real Illustrator, through the CEP panel.

Not collected by default. Run it with Illustrator open and the MCP Control panel installed
(it connects on its own within a few seconds; no other MCP server may hold the port):

    python tests/live_catalog.py                 # all tools
    python tests/live_catalog.py create_text pathfinder   # only these (plus fixtures)

or under pytest with ``ILLUSTRATOR_LIVE=1 pytest tests/live_catalog.py``.

It works only in documents it creates (``mcp_live_test`` and the ones some tools make), and
closes them without saving at the end. Other open documents are never activated or changed.
"""
from __future__ import annotations

import asyncio
import json
import os
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from illustrator_mcp import catalog  # noqa: E402
from illustrator_mcp.libraries import inject_libraries  # noqa: E402

TEST_DOC = "mcp_live_test"
#: Fixture items other tests refer to; their creating tools run first.
FIXTURES = ["create_rectangle", "create_ellipse", "create_polygon", "create_star", "create_line", "create_path", "create_text"]
#: Documents tools create during the run; closed at the end.
CREATED_DOCS = ["mcp_doc_test", "mcp_close_test", "mcp_save_doc", "mcp_save_test"]
#: Tools whose setup creates the document they act on: the runner does not re-focus after setup.
OWN_DOCUMENT = {"save_document", "close_document"}


def substitute(value, tmp: str):
    if isinstance(value, str):
        return value.replace("{tmp}", tmp)
    if isinstance(value, list):
        return [substitute(v, tmp) for v in value]
    if isinstance(value, dict):
        return {k: substitute(v, tmp) for k, v in value.items()}
    return value


class Live:
    def __init__(self):
        from illustrator_mcp.runtime import get_runtime
        from illustrator_mcp.sdk import Illustrator
        self.loop = asyncio.new_event_loop()
        self.client = Illustrator(panel_timeout=120)
        self.loop.run_until_complete(self.client.open())  # starts the bridge, waits for the panel
        self.gw = get_runtime().get_gateway()
        self.tmp = Path(tempfile.mkdtemp(prefix="mcp_live_")).as_posix()
        self.version = self.raw("app.version;").get("data")

    def close(self):
        self.loop.run_until_complete(self.client.close())
        self.loop.close()

    def raw(self, script: str, timeout: float = 120):
        response = self.loop.run_until_complete(
            self.gw.evaluate(inject_libraries(script, ["polyfills"]), timeout=timeout))
        if "result" not in response:
            return {"ok": False, "error": {"message": response.get("error")}}
        result = response["result"]
        return json.loads(result) if isinstance(result, str) else result

    def invoke(self, name: str, args: dict):
        entry = catalog.get(name)
        args = substitute(args, self.tmp)
        problem = catalog.validate(entry, args)
        if problem:
            return {"ok": False, "error": {"message": "schema: " + problem}}
        envelope = self.raw(catalog.build_script(entry, args))
        if envelope.get("ok") and isinstance(envelope.get("data"), str):
            try:
                envelope["data"] = json.loads(envelope["data"])
            except ValueError:
                pass
        return envelope

    def focus(self):
        """Activate the test document, never any other. Raises if it is gone, so no tool can run
        against a document this runner did not create."""
        out = self.raw(f'var d = app.documents.getByName("{TEST_DOC}"); d.activate(); app.activeDocument.name;')
        if not out.get("ok") or out.get("data") != TEST_DOC:
            raise RuntimeError(f"test document {TEST_DOC!r} is not available ({out}); stopping before touching other documents")

    def setup_doc(self):
        self.raw('app.userInteractionLevel = UserInteractionLevel.DONTDISPLAYALERTS; '
                 'var p = new DocumentPreset(); p.width = 800; p.height = 800; p.colorMode = DocumentColorSpace.RGB; p.title = "' + TEST_DOC + '"; '
                 'app.documents.addDocument(DocumentPresetType.BasicRGB, p).name;')
        Path(self.tmp, "merge.csv").write_text("t_text\nAlpha\nBeta\n", encoding="utf-8")

    def cleanup(self):
        names = json.dumps([TEST_DOC] + CREATED_DOCS)
        return self.raw("var names = " + names + ", closed = []; for (var i = app.documents.length - 1; i >= 0; i--) {"
                        " var d = app.documents[i]; for (var k = 0; k < names.length; k++) if (d.name === names[k] ||"
                        " d.name.indexOf(names[k] + '.') === 0) { d.close(SaveOptions.DONOTSAVECHANGES); closed.push(names[k]); break; } }"
                        " app.userInteractionLevel = UserInteractionLevel.DISPLAYALERTS; closed.join(',');")


def run(only=None, verbose=True):
    live = Live()
    entries = catalog.load()
    order = FIXTURES + [n for n in entries if n not in FIXTURES]
    if only:
        order = [n for n in order if n in FIXTURES or n in only]
    results = {}
    live.setup_doc()
    try:
        for name in order:
            entry = entries[name]
            if entry.test is None:
                results[name] = ("skip", "no live test")
                continue
            live.focus()
            start = time.time()
            failure = None
            for step_name, step_args in entry.setup:
                step = live.invoke(step_name, step_args)
                if not step.get("ok"):
                    failure = f"setup {step_name}: {step.get('error', {}).get('message')}"
                    break
                if name not in OWN_DOCUMENT:
                    live.focus()
            out = live.invoke(name, entry.test) if failure is None else {"ok": False, "error": {"message": failure}}
            elapsed = time.time() - start
            if out.get("ok"):
                results[name] = ("pass", json.dumps(out.get("data"), default=str)[:160])
            else:
                err = out.get("error") or {}
                results[name] = ("FAIL", f"{err.get('name') or ''} {err.get('message')} (line {err.get('line')})")
            if verbose:
                print(f"{results[name][0]:4} {name:24} {elapsed:5.1f}s  {results[name][1]}", flush=True)
            if name == "create_document":
                live.raw('try { app.documents.getByName("mcp_doc_test").close(SaveOptions.DONOTSAVECHANGES); } catch (e) {} 1;')
    finally:
        print("cleanup closed:", live.cleanup().get("data"))
        live.close()
    failed = {k: v for k, v in results.items() if v[0] == "FAIL"}
    print(f"\nIllustrator {live.version}: {sum(v[0] == 'pass' for v in results.values())} passed, "
          f"{len(failed)} failed, {sum(v[0] == 'skip' for v in results.values())} without a live test")
    return results


def test_catalog_live():
    import pytest
    if os.environ.get("ILLUSTRATOR_LIVE") != "1":
        pytest.skip("set ILLUSTRATOR_LIVE=1 with Illustrator open")
    results = run(verbose=False)
    failed = {k: v for k, v in results.items() if v[0] == "FAIL"}
    assert not failed, failed


if __name__ == "__main__":
    run(set(sys.argv[1:]) or None)

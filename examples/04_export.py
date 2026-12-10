"""Save the artwork, then export it to PDF, SVG and PNG in a temporary folder.

    python examples/04_export.py [--mode auto|embedded|attached]

PDF and SVG are written from a copy of the saved file, so the document is saved first (as an
.ai file in the same folder). The files are left in the folder the example prints.

If the service confines writes (``WRITE_ROOTS``, or ``illustrator-mcp serve --write-root``), a
save or export outside a write root is refused before anything is dispatched
(``PATH_OUTSIDE_ROOTS``); point ``TMP`` inside one.
"""
import sys
import tempfile
from pathlib import Path

from _common import ExampleError, client_from_args, run, scratch_document, show, succeeded

DRAW = {"operations": [
    {"task": "element_create", "params": {"type": "rect", "x": 40, "y": 40, "width": 200, "height": 120,
                                          "fill": {"r": 0, "g": 150, "b": 136}}},
]}


async def main():
    async with client_from_args(__doc__) as ai:
        print(f"mode: {ai.mode}")
        folder = Path(tempfile.mkdtemp(prefix="illustrator-sdk-export-"))
        async with scratch_document(ai, "example_export"):
            show("draw", await ai.call("illustrator_execute_task", {"batch": DRAW, "return_preview": False}))
            saved = show("save", await ai.call("illustrator_document", {
                "action": "save", "file_path": str(folder / "example.ai")}))
            if not succeeded(saved):
                raise ExampleError("could not save the document; PDF and SVG export need a saved file")
            # PDF and SVG always write the whole document; PNG and JPG can clip to the artboard.
            for fmt, options in (("pdf", {}), ("svg", {}), ("png", {"artboard_only": True, "scale": 2.0})):
                target = folder / f"example.{fmt}"
                outcome = show(f"export {fmt}", await ai.call("illustrator_export_document", {
                    "file_path": str(target), "format": fmt, **options}))
                if succeeded(outcome):
                    print(f"  {target} ({target.stat().st_size if target.exists() else '?'} bytes)")
        print(f"exports are in {folder}")


if __name__ == "__main__":
    sys.exit(run(main))

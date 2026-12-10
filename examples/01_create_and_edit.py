"""Create a document, draw with a raw script, edit the item by name, and query it back.

    python examples/01_create_and_edit.py [--mode auto|embedded|attached]
"""
import sys

from _common import ExampleError, client_from_args, data, run, scratch_document, show, succeeded

DRAW = """
var r = app.activeDocument.pathItems.rectangle(-40, 40, 120, 80);  // top, left, width, height
r.name = 'example_box';
'drawn';
"""
EDIT = """
var r = app.activeDocument.pathItems.getByName('example_box');
var c = new RGBColor(); c.red = 0; c.green = 150; c.blue = 136;
r.fillColor = c;
r.translate(60, 0);
JSON.stringify({left: r.left, top: r.top});
"""


async def main():
    async with client_from_args(__doc__) as ai:
        print(f"mode: {ai.mode}")
        async with scratch_document(ai, "example_create_and_edit"):
            show("draw", await ai.call("illustrator_execute_script", {"script": DRAW, "return_preview": False}))
            edited = show("edit", await ai.call("illustrator_execute_script",
                                                 {"script": EDIT, "return_preview": False}))
            if not succeeded(edited):
                raise ExampleError("the edit failed; see the error above")
            print(f"  moved to: {data(edited)}")
            found = show("query", await ai.call("illustrator_query_items", {
                "targets": {"type": "query", "pattern": "example_*"}}))
            report = data(found) if isinstance(data(found), dict) else {}
            items = report.get("items") or (report.get("artifacts") or {}).get("items") or []
            print(f"  items named example_*: {[item.get('name') for item in items]}")


if __name__ == "__main__":
    sys.exit(run(main))

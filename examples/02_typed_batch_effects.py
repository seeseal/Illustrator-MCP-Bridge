"""Run typed batches and read what they report changed (``effects``).

    python examples/02_typed_batch_effects.py [--mode auto|embedded|attached]

A typed batch is a list of structured operations run as one call. Its result says which items
it created, modified or deleted, and whether that list is complete. A raw script's effects are
never complete: nothing inspects arbitrary code to find out what it touched.
"""
import sys

from _common import ExampleError, client_from_args, run, scratch_document, show, succeeded

CREATE = {"operations": [
    {"task": "element_create", "params": {"type": "rect", "x": 40, "y": 40, "width": 120, "height": 80,
                                          "id": "box", "name": "example_box"}},
    {"task": "element_create", "params": {"type": "ellipse", "x": 200, "y": 40, "width": 60, "height": 60,
                                          "id": "dot", "name": "example_dot"}},
]}
MODIFY = {"operations": [
    {"task": "style_set_fill", "targets": {"type": "id", "ids": ["box"]}, "params": {"r": 0, "g": 150, "b": 136}},
    {"task": "element_modify", "targets": {"type": "id", "ids": ["dot"]}, "params": {"x": 260}},
]}


async def main():
    async with client_from_args(__doc__) as ai:
        print(f"mode: {ai.mode}")
        async with scratch_document(ai, "example_typed_batch"):
            created = show("create", await ai.call("illustrator_execute_task",
                                                    {"batch": CREATE, "return_preview": False}))
            if not succeeded(created):
                raise ExampleError("the create batch failed; see the error above")
            effects = created.result.effects
            print(f"  created {effects.created}; complete list: {effects.complete}")
            modified = show("modify", await ai.call("illustrator_execute_task",
                                                     {"batch": MODIFY, "return_preview": False}))
            print(f"  modified {modified.result.effects.modified}; complete list: "
                  f"{modified.result.effects.complete}")
            raw = show("raw script", await ai.call("illustrator_execute_script", {
                "script": "app.activeDocument.pathItems.getByName('example_dot').opacity = 50; 'ok';",
                "return_preview": False}))
            print(f"  raw script effects complete: {raw.result.effects.complete} (never, by design)")


if __name__ == "__main__":
    sys.exit(run(main))

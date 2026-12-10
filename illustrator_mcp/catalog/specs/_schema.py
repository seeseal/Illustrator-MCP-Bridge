"""JSON-schema fragments shared by catalog entries."""

def num(desc, **kw):
    return {"type": "number", "description": desc, **kw}


def integer(desc, **kw):
    return {"type": "integer", "description": desc, **kw}


def string(desc, **kw):
    return {"type": "string", "description": desc, **kw}


def boolean(desc, default=None):
    out = {"type": "boolean", "description": desc}
    if default is not None:
        out["default"] = default
    return out


def enum(desc, values, default=None):
    out = {"type": "string", "enum": list(values), "description": desc}
    if default is not None:
        out["default"] = default
    return out


COLOR = {
    "description": 'Colour: "#RRGGBB", "none", {"r","g","b"} 0-255, {"c","m","y","k"} 0-100, {"gray"} 0-100 or {"swatch": name}.',
    "anyOf": [
        {"type": "string"},
        {"type": "object", "properties": {"r": {"type": "number"}, "g": {"type": "number"}, "b": {"type": "number"}},
         "required": ["r", "g", "b"], "additionalProperties": False},
        {"type": "object", "properties": {"c": {"type": "number"}, "m": {"type": "number"},
                                          "y": {"type": "number"}, "k": {"type": "number"}},
         "required": ["c", "m", "y", "k"], "additionalProperties": False},
        {"type": "object", "properties": {"gray": {"type": "number"}}, "required": ["gray"], "additionalProperties": False},
        {"type": "object", "properties": {"swatch": {"type": "string"}}, "required": ["swatch"], "additionalProperties": False},
    ],
}

REF = string('Item: its name, "uuid:<uuid>", or "selection" (first selected item).', default="selection")
REFS = {"description": 'Items: a list of names / "uuid:<uuid>" values, or "selection".',
        "anyOf": [{"type": "string"}, {"type": "array", "items": {"type": "string"}, "minItems": 1}],
        "default": "selection"}
ARTBOARD = integer("Artboard index for coordinates; default the active artboard.", minimum=0)
LAYER = string("Layer name to create in; default the active layer.")
NAME = string("Name to give the new item, so later calls can find it.")
X = num("Left edge, points from the artboard's left.")
Y = num("Top edge, points from the artboard's top (y grows downward).")
PATH = string("Absolute file path.")

PAINT = {
    "fill": COLOR,
    "stroke": COLOR,
    "stroke_width": num("Stroke width in points.", minimum=0),
    "opacity": num("Opacity 0-100.", minimum=0, maximum=100),
    "name": NAME,
    "layer": LAYER,
    "artboard": ARTBOARD,
}

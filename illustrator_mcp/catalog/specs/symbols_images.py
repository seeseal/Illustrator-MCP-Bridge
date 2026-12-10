"""Symbols, placed images, links, image trace and rasterize."""
from illustrator_mcp.catalog import tool
from illustrator_mcp.catalog.specs._schema import ARTBOARD, LAYER, NAME, PATH, REF, REFS, X, Y, boolean, enum, integer, num, string

SY = "symbols"

tool("list_symbols", SY, "Symbols defined in the document and how many instances each has.", """
var d = CAT.doc(), counts = {}, out = [];
CAT.each(d.symbolItems, function (s) { var n = s.symbol.name; counts[n] = (counts[n] || 0) + 1; });
CAT.each(d.symbols, function (s) { out.push({name: s.name, instances: counts[s.name] || 0}); });
return {symbols: out};
""", read_only=True, test={})

tool("create_symbol", SY, "Turn an item into a symbol definition; the original is replaced by an instance unless keep_original.", """
var it = CAT.item(args.item), d = CAT.doc(), s = d.symbols.add(it);
s.name = args.name;
var inst = null;
if (!args.keep_original) { var b = it.position; inst = it.layer.symbolItems.add(s); inst.position = b; inst.name = args.name + "_1"; it.remove(); }
return {symbol: s.name, instance: inst ? CAT.info(inst, args) : null};
""", props={"item": REF, "name": string("Symbol name."), "keep_original": boolean("Keep the original artwork.", False), "artboard": ARTBOARD},
     required=["item", "name"], test={"item": "t_sym_src", "name": "mcp_symbol"},
     setup=(("create_star", {"cx": 700, "cy": 700, "radius": 30, "inner_radius": 12, "fill": "#ffbe0b", "name": "t_sym_src"}),))

tool("place_symbol", SY, "Place an instance of a symbol at x, y, optionally scaled.", """
var d = CAT.doc(), s; try { s = d.symbols.getByName(args.symbol); } catch (e) { CAT.fail("NOT_FOUND", "No symbol named " + args.symbol); }
var inst = CAT.target(args).symbolItems.add(s), pos = CAT.toDoc(args.x, args.y, args);
inst.position = pos;
if (args.scale && args.scale !== 100) inst.resize(args.scale, args.scale);
if (args.name) inst.name = args.name;
return CAT.info(inst, args);
""", props={"symbol": string("Symbol name."), "x": X, "y": Y, "scale": num("Scale in percent.", exclusiveMinimum=0, default=100),
            "name": NAME, "layer": LAYER, "artboard": ARTBOARD},
     required=["symbol", "x", "y"], test={"symbol": "mcp_symbol", "x": 700, "y": 760, "scale": 50, "name": "t_sym_inst"})

tool("break_symbol", SY, "Break the link of symbol instances, turning them into ordinary artwork.", """
var items = CAT.items(args.items), out = [];
for (var i = 0; i < items.length; i++) { if (items[i].typename !== "SymbolItem") continue; items[i].breakLink(); out.push(i); }
return {broken: out.length};
""", props={"items": REFS}, test={"items": ["t_sym_inst"]})

IM = "images"

tool("place_image", IM, "Place an image or vector file at x, y, optionally scaled to a width, linked or embedded.", """
var f = CAT.file(args.path, true), p = CAT.target(args).placedItems.add();
p.file = f;
var pos = CAT.toDoc(args.x, args.y, args); p.position = pos;
if (args.width) { var s = args.width / p.width * 100; p.resize(s, s); p.position = pos; }
if (args.name) p.name = args.name;
var info = CAT.info(p, args);
if (args.embed) { p.embed(); info.embedded = true; }
return info;
""", props={"path": PATH, "x": X, "y": Y, "width": num("Scale to this width (keeps proportions).", exclusiveMinimum=0),
            "embed": boolean("Embed instead of linking.", False), "name": NAME, "layer": LAYER, "artboard": ARTBOARD},
     required=["path", "x", "y"], test={"path": "{tmp}/mcp_test_image.png", "x": 450, "y": 450, "width": 120, "name": "t_image"},
     setup=(("export_png", {"path": "{tmp}/mcp_test_image.png", "scale": 25}),))

tool("list_links", IM, "Placed (linked) and embedded images with file paths, missing-link status and effective resolution.", """
var d = CAT.doc(), out = [];
CAT.each(d.placedItems, function (p) {
    var o = CAT.info(p, args), f = null;
    try { f = p.file; o.file = f.fsName; o.missing = !f.exists; } catch (e) { o.file = null; o.missing = true; }
    o.linked = true; out.push(o);
});
CAT.each(d.rasterItems, function (r) {
    var o = CAT.info(r, args); o.linked = false; o.embedded = r.embedded;
    try { o.bitsPerChannel = r.bitsPerChannel; o.colorants = r.colorants.length; } catch (e) {}
    try { var m = r.matrix; o.ppi = CAT.round(72 / Math.sqrt(m.mValueA * m.mValueA + m.mValueB * m.mValueB)); } catch (e2) {}
    out.push(o);
});
var missing = 0; for (var k = 0; k < out.length; k++) if (out[k].missing) missing++;
return {count: out.length, missing: missing, images: out};
""", props={"artboard": ARTBOARD}, read_only=True, test={})

tool("relink", IM, "Point a placed item at a different file.", """
var p = CAT.item(args.item); if (p.typename !== "PlacedItem") CAT.fail("NOT_PLACED", "Item is not a placed (linked) item.");
p.file = CAT.file(args.path, true); return CAT.info(p, args);
""", props={"item": REF, "path": PATH, "artboard": ARTBOARD}, required=["item", "path"],
     test={"item": "t_image", "path": "{tmp}/mcp_test_image.png"})

tool("embed_image", IM, "Embed linked images into the document.", """
var items = CAT.items(args.items), n = 0;
for (var i = 0; i < items.length; i++) if (items[i].typename === "PlacedItem") { items[i].embed(); n++; }
return {embedded: n};
""", props={"items": REFS}, test={"items": ["t_image"]})

tool("image_trace", IM, "Image Trace a placed or raster image into vectors with a preset, optionally expanding to paths.", """
var it = CAT.item(args.item);
if (it.typename !== "PlacedItem" && it.typename !== "RasterItem") CAT.fail("NOT_IMAGE", "Item is a " + it.typename + "; trace needs an image.");
var traced = it.trace();
if (args.preset) { try { traced.tracing.tracingOptions.loadFromPreset(args.preset); } catch (e) { CAT.fail("BAD_PRESET", "Unknown tracing preset " + args.preset + ". Built-in names include: [Default], High Fidelity Photo, Low Fidelity Photo, 3 Colors, 6 Colors, 16 Colors, Shades of Gray, Black and White Logo, Sketched Art, Silhouettes, Line Art, Technical Drawing."); } }
app.redraw();
var out = traced;
if (args.expand) { out = traced.tracing.expandTracing(); }
if (args.name) out.name = args.name;
return CAT.info(out, args);
""", props={"item": REF, "preset": string("Tracing preset, e.g. '6 Colors', 'Black and White Logo', 'High Fidelity Photo'."),
            "expand": boolean("Expand to editable paths.", True), "name": NAME, "artboard": ARTBOARD},
     required=["item"], test={"item": "t_trace_src", "preset": "3 Colors", "name": "t_traced"},
     setup=(("place_image", {"path": "{tmp}/mcp_test_image.png", "x": 450, "y": 600, "width": 80, "embed": True, "name": "t_trace_src"}),))

tool("rasterize", IM, "Rasterize items into an embedded image at a resolution, with or without antialiasing and transparency.", """
var d = CAT.doc(), items = CAT.items(args.items), out = [];
var o = new RasterizeOptions(); o.resolution = args.resolution; o.transparency = args.transparent;
o.antiAliasingMethod = args.antialias ? AntiAliasingMethod.ARTOPTIMIZED : AntiAliasingMethod.None;
for (var i = 0; i < items.length; i++) { var r = d.rasterize(items[i], items[i].visibleBounds, o); out.push(CAT.info(r, args)); }
return {rasterized: out};
""", props={"items": REFS, "resolution": integer("Pixels per inch.", minimum=36, maximum=2400, default=150),
            "transparent": boolean("Transparent background.", True), "antialias": boolean("Antialias for art.", True),
            "artboard": ARTBOARD},
     test={"items": ["t_rect2"], "resolution": 72})

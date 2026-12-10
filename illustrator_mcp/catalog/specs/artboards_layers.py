"""Artboard, layer, selection and view tools."""
from illustrator_mcp.catalog import tool
from illustrator_mcp.catalog.specs._schema import ARTBOARD, REFS, boolean, enum, integer, num, string, COLOR

A = "artboards"

tool("list_artboards", A, "Every artboard: index, name, position and size in points (document space, y down).", """
var d = CAT.doc(), out = [];
CAT.each(d.artboards, function (a, i) { var r = a.artboardRect; out.push({index: i, name: a.name, x: r[0], y: -r[1], width: r[2] - r[0], height: r[1] - r[3]}); });
return {active: d.artboards.getActiveArtboardIndex(), artboards: out};
""", read_only=True, test={})

tool("add_artboard", A, "Add an artboard at a document position (y down) with a size; placed right of the last one when x/y are omitted.", """
var d = CAT.doc(), last = d.artboards[d.artboards.length - 1].artboardRect;
var x = args.x !== undefined ? args.x : last[2] + args.gap, y = args.y !== undefined ? args.y : -last[1];
var ab = d.artboards.add([x, -y, x + args.width, -y - args.height]);
if (args.name) ab.name = args.name;
return {index: d.artboards.length - 1, name: ab.name};
""", props={"width": num("Width in points.", exclusiveMinimum=0), "height": num("Height in points.", exclusiveMinimum=0),
            "x": num("Left edge in document points."), "y": num("Top edge in document points, y down."),
            "gap": num("Gap from the last artboard when x/y are omitted.", default=40), "name": string("Artboard name.")},
     required=["width", "height"], test={"width": 300, "height": 200, "name": "mcp_ab2"})

tool("remove_artboard", A, "Delete an artboard (its artwork stays). The last artboard cannot be removed.", """
var d = CAT.doc();
if (d.artboards.length < 2) CAT.fail("LAST_ARTBOARD", "A document needs at least one artboard.");
var name = d.artboards[args.index].name; d.artboards.remove(args.index);
return {removed: name, remaining: d.artboards.length};
""", props={"index": integer("Artboard index.", minimum=0)}, required=["index"],
     test={"index": 1}, setup=(("add_artboard", {"width": 100, "height": 100, "name": "mcp_tmp_ab"}),))

tool("set_artboard", A, "Rename, move or resize an artboard. Resizing keeps the anchor point fixed.", """
var d = CAT.doc(), ab = d.artboards[args.index], r = ab.artboardRect;
var w = r[2] - r[0], h = r[1] - r[3];
var nw = args.width !== undefined ? args.width : w, nh = args.height !== undefined ? args.height : h;
var left = args.x !== undefined ? args.x : r[0], top = args.y !== undefined ? -args.y : r[1];
if (args.x === undefined) { if (/center/.test(args.anchor) || args.anchor === "middle") left = r[0] + (w - nw) / 2; else if (/right/.test(args.anchor)) left = r[2] - nw; }
if (args.y === undefined) { if (/^(left|center|right|middle)$/.test(args.anchor)) top = r[1] - (h - nh) / 2; else if (/bottom/.test(args.anchor)) top = r[3] + nh; }
ab.artboardRect = [left, top, left + nw, top - nh];
if (args.name) ab.name = args.name;
r = ab.artboardRect;
return {index: args.index, name: ab.name, x: r[0], y: -r[1], width: r[2] - r[0], height: r[1] - r[3]};
""", props={"index": integer("Artboard index.", minimum=0), "name": string("New name."),
            "width": num("New width.", exclusiveMinimum=0), "height": num("New height.", exclusiveMinimum=0),
            "x": num("New left edge (document points)."), "y": num("New top edge (document points, y down)."),
            "anchor": enum("Fixed point when resizing.", ["top-left", "top-center", "top-right", "left", "center", "right",
                                                         "bottom-left", "bottom-center", "bottom-right"], "top-left")},
     required=["index"], test={"index": 0, "name": "Main", "width": 1080, "height": 1080, "anchor": "center"})

tool("activate_artboard", A, "Make an artboard active (coordinates and exports default to it).", """
CAT.doc().artboards.setActiveArtboardIndex(args.index); return {active: args.index};
""", props={"index": integer("Artboard index.", minimum=0)}, required=["index"], test={"index": 0})

tool("fit_artboard", A, "Fit an artboard to all artwork, to the selection, or to the artwork on it.", """
var d = CAT.doc(); d.artboards.setActiveArtboardIndex(args.index);
if (args.to === "selection") { if (!d.selection.length) CAT.fail("NO_SELECTION", "Select artwork first."); d.fitArtboardToSelectedArt(args.index); }
else if (args.to === "all") d.artboards[args.index].artboardRect = d.visibleBounds;
else { d.selectObjectsOnActiveArtboard(); if (!d.selection.length) CAT.fail("EMPTY", "No artwork on this artboard."); d.fitArtboardToSelectedArt(args.index); d.selection = null; }
var r = d.artboards[args.index].artboardRect;
return {index: args.index, x: r[0], y: -r[1], width: r[2] - r[0], height: r[1] - r[3]};
""", props={"index": integer("Artboard index.", minimum=0, default=0),
            "to": enum("What to fit to.", ["artwork_on_artboard", "selection", "all"], "artwork_on_artboard")},
     test={"index": 0, "to": "all"})

tool("rearrange_artboards", A, "Lay all artboards out in a grid by rows or columns with a spacing.", """
var layouts = {grid_by_row: DocumentArtboardLayout.GridByRow, grid_by_col: DocumentArtboardLayout.GridByCol,
               row: DocumentArtboardLayout.Row, column: DocumentArtboardLayout.Column};
CAT.doc().rearrangeArtboards(layouts[args.layout], args.per_row, args.spacing, args.move_artwork);
return {layout: args.layout};
""", props={"layout": enum("Arrangement.", ["grid_by_row", "grid_by_col", "row", "column"], "grid_by_row"),
            "per_row": integer("Artboards per row (or column).", minimum=1, default=3),
            "spacing": num("Gap in points.", minimum=0, default=40),
            "move_artwork": boolean("Move artwork with its artboard.", True)},
     test={"layout": "row", "spacing": 40})

L = "layers"

tool("list_layers", L, "Layers and sublayers with visibility, lock, print state and item counts.", """
function walk(layers, depth) {
    var out = [];
    CAT.each(layers, function (l) {
        out.push({name: l.name, depth: depth, visible: l.visible, locked: l.locked, printable: l.printable,
                  template: l.isTemplate, opacity: l.opacity, items: l.pageItems.length, sublayers: walk(l.layers, depth + 1)});
    });
    return out;
}
var d = CAT.doc();
return {active: d.activeLayer.name, layers: walk(d.layers, 0)};
""", read_only=True, test={})

tool("add_layer", L, "Add a layer (or a sublayer inside a parent) and make it active.", """
var d = CAT.doc(), parent = args.parent ? CAT.layer(args.parent) : d;
var l = parent.layers.add(); l.name = args.name;
if (args.color) l.color = CAT.color(args.color);
if (args.position === "bottom") l.zOrder(ZOrderMethod.SENDTOBACK);
d.activeLayer = l;
return {name: l.name, parent: args.parent || null};
""", props={"name": string("Layer name."), "parent": string("Parent layer for a sublayer."),
            "color": COLOR, "position": enum("Stacking position.", ["top", "bottom"], "top")},
     required=["name"], test={"name": "mcp_layer"})

tool("set_layer", L, "Rename a layer or change visibility, lock, printing, template or opacity.", """
var l = CAT.layer(args.layer);
if (args.name) l.name = args.name;
if (args.visible !== undefined) l.visible = args.visible;
if (args.locked !== undefined) l.locked = args.locked;
if (args.printable !== undefined) l.printable = args.printable;
if (args.template !== undefined) l.isTemplate = args.template;
if (args.opacity !== undefined) l.opacity = args.opacity;
return {name: l.name, visible: l.visible, locked: l.locked, printable: l.printable, opacity: l.opacity};
""", props={"layer": string("Layer to change."), "name": string("New name."), "visible": boolean("Visible."),
            "locked": boolean("Locked."), "printable": boolean("Printable."), "template": boolean("Template layer."),
            "opacity": num("Opacity 0-100.", minimum=0, maximum=100)},
     required=["layer"], test={"layer": "mcp_layer2", "opacity": 80, "printable": True},
     setup=(("add_layer", {"name": "mcp_layer2"}),))

tool("delete_layer", L, "Delete a layer and everything on it.", """
var l = CAT.layer(args.layer), n = l.pageItems.length; l.remove();
return {deleted: args.layer, itemsRemoved: n};
""", props={"layer": string("Layer to delete.")}, required=["layer"],
     test={"layer": "mcp_layer_del"}, setup=(("add_layer", {"name": "mcp_layer_del"}),))

tool("arrange_layer", L, "Move a layer to the top, bottom, up or down in the stack.", """
var l = CAT.layer(args.layer), m = {top: ZOrderMethod.BRINGTOFRONT, bottom: ZOrderMethod.SENDTOBACK, up: ZOrderMethod.BRINGFORWARD, down: ZOrderMethod.SENDBACKWARD};
l.zOrder(m[args.to]); return {layer: l.name, zOrderPosition: l.zOrderPosition};
""", props={"layer": string("Layer."), "to": enum("Direction.", ["top", "bottom", "up", "down"])},
     required=["layer", "to"], test={"layer": "Layer 1", "to": "bottom"})

tool("activate_layer", L, "Make a layer active (new artwork goes there).", """
var d = CAT.doc(); d.activeLayer = CAT.layer(args.layer); return {active: d.activeLayer.name};
""", props={"layer": string("Layer.")}, required=["layer"], test={"layer": "Layer 1"})

tool("move_to_layer", L, "Move items to another layer (on top of its stack).", """
var target = CAT.layer(args.layer), items = CAT.items(args.items), out = [];
for (var i = 0; i < items.length; i++) { items[i].move(target, ElementPlacement.PLACEATBEGINNING); out.push(CAT.info(items[i], args)); }
return {moved: out};
""", props={"items": REFS, "layer": string("Destination layer.")}, required=["items", "layer"],
     test={"items": ["t_rect"], "layer": "Layer 1"})

S = "selection"

tool("get_selection", S, "What is selected: type, name, uuid and artboard-relative bounds of each item.", """
var d = CAT.doc(), out = [], sel = d.selection || [];
if (sel.typename === "TextRange") return {textSelection: String(sel.contents)};
for (var i = 0; i < sel.length && i < args.limit; i++) out.push(CAT.info(sel[i], args));
return {count: sel.length, items: out};
""", props={"limit": integer("Most items to describe.", minimum=1, default=100), "artboard": ARTBOARD},
     read_only=True, test={})

tool("select", S, "Select items by reference, by name pattern (regular expression) or by type; replaces or adds to the selection.", """
var d = CAT.doc(), picked = [], i;
if (args.items) picked = CAT.items(args.items);
else {
    var re = args.name_pattern ? new RegExp(args.name_pattern, "i") : null;
    for (i = 0; i < d.pageItems.length; i++) {
        var it = d.pageItems[i];
        if (it.parent.typename !== "Layer" && !args.include_nested) continue;
        if (re && !re.test(it.name)) continue;
        if (args.type && it.typename !== args.type) continue;
        if (it.locked || it.hidden) continue;
        picked.push(it);
    }
}
if (!args.add) d.selection = null;
for (i = 0; i < picked.length; i++) picked[i].selected = true;
return {selected: d.selection.length};
""", props={"items": {"description": "Items to select by name / uuid:<uuid>; omit to match by pattern or type.",
                      "type": "array", "items": {"type": "string"}, "minItems": 1},
            "name_pattern": string("Regular expression on item names."),
            "type": enum("Item type.", ["PathItem", "CompoundPathItem", "GroupItem", "TextFrame", "PlacedItem",
                                        "RasterItem", "SymbolItem", "MeshItem", "PluginItem"]),
            "include_nested": boolean("Also match items inside groups.", False),
            "add": boolean("Add to the current selection instead of replacing it.", False)},
     test={"name_pattern": "^t_"})

tool("select_all", S, "Select everything (all artboards) or everything on the active artboard.", """
var d = CAT.doc();
if (args.scope === "artboard") d.selectObjectsOnActiveArtboard(); else app.executeMenuCommand("selectall");
return {selected: d.selection.length};
""", props={"scope": enum("What to select.", ["document", "artboard"], "document")}, test={"scope": "artboard"})

tool("deselect", S, "Clear the selection.", """
CAT.doc().selection = null; return {selected: 0};
""", test={})

tool("select_similar", S, "Select items with the same fill, stroke, opacity or appearance as the current selection (Select > Same).", """
var cmds = {fill: "Find Fill Color menu item", stroke: "Find Stroke Color menu item", fill_and_stroke: "Find Fill & Stroke menu item",
            stroke_weight: "Find Stroke Weight menu item", opacity: "Find Opacity menu item", appearance: "Find Appearance menu item",
            style: "Find Style menu item", blending: "Find Blending Mode menu item"};
var d = CAT.doc();
if (!d.selection.length) CAT.fail("NO_SELECTION", "Select one example item first.");
app.executeMenuCommand(cmds[args.by]);
return {selected: d.selection.length};
""", props={"by": enum("Attribute to match.", ["fill", "stroke", "fill_and_stroke", "stroke_weight", "opacity",
                                              "appearance", "style", "blending"], "fill")},
     test={"by": "fill"}, setup=(("select", {"items": ["t_rect"]}),))

V = "view"

tool("zoom", V, "Zoom the view: fit the artboard, fit all, actual size, or an exact zoom factor centred on a point.", """
var d = CAT.doc(), v = d.views[0];
if (args.mode === "fit_artboard") app.executeMenuCommand("fitin");
else if (args.mode === "fit_all") app.executeMenuCommand("fitall");
else if (args.mode === "actual_size") app.executeMenuCommand("actualsize");
else { v.zoom = args.factor; if (args.x !== undefined) v.centerPoint = CAT.toDoc(args.x, args.y, args); }
return {zoom: CAT.round(v.zoom), center: v.centerPoint};
""", props={"mode": enum("Zoom mode.", ["fit_artboard", "fit_all", "actual_size", "factor"], "fit_artboard"),
            "factor": num("Zoom factor for mode=factor (1 = 100%).", minimum=0.03, maximum=640, default=1),
            "x": num("Centre x (artboard-relative)."), "y": num("Centre y (artboard-relative)."), "artboard": ARTBOARD},
     test={"mode": "fit_artboard"})

tool("screen_mode", V, "Switch between normal, full screen with menus, and full screen.", """
var m = {normal: ScreenMode.MULTIWINDOW, full_with_menu: ScreenMode.DESKTOP, full: ScreenMode.FULLSCREEN};
CAT.doc().views[0].screenMode = m[args.mode]; return {screenMode: args.mode};
""", props={"mode": enum("Screen mode.", ["normal", "full_with_menu", "full"], "normal")}, test={"mode": "normal"})

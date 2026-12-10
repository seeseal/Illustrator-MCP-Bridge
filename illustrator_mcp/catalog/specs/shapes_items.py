"""Shape creation and item transform / arrangement tools."""
from illustrator_mcp.catalog import tool
from illustrator_mcp.catalog.specs._schema import (ARTBOARD, PAINT, REF, REFS, X, Y, boolean, enum, integer, num,
                                                   string)

S = "shapes"


def paint(**extra):
    out = dict(PAINT)
    out.update(extra)
    return out


tool("create_rectangle", S, "Rectangle at artboard-relative x, y (top-left, y down), optionally with rounded corners.", """
var pos = CAT.toDoc(args.x, args.y, args), layer = CAT.target(args), r;
if (args.corner_radius > 0) r = layer.pathItems.roundedRectangle(pos[1], pos[0], args.width, args.height, args.corner_radius, args.corner_radius);
else r = layer.pathItems.rectangle(pos[1], pos[0], args.width, args.height);
CAT.paint(r, args);
return CAT.info(r, args);
""", props=paint(x=X, y=Y, width=num("Width.", exclusiveMinimum=0), height=num("Height.", exclusiveMinimum=0),
                 corner_radius=num("Corner radius.", minimum=0, default=0)),
     required=["x", "y", "width", "height"],
     test={"x": 50, "y": 50, "width": 200, "height": 120, "fill": "#2a9d8f", "name": "t_rect"})

tool("create_ellipse", S, "Ellipse (or circle) inside the box at x, y with width and height.", """
var pos = CAT.toDoc(args.x, args.y, args), e = CAT.target(args).pathItems.ellipse(pos[1], pos[0], args.width, args.height);
CAT.paint(e, args); return CAT.info(e, args);
""", props=paint(x=X, y=Y, width=num("Width.", exclusiveMinimum=0), height=num("Height.", exclusiveMinimum=0)),
     required=["x", "y", "width", "height"],
     test={"x": 300, "y": 50, "width": 150, "height": 150, "fill": "#e76f51", "name": "t_ellipse"})

tool("create_polygon", S, "Regular polygon centred at cx, cy with a radius and number of sides.", """
var c = CAT.toDoc(args.cx, args.cy, args), p = CAT.target(args).pathItems.polygon(c[0], c[1], args.radius, args.sides);
if (args.rotation) p.rotate(args.rotation);
CAT.paint(p, args); return CAT.info(p, args);
""", props=paint(cx=num("Centre x."), cy=num("Centre y."), radius=num("Radius.", exclusiveMinimum=0),
                 sides=integer("Sides.", minimum=3, maximum=1000, default=6), rotation=num("Rotation in degrees.", default=0)),
     required=["cx", "cy", "radius"], test={"cx": 120, "cy": 300, "radius": 60, "sides": 6, "fill": "#264653", "name": "t_poly"})

tool("create_star", S, "Star centred at cx, cy with outer and inner radius and number of points.", """
var c = CAT.toDoc(args.cx, args.cy, args), inner = args.inner_radius || args.radius * 0.45;
var s = CAT.target(args).pathItems.star(c[0], c[1], args.radius, inner, args.points);
CAT.paint(s, args); return CAT.info(s, args);
""", props=paint(cx=num("Centre x."), cy=num("Centre y."), radius=num("Outer radius.", exclusiveMinimum=0),
                 inner_radius=num("Inner radius; default 45% of the outer radius.", exclusiveMinimum=0), points=integer("Points.", minimum=3, maximum=1000, default=5)),
     required=["cx", "cy", "radius"],
     test={"cx": 300, "cy": 300, "radius": 70, "inner_radius": 30, "fill": "#f4a261", "name": "t_star"})

tool("create_line", S, "Straight line from (x1, y1) to (x2, y2), stroked.", """
var a = CAT.toDoc(args.x1, args.y1, args), b = CAT.toDoc(args.x2, args.y2, args), l = CAT.target(args).pathItems.add();
l.setEntirePath([a, b]); l.filled = false; l.stroked = true; l.strokeWidth = 1; l.strokeColor = CAT.color("#000000");
CAT.paint(l, args); return CAT.info(l, args);
""", props=paint(x1=num("Start x."), y1=num("Start y."), x2=num("End x."), y2=num("End y.")),
     required=["x1", "y1", "x2", "y2"], test={"x1": 40, "y1": 420, "x2": 500, "y2": 420, "stroke_width": 2, "name": "t_line"})

tool("create_path", S, "Path through points [[x, y], ...]; closed or open, with corner points or automatically smoothed curves.", """
var layer = CAT.target(args), p = layer.pathItems.add(), pts = args.points, i;
for (i = 0; i < pts.length; i++) {
    var pp = p.pathPoints.add(), a = CAT.toDoc(pts[i][0], pts[i][1], args);
    pp.anchor = a; pp.leftDirection = a; pp.rightDirection = a; pp.pointType = PointType.CORNER;
}
p.closed = args.closed;
if (args.smooth && pts.length > 2) {
    var n = pts.length, k = args.tension;
    for (i = 0; i < n; i++) {
        if (!args.closed && (i === 0 || i === n - 1)) continue;
        var prev = p.pathPoints[(i - 1 + n) % n].anchor, next = p.pathPoints[(i + 1) % n].anchor, cur = p.pathPoints[i].anchor;
        var dx = (next[0] - prev[0]) * k / 2, dy = (next[1] - prev[1]) * k / 2;
        p.pathPoints[i].leftDirection = [cur[0] - dx, cur[1] - dy];
        p.pathPoints[i].rightDirection = [cur[0] + dx, cur[1] + dy];
        p.pathPoints[i].pointType = PointType.SMOOTH;
    }
}
if (args.fill === undefined && !args.closed) p.filled = false;
if (args.stroke === undefined) { p.stroked = true; p.strokeColor = CAT.color("#000000"); }
CAT.paint(p, args); return CAT.info(p, args);
""", props=paint(points={"type": "array", "minItems": 2, "items": {"type": "array", "items": {"type": "number"},
                                                                    "minItems": 2, "maxItems": 2},
                         "description": "Points [[x, y], ...], artboard-relative."},
                 closed=boolean("Close the path.", False), smooth=boolean("Smooth curves through the points.", False),
                 tension=num("Curve tension for smooth paths (0-1).", minimum=0, maximum=1, default=0.5)),
     required=["points"],
     test={"points": [[50, 500], [150, 460], [250, 540], [350, 480]], "smooth": True, "stroke_width": 3, "name": "t_wave"})

I = "items"

tool("item_info", I, "Details of one item: type, bounds, fill and stroke, opacity, blend mode, layer, text contents.", """
var it = CAT.item(args.item), o = CAT.info(it, args);
try { o.opacity = it.opacity; o.blendingMode = String(it.blendingMode); } catch (e) {}
if (it.typename === "PathItem") {
    o.closed = it.closed; o.points = it.pathPoints.length; o.area = CAT.round(Math.abs(it.area)); o.length = CAT.round(it.length);
    o.fill = it.filled ? CAT.colorOut(it.fillColor) : "none"; o.stroke = it.stroked ? CAT.colorOut(it.strokeColor) : "none";
    o.strokeWidth = it.strokeWidth; o.clipping = it.clipping;
}
if (it.typename === "GroupItem") { o.children = it.pageItems.length; o.clipped = it.clipped; }
if (it.typename === "TextFrame") { o.kind = String(it.kind); o.font = it.textRange.characterAttributes.textFont.name; o.size = it.textRange.characterAttributes.size; }
if (it.typename === "PlacedItem") { try { o.file = it.file.fsName; } catch (e2) { o.file = null; } }
return o;
""", props={"item": REF, "artboard": ARTBOARD}, required=["item"], read_only=True, test={"item": "t_rect"})

tool("list_items", I, "Top-level items (or all, recursive) on a layer or the document, optionally filtered by type or name pattern.", """
var d = CAT.doc(), src = args.layer ? CAT.layer(args.layer).pageItems : d.pageItems, out = [], re = args.name_pattern ? new RegExp(args.name_pattern, "i") : null;
for (var i = 0; i < src.length && out.length < args.limit; i++) {
    var it = src[i];
    if (!args.recursive && it.parent.typename !== "Layer") continue;
    if (args.type && it.typename !== args.type) continue;
    if (re && !re.test(it.name)) continue;
    out.push(CAT.info(it, args));
}
return {total: src.length, items: out};
""", props={"layer": string("Only this layer."), "type": string("Only this typename, e.g. PathItem, TextFrame, GroupItem."),
            "name_pattern": string("Regular expression on names."), "recursive": boolean("Include items inside groups.", False),
            "limit": integer("Most items.", minimum=1, maximum=2000, default=200), "artboard": ARTBOARD},
     read_only=True, test={"name_pattern": "^t_"})

tool("move", I, "Move items by an offset (dx, dy; y down) or to an artboard-relative top-left position.", """
var items = CAT.items(args.items), out = [];
for (var i = 0; i < items.length; i++) {
    var it = items[i];
    if (args.x !== undefined || args.y !== undefined) {
        var b = it.visibleBounds, cur = CAT.fromDocBounds(b, args);
        var tx = args.x !== undefined ? args.x - cur.x : 0, ty = args.y !== undefined ? args.y - cur.y : 0;
        it.translate(tx, -ty);
    } else it.translate(args.dx || 0, -(args.dy || 0));
    out.push(CAT.info(it, args));
}
return {moved: out};
""", props={"items": REFS, "dx": num("Horizontal offset."), "dy": num("Vertical offset, positive is down."),
            "x": num("Target left edge (artboard-relative)."), "y": num("Target top edge (artboard-relative)."), "artboard": ARTBOARD},
     test={"items": ["t_rect"], "dx": 10, "dy": 10})

tool("resize", I, "Scale items by percentages, or to an exact width and/or height (keeping proportions if only one is given).", """
var items = CAT.items(args.items), out = [], anchors = {center: Transformation.CENTER, "top-left": Transformation.TOPLEFT, top: Transformation.TOP,
    "top-right": Transformation.TOPRIGHT, left: Transformation.LEFT, right: Transformation.RIGHT, "bottom-left": Transformation.BOTTOMLEFT,
    bottom: Transformation.BOTTOM, "bottom-right": Transformation.BOTTOMRIGHT};
for (var i = 0; i < items.length; i++) {
    var it = items[i], b = it.geometricBounds, w = b[2] - b[0], h = b[1] - b[3], sx = args.scale_x, sy = args.scale_y;
    if (args.width !== undefined || args.height !== undefined) {
        sx = args.width !== undefined ? args.width / w * 100 : args.height / h * 100;
        sy = args.height !== undefined ? args.height / h * 100 : sx;
        if (args.width !== undefined && args.height === undefined) sy = sx;
    }
    if (sx === undefined) sx = sy !== undefined ? sy : 100;
    if (sy === undefined) sy = sx;
    it.resize(sx, sy, true, true, true, true, args.scale_strokes ? (sx + sy) / 2 : 100, anchors[args.anchor]);
    out.push(CAT.info(it, args));
}
return {resized: out};
""", props={"items": REFS, "scale_x": num("Horizontal scale in percent."), "scale_y": num("Vertical scale in percent."),
            "width": num("Exact width.", exclusiveMinimum=0), "height": num("Exact height.", exclusiveMinimum=0),
            "anchor": enum("Fixed point.", ["center", "top-left", "top", "top-right", "left", "right", "bottom-left", "bottom", "bottom-right"], "center"),
            "scale_strokes": boolean("Scale stroke widths and effects too.", True), "artboard": ARTBOARD},
     test={"items": ["t_ellipse"], "width": 120})

tool("rotate", I, "Rotate items by an angle in degrees (counter-clockwise positive) about their centre or a corner.", """
var items = CAT.items(args.items), out = [], anchors = {center: Transformation.CENTER, "top-left": Transformation.TOPLEFT, "bottom-left": Transformation.BOTTOMLEFT,
    "top-right": Transformation.TOPRIGHT, "bottom-right": Transformation.BOTTOMRIGHT};
for (var i = 0; i < items.length; i++) { items[i].rotate(args.angle, true, true, true, true, anchors[args.anchor]); out.push(CAT.info(items[i], args)); }
return {rotated: out};
""", props={"items": REFS, "angle": num("Degrees, counter-clockwise."),
            "anchor": enum("Pivot.", ["center", "top-left", "top-right", "bottom-left", "bottom-right"], "center"), "artboard": ARTBOARD},
     required=["angle"], test={"items": ["t_star"], "angle": 15})

tool("reflect", I, "Mirror items horizontally or vertically about their centre.", """
var items = CAT.items(args.items);
for (var i = 0; i < items.length; i++) items[i].resize(args.axis === "horizontal" ? -100 : 100, args.axis === "vertical" ? -100 : 100);
return {reflected: items.length, axis: args.axis};
""", props={"items": REFS, "axis": enum("horizontal flips left-right, vertical flips top-bottom.", ["horizontal", "vertical"], "horizontal")},
     test={"items": ["t_wave"], "axis": "vertical"})

tool("duplicate", I, "Duplicate items, offset by dx, dy, optionally several times (a step-and-repeat).", """
var items = CAT.items(args.items), out = [];
for (var c = 1; c <= args.copies; c++) for (var i = 0; i < items.length; i++) {
    var dup = items[i].duplicate(); dup.translate((args.dx || 0) * c, -(args.dy || 0) * c);
    if (args.name_suffix) dup.name = (items[i].name || "copy") + args.name_suffix + c;
    out.push(CAT.info(dup, args));
}
return {created: out};
""", props={"items": REFS, "dx": num("Horizontal offset per copy.", default=20), "dy": num("Vertical offset per copy.", default=20),
            "copies": integer("Copies.", minimum=1, maximum=500, default=1), "name_suffix": string("Name copies <name><suffix><n>."),
            "artboard": ARTBOARD},
     test={"items": ["t_poly"], "dx": 0, "dy": 0, "copies": 1, "name_suffix": "_dup"})

tool("delete", I, "Delete items.", """
var items = CAT.items(args.items), n = items.length;
for (var i = n - 1; i >= 0; i--) items[i].remove();
return {deleted: n};
""", props={"items": REFS}, test={"items": ["t_poly_dup1"]})

tool("rename", I, "Rename an item (names are how later calls find items).", """
var it = CAT.item(args.item); it.name = args.name; return CAT.info(it, args);
""", props={"item": REF, "name": string("New name.")}, required=["item", "name"],
     test={"item": "t_line", "name": "t_line"})

tool("set_appearance", I, "Opacity, blend mode, visibility and lock of items.", """
var modes = {normal: BlendModes.NORMAL, multiply: BlendModes.MULTIPLY, screen: BlendModes.SCREEN, overlay: BlendModes.OVERLAY,
    soft_light: BlendModes.SOFTLIGHT, hard_light: BlendModes.HARDLIGHT, darken: BlendModes.DARKEN, lighten: BlendModes.LIGHTEN,
    color_dodge: BlendModes.COLORDODGE, color_burn: BlendModes.COLORBURN, difference: BlendModes.DIFFERENCE, exclusion: BlendModes.EXCLUSION,
    hue: BlendModes.HUE, saturation: BlendModes.SATURATIONBLEND, color: BlendModes.COLORBLEND, luminosity: BlendModes.LUMINOSITY};
var items = CAT.items(args.items);
for (var i = 0; i < items.length; i++) {
    var it = items[i];
    if (args.opacity !== undefined) it.opacity = args.opacity;
    if (args.blend_mode) it.blendingMode = modes[args.blend_mode];
    if (args.hidden !== undefined) it.hidden = args.hidden;
    if (args.locked !== undefined) it.locked = args.locked;
}
return {changed: items.length};
""", props={"items": REFS, "opacity": num("0-100.", minimum=0, maximum=100),
            "blend_mode": enum("Blend mode.", ["normal", "multiply", "screen", "overlay", "soft_light", "hard_light", "darken", "lighten",
                                               "color_dodge", "color_burn", "difference", "exclusion", "hue", "saturation", "color", "luminosity"]),
            "hidden": boolean("Hide."), "locked": boolean("Lock.")},
     test={"items": ["t_ellipse"], "opacity": 85, "blend_mode": "multiply"})

tool("arrange", I, "Stacking order: bring to front, send to back, forward or backward.", """
var m = {front: ZOrderMethod.BRINGTOFRONT, back: ZOrderMethod.SENDTOBACK, forward: ZOrderMethod.BRINGFORWARD, backward: ZOrderMethod.SENDBACKWARD};
var items = CAT.items(args.items);
for (var i = 0; i < items.length; i++) items[i].zOrder(m[args.to]);
return {arranged: items.length, to: args.to};
""", props={"items": REFS, "to": enum("Direction.", ["front", "back", "forward", "backward"])}, required=["to"],
     test={"items": ["t_rect"], "to": "front"})

tool("group", I, "Group items (optionally as a clipping group whose top item is the mask).", """
var items = CAT.items(args.items), parent = items[0].parent, g = parent.groupItems.add();
for (var i = items.length - 1; i >= 0; i--) items[i].move(g, ElementPlacement.PLACEATEND);
if (args.name) g.name = args.name;
if (args.clip) g.clipped = true;
return CAT.info(g, args);
""", props={"items": REFS, "name": string("Group name."), "clip": boolean("Use the top item as a clipping mask.", False),
            "artboard": ARTBOARD},
     test={"items": ["t_star", "t_poly"], "name": "t_group"})

tool("ungroup", I, "Release a group: its children move to the group's parent and the group is deleted.", """
var g = CAT.item(args.item);
if (g.typename !== "GroupItem") CAT.fail("NOT_A_GROUP", "Item is a " + g.typename + ", not a group.");
var out = [], parent = g.parent;
while (g.pageItems.length) { var c = g.pageItems[0]; c.move(g, ElementPlacement.PLACEBEFORE); out.push(CAT.info(c, args)); }
g.remove();
return {released: out};
""", props={"item": REF, "artboard": ARTBOARD}, required=["item"], test={"item": "t_group"})

tool("clipping_mask", I, "Make a clipping mask from items (top item clips the rest), or release one.", """
var d = CAT.doc();
if (args.release) { var g = CAT.item(args.items === "selection" ? "selection" : args.items[0]); g.clipped = false; return {released: true}; }
var items = CAT.items(args.items), grp = items[0].parent.groupItems.add();
for (var i = items.length - 1; i >= 0; i--) items[i].move(grp, ElementPlacement.PLACEATEND);
grp.clipped = true; if (args.name) grp.name = args.name;
return CAT.info(grp, args);
""", props={"items": REFS, "release": boolean("Release instead of make.", False), "name": string("Name of the clip group."),
            "artboard": ARTBOARD},
     test={"items": ["t_ellipse", "t_rect"], "name": "t_clip"})

tool("compound_path", I, "Make a compound path from paths (holes where they overlap), or release one.", """
var items = CAT.items(args.items);
if (args.release) {
    var cp = items[0], out = [];
    if (cp.typename !== "CompoundPathItem") CAT.fail("NOT_COMPOUND", "Item is not a compound path.");
    while (cp.pathItems.length) { var p = cp.pathItems[0]; p.move(cp, ElementPlacement.PLACEBEFORE); out.push(CAT.info(p, args)); }
    cp.remove(); return {released: out};
}
var c = items[0].parent.compoundPathItems.add();
for (var i = items.length - 1; i >= 0; i--) items[i].move(c, ElementPlacement.PLACEATBEGINNING);
if (args.name) c.name = args.name;
return CAT.info(c, args);
""", props={"items": REFS, "release": boolean("Release instead of make.", False), "name": string("Name."), "artboard": ARTBOARD},
     test={"items": ["t_cp_a", "t_cp_b"], "name": "t_compound"},
     setup=(("create_rectangle", {"x": 600, "y": 50, "width": 100, "height": 100, "fill": "#000000", "name": "t_cp_a"}),
            ("create_ellipse", {"x": 625, "y": 75, "width": 50, "height": 50, "fill": "#000000", "name": "t_cp_b"})))

tool("align", I, "Align items to each other (selection bounds), to the artboard, or to a key item.", """
var items = CAT.items(args.items), i, b, ref;
if (args.to === "artboard") { var r = CAT.abRect(args); ref = [r[0], r[1], r[2], r[3]]; }
else if (args.to === "key") { ref = CAT.item(args.key).visibleBounds; }
else { ref = items[0].visibleBounds.slice(0); for (i = 1; i < items.length; i++) { b = items[i].visibleBounds; ref[0] = Math.min(ref[0], b[0]); ref[1] = Math.max(ref[1], b[1]); ref[2] = Math.max(ref[2], b[2]); ref[3] = Math.min(ref[3], b[3]); } }
for (i = 0; i < items.length; i++) {
    b = items[i].visibleBounds; var dx = 0, dy = 0;
    switch (args.alignment) {
        case "left": dx = ref[0] - b[0]; break;
        case "right": dx = ref[2] - b[2]; break;
        case "center": dx = (ref[0] + ref[2]) / 2 - (b[0] + b[2]) / 2; break;
        case "top": dy = ref[1] - b[1]; break;
        case "bottom": dy = ref[3] - b[3]; break;
        case "middle": dy = (ref[1] + ref[3]) / 2 - (b[1] + b[3]) / 2; break;
    }
    items[i].translate(dx, dy);
}
return {aligned: items.length, alignment: args.alignment, to: args.to};
""", props={"items": REFS, "alignment": enum("Edge or centre line.", ["left", "center", "right", "top", "middle", "bottom"]),
            "to": enum("Align relative to.", ["selection", "artboard", "key"], "selection"), "key": string("Key item for to=key."),
            "artboard": ARTBOARD},
     required=["alignment"], test={"items": ["t_rect", "t_ellipse"], "alignment": "top"})

tool("distribute", I, "Space items evenly along an axis, by equal gaps or a fixed gap in points.", """
var items = CAT.items(args.items), horiz = args.axis === "horizontal", i;
if (items.length < 2) CAT.fail("TOO_FEW", "Need at least two items.");
items.sort(function (a, b) { return horiz ? a.visibleBounds[0] - b.visibleBounds[0] : b.visibleBounds[1] - a.visibleBounds[1]; });
function size(it) { var b = it.visibleBounds; return horiz ? b[2] - b[0] : b[1] - b[3]; }
var gap = args.gap;
if (gap === undefined) {
    var first = items[0].visibleBounds, last = items[items.length - 1].visibleBounds, total = 0;
    for (i = 0; i < items.length; i++) total += size(items[i]);
    var span = horiz ? last[2] - first[0] : first[1] - last[3];
    gap = (span - total) / (items.length - 1);
}
var cursor = horiz ? items[0].visibleBounds[2] : items[0].visibleBounds[3];
for (i = 1; i < items.length; i++) {
    var b = items[i].visibleBounds;
    if (horiz) { items[i].translate(cursor + gap - b[0], 0); cursor = items[i].visibleBounds[2]; }
    else { items[i].translate(0, cursor - gap - b[1]); cursor = items[i].visibleBounds[3]; }
}
return {distributed: items.length, gap: CAT.round(gap)};
""", props={"items": REFS, "axis": enum("Axis.", ["horizontal", "vertical"], "horizontal"),
            "gap": num("Fixed gap in points; equal spacing when omitted.")},
     test={"items": ["t_rect", "t_ellipse", "t_star"], "axis": "horizontal", "gap": 20})

tool("lock_hide", I, "Lock, unlock, hide or show items, or unlock / show everything.", """
var d = CAT.doc(), n = 0;
if (args.action === "unlock_all") { app.executeMenuCommand("unlockAll"); return {done: "unlock_all"}; }
if (args.action === "show_all") { app.executeMenuCommand("showAll"); return {done: "show_all"}; }
var items = CAT.items(args.items);
for (var i = 0; i < items.length; i++, n++) {
    if (args.action === "lock") items[i].locked = true; else if (args.action === "unlock") items[i].locked = false;
    else if (args.action === "hide") items[i].hidden = true; else if (args.action === "show") items[i].hidden = false;
}
return {changed: n, action: args.action};
""", props={"items": REFS, "action": enum("What to do.", ["lock", "unlock", "hide", "show", "unlock_all", "show_all"])},
     required=["action"], test={"action": "show_all"})

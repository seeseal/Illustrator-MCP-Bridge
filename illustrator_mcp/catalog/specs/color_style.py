"""Colour, swatch, gradient, graphic style and brush tools."""
from illustrator_mcp.catalog import tool
from illustrator_mcp.catalog.specs._schema import COLOR, REFS, boolean, enum, integer, num, string

C = "color"

_PAINTABLE = """
function paintTargets(items) {
    var out = [];
    function add(it) {
        if (it.typename === "PathItem") out.push(it);
        else if (it.typename === "CompoundPathItem") { if (it.pathItems.length) out.push(it.pathItems[0]); }
        else if (it.typename === "GroupItem") { for (var k = 0; k < it.pageItems.length; k++) add(it.pageItems[k]); }
        else if (it.typename === "TextFrame") out.push(it.textRange.characterAttributes);
    }
    for (var i = 0; i < items.length; i++) add(items[i]);
    return out;
}
"""

tool("set_fill", C, "Fill colour of paths, compound paths, groups (every path inside) and text.", _PAINTABLE + """
var t = paintTargets(CAT.items(args.items)), c = CAT.color(args.color);
for (var i = 0; i < t.length; i++) {
    if (t[i].typename === "CharacterAttributes") { t[i].fillColor = c; continue; }
    if (args.color === "none") t[i].filled = false; else { t[i].filled = true; t[i].fillColor = c; }
}
return {painted: t.length};
""", props={"items": REFS, "color": COLOR}, required=["color"], test={"items": ["t_star"], "color": {"r": 255, "g": 200, "b": 0}})

tool("set_stroke", C, "Stroke colour, width, dashes, caps, joins and alignment of paths, groups and text.", _PAINTABLE + """
var t = paintTargets(CAT.items(args.items)), caps = {butt: StrokeCap.BUTTENDCAP, round: StrokeCap.ROUNDENDCAP, square: StrokeCap.PROJECTINGENDCAP},
    joins = {miter: StrokeJoin.MITERENDJOIN, round: StrokeJoin.ROUNDENDJOIN, bevel: StrokeJoin.BEVELENDJOIN};
for (var i = 0; i < t.length; i++) {
    var p = t[i];
    if (p.typename === "CharacterAttributes") { if (args.color !== undefined) p.strokeColor = CAT.color(args.color); if (args.width !== undefined) p.strokeWeight = args.width; continue; }
    if (args.color === "none") { p.stroked = false; continue; }
    p.stroked = true;
    if (args.color !== undefined) p.strokeColor = CAT.color(args.color);
    if (args.width !== undefined) p.strokeWidth = args.width;
    if (args.dashes !== undefined) p.strokeDashes = args.dashes;
    if (args.cap) p.strokeCap = caps[args.cap];
    if (args.join) p.strokeJoin = joins[args.join];
}
return {stroked: t.length};
""", props={"items": REFS, "color": COLOR, "width": num("Width in points.", minimum=0),
            "dashes": {"type": "array", "items": {"type": "number", "minimum": 0}, "description": "Dash and gap lengths; [] for solid."},
            "cap": enum("Line caps.", ["butt", "round", "square"]), "join": enum("Corner joins.", ["miter", "round", "bevel"])},
     test={"items": ["t_rect"], "color": "#000000", "width": 3, "dashes": [6, 3], "cap": "round"})

tool("apply_gradient", C, "Fill items with a linear or radial gradient from colour stops, at an angle.", _PAINTABLE + """
var d = CAT.doc(), g = d.gradients.add();
g.name = args.name || ("mcp gradient " + d.gradients.length);
g.type = args.type === "radial" ? GradientType.RADIAL : GradientType.LINEAR;
var stops = args.stops;
while (g.gradientStops.length < stops.length) g.gradientStops.add();
for (var i = 0; i < stops.length; i++) {
    var s = g.gradientStops[i];
    s.color = CAT.color(stops[i].color);
    s.rampPoint = stops[i].position !== undefined ? stops[i].position : i * 100 / (stops.length - 1);
    if (stops[i].opacity !== undefined) s.opacity = stops[i].opacity;
}
var gc = new GradientColor(); gc.gradient = g;
var t = paintTargets(CAT.items(args.items));
for (var k = 0; k < t.length; k++) {
    if (t[k].typename === "CharacterAttributes") { t[k].fillColor = gc; continue; }
    t[k].filled = true; t[k].fillColor = gc;
    if (args.angle && g.type === GradientType.LINEAR) t[k].rotate(args.angle, false, false, true, false, Transformation.CENTER);
}
return {gradient: g.name, painted: t.length};
""", props={"items": REFS, "type": enum("Gradient type.", ["linear", "radial"], "linear"),
            "stops": {"type": "array", "minItems": 2, "items": {"type": "object", "properties": {
                "color": COLOR, "position": {"type": "number", "minimum": 0, "maximum": 100},
                "opacity": {"type": "number", "minimum": 0, "maximum": 100}}, "required": ["color"], "additionalProperties": False},
                      "description": "Colour stops; positions 0-100 default to even spacing."},
            "angle": num("Angle in degrees for linear gradients.", default=0), "name": string("Gradient swatch name.")},
     required=["stops"], test={"items": ["t_ellipse"], "stops": [{"color": "#ff006e"}, {"color": "#3a86ff"}], "angle": 45})

tool("list_swatches", C, "Document swatches (and swatch groups) with their colours.", """
var d = CAT.doc(), out = [], groups = [];
for (var i = 0; i < d.swatches.length && out.length < args.limit; i++) { var s = d.swatches[i]; out.push({name: s.name, color: CAT.colorOut(s.color)}); }
CAT.each(d.swatchGroups, function (g) { groups.push({name: g.name, count: g.getAllSwatches().length}); });
return {total: d.swatches.length, swatches: out, groups: groups};
""", props={"limit": integer("Most swatches.", minimum=1, maximum=2000, default=200)}, read_only=True, test={})

tool("add_swatch", C, "Add a process or spot colour swatch, optionally into a (new) swatch group.", """
var d = CAT.doc(), c = CAT.color(args.color), sw;
if (args.spot) {
    var sp = d.spots.add(); sp.name = args.name; sp.color = c; sp.colorType = ColorModel.SPOT;
    var sc = new SpotColor(); sc.spot = sp; sc.tint = 100;
    sw = d.swatches.getByName(args.name);
} else { sw = d.swatches.add(); sw.name = args.name; sw.color = c; }
if (args.group) {
    var g; try { g = d.swatchGroups.getByName(args.group); } catch (e) { g = d.swatchGroups.add(); g.name = args.group; }
    g.addSwatch(sw);
}
return {name: sw.name, color: CAT.colorOut(sw.color), spot: !!args.spot, group: args.group || null};
""", props={"name": string("Swatch name."), "color": COLOR, "spot": boolean("Spot colour instead of process.", False),
            "group": string("Swatch group to put it in (created if missing).")},
     required=["name", "color"], test={"name": "mcp_teal", "color": "#2a9d8f", "group": "MCP Palette"})

tool("delete_swatch", C, "Delete a swatch by name.", """
var d = CAT.doc(); try { d.swatches.getByName(args.name).remove(); } catch (e) { CAT.fail("NOT_FOUND", "No swatch named " + args.name); }
return {deleted: args.name};
""", props={"name": string("Swatch name.")}, required=["name"],
     test={"name": "mcp_tmp_swatch"}, setup=(("add_swatch", {"name": "mcp_tmp_swatch", "color": "#123456"}),))

tool("colors_in_use", C, "Distinct fill and stroke colours used by paths and text, with counts (a quick palette audit).", """
var d = CAT.doc(), seen = {}, list = [];
function note(c, role) {
    if (!c || c.typename === "NoColor") return;
    var key = role + ":" + JSON.stringify(CAT.colorOut(c));
    if (!seen[key]) { seen[key] = {role: role, color: CAT.colorOut(c), count: 0}; list.push(seen[key]); }
    seen[key].count++;
}
for (var i = 0; i < d.pathItems.length && i < args.scan_limit; i++) { var p = d.pathItems[i]; if (p.filled) note(p.fillColor, "fill"); if (p.stroked) note(p.strokeColor, "stroke"); }
for (var t = 0; t < d.textFrames.length && t < args.scan_limit; t++) { try { note(d.textFrames[t].textRange.characterAttributes.fillColor, "text"); } catch (e) {} }
list.sort(function (a, b) { return b.count - a.count; });
return {distinct: list.length, colors: list};
""", props={"scan_limit": integer("Most items to scan.", minimum=1, default=5000)}, read_only=True, test={})

tool("recolor", C, "Replace one colour with another in every path fill/stroke and text fill that matches it.", """
var d = CAT.doc(), from = JSON.stringify(CAT.colorOut(CAT.color(args.from))), to = CAT.color(args.to), n = 0;
function same(c) { return c && JSON.stringify(CAT.colorOut(c)) === from; }
for (var i = 0; i < d.pathItems.length; i++) {
    var p = d.pathItems[i]; if (p.locked) continue;
    if (p.filled && same(p.fillColor)) { p.fillColor = to; n++; }
    if (p.stroked && same(p.strokeColor)) { p.strokeColor = to; n++; }
}
for (var t = 0; t < d.textFrames.length; t++) { var ca = d.textFrames[t].textRange.characterAttributes; if (same(ca.fillColor)) { ca.fillColor = to; n++; } }
return {replaced: n};
""", props={"from": COLOR, "to": COLOR}, required=["from", "to"],
     test={"from": "#264653", "to": "#2b2d42"}, notes="Matches exact colour values in the document's colour mode.")

ST = "styles"

tool("list_graphic_styles", ST, "Graphic styles in the document.", """
var out = []; CAT.each(CAT.doc().graphicStyles, function (s) { out.push(s.name); }); return {graphicStyles: out};
""", read_only=True, test={})

tool("apply_graphic_style", ST, "Apply a graphic style to items (replacing their appearance, or merged with it).", """
var d = CAT.doc(), s; try { s = d.graphicStyles.getByName(args.style); } catch (e) { CAT.fail("NOT_FOUND", "No graphic style named " + args.style); }
var items = CAT.items(args.items);
for (var i = 0; i < items.length; i++) { if (args.merge) s.mergeTo(items[i]); else s.applyTo(items[i]); }
return {applied: items.length, style: s.name};
""", props={"items": REFS, "style": string("Graphic style name."), "merge": boolean("Merge with the existing appearance.", False)},
     required=["style"], test={"items": ["t_rect"], "style": "[Default]"})

tool("list_brushes", ST, "Brushes in the document.", """
var out = []; CAT.each(CAT.doc().brushes, function (b) { out.push(b.name); }); return {brushes: out};
""", read_only=True, test={})

tool("apply_brush", ST, "Apply a brush to paths.", """
var d = CAT.doc(), b; try { b = d.brushes.getByName(args.brush); } catch (e) { CAT.fail("NOT_FOUND", "No brush named " + args.brush); }
var items = CAT.items(args.items); for (var i = 0; i < items.length; i++) b.applyTo(items[i]);
return {applied: items.length, brush: b.name};
""", props={"items": REFS, "brush": string("Brush name (list_brushes).")}, required=["brush"])

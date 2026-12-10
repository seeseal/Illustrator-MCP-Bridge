"""Live effects, Pathfinder and path operations."""
from illustrator_mcp.catalog import tool
from illustrator_mcp.catalog.specs._schema import COLOR, REFS, boolean, enum, integer, num, string

E = "effects"

_APPLY = """
function applyXml(items, xml) { for (var i = 0; i < items.length; i++) items[i].applyEffect(xml); return items.length; }
"""

tool("drop_shadow", E, "Live drop shadow on items: offset, blur, opacity and blend mode (stays editable in Appearance).", _APPLY + """
var modes = {normal: 0, multiply: 1, screen: 2};
var xml = '<LiveEffect name="Adobe Drop Shadow"><Dict data="R horz ' + args.x_offset + ' R vert ' + args.y_offset +
          ' R blur ' + args.blur + ' R opac ' + (args.opacity / 100) + ' I blnd ' + modes[args.blend_mode] +
          ' B pstv 0 I csrc 1 R dark 100 I usePSLBlur 1 I Adobe Effect Expand Before Version 16 "/></LiveEffect>';
return {applied: applyXml(CAT.items(args.items), xml)};
""", props={"items": REFS, "x_offset": num("Horizontal offset in points.", default=5), "y_offset": num("Vertical offset in points.", default=5),
            "blur": num("Blur radius in points.", minimum=0, default=5), "opacity": num("Opacity 0-100.", minimum=0, maximum=100, default=60),
            "blend_mode": enum("Blend mode.", ["multiply", "normal", "screen"], "multiply")},
     test={"items": ["t_rect"], "blur": 8})

tool("gaussian_blur", E, "Live Gaussian blur on items.", _APPLY + """
return {applied: applyXml(CAT.items(args.items), '<LiveEffect name="Adobe PSL Gaussian Blur"><Dict data="R blur ' + args.radius + ' "/></LiveEffect>')};
""", props={"items": REFS, "radius": num("Radius in pixels.", minimum=0.1, maximum=250, default=4)},
     test={"items": ["t_star"], "radius": 3})

tool("offset_path", E, "Live Offset Path: grow or shrink outlines by a distance, with miter, round or bevel joins.", _APPLY + """
var joins = {round: 0, bevel: 1, miter: 2};
return {applied: applyXml(CAT.items(args.items), '<LiveEffect name="Adobe Offset Path"><Dict data="R ofst ' + args.offset +
        ' I jntp ' + joins[args.join] + ' R mlim ' + args.miter_limit + ' "/></LiveEffect>')};
""", props={"items": REFS, "offset": num("Distance in points; negative shrinks.", default=5),
            "join": enum("Joins.", ["miter", "round", "bevel"], "round"), "miter_limit": num("Miter limit.", minimum=1, default=4)},
     test={"items": ["t_poly"], "offset": 4})

tool("round_corners", E, "Live Round Corners effect with a radius.", _APPLY + """
return {applied: applyXml(CAT.items(args.items), '<LiveEffect name="Adobe Round Corners"><Dict data="R radi ' + args.radius + ' "/></LiveEffect>')};
""", props={"items": REFS, "radius": num("Radius in points.", minimum=0, default=10)}, test={"items": ["t_rect"], "radius": 12})

tool("roughen", E, "Live Roughen effect: jagged or smooth distortion of outlines.", _APPLY + """
return {applied: applyXml(CAT.items(args.items), '<LiveEffect name="Adobe Roughen"><Dict data="R size ' + args.size +
        ' R detl ' + args.detail + ' I absl 0 I pnts ' + (args.smooth ? 0 : 1) + ' "/></LiveEffect>')};
""", props={"items": REFS, "size": num("Size in percent of the item.", minimum=0, maximum=100, default=3),
            "detail": num("Detail per inch.", minimum=0, maximum=100, default=10), "smooth": boolean("Smooth points.", True)},
     test={"items": ["t_wave"], "size": 2})

tool("apply_live_effect", E, "Apply any live effect from its LiveEffect XML (advanced; for effects without a dedicated tool).", _APPLY + """
return {applied: applyXml(CAT.items(args.items), args.xml)};
""", props={"items": REFS, "xml": string('LiveEffect XML, e.g. <LiveEffect name="Adobe Twist"><Dict data="R angl 30 "/></LiveEffect>')},
     required=["xml"], test={"items": ["t_star"], "xml": '<LiveEffect name="Adobe Twist"><Dict data="R angl 20 "/></LiveEffect>'})

tool("expand_appearance", E, "Expand appearance (effects, brushes, strokes) into plain paths, or Expand objects (fills and strokes).", """
var d = CAT.doc(), items = CAT.items(args.items); d.selection = null;
for (var i = 0; i < items.length; i++) items[i].selected = true;
app.executeMenuCommand(args.mode === "appearance" ? "expandStyle" : "Expand3");
var out = []; for (var k = 0; k < d.selection.length; k++) out.push(CAT.info(d.selection[k], args));
return {expanded: out};
""", props={"items": REFS, "mode": enum("appearance = Object > Expand Appearance; objects = Object > Expand.", ["appearance", "objects"], "appearance")},
     test={"items": ["t_poly"], "mode": "appearance"})

P = "paths"

_PF = {"unite": "Live Pathfinder Add", "minus_front": "Live Pathfinder Subtract", "intersect": "Live Pathfinder Intersect",
       "exclude": "Live Pathfinder Exclude", "divide": "Live Pathfinder Divide", "trim": "Live Pathfinder Trim",
       "merge": "Live Pathfinder Merge", "crop": "Live Pathfinder Crop", "outline": "Live Pathfinder Outline",
       "minus_back": "Live Pathfinder Minus Back"}

tool("pathfinder", P, "Illustrator's native Pathfinder on items: unite, minus_front, intersect, exclude, divide, trim, merge, crop, outline, minus_back.", """
var cmds = %s;
var d = CAT.doc(), items = CAT.items(args.items);
if (items.length < 2 && args.operation !== "outline") CAT.fail("TOO_FEW", "Pathfinder needs at least two items.");
d.selection = null;
for (var i = 0; i < items.length; i++) items[i].selected = true;
app.executeMenuCommand(cmds[args.operation]);
if (args.expand) app.executeMenuCommand("expandStyle");
var res = d.selection.length ? d.selection[0] : null;
if (res && args.name) res.name = args.name;
return {operation: args.operation, result: res ? CAT.info(res, args) : null};
""" % (str(_PF).replace("'", '"')),
     props={"items": REFS, "operation": enum("Pathfinder operation.", list(_PF)), "expand": boolean("Expand to plain paths.", True),
            "name": string("Name of the result.")},
     required=["operation"], test={"items": ["t_pf_a", "t_pf_b"], "operation": "unite", "name": "t_united"},
     setup=(("create_rectangle", {"x": 600, "y": 300, "width": 80, "height": 80, "fill": "#8338ec", "name": "t_pf_a"}),
            ("create_ellipse", {"x": 640, "y": 330, "width": 80, "height": 80, "fill": "#8338ec", "name": "t_pf_b"})))

tool("outline_stroke", P, "Convert strokes to filled outlines (Object > Path > Outline Stroke).", """
var d = CAT.doc(), items = CAT.items(args.items); d.selection = null;
for (var i = 0; i < items.length; i++) items[i].selected = true;
app.executeMenuCommand("OffsetPath v22");
var out = []; for (var k = 0; k < d.selection.length; k++) out.push(CAT.info(d.selection[k], args));
return {outlined: out};
""", props={"items": REFS}, test={"items": ["t_line"]})

tool("join_paths", P, "Join open paths end to end (Object > Path > Join).", """
var d = CAT.doc(), items = CAT.items(args.items); d.selection = null;
for (var i = 0; i < items.length; i++) items[i].selected = true;
app.executeMenuCommand("join");
return {result: d.selection.length ? CAT.info(d.selection[0], args) : null};
""", props={"items": REFS}, test={"items": ["t_j1", "t_j2"]},
     setup=(("create_line", {"x1": 600, "y1": 500, "x2": 650, "y2": 500, "name": "t_j1"}),
            ("create_line", {"x1": 650, "y1": 500, "x2": 700, "y2": 540, "name": "t_j2"})))

tool("simplify_path", P, "Reduce the number of anchor points on paths by removing points that change the shape least.", """
var items = CAT.items(args.items), report = [];
function dist(p, a, b) { var dx = b[0] - a[0], dy = b[1] - a[1], l = Math.sqrt(dx * dx + dy * dy); if (!l) return Math.sqrt(Math.pow(p[0] - a[0], 2) + Math.pow(p[1] - a[1], 2)); return Math.abs(dy * p[0] - dx * p[1] + b[0] * a[1] - b[1] * a[0]) / l; }
for (var i = 0; i < items.length; i++) {
    var p = items[i]; if (p.typename !== "PathItem") continue;
    var before = p.pathPoints.length, k = 1;
    while (k < p.pathPoints.length - 1 && p.pathPoints.length > 3) {
        var a = p.pathPoints[k - 1].anchor, b = p.pathPoints[k].anchor, c = p.pathPoints[k + 1].anchor;
        if (dist(b, a, c) < args.tolerance) p.pathPoints[k].remove(); else k++;
    }
    report.push({item: p.name, before: before, after: p.pathPoints.length});
}
return {simplified: report};
""", props={"items": REFS, "tolerance": num("Remove points closer than this many points to the line through their neighbours.", minimum=0, default=1)},
     test={"items": ["t_wave"], "tolerance": 0.5})

tool("add_anchor_points", P, "Add an anchor point midway along every segment (Object > Path > Add Anchor Points).", """
var d = CAT.doc(), items = CAT.items(args.items); d.selection = null;
for (var i = 0; i < items.length; i++) items[i].selected = true;
for (var n = 0; n < args.times; n++) app.executeMenuCommand("Add Anchor Points2");
return {points: items[0].pathPoints ? items[0].pathPoints.length : null};
""", props={"items": REFS, "times": integer("How many times.", minimum=1, maximum=5, default=1)},
     test={"items": ["t_rect2"], "times": 1},
     setup=(("create_rectangle", {"x": 600, "y": 600, "width": 60, "height": 60, "fill": "#06d6a0", "name": "t_rect2"}),))

tool("path_points", P, "Read a path's anchor points and handles, artboard-relative (y down).", """
var p = CAT.item(args.item); if (p.typename !== "PathItem") CAT.fail("NOT_A_PATH", "Item is a " + p.typename);
var r = CAT.abRect(args), out = [];
function rel(v) { return [CAT.round(v[0] - r[0]), CAT.round(r[1] - v[1])]; }
for (var i = 0; i < p.pathPoints.length; i++) { var q = p.pathPoints[i]; out.push({anchor: rel(q.anchor), left: rel(q.leftDirection), right: rel(q.rightDirection), type: String(q.pointType)}); }
return {closed: p.closed, points: out};
""", props={"item": {"type": "string", "description": "Path name or uuid:<uuid>."}, "artboard": {"type": "integer", "minimum": 0}},
     required=["item"], read_only=True, test={"item": "t_rect2"})

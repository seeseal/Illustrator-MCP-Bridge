"""Read-only audits: preflight-style checks that report problems without changing anything."""
from illustrator_mcp.catalog import tool
from illustrator_mcp.catalog.specs._schema import ARTBOARD, integer, num

Q = "inspect"

tool("find_off_artboard", Q, "Items that lie entirely outside every artboard (often forgotten artwork that still exports).", """
var d = CAT.doc(), out = [], rects = [];
CAT.each(d.artboards, function (a) { rects.push(a.artboardRect); });
for (var i = 0; i < d.pageItems.length && out.length < args.limit; i++) {
    var it = d.pageItems[i]; if (it.parent.typename !== "Layer") continue;
    var b = it.visibleBounds, inside = false;
    for (var r = 0; r < rects.length; r++) { var a = rects[r]; if (b[2] > a[0] && b[0] < a[2] && b[3] < a[1] && b[1] > a[3]) { inside = true; break; } }
    if (!inside) out.push(CAT.info(it, args));
}
return {count: out.length, items: out};
""", props={"limit": integer("Most items.", minimum=1, default=200), "artboard": ARTBOARD}, read_only=True, test={})

tool("find_small_text", Q, "Text frames using a font size below a minimum (legibility and print checks).", """
var d = CAT.doc(), out = [];
for (var i = 0; i < d.textFrames.length; i++) {
    var t = d.textFrames[i], min = 1e9;
    try { for (var c = 0; c < t.textRanges.length; c++) min = Math.min(min, t.textRanges[c].characterAttributes.size); } catch (e) { min = t.textRange.characterAttributes.size; }
    if (min < args.min_size) { var o = CAT.info(t, args); o.smallestSize = CAT.round(min); out.push(o); }
}
return {minSize: args.min_size, count: out.length, items: out};
""", props={"min_size": num("Minimum size in points.", exclusiveMinimum=0, default=6), "artboard": ARTBOARD}, read_only=True, test={"min_size": 20})

tool("find_thin_strokes", Q, "Stroked paths thinner than a minimum width (hairlines that may not print).", """
var d = CAT.doc(), out = [];
for (var i = 0; i < d.pathItems.length && out.length < args.limit; i++) {
    var p = d.pathItems[i];
    if (p.stroked && p.strokeWidth < args.min_width) { var o = CAT.info(p, args); o.strokeWidth = p.strokeWidth; out.push(o); }
}
return {minWidth: args.min_width, count: out.length, items: out};
""", props={"min_width": num("Minimum width in points.", exclusiveMinimum=0, default=0.25), "limit": integer("Most items.", minimum=1, default=200),
            "artboard": ARTBOARD}, read_only=True, test={"min_width": 2})

tool("find_empty", Q, "Empty text frames, unpainted paths (no fill and no stroke) and stray single-point paths.", """
var d = CAT.doc(), empty = [], unpainted = [], stray = [];
CAT.each(d.textFrames, function (t) { if (!String(t.contents).replace(/\\s/g, "").length) empty.push(CAT.info(t, args)); });
CAT.each(d.pathItems, function (p) {
    if (p.pathPoints.length < 2) stray.push(CAT.info(p, args));
    else if (!p.filled && !p.stroked && !p.clipping && p.parent.typename !== "CompoundPathItem") unpainted.push(CAT.info(p, args));
});
return {emptyText: empty, unpaintedPaths: unpainted, strayPoints: stray};
""", props={"artboard": ARTBOARD}, read_only=True, test={})

tool("find_rgb_in_cmyk", Q, "In a CMYK document, paths and text still painted with RGB colours (or the reverse), which shift when printed.", """
var d = CAT.doc(), cmyk = d.documentColorSpace === DocumentColorSpace.CMYK, wrong = cmyk ? "RGBColor" : "CMYKColor", out = [];
function bad(c) { return c && c.typename === wrong; }
CAT.each(d.pathItems, function (p) { if ((p.filled && bad(p.fillColor)) || (p.stroked && bad(p.strokeColor))) out.push(CAT.info(p, args)); });
CAT.each(d.textFrames, function (t) { if (bad(t.textRange.characterAttributes.fillColor)) out.push(CAT.info(t, args)); });
return {documentMode: cmyk ? "CMYK" : "RGB", foreignColor: wrong, count: out.length, items: out};
""", props={"artboard": ARTBOARD}, read_only=True, test={})

tool("document_stats", Q, "Counts of every item type, anchor points, fonts used, embedded vs linked images and file size, for a quick health check.", """
var d = CAT.doc(), fonts = {}, fontList = [], points = 0, p = null;
CAT.each(d.pathItems, function (q) { points += q.pathPoints.length; });
CAT.each(d.textFrames, function (t) { try { var n = t.textRange.characterAttributes.textFont.name; if (!fonts[n]) { fonts[n] = 1; fontList.push(n); } } catch (e) {} });
var size = null; try { p = d.fullName; size = p.length; } catch (e2) {}
return {paths: d.pathItems.length, compoundPaths: d.compoundPathItems.length, groups: d.groupItems.length, text: d.textFrames.length,
        placed: d.placedItems.length, raster: d.rasterItems.length, symbols: d.symbolItems.length, meshes: d.meshItems.length,
        plugins: d.pluginItems.length, anchorPoints: points, fonts: fontList, layers: d.layers.length, artboards: d.artboards.length,
        swatches: d.swatches.length, gradients: d.gradients.length, fileBytes: size};
""", read_only=True, test={})

/* Catalog runtime: helpers shared by every catalog tool (illustrator_mcp/catalog).
 * ExtendScript is ES3: no let/const, arrow functions or native JSON (polyfills.jsx supplies JSON).
 *
 * Conventions every catalog tool follows:
 *  - Coordinates are points, relative to an artboard's top-left, with y increasing downward.
 *    The artboard is args.artboard (index) or the active one.
 *  - An item reference is a name, "uuid:<uuid>", or "selection" (the first selected item).
 *    A list of references may also be the string "selection" (every selected item).
 *  - A colour is "#RRGGBB", "none", {r,g,b}, {c,m,y,k}, {gray} or {swatch: "name"}.
 */
var CAT = {};

CAT.fail = function (code, message) {
    var e = new Error(message);
    e.name = code;
    throw e;
};

CAT.doc = function () {
    if (app.documents.length === 0) CAT.fail("NO_DOCUMENT", "No document is open. Create or open one first.");
    return app.activeDocument;
};

CAT.abIndex = function (args) {
    var d = CAT.doc();
    if (args && typeof args.artboard === "number") {
        if (args.artboard < 0 || args.artboard >= d.artboards.length)
            CAT.fail("BAD_ARTBOARD", "Artboard index " + args.artboard + " is out of range (0-" + (d.artboards.length - 1) + ").");
        return args.artboard;
    }
    return d.artboards.getActiveArtboardIndex();
};

CAT.abRect = function (args) {
    return CAT.doc().artboards[CAT.abIndex(args)].artboardRect; // [left, top, right, bottom], y up
};

/* Artboard-relative (x, y-down) to document [x, y-up]. */
CAT.toDoc = function (x, y, args) {
    var r = CAT.abRect(args);
    return [r[0] + x, r[1] - y];
};

/* Document bounds [l, t, r, b] to artboard-relative {x, y, width, height}. */
CAT.fromDocBounds = function (b, args) {
    var r = CAT.abRect(args);
    return { x: CAT.round(b[0] - r[0]), y: CAT.round(r[1] - b[1]),
             width: CAT.round(b[2] - b[0]), height: CAT.round(b[1] - b[3]) };
};

CAT.round = function (v) { return Math.round(v * 1000) / 1000; };

CAT.uuid = function (item) { try { return item.uuid; } catch (e) { return null; } };

CAT.info = function (item, args) {
    var o = { name: item.name || "", type: item.typename, uuid: CAT.uuid(item) };
    try { o.bounds = CAT.fromDocBounds(item.visibleBounds, args); } catch (e1) {}
    try { o.layer = item.layer.name; } catch (e2) {}
    try { o.locked = item.locked; o.hidden = item.hidden; } catch (e3) {}
    if (item.typename === "TextFrame") { try { o.contents = String(item.contents).substr(0, 200); } catch (e4) {} }
    return o;
};

CAT.findByName = function (container, name) {
    try { return container.pageItems.getByName(name); } catch (e) { return null; }
};

CAT.item = function (ref) {
    var d = CAT.doc();
    if (ref === undefined || ref === null || ref === "selection") {
        if (!d.selection || d.selection.length === 0) CAT.fail("NO_SELECTION", "Nothing is selected and no item was named.");
        return d.selection[0];
    }
    ref = String(ref);
    if (ref.indexOf("uuid:") === 0) {
        try { return d.getPageItemFromUuid(ref.substr(5)); }
        catch (e) { CAT.fail("NOT_FOUND", "No item with uuid " + ref.substr(5) + "."); }
    }
    var found = CAT.findByName(d, ref);
    if (!found) CAT.fail("NOT_FOUND", "No item named \"" + ref + "\". Name items when you create them, or use uuid:<uuid>.");
    return found;
};

CAT.items = function (refs) {
    var d = CAT.doc(), out = [], i;
    if (refs === undefined || refs === null || refs === "selection") {
        if (!d.selection || d.selection.length === 0) CAT.fail("NO_SELECTION", "Nothing is selected and no items were named.");
        for (i = 0; i < d.selection.length; i++) out.push(d.selection[i]);
        return out;
    }
    if (!(refs instanceof Array)) refs = [refs];
    for (i = 0; i < refs.length; i++) out.push(CAT.item(refs[i]));
    return out;
};

CAT.layer = function (name) {
    var d = CAT.doc();
    if (name === undefined || name === null) return d.activeLayer;
    try { return d.layers.getByName(name); }
    catch (e) { CAT.fail("NOT_FOUND", "No layer named \"" + name + "\"."); }
};

CAT.hex = function (h) {
    h = String(h).replace("#", "");
    if (h.length === 3) h = h.charAt(0) + h.charAt(0) + h.charAt(1) + h.charAt(1) + h.charAt(2) + h.charAt(2);
    if (!/^[0-9a-fA-F]{6}$/.test(h)) CAT.fail("BAD_COLOR", "Colour \"" + h + "\" is not #RRGGBB.");
    var c = new RGBColor();
    c.red = parseInt(h.substr(0, 2), 16); c.green = parseInt(h.substr(2, 2), 16); c.blue = parseInt(h.substr(4, 2), 16);
    return c;
};

CAT.color = function (spec) {
    if (spec === undefined || spec === null || spec === "none") return new NoColor();
    if (typeof spec === "string") return CAT.hex(spec);
    var c;
    if (spec.swatch !== undefined) {
        try { return CAT.doc().swatches.getByName(spec.swatch).color; }
        catch (e) { CAT.fail("NOT_FOUND", "No swatch named \"" + spec.swatch + "\"."); }
    }
    if (spec.c !== undefined) { c = new CMYKColor(); c.cyan = spec.c; c.magenta = spec.m; c.yellow = spec.y; c.black = spec.k; return c; }
    if (spec.gray !== undefined) { c = new GrayColor(); c.gray = spec.gray; return c; }
    if (spec.r !== undefined) { c = new RGBColor(); c.red = spec.r; c.green = spec.g; c.blue = spec.b; return c; }
    CAT.fail("BAD_COLOR", "Unrecognised colour: use #RRGGBB, none, {r,g,b}, {c,m,y,k}, {gray} or {swatch}.");
};

CAT.colorOut = function (c) {
    if (!c) return null;
    switch (c.typename) {
        case "RGBColor": return { r: Math.round(c.red), g: Math.round(c.green), b: Math.round(c.blue) };
        case "CMYKColor": return { c: CAT.round(c.cyan), m: CAT.round(c.magenta), y: CAT.round(c.yellow), k: CAT.round(c.black) };
        case "GrayColor": return { gray: CAT.round(c.gray) };
        case "SpotColor": return { spot: c.spot.name, tint: c.tint };
        case "NoColor": return "none";
        default: return { type: c.typename };
    }
};

/* Fill and stroke shared by the shape tools. */
CAT.paint = function (item, args) {
    if (args.fill !== undefined) {
        if (args.fill === "none") item.filled = false;
        else { item.filled = true; item.fillColor = CAT.color(args.fill); }
    }
    if (args.stroke !== undefined) {
        if (args.stroke === "none") item.stroked = false;
        else { item.stroked = true; item.strokeColor = CAT.color(args.stroke); }
    }
    if (typeof args.stroke_width === "number") { item.stroked = true; item.strokeWidth = args.stroke_width; }
    if (typeof args.opacity === "number") item.opacity = args.opacity;
    if (args.name) item.name = args.name;
};

CAT.target = function (args) {
    return args && args.layer ? CAT.layer(args.layer) : CAT.doc().activeLayer;
};

CAT.file = function (path, mustExist) {
    var f = new File(path);
    if (mustExist && !f.exists) CAT.fail("FILE_NOT_FOUND", "File not found: " + path);
    return f;
};

CAT.folder = function (path) {
    var f = new Folder(path);
    if (!f.exists && !f.create()) CAT.fail("FOLDER", "Cannot create folder: " + path);
    return f;
};

/* SVG of one artboard. Document.exportFile(..., ExportType.SVG) re-points the open document at the
 * .svg file (a later Save would write SVG), so this goes through Export for Screens, which does not,
 * into a private temporary folder, and moves the result to `path`. */
CAT.exportSvg = function (d, path, abIndex, o) {
    o = o || {};
    var tmp = new Folder(Folder.temp.fsName + "/mcp_svg_" + (new Date()).getTime() + "_" + Math.floor(Math.random() * 1e6));
    tmp.create();
    var opts = new ExportForScreensOptionsWebOptimizedSVG();
    opts.fontType = o.outlineText ? SVGFontType.OUTLINEFONT : SVGFontType.SVGFONT;
    opts.rasterImageLocation = o.embedImages === false ? RasterImageLocation.LINK : RasterImageLocation.EMBED;
    if (o.precision) opts.coordinatePrecision = o.precision;
    var item = new ExportForScreensItemToExport();
    item.artboards = String(abIndex + 1); item.document = false;
    d.exportForScreens(tmp, ExportForScreensType.SE_SVG, opts, item, "");
    var found = null, stack = [tmp];
    while (stack.length && !found) {
        var files = stack.pop().getFiles();
        for (var i = 0; i < files.length; i++) {
            if (files[i] instanceof Folder) stack.push(files[i]);
            else if (/\.svg$/i.test(files[i].name)) { found = files[i]; break; }
        }
    }
    if (!found) CAT.fail("EXPORT_FAILED", "Export for Screens wrote no SVG.");
    var target = new File(path);
    if (target.exists) target.remove();
    if (!found.copy(target)) CAT.fail("EXPORT_FAILED", "Cannot write " + path);
    found.remove();
    return target;
};

CAT.each = function (collection, fn) {
    for (var i = 0; i < collection.length; i++) fn(collection[i], i);
};

CAT.allText = function (d) {
    var out = [];
    CAT.each(d.textFrames, function (t) { out.push(t); });
    return out;
};

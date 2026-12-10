"""Export and data-driven graphics (variables, data sets, CSV merge)."""
from illustrator_mcp.catalog import tool
from illustrator_mcp.catalog.specs._schema import PATH, REF, boolean, enum, integer, num, string

X = "export"

_AB = """
function useArtboard(d, a) {
    if (typeof a.artboard === "number") d.artboards.setActiveArtboardIndex(a.artboard);
}
"""

tool("export_png", X, "Export the active artboard (or the whole document) to PNG at a scale, with transparency.", _AB + """
var d = CAT.doc(); useArtboard(d, args);
var o = new ExportOptionsPNG24(); o.horizontalScale = args.scale; o.verticalScale = args.scale;
o.transparency = args.transparent; o.artBoardClipping = args.clip_to_artboard; o.antiAliasing = true;
var f = new File(args.path); d.exportFile(f, ExportType.PNG24, o);
return {path: f.fsName, exists: f.exists, bytes: f.length};
""", props={"path": PATH, "scale": num("Scale in percent (100 = 72 ppi, 416.67 = 300 ppi).", minimum=1, maximum=7776, default=100),
            "transparent": boolean("Transparent background.", True), "clip_to_artboard": boolean("Only the artboard area.", True),
            "artboard": integer("Artboard to export; default the active one.", minimum=0)},
     required=["path"], test={"path": "{tmp}/mcp_export.png", "scale": 50})

tool("export_jpg", X, "Export the active artboard to JPEG at a scale and quality.", _AB + """
var d = CAT.doc(); useArtboard(d, args);
var o = new ExportOptionsJPEG(); o.horizontalScale = args.scale; o.verticalScale = args.scale; o.qualitySetting = args.quality;
o.artBoardClipping = true; o.antiAliasing = true;
var f = new File(args.path); d.exportFile(f, ExportType.JPEG, o);
return {path: f.fsName, exists: f.exists, bytes: f.length};
""", props={"path": PATH, "scale": num("Scale in percent.", minimum=1, maximum=7776, default=100),
            "quality": integer("JPEG quality 0-100.", minimum=0, maximum=100, default=85),
            "artboard": integer("Artboard to export.", minimum=0)},
     required=["path"], test={"path": "{tmp}/mcp_export.jpg", "quality": 70})

tool("export_svg", X, "Export the active artboard to SVG (fonts as SVG text or outlines, images embedded or linked).", _AB + """
var d = CAT.doc(); useArtboard(d, args);
var f = CAT.exportSvg(d, args.path, d.artboards.getActiveArtboardIndex(),
                      {outlineText: args.outline_text, embedImages: args.embed_images, precision: args.precision});
return {path: f.fsName, exists: f.exists, bytes: f.length};
""", props={"path": PATH, "embed_images": boolean("Embed raster images.", True), "outline_text": boolean("Convert text to outlines.", False),
            "precision": integer("Decimal places.", minimum=1, maximum=7, default=3), "artboard": integer("Artboard to export.", minimum=0)},
     required=["path"], test={"path": "{tmp}/mcp_export.svg"})

tool("export_pdf", X, "Save a PDF copy (the open document stays as it is) with a PDF preset and optional artboard range.", """
var d = CAT.doc(), o = new PDFSaveOptions();
if (args.preset) o.pDFPreset = args.preset;
o.preserveEditability = args.editable;
if (args.artboards) o.artboardRange = args.artboards;
var f = new File(args.path); d.saveAs(f, o);
var saved = d.fullName.fsName;
return {path: f.fsName, exists: f.exists, note: "Illustrator now points at the PDF; the document was saved as " + saved};
""", props={"path": PATH, "preset": string("PDF preset, e.g. '[High Quality Print]', '[Press Quality]', '[Smallest File Size]'."),
            "editable": boolean("Preserve Illustrator editing capabilities.", False),
            "artboards": string("Artboard range, e.g. '1-3,5'. All when omitted.")},
     required=["path"],
     notes="Illustrator's scripting saves PDFs with Save As, so the open document becomes the PDF. Save the .ai first.")

tool("export_for_screens", X, "Export artboards to several formats and scales at once (File > Export > Export for Screens).", """
var d = CAT.doc(), folder = CAT.folder(args.folder);
var types = {png: ExportForScreensType.SE_PNG24, jpg: ExportForScreensType.SE_JPEG100, svg: ExportForScreensType.SE_SVG, pdf: ExportForScreensType.SE_PDF};
var opts = {png: function () { var o = new ExportForScreensOptionsPNG24(); o.transparency = true; return o; },
            jpg: function () { return new ExportForScreensOptionsJPEG(); }, svg: function () { return new ExportForScreensOptionsWebOptimizedSVG(); },
            pdf: function () { return new ExportForScreensPDFOptions(); }};
var item = new ExportForScreensItemToExport(); item.artboards = args.artboards; item.document = false;
var written = [];
for (var i = 0; i < args.formats.length; i++) {
    var fmt = args.formats[i], scales = (fmt === "png" || fmt === "jpg") ? args.scales : [1];
    for (var s = 0; s < scales.length; s++) {
        var o = opts[fmt]();
        if (fmt === "png" || fmt === "jpg") { o.scaleType = ExportForScreensScaleType.SCALEBYFACTOR; o.scaleTypeValue = scales[s]; }
        var prefix = args.prefix + (scales.length > 1 ? "@" + scales[s] + "x_" : "");
        d.exportForScreens(folder, types[fmt], o, item, prefix);
        written.push({format: fmt, scale: scales[s]});
    }
}
var files = []; var list = folder.getFiles(); for (var k = 0; k < list.length; k++) if (list[k] instanceof File) files.push(list[k].name);
return {folder: folder.fsName, exports: written, files: files};
""", props={"folder": string("Destination folder (created if missing)."),
            "formats": {"type": "array", "items": {"type": "string", "enum": ["png", "jpg", "svg", "pdf"]}, "minItems": 1,
                        "default": ["png"], "description": "Formats."},
            "scales": {"type": "array", "items": {"type": "number", "exclusiveMinimum": 0}, "default": [1],
                       "description": "Scale factors for PNG/JPG, e.g. [1, 2, 3]."},
            "artboards": string("Artboard range, e.g. '1-3'; empty means all.", default=""),
            "prefix": string("File name prefix.", default="")},
     required=["folder"], test={"folder": "{tmp}/screens", "formats": ["png", "svg"], "scales": [1, 2]})

tool("export_selection_png", X, "Export only the given items to PNG, cropped to their bounds (other artwork is hidden meanwhile).", """
var d = CAT.doc(), items = CAT.items(args.items), b = items[0].visibleBounds.slice(0), i;
for (i = 1; i < items.length; i++) { var v = items[i].visibleBounds; b[0] = Math.min(b[0], v[0]); b[1] = Math.max(b[1], v[1]); b[2] = Math.max(b[2], v[2]); b[3] = Math.min(b[3], v[3]); }
// Kept items and their ancestors, by uuid. Everything else that is visible is hidden for the export.
var keep = {}, path = {};
for (i = 0; i < items.length; i++) {
    keep[items[i].uuid] = true;
    for (var p = items[i].parent; p && p.typename !== "Layer" && p.typename !== "Document"; p = p.parent) path[p.uuid] = true;
}
var hidden = [], hiddenLayers = [];
function sweep(container) {
    for (var k = 0; k < container.pageItems.length; k++) {
        var it = container.pageItems[k];
        if (keep[it.uuid]) continue;
        if (path[it.uuid]) { sweep(it); continue; }
        if (!it.hidden) { it.hidden = true; hidden.push(it); }
    }
}
function sweepLayer(layer) {
    if (!layer.visible) return;
    sweep(layer);
    for (var s = 0; s < layer.layers.length; s++) sweepLayer(layer.layers[s]);
}
var abIndex = d.artboards.getActiveArtboardIndex(), ab = null, f = new File(args.path);
try {
    for (i = 0; i < d.layers.length; i++) sweepLayer(d.layers[i]);
    var pad = args.padding;
    ab = d.artboards.add([b[0] - pad, b[1] + pad, b[2] + pad, b[3] - pad]);
    d.artboards.setActiveArtboardIndex(d.artboards.length - 1);
    var o = new ExportOptionsPNG24(); o.horizontalScale = args.scale; o.verticalScale = args.scale;
    o.transparency = args.transparent; o.artBoardClipping = true; o.antiAliasing = true;
    d.exportFile(f, ExportType.PNG24, o);
} finally {
    for (i = 0; i < hidden.length; i++) { try { hidden[i].hidden = false; } catch (e1) {} }
    if (ab) { try { ab.remove(); } catch (e2) {} }
    try { d.artboards.setActiveArtboardIndex(Math.min(abIndex, d.artboards.length - 1)); } catch (e3) {}
}
return {path: f.fsName, exists: f.exists, bytes: f.length, hiddenDuringExport: hidden.length};
""", props={"items": {"description": "Items to export.", "anyOf": [{"type": "string"}, {"type": "array", "items": {"type": "string"}}],
                      "default": "selection"},
            "path": PATH, "scale": num("Scale in percent.", minimum=1, maximum=7776, default=200),
            "padding": num("Padding in points.", minimum=0, default=0), "transparent": boolean("Transparent background.", True)},
     required=["path"], test={"items": ["t_star"], "path": "{tmp}/mcp_star.png"})

DD = "data"

tool("list_variables", DD, "Document variables (data-driven graphics) and data sets, with bound items.", """
var d = CAT.doc(), vars = [], sets = [];
CAT.each(d.variables, function (v) {
    var bound = []; try { CAT.each(v.pageItems, function (p) { bound.push(p.name || p.typename); }); } catch (e) {}
    vars.push({name: v.name, kind: String(v.kind), boundTo: bound});
});
CAT.each(d.dataSets, function (s) { sets.push(s.name); });
return {variables: vars, dataSets: sets};
""", read_only=True, test={})

tool("bind_variable", DD, "Create a variable (if needed) and bind an item to it: text contents, visibility, linked file or graph data.", """
var d = CAT.doc(), it = CAT.item(args.item), v = null;
try { v = d.variables.getByName(args.variable); } catch (e) {}
var kinds = {text: VariableKind.TEXTUAL, visibility: VariableKind.VISIBILITY, image: VariableKind.IMAGE, graph: VariableKind.GRAPH};
if (!v) { v = d.variables.add(); v.name = args.variable; v.kind = kinds[args.kind]; }
if (args.kind === "text") it.contentVariable = v; else if (args.kind === "visibility") it.visibilityVariable = v; else it.contentVariable = v;
return {variable: v.name, kind: String(v.kind), item: it.name};
""", props={"item": REF, "variable": string("Variable name."), "kind": enum("Variable kind.", ["text", "visibility", "image", "graph"], "text")},
     required=["item", "variable"], test={"item": "t_text", "variable": "headline", "kind": "text"})

tool("data_sets", DD, "Capture the current variable values as a data set, display a data set, update one, or import variables XML.", """
var d = CAT.doc();
if (args.action === "import_xml") { d.importVariables(CAT.file(args.path, true)); return {imported: args.path, dataSets: d.dataSets.length}; }
if (args.action === "capture") { var s = d.dataSets.add(); if (args.name) s.name = args.name; return {captured: s.name, count: d.dataSets.length}; }
var ds; try { ds = args.name ? d.dataSets.getByName(args.name) : d.dataSets[args.index]; } catch (e) { CAT.fail("NOT_FOUND", "No data set " + (args.name || args.index)); }
if (args.action === "display") ds.display(); else if (args.action === "update") ds.update(); else if (args.action === "remove") ds.remove();
return {action: args.action, dataSet: args.name || args.index};
""", props={"action": enum("What to do.", ["capture", "display", "update", "remove", "import_xml"]),
            "name": string("Data set name."), "index": integer("Data set index.", minimum=0, default=0),
            "path": string("Variables XML file for import_xml.")},
     required=["action"], test={"action": "capture", "name": "row_1"})

tool("csv_merge", DD, "Data merge from a CSV: for each row, put column values into same-named text frames (and show/hide items named in visibility columns), then export each result.", """
function parseCsv(text) {
    var rows = [], row = [], cell = "", q = false, c, i;
    for (i = 0; i < text.length; i++) {
        c = text.charAt(i);
        if (q) { if (c === '"') { if (text.charAt(i + 1) === '"') { cell += '"'; i++; } else q = false; } else cell += c; }
        else if (c === '"') q = true;
        else if (c === args.delimiter) { row.push(cell); cell = ""; }
        else if (c === "\\n" || c === "\\r") { if (c === "\\r" && text.charAt(i + 1) === "\\n") i++; row.push(cell); rows.push(row); row = []; cell = ""; }
        else cell += c;
    }
    if (cell.length || row.length) { row.push(cell); rows.push(row); }
    return rows;
}
var d = CAT.doc(), f = CAT.file(args.csv, true); f.encoding = "UTF-8"; f.open("r"); var text = f.read(); f.close();
text = text.replace(/^\\uFEFF/, "");
var rows = parseCsv(text); if (rows.length < 2) CAT.fail("EMPTY_CSV", "The CSV needs a header row and at least one data row.");
var header = rows[0], targets = {}, originals = {}, h, k;
for (h = 0; h < header.length; h++) {
    var name = header[h], it = CAT.findByName(d, name);
    if (it) { targets[name] = it; originals[name] = it.typename === "TextFrame" ? {contents: it.contents} : {hidden: it.hidden}; }
}
var folder = CAT.folder(args.output_folder), written = [], last = Math.min(rows.length - 1, args.max_rows);
for (var r = 1; r <= last; r++) {
    var row = rows[r]; if (row.length === 1 && row[0] === "") continue;
    for (h = 0; h < header.length; h++) {
        var t = targets[header[h]]; if (!t) continue;
        var val = row[h] !== undefined ? row[h] : "";
        if (t.typename === "TextFrame") t.contents = val;
        else t.hidden = /^(0|false|no|hide|hidden)?$/i.test(val);
    }
    app.redraw();
    var base = args.name_column && row[header.indexOf ? header.indexOf(args.name_column) : -1] ? row[header.indexOf(args.name_column)] : ("row_" + r);
    base = String(base).replace(/[\\\\\\/:*?"<>|]/g, "_");
    var out = new File(folder.fsName + "/" + args.prefix + base + "." + args.format);
    if (args.format === "png") { var o = new ExportOptionsPNG24(); o.horizontalScale = args.scale; o.verticalScale = args.scale; o.artBoardClipping = true; o.transparency = false; d.exportFile(out, ExportType.PNG24, o); }
    else if (args.format === "jpg") { var j = new ExportOptionsJPEG(); j.horizontalScale = args.scale; j.verticalScale = args.scale; j.qualitySetting = 90; j.artBoardClipping = true; d.exportFile(out, ExportType.JPEG, j); }
    else CAT.exportSvg(d, out.fsName, d.artboards.getActiveArtboardIndex(), {});
    written.push(out.name);
}
if (args.restore) for (k in targets) { if (originals[k].contents !== undefined) targets[k].contents = originals[k].contents; else targets[k].hidden = originals[k].hidden; }
var unmatched = []; for (h = 0; h < header.length; h++) if (!targets[header[h]]) unmatched.push(header[h]);
return {rows: written.length, folder: folder.fsName, files: written, boundColumns: header.length - unmatched.length, unmatchedColumns: unmatched};
""", props={"csv": string("CSV file with a header row. Header names must match item names."),
            "output_folder": string("Folder for the results."), "format": enum("Output format.", ["png", "jpg", "svg"], "png"),
            "scale": num("Scale in percent for PNG/JPG.", minimum=1, default=100),
            "name_column": string("Column whose value names each output file."), "prefix": string("File name prefix.", default=""),
            "delimiter": string("Field delimiter.", default=",", minLength=1, maxLength=1),
            "max_rows": integer("Most rows to process.", minimum=1, default=1000), "restore": boolean("Restore the original values afterwards.", True)},
     required=["csv", "output_folder"],
     test={"csv": "{tmp}/merge.csv", "output_folder": "{tmp}/merge_out", "name_column": "t_text", "scale": 25},
     notes="Columns that match no item are reported, not errors. Visibility columns hide an item for 0/false/no/hide or an empty cell.")

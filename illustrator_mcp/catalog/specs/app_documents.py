"""Application and document tools."""
from illustrator_mcp.catalog import tool
from illustrator_mcp.catalog.specs._schema import boolean, enum, integer, num, string, PATH

C = "application"

tool("app_info", C, "Illustrator version, locale, scripting version, open document count and free memory.", """
return {version: app.version, buildNumber: app.buildNumber, locale: app.locale, scriptingVersion: app.scriptingVersion,
        documents: app.documents.length, activeDocument: app.documents.length ? app.activeDocument.name : null,
        freeMemoryBytes: app.freeMemory, userInteractionLevel: String(app.userInteractionLevel), path: app.path.fsName};
""", read_only=True, test={})

tool("set_dialogs", C, "Show or suppress Illustrator's alert dialogs while scripts run (suppress keeps automation from blocking).", """
app.userInteractionLevel = args.show ? UserInteractionLevel.DISPLAYALERTS : UserInteractionLevel.DONTDISPLAYALERTS;
return {userInteractionLevel: String(app.userInteractionLevel)};
""", props={"show": boolean("true shows alerts, false suppresses them.")}, required=["show"],
     test={"show": True})

tool("redraw", C, "Force Illustrator to redraw the window (useful after many scripted changes).", """
app.redraw(); return {redrawn: true};
""", test={})

tool("list_fonts", C, "Installed fonts, filtered by a case-insensitive substring of family, style or PostScript name.", """
var q = (args.query || "").toLowerCase(), out = [], n = app.textFonts.length;
for (var i = 0; i < n && out.length < args.limit; i++) {
    var f = app.textFonts[i];
    var key = (f.family + " " + f.style + " " + f.name).toLowerCase();
    if (!q || key.indexOf(q) >= 0) out.push({name: f.name, family: f.family, style: f.style});
}
return {total: n, fonts: out};
""", props={"query": string("Substring to match, e.g. 'helvetica bold'."),
            "limit": integer("Most fonts to return.", minimum=1, maximum=500, default=50)},
     read_only=True, test={"query": "arial", "limit": 5})

D = "document"

tool("list_documents", D, "Open documents with name, path, saved state, colour mode, size and artboard count.", """
var out = [];
for (var i = 0; i < app.documents.length; i++) {
    var d = app.documents[i], p = null;
    try { if (String(d.path) !== "") p = d.fullName.fsName; } catch (e) {}
    out.push({index: i, name: d.name, path: p, saved: d.saved, colorMode: String(d.documentColorSpace),
              width: d.width, height: d.height, artboards: d.artboards.length, active: d === app.activeDocument});
}
return {documents: out};
""", read_only=True, test={}, lifecycle="list")

tool("document_info", D, "Active document summary: size, colour mode, rulers, artboards, layers, item counts, swatches, fonts in use.", """
var d = CAT.doc(), abs = [], lys = [], p = null;
try { if (String(d.path) !== "") p = d.fullName.fsName; } catch (e) {}
CAT.each(d.artboards, function (a, i) { var r = a.artboardRect; abs.push({index: i, name: a.name, x: r[0], y: -r[1], width: r[2] - r[0], height: r[1] - r[3]}); });
CAT.each(d.layers, function (l) { lys.push({name: l.name, visible: l.visible, locked: l.locked, items: l.pageItems.length}); });
return {name: d.name, path: p, saved: d.saved, colorMode: String(d.documentColorSpace), rulerUnits: String(d.rulerUnits),
        width: d.width, height: d.height, activeArtboard: d.artboards.getActiveArtboardIndex(), artboards: abs, layers: lys,
        counts: {pageItems: d.pageItems.length, paths: d.pathItems.length, text: d.textFrames.length, groups: d.groupItems.length,
                 placed: d.placedItems.length, raster: d.rasterItems.length, symbols: d.symbolItems.length, swatches: d.swatches.length},
        selection: d.selection ? d.selection.length : 0};
""", read_only=True, test={})

tool("create_document", D, "New document with a size in points (or a preset), RGB or CMYK, and optional artboard count.", """
var preset = new DocumentPreset();
var sizes = {A4: [595.28, 841.89], A3: [841.89, 1190.55], Letter: [612, 792], Tabloid: [792, 1224],
             HD: [1920, 1080], Square1080: [1080, 1080], Story: [1080, 1920], Banner: [1200, 628]};
var w = args.width, h = args.height;
if (args.preset) { w = sizes[args.preset][0]; h = sizes[args.preset][1]; }
if (!w || !h) CAT.fail("BAD_SIZE", "Give width and height, or a preset.");
preset.width = w; preset.height = h;
preset.colorMode = args.color_mode === "CMYK" ? DocumentColorSpace.CMYK : DocumentColorSpace.RGB;
preset.numArtboards = args.artboards;
if (args.name) preset.title = args.name;
var d = app.documents.addDocument(args.color_mode === "CMYK" ? DocumentPresetType.BasicCMYK : DocumentPresetType.BasicRGB, preset);
return {name: d.name, width: d.width, height: d.height, artboards: d.artboards.length, colorMode: String(d.documentColorSpace)};
""", props={"width": num("Width in points.", exclusiveMinimum=0), "height": num("Height in points.", exclusiveMinimum=0),
            "preset": enum("Named size instead of width/height.", ["A4", "A3", "Letter", "Tabloid", "HD", "Square1080", "Story", "Banner"]),
            "color_mode": enum("Document colour mode.", ["RGB", "CMYK"], "RGB"),
            "artboards": integer("Number of artboards.", minimum=1, maximum=100, default=1),
            "name": string("Document title.")},
     test={"preset": "Square1080", "name": "mcp_doc_test"}, notes="The live test closes this document again.", lifecycle="create")

tool("open_document", D, "Open an .ai, .pdf, .eps or .svg file.", """
var d = app.open(CAT.file(args.path, true));
return {name: d.name, artboards: d.artboards.length};
""", props={"path": PATH}, required=["path"], lifecycle="open")

tool("activate_document", D, "Make an open document active, by name or index.", """
var d = null;
if (args.name !== undefined) { try { d = app.documents.getByName(args.name); } catch (e) { CAT.fail("NOT_FOUND", "No open document named " + args.name); } }
else if (args.index !== undefined) { if (args.index >= app.documents.length) CAT.fail("NOT_FOUND", "No document at index " + args.index); d = app.documents[args.index]; }
else CAT.fail("BAD_ARGS", "Give name or index.");
d.activate();
return {active: app.activeDocument.name};
""", props={"name": string("Document name."), "index": integer("Document index from list_documents.", minimum=0)}, lifecycle="activate")

tool("save_document", D, "Save the active document, or Save As .ai / .pdf / .eps when a path is given.", """
var d = CAT.doc();
if (!args.path) { d.save(); return {saved: true, path: d.fullName.fsName}; }
var f = new File(args.path), fmt = args.format || (/\\.pdf$/i.test(args.path) ? "pdf" : /\\.eps$/i.test(args.path) ? "eps" : "ai"), opts;
if (fmt === "pdf") { opts = new PDFSaveOptions(); opts.preserveEditability = true; }
else if (fmt === "eps") opts = new EPSSaveOptions();
else { opts = new IllustratorSaveOptions(); opts.pdfCompatible = true; }
d.saveAs(f, opts);
return {saved: true, path: d.fullName.fsName, format: fmt};
""", props={"path": string("Absolute path for Save As; omit to save in place."),
            "format": enum("Format; inferred from the extension when omitted.", ["ai", "pdf", "eps"])},
     test={"path": "{tmp}/mcp_save_test.ai"},
     setup=(("create_document", {"width": 200, "height": 200, "name": "mcp_save_doc"}),),
     notes="Save As re-points the open document at the new file (its name changes).")

tool("close_document", D, "Close a document by name (default the active one), saving or discarding changes.", """
var d = CAT.doc();
if (args.name) { try { d = app.documents.getByName(args.name); } catch (e) { CAT.fail("NOT_FOUND", "No open document named " + args.name); } }
var name = d.name;
d.close(args.save ? SaveOptions.SAVECHANGES : SaveOptions.DONOTSAVECHANGES);
return {closed: name, remaining: app.documents.length};
""", props={"name": string("Document to close; default the active one."),
            "save": boolean("Save changes before closing.", False)},
     test={"name": "mcp_close_test"}, setup=(("create_document", {"width": 200, "height": 200, "name": "mcp_close_test"}),))

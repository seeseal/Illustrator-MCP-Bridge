"""Text tools: frames, styling, styles, find/replace, outlines."""
from illustrator_mcp.catalog import tool
from illustrator_mcp.catalog.specs._schema import ARTBOARD, COLOR, LAYER, NAME, REF, REFS, X, Y, boolean, enum, integer, num, string

T = "text"

_CHAR = {
    "font": string("Font PostScript name or 'Family Style' (see list_fonts)."),
    "size": num("Size in points.", exclusiveMinimum=0),
    "color": COLOR,
    "tracking": num("Tracking in 1/1000 em."),
    "leading": num("Leading in points (turns off auto leading)."),
    "justification": enum("Paragraph alignment.", ["left", "center", "right", "justify"]),
}

_STYLE_FN = """
function findFont(name) {
    try { return app.textFonts.getByName(name); } catch (e) {}
    var q = String(name).toLowerCase();
    for (var i = 0; i < app.textFonts.length; i++) { var f = app.textFonts[i]; if ((f.family + " " + f.style).toLowerCase() === q) return f; }
    CAT.fail("FONT_NOT_FOUND", "Font \\"" + name + "\\" is not installed. Use list_fonts.");
}
function styleRange(r, a) {
    var ca = r.characterAttributes;
    if (a.font) ca.textFont = findFont(a.font);
    if (a.size) ca.size = a.size;
    if (a.color !== undefined) ca.fillColor = CAT.color(a.color);
    if (a.tracking !== undefined) ca.tracking = a.tracking;
    if (a.leading !== undefined) { ca.autoLeading = false; ca.leading = a.leading; }
    if (a.justification) {
        var j = {left: Justification.LEFT, center: Justification.CENTER, right: Justification.RIGHT, justify: Justification.FULLJUSTIFYLASTLINELEFT};
        r.paragraphAttributes.justification = j[a.justification];
    }
}
"""

tool("create_text", T, "Point text at x, y (y is the top of the first line), with font, size, colour and alignment.", _STYLE_FN + """
var pos = CAT.toDoc(args.x, args.y, args), t = CAT.target(args).textFrames.add();
t.contents = args.contents;
styleRange(t.textRange, args);
t.position = [pos[0], pos[1]];
if (args.name) t.name = args.name;
return CAT.info(t, args);
""", props=dict(_CHAR, contents=string("Text; \\r starts a new paragraph."), x=X, y=Y, name=NAME, layer=LAYER, artboard=ARTBOARD),
     required=["contents", "x", "y"],
     test={"contents": "Hello Illustrator", "x": 50, "y": 600, "size": 36, "color": "#1d3557", "name": "t_text"})

tool("create_area_text", T, "Text that wraps inside a box at x, y with width and height. Reports whether the text overflows.", _STYLE_FN + """
var pos = CAT.toDoc(args.x, args.y, args), layer = CAT.target(args);
var box = layer.pathItems.rectangle(pos[1], pos[0], args.width, args.height);
var t = layer.textFrames.areaText(box);
t.contents = args.contents; styleRange(t.textRange, args);
if (args.name) t.name = args.name;
var o = CAT.info(t, args), shown = 0;
try { for (var i = 0; i < t.lines.length; i++) shown += t.lines[i].characters.length; o.overflow = shown < t.characters.length; } catch (e) {}
return o;
""", props=dict(_CHAR, contents=string("Text."), x=X, y=Y, width=num("Box width.", exclusiveMinimum=0),
                height=num("Box height.", exclusiveMinimum=0), name=NAME, layer=LAYER, artboard=ARTBOARD),
     required=["contents", "x", "y", "width", "height"],
     test={"contents": "Area text wraps inside its box. " * 4, "x": 50, "y": 680, "width": 300, "height": 120, "size": 14,
           "name": "t_area"})

tool("text_on_path", T, "Text that runs along an existing path.", _STYLE_FN + """
var p = CAT.item(args.path), t = CAT.target(args).textFrames.pathText(p);
t.contents = args.contents; styleRange(t.textRange, args); if (args.name) t.name = args.name;
return CAT.info(t, args);
""", props=dict(_CHAR, path=string("Name or uuid:<uuid> of the path."), contents=string("Text."), name=NAME, layer=LAYER,
                artboard=ARTBOARD),
     required=["path", "contents"], test={"path": "t_tp_path", "contents": "along the curve", "size": 18, "name": "t_pathtext"},
     setup=(("create_path", {"points": [[50, 740], [200, 700], [350, 760]], "smooth": True, "name": "t_tp_path"}),),
     notes="The path becomes the text's baseline: it is no longer a separate item afterwards.")

tool("set_text", T, "Replace a text frame's contents (its first character's style is kept).", """
var t = CAT.item(args.item); if (t.typename !== "TextFrame") CAT.fail("NOT_TEXT", "Item is not a text frame.");
t.contents = args.contents; return CAT.info(t, args);
""", props={"item": REF, "contents": string("New text."), "artboard": ARTBOARD}, required=["item", "contents"],
     test={"item": "t_text", "contents": "Hello MCP"})

tool("style_text", T, "Change font, size, colour, tracking, leading or alignment of whole frames or a character range.", _STYLE_FN + """
var items = CAT.items(args.items), n = 0;
for (var i = 0; i < items.length; i++) {
    var t = items[i]; if (t.typename !== "TextFrame") continue;
    var r = t.textRange;
    if (args.start !== undefined) {
        var len = t.characters.length, s = Math.min(args.start, len), e = Math.min(args.end !== undefined ? args.end : len, len);
        if (e <= s) continue;
        r = t.characters[s]; r.length = e - s;
    }
    styleRange(r, args); n++;
}
return {styled: n};
""", props=dict(_CHAR, items=REFS, start=integer("First character (0-based) of a range.", minimum=0),
                end=integer("End character (exclusive).", minimum=0)),
     test={"items": ["t_text"], "start": 0, "end": 5, "color": "#e63946", "tracking": 50})

tool("find_replace_text", T, "Find and replace across all text frames (plain text or regular expression), reporting each change.", """
var d = CAT.doc(), frames = CAT.allText(d), changes = [], flags = args.match_case ? "g" : "gi";
var re = args.regex ? new RegExp(args.find, flags) : new RegExp(args.find.replace(/[.*+?^${}()|[\\]\\\\]/g, "\\\\$&"), flags);
for (var i = 0; i < frames.length; i++) {
    var t = frames[i]; if (t.locked || t.hidden) continue;
    var before = String(t.contents); if (!re.test(before)) continue; re.lastIndex = 0;
    var after = before.replace(re, args.replace);
    if (!args.dry_run) t.contents = after;
    changes.push({item: t.name || null, uuid: CAT.uuid(t), before: before.substr(0, 120), after: after.substr(0, 120)});
}
return {frames: changes.length, dryRun: args.dry_run, changes: changes};
""", props={"find": string("Text or pattern to find."), "replace": string("Replacement ($1 etc. for regex groups)."),
            "regex": boolean("Treat find as a regular expression.", False), "match_case": boolean("Case-sensitive.", False),
            "dry_run": boolean("Report without changing.", False)},
     required=["find", "replace"], test={"find": "MCP", "replace": "Bridge", "dry_run": True},
     notes="Replacing contents resets per-character styling to the frame's first character.")

tool("list_text", T, "Every text frame with contents, font, size and kind (point, area, path).", """
var d = CAT.doc(), out = [];
for (var i = 0; i < d.textFrames.length && out.length < args.limit; i++) {
    var t = d.textFrames[i], o = CAT.info(t, args);
    o.kind = String(t.kind);
    try { o.font = t.textRange.characterAttributes.textFont.name; o.size = t.textRange.characterAttributes.size; } catch (e) {}
    out.push(o);
}
return {total: d.textFrames.length, frames: out};
""", props={"limit": integer("Most frames.", minimum=1, maximum=2000, default=200), "artboard": ARTBOARD},
     read_only=True, test={})

tool("create_outlines", T, "Convert text frames to vector outlines (a group of paths). Not reversible except by undo.", """
var items = CAT.items(args.items), out = [];
for (var i = 0; i < items.length; i++) {
    if (items[i].typename !== "TextFrame") continue;
    var nm = items[i].name, g = items[i].createOutline(); if (nm) g.name = nm + "_outlined";
    out.push(CAT.info(g, args));
}
return {outlined: out};
""", props={"items": REFS, "artboard": ARTBOARD}, test={"items": ["t_outline_me"]},
     setup=(("create_text", {"contents": "Outline", "x": 400, "y": 600, "size": 30, "name": "t_outline_me"}),))

tool("list_text_styles", T, "Paragraph and character styles defined in the document.", """
var d = CAT.doc(), ps = [], cs = [];
CAT.each(d.paragraphStyles, function (s) { ps.push(s.name); });
CAT.each(d.characterStyles, function (s) { cs.push(s.name); });
return {paragraphStyles: ps, characterStyles: cs};
""", read_only=True, test={})

tool("create_text_style", T, "Create a paragraph or character style from font, size, colour, tracking, leading and alignment.", _STYLE_FN + """
var d = CAT.doc(), s = args.kind === "character" ? d.characterStyles.add(args.name) : d.paragraphStyles.add(args.name);
var ca = s.characterAttributes;
if (args.font) ca.textFont = findFont(args.font);
if (args.size) ca.size = args.size;
if (args.color !== undefined) ca.fillColor = CAT.color(args.color);
if (args.tracking !== undefined) ca.tracking = args.tracking;
if (args.leading !== undefined) { ca.autoLeading = false; ca.leading = args.leading; }
if (args.justification && args.kind !== "character") {
    var j = {left: Justification.LEFT, center: Justification.CENTER, right: Justification.RIGHT, justify: Justification.FULLJUSTIFYLASTLINELEFT};
    s.paragraphAttributes.justification = j[args.justification];
}
return {created: s.name, kind: args.kind};
""", props=dict(_CHAR, name=string("Style name."), kind=enum("Style kind.", ["paragraph", "character"], "paragraph")),
     required=["name"], test={"name": "mcp_heading", "size": 28, "color": "#457b9d"})

tool("apply_text_style", T, "Apply a paragraph or character style to text frames, optionally clearing local overrides.", """
var d = CAT.doc(), items = CAT.items(args.items), s, n = 0;
try { s = args.kind === "character" ? d.characterStyles.getByName(args.style) : d.paragraphStyles.getByName(args.style); }
catch (e) { CAT.fail("NOT_FOUND", "No " + args.kind + " style named " + args.style); }
for (var i = 0; i < items.length; i++) {
    if (items[i].typename !== "TextFrame") continue;
    if (args.kind === "character") s.applyTo(items[i].textRange, args.clear_overrides);
    else { for (var p = 0; p < items[i].paragraphs.length; p++) s.applyTo(items[i].paragraphs[p], args.clear_overrides); }
    n++;
}
return {applied: n};
""", props={"items": REFS, "style": string("Style name."), "kind": enum("Style kind.", ["paragraph", "character"], "paragraph"),
            "clear_overrides": boolean("Remove local formatting first.", True)},
     required=["style"], test={"items": ["t_text"], "style": "mcp_heading"})

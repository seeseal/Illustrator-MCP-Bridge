/**
 * sci_text.jsx - Scientific labels from one line of LaTeX (G5e, schematic feedback plan 2026-11-26)
 * Part of Illustrator MCP SOC Framework
 *
 * sciText(latex, x, y, opts) parses (sci_parse), lays out (sci_layout) and
 * draws one live point-text frame per text box, then writes and reads back
 * the character attributes with text_runs, as text_create does. Returns
 *   {items, runs, fonts, uncovered, unverified, warnings, runVerification, bounds}
 * items are the TextFrame objects (return their names, not the objects);
 * bounds is [left, top, right, bottom], artboard-relative points, y down.
 *
 * x, y: artboard-relative points, y down, like the geometry helpers. y is the
 * baseline (the frame is created with pointText).
 * opts: size (12), fontFamily ("Arial") or font/italic/bold/boldItalic
 *   (PostScript names), fill {r,g,b}, align left|center|right (paragraph
 *   justification), anchor baseline (default) | middle | top (middle and top
 *   shift the frame by its measured bounds, so they are bounds-based),
 *   fallbacks [PostScript names] (default CambriaMath, SegoeUISymbol; only
 *   installed ones are used), container (a Layer or GroupItem; default the
 *   active layer), name, scope (an ownership scope from mcpOwnBegin; without
 *   one, sciText owns what it draws until it returns).
 *
 * Everything drawn stays live, editable text: real Unicode characters in
 * installed fonts, no outlines, no private-use codepoints, spacing by space
 * characters and baseline shift. A failure removes what it created.
 * Probe P2 (Illustrator 30.8.2, 2026-11-26): the anchor lands exactly on (x, y),
 * centre justification pivots on x, anchor top puts the frame top at y, every
 * character reads back with its requested font, size and shift, and characters
 * Arial and Times lack fall back to Cambria Math. Evidence:
 * docs/evidence/schematic-feedback-probes-20261126.
 *
 * @requires sci_parse, sci_layout, glyph_coverage, text_runs, ownership
 * @version 1.0.0
 */

var SCI_TEXT_DEFAULT_FALLBACKS = ["CambriaMath", "SegoeUISymbol"];

/** The fonts capability sci_layout needs, backed by app.textFonts and glyph_coverage. */
function sciFontCapability() {
    var cache = {};
    return {
        installed: function (name) {
            if (cache.hasOwnProperty(name)) return cache[name];
            var found = false;
            try { found = app.textFonts.getByName(name).name === name; } catch (e) { found = false; }
            cache[name] = found;
            return found;
        },
        covered: function (name, codepoint) { return mcpGlyphCovered(name, codepoint); }
    };
}

/** The four faces of a family, by style name, from app.textFonts. */
function sciFamilyFaces(family) {
    var styles = {upright: ["regular", "roman", "book", "normal"], italic: ["italic", "oblique"],
                  bold: ["bold"], boldItalic: ["bold italic", "bold oblique"]};
    var faces = {};
    function norm(v) { return String(v || "").replace(/^\s+|\s+$/g, "").toLowerCase(); }
    for (var i = 0; i < app.textFonts.length; i++) {
        var f = app.textFonts[i];
        if (norm(f.family) !== norm(family)) continue;
        for (var key in styles) {
            if (!styles.hasOwnProperty(key) || faces[key]) continue;
            for (var s = 0; s < styles[key].length; s++) if (norm(f.style) === styles[key][s]) faces[key] = f.name;
        }
    }
    if (!faces.upright) throw new Error("sciText: no regular face of the font family '" + family + "' is installed");
    return faces;
}

function _sciTextStyle(opts, fonts) {
    var faces;
    if (opts.font) faces = {upright: opts.font, italic: opts.italic, bold: opts.bold, boldItalic: opts.boldItalic};
    else faces = sciFamilyFaces(opts.fontFamily || "Arial");
    if (!fonts.installed(faces.upright)) throw new Error("sciText: font '" + faces.upright + "' is not installed");
    var names = ["italic", "bold", "boldItalic"];
    for (var i = 0; i < names.length; i++) {
        if (faces[names[i]] && !fonts.installed(faces[names[i]])) throw new Error("sciText: font '" + faces[names[i]] + "' is not installed");
    }
    var fallbacks = opts.fallbacks || SCI_TEXT_DEFAULT_FALLBACKS, installed = [];
    for (var f = 0; f < fallbacks.length; f++) if (fonts.installed(fallbacks[f])) installed.push(fallbacks[f]);
    var size = opts.size === undefined ? 12 : opts.size;
    return {font: faces.upright, italic: faces.italic, bold: faces.bold, boldItalic: faces.boldItalic,
            size: size, fill: opts.fill, fallbacks: installed, scriptRatio: opts.scriptRatio,
            scriptScriptRatio: opts.scriptScriptRatio, supShift: opts.supShift, subShift: opts.subShift,
            subShiftWithSup: opts.subShiftWithSup};
}

function sciText(latex, x, y, opts) {
    opts = opts || {};
    var align = opts.align || "left", anchor = opts.anchor || "baseline";
    if (align !== "left" && align !== "center" && align !== "right") throw new Error("sciText: align is left, center or right");
    if (anchor !== "baseline" && anchor !== "middle" && anchor !== "top") throw new Error("sciText: anchor is baseline, middle or top");
    if (typeof x !== "number" || typeof y !== "number" || !isFinite(x) || !isFinite(y)) throw new Error("sciText: x and y must be finite points");

    // Parse and lay out before anything is drawn: a refusal draws nothing.
    var parsed = sciParse(latex);
    var fonts = sciFontCapability();
    var style = _sciTextStyle(opts, fonts);
    var laid = sciLayout(parsed.tree, style, fonts);
    if (!laid.boxes.length) throw new Error("sciText: the label is empty");
    var warnings = parsed.warnings.concat(laid.warnings);
    // Plan the runs (fonts resolved) before the first frame exists.
    var planned = [];
    for (var p = 0; p < laid.boxes.length; p++) {
        if (laid.boxes[p].kind === "text") planned.push(_mcpTextRuns({runs: laid.boxes[p].runs}));
        else planned.push(null);
    }

    var doc = app.activeDocument;
    var ab = doc.artboards[doc.artboards.getActiveArtboardIndex()].artboardRect;
    var container = opts.container || doc.activeLayer;
    var created = [], frames = [], verification = [];
    var justification = {left: Justification.LEFT, center: Justification.CENTER, right: Justification.RIGHT}[align];
    // Ownership, as addLabel: with no opts.scope the helper owns what it draws for the length of
    // its own construction, and a failure removes it; with one, the caller's scope owns it.
    var ownScope = opts.scope || mcpOwnBegin("sciText");
    try {
        for (var i = 0; i < laid.boxes.length; i++) {
            var box = laid.boxes[i], X = ab[0] + x + box.dx, Y = ab[1] - (y + box.dy);
            if (box.kind === "rule") {
                var line = container.pathItems.add();
                mcpOwnAllocate(ownScope, line, "rule");
                created.push(line);
                line.setEntirePath([[X, Y], [X + box.width, Y]]);
                line.filled = false;
                line.stroked = true;
                line.strokeWidth = box.thickness;
                continue;
            }
            var runs = planned[i];
            var tf = container.textFrames.pointText([X, Y]);
            mcpOwnAllocate(ownScope, tf, "label");
            created.push(tf);
            frames.push(tf);
            tf.contents = runs.text;
            tf.textRange.paragraphAttributes.justification = justification;
            var report = _mcpApplyTextRuns(_mcpTextRunPlan(tf, runs));
            report.target = "box " + i;
            verification.push(report);
            if (report.status !== "passed") {
                warnings.push("Requested run attributes were substituted, changed or unreadable in box " + i +
                              "; inspect runVerification.");
            }
            warnings = warnings.concat(runs.warnings);
        }
        if (anchor !== "baseline") {
            var gb = frames[0].geometricBounds, targetY = ab[1] - y;
            var current = anchor === "top" ? gb[1] : (gb[1] + gb[3]) / 2;
            for (var c = 0; c < created.length; c++) created[c].translate(0, targetY - current);
        }
        var item = created[0];
        if (created.length > 1) {
            item = container.groupItems.add();
            mcpOwnAllocate(ownScope, item, "group");
            for (var g = created.length - 1; g >= 0; g--) created[g].move(item, ElementPlacement.PLACEATBEGINNING);
            mcpOwnAbsorb(ownScope, created, item);
            created = [item];
        }
        if (opts.name) item.name = opts.name;
    } catch (e) {
        if (!opts.scope) {
            var cleanup = mcpOwnCleanup(ownScope);
            if (!cleanup.ok) {
                try { e.mcpCleanupFailures = [{stage: "sciText", failed: cleanup.failed}]; } catch (attachError) { }
            }
        }
        throw e;
    }
    if (!opts.scope) mcpOwnRelease(ownScope);

    var bounds = null;
    for (var b = 0; b < created.length; b++) {
        var vb = created[b].geometricBounds;
        var box2 = [vb[0] - ab[0], ab[1] - vb[1], vb[2] - ab[0], ab[1] - vb[3]];
        bounds = bounds ? [Math.min(bounds[0], box2[0]), Math.min(bounds[1], box2[1]),
                           Math.max(bounds[2], box2[2]), Math.max(bounds[3], box2[3])] : box2;
    }
    var used = {}, fontList = [], allRuns = [];
    for (var k = 0; k < laid.boxes.length; k++) {
        var bx = laid.boxes[k];
        if (bx.kind !== "text") continue;
        for (var q = 0; q < bx.runs.length; q++) {
            allRuns.push(bx.runs[q]);
            if (!used[bx.runs[q].fontName]) { used[bx.runs[q].fontName] = true; fontList.push(bx.runs[q].fontName); }
        }
    }
    return {items: created, runs: allRuns, fonts: fontList, uncovered: laid.uncovered, unverified: laid.unverified,
            warnings: warnings, runVerification: verification, bounds: bounds};
}

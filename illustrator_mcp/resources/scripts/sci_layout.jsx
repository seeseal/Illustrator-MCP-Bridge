/**
 * sci_layout.jsx - A sci_parse tree to boxes (G5d, schematic feedback plan 2026-11-26)
 * Part of Illustrator MCP SOC Framework
 *
 * sciLayout(tree, style, fonts) is pure and returns
 *   {boxes, uncovered, unverified, warnings}.
 *
 * style: {font, italic?, bold?, boldItalic?, size, fill?: {r,g,b},
 *         fallbacks?: [PostScript names], scriptRatio? (0.7),
 *         scriptScriptRatio? (0.5), supShift? (0.36), subShift? (0.15),
 *         subShiftWithSup? (0.25)}
 *   Faces are PostScript names. Ratios are of the base size; shifts are of
 *   the size of the text the script is attached to.
 * fonts: a capability {installed(name) -> boolean,
 *                      covered(name, codepoint) -> true | false | null}.
 *   sci_text passes one backed by app.textFonts and glyph_coverage; tests
 *   pass a fake. Nothing here reads Illustrator.
 *
 * A box is one of two kinds:
 *   text  {kind, runs, dx, dy}: runs use exactly the fields text_runs accepts
 *         (text, fontName, fontSize, baselineShift, fill)
 *   rule  {kind, width, thickness, dx, dy}: reserved for fraction bars and
 *         radical overlines
 * Version 1 always returns one text box at offset zero.
 *
 * Layout rules are a registry keyed by node kind (SCI_LAYOUT_RULES); a new
 * kind is a new entry. A rule may lay its children into new boxes through
 * sciNewTextBox and add rules through sciAddRule, without a change here.
 *
 * Editable text, by construction: every character drawn is a real Unicode
 * character of the basic plane, never private-use; spacing is space
 * characters and baseline shift, never a position per character.
 *
 * @version 1.0.0
 */

var SCI_SPACE_CHARS = {normal: 0x20, nobreak: 0xA0, thin: 0x2009, medium: 0x2005, quad: 0x2003};

var SCI_LAYOUT_DEFAULTS = {scriptRatio: 0.7, scriptScriptRatio: 0.5, supShift: 0.36, subShift: 0.15,
                           subShiftWithSup: 0.25};

function _sciRound(v) { return Math.round(v * 1000) / 1000; }

function _sciCodepoint(ch) { return ch.charCodeAt(0); }

/** A new text box at (dx, dy) from the label's anchor, made current for the rule that asked. */
function sciNewTextBox(state, dx, dy) {
    var box = {kind: "text", runs: [], dx: dx || 0, dy: dy || 0};
    state.boxes.push(box);
    return box;
}

/** A rule (a line) box: for fraction bars and radical overlines. */
function sciAddRule(state, width, dx, dy, thickness) {
    var box = {kind: "rule", width: width, thickness: thickness || 0.5, dx: dx || 0, dy: dy || 0};
    state.boxes.push(box);
    return box;
}

function _sciFace(state, variant) {
    var style = state.style, wanted = {upright: style.font, italic: style.italic, bold: style.bold,
                                       boldItalic: style.boldItalic}[variant];
    if (wanted) return wanted;
    var fallback = variant === "boldItalic" ? (style.bold || style.italic || style.font) : style.font;
    var key = "face:" + variant;
    if (!state.noted[key]) {
        state.noted[key] = true;
        state.warnings.push("No " + variant + " face was given; those characters are set in " + fallback + ".");
    }
    return fallback;
}

function _sciNote(list, seen, ch, font) {
    var key = font + ":" + ch;
    if (seen[key]) return;
    seen[key] = true;
    list.push({ch: ch, codepoint: "U+" + ("000" + _sciCodepoint(ch).toString(16).toUpperCase()).slice(-4), font: font});
}

/** The font for one character: its face if covered, else the first installed fallback that covers it. */
function _sciFontFor(state, face, ch) {
    var cp = _sciCodepoint(ch), fonts = state.fonts;
    var covered = fonts.covered(face, cp);
    if (covered === true) return face;
    if (covered === false) {
        var fallbacks = state.style.fallbacks || [];
        for (var i = 0; i < fallbacks.length; i++) {
            if (fallbacks[i] !== face && fonts.installed(fallbacks[i]) && fonts.covered(fallbacks[i], cp) === true) {
                return fallbacks[i];
            }
        }
        _sciNote(state.uncovered, state.seenUncovered, ch, face);
        return face;
    }
    _sciNote(state.unverified, state.seenUnverified, ch, face);
    return face;
}

/** Append one character to the current box with the context's size and shift. */
function sciEmitChar(state, ctx, ch, variant) {
    var cp = _sciCodepoint(ch);
    if (ch.length !== 1 || (cp >= 0xD800 && cp <= 0xDFFF)) throw new Error("sci_layout: a character outside the basic plane reached layout");
    if (cp >= 0xE000 && cp <= 0xF8FF) throw new Error("sci_layout: a private-use character reached layout");
    var font = _sciFontFor(state, _sciFace(state, variant), ch);
    var run = {text: ch, fontName: font, fontSize: _sciRound(ctx.size), baselineShift: _sciRound(ctx.shift)};
    if (state.style.fill) run.fill = {r: state.style.fill.r, g: state.style.fill.g, b: state.style.fill.b};
    var runs = ctx.box.runs, last = runs.length ? runs[runs.length - 1] : null;
    if (last && last.fontName === run.fontName && last.fontSize === run.fontSize &&
            last.baselineShift === run.baselineShift) {
        last.text += ch;
        return;
    }
    runs.push(run);
}

function sciEmitSpace(state, ctx, width) {
    sciEmitChar(state, ctx, String.fromCharCode(SCI_SPACE_CHARS[width]), "upright");
}

/** The variant a leaf is drawn in, given the styles around it. */
function _sciVariant(node, ctx) {
    if (node.forced) return node.variant;
    var italic;
    if (ctx.italic === "default") italic = node.mode === "math" && node.variant === "italic";
    else italic = ctx.italic === true;
    if (ctx.bold) return italic ? "boldItalic" : "bold";
    return italic ? "italic" : "upright";
}

function _sciChild(ctx, changes) {
    var out = {};
    for (var k in ctx) if (ctx.hasOwnProperty(k)) out[k] = ctx[k];
    for (var c in changes) if (changes.hasOwnProperty(c)) out[c] = changes[c];
    return out;
}

/** TeX class of an atom, for spacing. */
function _sciClass(node) {
    if (!node) return null;
    if (node.kind === "text" || node.kind === "symbol") return node.cls;
    if (node.kind === "script") return node.base ? _sciClass(node.base) : "ord";
    if (node.kind === "space") return "space";
    return "ord";
}

function sciLayoutNode(node, ctx, state) {
    if (!node) return;
    var rule = SCI_LAYOUT_RULES.hasOwnProperty(node.kind) ? SCI_LAYOUT_RULES[node.kind] : null;
    if (!rule) throw new Error("sci_layout: no layout rule for node kind '" + node.kind + "'");
    rule(node, ctx, state);
}

function sciLayoutChildren(children, ctx, state) {
    if (ctx.mode !== "math") {
        for (var t = 0; t < children.length; t++) sciLayoutNode(children[t], ctx, state);
        return;
    }
    // Math: TeX's class spacing, approximated with space characters. A binary operator with
    // nothing to its left (or after an operator, relation, opening or punctuation) is unary.
    var classes = [];
    for (var i = 0; i < children.length; i++) classes.push(_sciClass(children[i]));
    for (var j = 0; j < classes.length; j++) {
        if (classes[j] !== "bin") continue;
        var prev = j > 0 ? classes[j - 1] : null, next = j + 1 < classes.length ? classes[j + 1] : null;
        if (prev === null || prev === "bin" || prev === "op" || prev === "rel" || prev === "open" ||
                prev === "punct" || prev === "space" || next === null || next === "rel" || next === "close" ||
                next === "punct") classes[j] = "ord";
    }
    var spaced = ctx.level === 0;
    for (var n = 0; n < children.length; n++) {
        var cls = classes[n], before = n > 0 ? classes[n - 1] : null, after = n + 1 < children.length ? classes[n + 1] : null;
        var spaceBefore = spaced && before !== null && before !== "space" && before !== "open" &&
                          (cls === "rel" && before !== "rel" || cls === "bin");
        if (spaceBefore) sciEmitSpace(state, ctx, "thin");
        sciLayoutNode(children[n], ctx, state);
        if (spaced && after !== null && after !== "space" && after !== "close" && after !== "punct" &&
                (cls === "rel" && after !== "rel" || cls === "bin" || cls === "punct" ||
                 cls === "op" && (after === "ord" || after === "op"))) {
            sciEmitSpace(state, ctx, "thin");
        }
    }
}

var SCI_LAYOUT_RULES = {
    group: function (node, ctx, state) {
        // $...$ inside \textit or \textbf: math ignores the text font, as in LaTeX.
        var inner = node.mode === "math" ? _sciChild(ctx, {mode: "math", italic: "default", bold: false})
                    : (node.mode ? _sciChild(ctx, {mode: node.mode}) : ctx);
        sciLayoutChildren(node.children || [], inner, state);
    },
    text: function (node, ctx, state) {
        sciEmitChar(state, ctx, node.ch, _sciVariant(node, ctx));
    },
    symbol: function (node, ctx, state) {
        sciEmitChar(state, ctx, node.ch, _sciVariant(node, ctx));
    },
    space: function (node, ctx, state) {
        // A typed space takes the face of the text around it, so it joins that run.
        var variant = _sciVariant({mode: "text", variant: "upright"}, ctx);
        sciEmitChar(state, ctx, String.fromCharCode(SCI_SPACE_CHARS[node.width]), variant);
    },
    styled: function (node, ctx, state) {
        var s = node.style, changes = {mode: node.mode};
        if (s === "rm" || s === "text") { changes.italic = false; changes.bold = false; }
        else if (s === "it") changes.italic = true;
        else if (s === "bf") { changes.bold = true; changes.italic = false; }
        else if (s === "textit") changes.italic = true;
        else if (s === "textbf") changes.bold = true;
        else if (s === "emph") changes.italic = ctx.italic !== true;
        else throw new Error("sci_layout: unknown style '" + s + "'");
        sciLayoutChildren(node.children || [], _sciChild(ctx, changes), state);
    },
    script: function (node, ctx, state) {
        var style = state.style, level = ctx.level + 1;
        var ratio = level === 1 ? style.scriptRatio : style.scriptScriptRatio;
        var size = style.size * ratio;
        if (node.base) sciLayoutNode(node.base, ctx, state);
        // x_a^b: subscript then superscript, side by side. Probe P2 showed kerning can stack them
        // in one frame; that needs the subscript's advance, which layout does not know yet.
        if (node.sub) {
            var subShift = (node.sup ? style.subShiftWithSup : style.subShift) * ctx.size;
            sciLayoutNode(node.sub, _sciChild(ctx, {level: level, size: size, shift: ctx.shift - subShift}), state);
        }
        if (node.sup) {
            sciLayoutNode(node.sup, _sciChild(ctx, {level: level, size: size, shift: ctx.shift + style.supShift * ctx.size}), state);
        }
    }
};

function sciLayout(tree, style, fonts) {
    if (!style || typeof style.font !== "string" || !style.font) throw new Error("sciLayout: style.font (a PostScript name) is required");
    if (typeof style.size !== "number" || !(style.size > 0)) throw new Error("sciLayout: style.size must be positive points");
    if (!fonts || typeof fonts.covered !== "function" || typeof fonts.installed !== "function") {
        throw new Error("sciLayout: fonts must provide installed(name) and covered(name, codepoint)");
    }
    var merged = {};
    for (var d in SCI_LAYOUT_DEFAULTS) if (SCI_LAYOUT_DEFAULTS.hasOwnProperty(d)) merged[d] = SCI_LAYOUT_DEFAULTS[d];
    for (var k in style) if (style.hasOwnProperty(k) && style[k] !== undefined) merged[k] = style[k];
    var state = {style: merged, fonts: fonts, boxes: [], uncovered: [], unverified: [], warnings: [],
                 noted: {}, seenUncovered: {}, seenUnverified: {}};
    var box = sciNewTextBox(state, 0, 0);
    var ctx = {box: box, level: 0, size: merged.size, shift: 0, mode: "text", italic: "default", bold: false};
    sciLayoutNode(tree, ctx, state);
    var boxes = [];
    for (var b = 0; b < state.boxes.length; b++) {
        if (state.boxes[b].kind !== "text" || state.boxes[b].runs.length) boxes.push(state.boxes[b]);
    }
    return {boxes: boxes, uncovered: state.uncovered, unverified: state.unverified, warnings: state.warnings};
}

/**
 * sci_parse.jsx - Strict LaTeX subset to a tree (G5c, schematic feedback plan 2026-11-26)
 * Part of Illustrator MCP SOC Framework
 *
 * sciParse(latex) returns {tree, warnings} or throws an Error whose
 * `position` is the index in the input where parsing stopped.
 *
 * The input is LaTeX source with LaTeX's own meaning. A stated subset is
 * supported; everything else is refused. Nothing is passed through as literal
 * text and nothing is guessed.
 *
 * Pure: no reference to the Illustrator DOM. The data contract with
 * sci_layout is the tree:
 *   group   {kind, children}
 *   text    {kind, ch, mode, cls, variant}         one character
 *   symbol  {kind, name, ch, mode, cls, variant}   one character from SCI_COMMANDS
 *   script  {kind, base, sub, sup}                 base may be null
 *   styled  {kind, style, mode, children}          style: rm it bf text textit textbf emph
 *   space   {kind, width}                           width: normal thin medium quad
 *   any other kind (reserved: fraction radical accent delimited)
 *           {kind, name, args}                      built from a SCI_COMMANDS row
 * mode is "text" or "math"; cls is one of ord op bin rel open close punct;
 * variant is "upright" or "italic" (the default for that character) or a
 * forced "bold", "italic", "boldItalic" (from a Mathematical Alphanumeric
 * letter, with forced: true).
 *
 * Commands are data: SCI_COMMANDS maps a name to its kind, codepoint, class,
 * style and argument count; SCI_REFUSED maps a name to its refusal message.
 * Supporting a refused construct later is moving its row from one table to
 * the other, plus a layout rule in sci_layout.
 *
 * @version 1.0.0
 */

// ── The command table ──────────────────────────────────────────────────────
// Symbol rows: [name, codepoint, class, variant]. mode "math" unless stated.
var SCI_SYMBOL_ROWS = [
    // Greek, lowercase: italic, as LaTeX sets them.
    ["alpha", 0x03B1, "ord", "italic"], ["beta", 0x03B2, "ord", "italic"], ["gamma", 0x03B3, "ord", "italic"],
    ["delta", 0x03B4, "ord", "italic"], ["epsilon", 0x03F5, "ord", "italic"], ["varepsilon", 0x03B5, "ord", "italic"],
    ["zeta", 0x03B6, "ord", "italic"], ["eta", 0x03B7, "ord", "italic"], ["theta", 0x03B8, "ord", "italic"],
    ["vartheta", 0x03D1, "ord", "italic"], ["iota", 0x03B9, "ord", "italic"], ["kappa", 0x03BA, "ord", "italic"],
    ["lambda", 0x03BB, "ord", "italic"], ["mu", 0x03BC, "ord", "italic"], ["nu", 0x03BD, "ord", "italic"],
    ["xi", 0x03BE, "ord", "italic"], ["pi", 0x03C0, "ord", "italic"], ["varpi", 0x03D6, "ord", "italic"],
    ["rho", 0x03C1, "ord", "italic"], ["varrho", 0x03F1, "ord", "italic"], ["sigma", 0x03C3, "ord", "italic"],
    ["varsigma", 0x03C2, "ord", "italic"], ["tau", 0x03C4, "ord", "italic"], ["upsilon", 0x03C5, "ord", "italic"],
    ["phi", 0x03D5, "ord", "italic"], ["varphi", 0x03C6, "ord", "italic"], ["chi", 0x03C7, "ord", "italic"],
    ["psi", 0x03C8, "ord", "italic"], ["omega", 0x03C9, "ord", "italic"],
    // Greek, uppercase: upright.
    ["Gamma", 0x0393, "ord", "upright"], ["Delta", 0x0394, "ord", "upright"], ["Theta", 0x0398, "ord", "upright"],
    ["Lambda", 0x039B, "ord", "upright"], ["Xi", 0x039E, "ord", "upright"], ["Pi", 0x03A0, "ord", "upright"],
    ["Sigma", 0x03A3, "ord", "upright"], ["Upsilon", 0x03A5, "ord", "upright"], ["Phi", 0x03A6, "ord", "upright"],
    ["Psi", 0x03A8, "ord", "upright"], ["Omega", 0x03A9, "ord", "upright"],
    // Binary operators.
    ["pm", 0x00B1, "bin", "upright"], ["mp", 0x2213, "bin", "upright"], ["times", 0x00D7, "bin", "upright"],
    ["cdot", 0x22C5, "bin", "upright"], ["otimes", 0x2297, "bin", "upright"], ["oplus", 0x2295, "bin", "upright"],
    ["dagger", 0x2020, "bin", "upright"], ["circ", 0x2218, "bin", "upright"],
    // Relations, arrows included (TeX classes arrows as relations).
    ["approx", 0x2248, "rel", "upright"], ["sim", 0x223C, "rel", "upright"], ["simeq", 0x2243, "rel", "upright"],
    ["propto", 0x221D, "rel", "upright"], ["ll", 0x226A, "rel", "upright"], ["gg", 0x226B, "rel", "upright"],
    ["leq", 0x2264, "rel", "upright"], ["geq", 0x2265, "rel", "upright"], ["neq", 0x2260, "rel", "upright"],
    ["equiv", 0x2261, "rel", "upright"], ["rightarrow", 0x2192, "rel", "upright"],
    ["leftarrow", 0x2190, "rel", "upright"], ["leftrightarrow", 0x2194, "rel", "upright"],
    ["uparrow", 0x2191, "rel", "upright"], ["downarrow", 0x2193, "rel", "upright"],
    // Large operators.
    ["int", 0x222B, "op", "upright"], ["sum", 0x2211, "op", "upright"], ["prod", 0x220F, "op", "upright"],
    // Ordinary symbols.
    ["partial", 0x2202, "ord", "upright"], ["nabla", 0x2207, "ord", "upright"], ["infty", 0x221E, "ord", "upright"],
    ["hbar", 0x210F, "ord", "upright"], ["ell", 0x2113, "ord", "upright"], ["prime", 0x2032, "ord", "upright"],
    ["ldots", 0x2026, "ord", "upright"], ["cdots", 0x22EF, "ord", "upright"],
    // Delimiters (fixed size).
    ["langle", 0x27E8, "open", "upright"], ["rangle", 0x27E9, "close", "upright"]
];

// LaTeX's own short names for rows above. Not character keys: the character maps to the row.
var SCI_ALIASES = {le: "leq", ge: "geq", ne: "neq", to: "rightarrow", gets: "leftarrow"};

var SCI_COMMANDS = {};
(function () {
    for (var i = 0; i < SCI_SYMBOL_ROWS.length; i++) {
        var r = SCI_SYMBOL_ROWS[i];
        SCI_COMMANDS[r[0]] = {kind: "symbol", cp: r[1], cls: r[2], variant: r[3], argc: 0, mode: "math"};
    }
    for (var alias in SCI_ALIASES) {
        if (SCI_ALIASES.hasOwnProperty(alias)) {
            var target = SCI_COMMANDS[SCI_ALIASES[alias]];
            SCI_COMMANDS[alias] = {kind: "symbol", cp: target.cp, cls: target.cls, variant: target.variant,
                                   argc: 0, mode: "math", aliasOf: SCI_ALIASES[alias]};
        }
    }
    var rows = {
        // Styles. inner: the mode of the argument.
        mathrm: {kind: "styled", style: "rm", argc: 1, mode: "math", inner: "math"},
        mathit: {kind: "styled", style: "it", argc: 1, mode: "math", inner: "math"},
        mathbf: {kind: "styled", style: "bf", argc: 1, mode: "math", inner: "math"},
        text: {kind: "styled", style: "text", argc: 1, mode: "math", inner: "text"},
        textit: {kind: "styled", style: "textit", argc: 1, mode: "text", inner: "text"},
        emph: {kind: "styled", style: "emph", argc: 1, mode: "text", inner: "text"},
        textbf: {kind: "styled", style: "textbf", argc: 1, mode: "text", inner: "text"},
        // Text-mode scripts: a script node with no base.
        textsuperscript: {kind: "script", which: "sup", argc: 1, mode: "text", inner: "text"},
        textsubscript: {kind: "script", which: "sub", argc: 1, mode: "text", inner: "text"},
        // Spacing, both modes.
        ",": {kind: "space", width: "thin", argc: 0, mode: "both"},
        ";": {kind: "space", width: "medium", argc: 0, mode: "both"},
        quad: {kind: "space", width: "quad", argc: 0, mode: "both"},
        " ": {kind: "space", width: "normal", argc: 0, mode: "both"},
        // Escaped characters, both modes.
        "$": {kind: "text", cp: 0x24, cls: "ord", argc: 0, mode: "both"},
        "%": {kind: "text", cp: 0x25, cls: "ord", argc: 0, mode: "both"},
        "&": {kind: "text", cp: 0x26, cls: "ord", argc: 0, mode: "both"},
        "_": {kind: "text", cp: 0x5F, cls: "ord", argc: 0, mode: "both"},
        "#": {kind: "text", cp: 0x23, cls: "ord", argc: 0, mode: "both"},
        "{": {kind: "text", cp: 0x7B, cls: "open", argc: 0, mode: "both"},
        "}": {kind: "text", cp: 0x7D, cls: "close", argc: 0, mode: "both"}
    };
    for (var name in rows) if (rows.hasOwnProperty(name)) SCI_COMMANDS[name] = rows[name];
})();

// Refusals: name -> {kind (reserved node kind, or null), message}.
var SCI_REFUSED = {};
(function () {
    function refuse(names, kind, message) {
        for (var i = 0; i < names.length; i++) SCI_REFUSED[names[i]] = {kind: kind, message: message};
    }
    refuse(["frac", "dfrac", "tfrac", "over", "atop", "choose", "binom"], "fraction",
           "fractions are not supported in version 1; write a/b");
    refuse(["sqrt"], "radical", "radicals are not supported in version 1; write x^{1/2}");
    refuse(["hat", "bar", "vec", "tilde", "dot", "ddot", "check", "breve", "acute", "grave", "overline",
            "underline", "widehat", "widetilde", "overrightarrow", "overleftarrow"], "accent",
           "accents are not supported in version 1");
    refuse(["left", "right", "middle", "big", "Big", "bigg", "Bigg", "bigl", "bigr", "Bigl", "Bigr"], "delimited",
           "growing delimiters are not supported in version 1; write the delimiter itself, e.g. ( or \\langle");
    refuse(["begin", "end"], null, "environments are not supported");
    refuse(["def", "newcommand", "renewcommand", "providecommand", "let", "DeclareMathOperator"], null,
           "macro definitions are not supported");
    refuse(["displaystyle", "textstyle", "scriptstyle", "scriptscriptstyle", "limits", "nolimits"], null,
           "math style commands are not supported in version 1");
    refuse(["mathcal", "mathbb", "mathfrak", "mathsf", "mathtt", "mathscr", "operatorname", "boldsymbol"], null,
           "this math alphabet is not supported in version 1; use \\mathrm, \\mathit or \\mathbf");
    refuse(["\\", "newline", "linebreak", "par"], null, "line breaks are not supported; draw one label per line");
    refuse(["[", "]"], null, "display math is not supported; use $...$ or \\(...\\)");
})();

// Character key -> row name: a literal character in math mode is the same node as its command.
var SCI_SYMBOL_BY_CP = {};
(function () {
    for (var i = 0; i < SCI_SYMBOL_ROWS.length; i++) {
        var key = "u" + SCI_SYMBOL_ROWS[i][1];
        if (!SCI_SYMBOL_BY_CP.hasOwnProperty(key)) SCI_SYMBOL_BY_CP[key] = SCI_SYMBOL_ROWS[i][0];
    }
})();

// ASCII in math mode: character -> [codepoint drawn, class]. Letters and digits are handled apart.
var SCI_MATH_ASCII = {
    "+": [0x2B, "bin"], "-": [0x2212, "bin"], "*": [0x2217, "bin"],
    "=": [0x3D, "rel"], "<": [0x3C, "rel"], ">": [0x3E, "rel"], ":": [0x3A, "rel"],
    ",": [0x2C, "punct"], ";": [0x3B, "punct"],
    ".": [0x2E, "ord"], "/": [0x2F, "ord"], "|": [0x7C, "ord"], "@": [0x40, "ord"],
    "(": [0x28, "open"], "[": [0x5B, "open"], ")": [0x29, "close"], "]": [0x5D, "close"],
    "!": [0x21, "close"], "?": [0x3F, "close"], "'": [0x2032, "ord"]
};
// A literal minus sign is the same node as "-".
var SCI_MATH_LITERAL = {"u8722": "-"};

var SCI_LOST_ESCAPES = {"9": "t", "10": "n", "8": "b", "12": "f", "13": "r", "11": "v"};

function sciParseError(message, position) {
    var e = new Error(message + " (at index " + position + ")");
    e.position = position;
    e.sciParse = true;
    throw e;
}

function _sciChar(cp) {
    if (cp <= 0xFFFF) return String.fromCharCode(cp);
    cp -= 0x10000;
    return String.fromCharCode(0xD800 + (cp >> 10), 0xDC00 + (cp & 0x3FF));
}

/** A Mathematical Alphanumeric letter as {cp, variant} of its base letter, or null if not one. */
function sciMathAlphanumeric(cp) {
    if (cp === 0x210E) return {cp: 0x68, variant: "italic"};
    var latin = [[0x1D400, "bold"], [0x1D434, "italic"], [0x1D468, "boldItalic"]];
    for (var i = 0; i < latin.length; i++) {
        var o = cp - latin[i][0];
        if (o >= 0 && o < 52) {
            if (latin[i][1] === "italic" && o === 33) return null; // U+1D455 is reserved (h is U+210E)
            return {cp: o < 26 ? 0x41 + o : 0x61 + o - 26, variant: latin[i][1]};
        }
    }
    if (cp >= 0x1D7CE && cp <= 0x1D7D7) return {cp: 0x30 + cp - 0x1D7CE, variant: "bold"};
    var greek = [[0x1D6A8, "bold"], [0x1D6E2, "italic"], [0x1D71C, "boldItalic"]];
    var tail = [0x2202, 0x03F5, 0x03D1, 0x03F0, 0x03D5, 0x03F1, 0x03D6];
    for (var g = 0; g < greek.length; g++) {
        var k = cp - greek[g][0];
        if (k < 0 || k >= 58) continue;
        var base;
        if (k <= 24) base = k === 17 ? 0x03F4 : 0x0391 + k;
        else if (k === 25) base = 0x2207;
        else if (k <= 50) base = 0x03B1 + k - 26;
        else base = tail[k - 51];
        return {cp: base, variant: greek[g][1]};
    }
    return null;
}

function _sciIsLetter(ch) { return (ch >= "a" && ch <= "z") || (ch >= "A" && ch <= "Z"); }

/**
 * Parse a label. Returns {tree, warnings}; throws an Error with .position on
 * anything outside the subset.
 */
function sciParse(latex) {
    if (typeof latex !== "string") sciParseError("the label must be a string", 0);
    var src = latex, pos = 0, warnings = [];

    // Guard 1: a control character is almost always a backslash a string literal consumed.
    for (var ci = 0; ci < src.length; ci++) {
        var code = src.charCodeAt(ci);
        if (code < 0x20 || code === 0x7F) {
            var letter = SCI_LOST_ESCAPES[String(code)];
            var rest = src.substr(ci + 1, 12).match(/^[A-Za-z]*/)[0];
            var hint = letter ? (" It is what \"\\" + letter + "\" becomes in a string literal, so a backslash was " +
                "probably lost: write \"\\\\" + letter + rest + "\" in a .jsx string, or pass the label through params.")
                : " Labels are one line of LaTeX.";
            sciParseError("control character U+" + ("000" + code.toString(16).toUpperCase()).slice(-4) +
                          " in the label." + hint, ci);
        }
    }

    function peek() { return pos < src.length ? src.charAt(pos) : null; }

    function readCodepoint() {
        var c = src.charCodeAt(pos);
        if (c >= 0xD800 && c <= 0xDBFF) {
            var d = src.charCodeAt(pos + 1);
            if (!(d >= 0xDC00 && d <= 0xDFFF)) sciParseError("unpaired UTF-16 surrogate", pos);
            pos += 2;
            return 0x10000 + ((c - 0xD800) << 10) + (d - 0xDC00);
        }
        if (c >= 0xDC00 && c <= 0xDFFF) sciParseError("unpaired UTF-16 surrogate", pos);
        pos += 1;
        return c;
    }

    function readCommandName() {
        var start = pos; // at the backslash
        pos++;
        if (pos >= src.length) sciParseError("a backslash ends the label", start);
        var name;
        if (_sciIsLetter(src.charAt(pos))) {
            var s = pos;
            while (pos < src.length && _sciIsLetter(src.charAt(pos))) pos++;
            name = src.substring(s, pos);
            while (pos < src.length && src.charAt(pos) === " ") pos++; // LaTeX skips spaces after a word command
        } else {
            name = src.charAt(pos);
            pos++;
        }
        return {name: name, start: start};
    }

    function refuseCommand(name, start) {
        var refused = SCI_REFUSED.hasOwnProperty(name) ? SCI_REFUSED[name] : null;
        if (refused) sciParseError("\\" + name + ": " + refused.message, start);
        sciParseError("unknown command \\" + name + "; sciText supports a stated LaTeX subset " +
                      "(see illustrator://libraries/sci_parse)", start);
    }

    function lookup(name, start, mode) {
        var row = SCI_COMMANDS.hasOwnProperty(name) ? SCI_COMMANDS[name] : null;
        if (!row) refuseCommand(name, start);
        if (row.mode !== "both" && row.mode !== mode) {
            sciParseError("\\" + name + " is allowed only in " + row.mode + " mode" +
                          (row.mode === "math" ? " (inside $...$)" : ""), start);
        }
        return row;
    }

    function symbolNode(name, row, mode) {
        var canonical = row.aliasOf || name;
        return {kind: "symbol", name: canonical, ch: _sciChar(row.cp), mode: mode, cls: row.cls, variant: row.variant};
    }

    // A braced argument, parsed in `mode`. Returns its children.
    function readArgument(mode, owner, ownerStart) {
        while (peek() === " ") pos++;
        if (peek() !== "{") sciParseError("\\" + owner + " needs a braced argument", ownerStart);
        var open = pos;
        pos++;
        var children = mode === "math" ? parseMath("}") : parseText("}");
        if (peek() !== "}") sciParseError("unclosed brace", open);
        pos++;
        return children;
    }

    function commandNode(name, start, mode) {
        var row = lookup(name, start, mode);
        if (row.kind === "symbol") return symbolNode(name, row, mode);
        if (row.kind === "text") return {kind: "text", ch: _sciChar(row.cp), mode: mode, cls: row.cls, variant: "upright"};
        if (row.kind === "space") return {kind: "space", width: row.width};
        if (row.kind === "styled") {
            // Letters in an upright or bold argument are set as written, not as italic variables:
            // \mathrm{int} means the word, so the "product of italic letters" warning is wrong there.
            var upright = row.style === "rm" || row.style === "bf";
            if (upright) uprightDepth++;
            var styledChildren;
            try { styledChildren = readArgument(row.inner, name, start); }
            finally { if (upright) uprightDepth--; }
            return {kind: "styled", style: row.style, mode: row.inner, children: styledChildren};
        }
        if (row.kind === "script") {
            var arg = {kind: "group", children: readArgument(row.inner, name, start)};
            return {kind: "script", base: null, sub: row.which === "sub" ? arg : null, sup: row.which === "sup" ? arg : null};
        }
        // Any other kind: generic, so a reserved kind is supported by a table row and a layout rule.
        var args = [];
        for (var a = 0; a < (row.argc || 0); a++) args.push({kind: "group", children: readArgument(row.inner || mode, name, start)});
        return {kind: row.kind, name: name, args: args};
    }

    // ── math mode ──
    var letterRun = "", letterRunStart = 0, uprightDepth = 0;
    function endLetterRun() {
        if (uprightDepth === 0 && letterRun.length >= 2 && SCI_COMMANDS.hasOwnProperty(letterRun) &&
                SCI_COMMANDS[letterRun].kind === "symbol") {
            warnings.push("'" + letterRun + "' at index " + letterRunStart + " is set as a product of italic letters; " +
                          "for the symbol write \\" + letterRun + " (in a .jsx string literal: \\\\" + letterRun +
                          "), or pass the label through params.");
        }
        letterRun = "";
    }

    function mathAtom() {
        var ch = peek(), start = pos;
        if (ch === "\\") {
            endLetterRun();
            var cmd = readCommandName();
            if (cmd.name === ")") sciParseError("\\) closes math mode here", cmd.start);
            if (cmd.name === "(") sciParseError("\\( inside math mode", cmd.start);
            return commandNode(cmd.name, cmd.start, "math");
        }
        if (ch === "{") {
            endLetterRun();
            pos++;
            var children = parseMath("}");
            if (peek() !== "}") sciParseError("unclosed brace", start);
            pos++;
            return {kind: "group", children: children};
        }
        if (ch === "}") sciParseError("unmatched }", start);
        if (ch === "~") { endLetterRun(); pos++; return {kind: "space", width: "nobreak"}; }
        if (ch === "&" || ch === "#" || ch === "%" || ch === "\"" || ch === "`") {
            sciParseError("'" + ch + "' is not supported in math mode" + (ch === "%" ? " (in LaTeX it starts a comment; write \\%)" : ""), start);
        }
        if (_sciIsLetter(ch)) {
            pos++;
            if (!letterRun) letterRunStart = start;
            letterRun += ch;
            return {kind: "text", ch: ch, mode: "math", cls: "ord", variant: "italic"};
        }
        endLetterRun();
        if (ch >= "0" && ch <= "9") { pos++; return {kind: "text", ch: ch, mode: "math", cls: "ord", variant: "upright"}; }
        if (SCI_MATH_ASCII.hasOwnProperty(ch)) {
            pos++;
            return {kind: "text", ch: _sciChar(SCI_MATH_ASCII[ch][0]), mode: "math", cls: SCI_MATH_ASCII[ch][1], variant: "upright"};
        }
        var cp = readCodepoint();
        if (SCI_MATH_LITERAL.hasOwnProperty("u" + cp)) {
            var a = SCI_MATH_ASCII[SCI_MATH_LITERAL["u" + cp]];
            return {kind: "text", ch: _sciChar(a[0]), mode: "math", cls: a[1], variant: "upright"};
        }
        var forced = null;
        if (cp >= 0x10000 || cp === 0x210E) {
            var decoded = sciMathAlphanumeric(cp);
            if (!decoded) sciParseError("character U+" + cp.toString(16).toUpperCase() + " is outside the supported " +
                                        "set; only bold, italic and bold italic mathematical letters are read", start);
            cp = decoded.cp;
            forced = decoded.variant;
        }
        var node = null;
        if (SCI_SYMBOL_BY_CP.hasOwnProperty("u" + cp)) {
            var name = SCI_SYMBOL_BY_CP["u" + cp];
            node = symbolNode(name, SCI_COMMANDS[name], "math");
        } else if (cp >= 0x0391 && cp <= 0x03C9 || cp === 0x03F4 || cp === 0x03F0) {
            var upper = cp <= 0x03A9 || cp === 0x03F4;
            node = {kind: "text", ch: _sciChar(cp), mode: "math", cls: "ord", variant: upper ? "upright" : "italic"};
        } else if (forced && (cp >= 0x41 && cp <= 0x5A || cp >= 0x61 && cp <= 0x7A)) {
            node = {kind: "text", ch: _sciChar(cp), mode: "math", cls: "ord", variant: "italic"};
        } else if (forced && cp >= 0x30 && cp <= 0x39) {
            node = {kind: "text", ch: _sciChar(cp), mode: "math", cls: "ord", variant: "upright"};
        }
        if (!node) {
            sciParseError("character '" + _sciChar(cp) + "' (U+" + cp.toString(16).toUpperCase() + ") is not supported " +
                          "in math mode; use its command, or \\text{...}", start);
        }
        if (forced && forced !== node.variant) { node.variant = forced; node.forced = true; }
        return node;
    }

    function scriptArgument(start) {
        while (peek() === " ") pos++;
        if (pos >= src.length) sciParseError("a script needs an argument", start);
        var ch = peek();
        if (ch === "_" || ch === "^") sciParseError("a script cannot start with '" + ch + "'", pos);
        endLetterRun();
        var atom = mathAtom();
        endLetterRun();
        return atom;
    }

    function parseMath(closer) {
        var children = [];
        while (pos < src.length) {
            var ch = peek();
            if (ch === " ") { endLetterRun(); pos++; continue; }
            if (closer === "}" && ch === "}") break;
            if (closer === "$" && ch === "$") break;
            if (closer === "\\)" && src.substr(pos, 2) === "\\)") break;
            if (ch === "$") sciParseError(closer === "}" ? "$ inside a math group" : "unexpected $", pos);
            var base = null;
            if (ch !== "_" && ch !== "^") {
                base = mathAtom();
            }
            var sub = null, sup = null, hadScript = false;
            while (true) {
                while (peek() === " ") { endLetterRun(); pos++; }
                var c = peek();
                if (c !== "_" && c !== "^") break;
                var at = pos;
                pos++;
                if (c === "_") {
                    if (sub) sciParseError("double subscript", at);
                    sub = scriptArgument(at);
                } else {
                    if (sup) sciParseError("double superscript", at);
                    sup = scriptArgument(at);
                }
                hadScript = true;
            }
            if (hadScript) { endLetterRun(); children.push({kind: "script", base: base, sub: sub, sup: sup}); }
            else children.push(base);
        }
        endLetterRun();
        return children;
    }

    // ── text mode ──
    function parseText(closer) {
        var children = [];
        while (pos < src.length) {
            var ch = peek(), start = pos;
            if (closer === "}" && ch === "}") break;
            if (ch === "}") sciParseError("unmatched }", start);
            if (ch === " ") {
                while (peek() === " ") pos++;
                children.push({kind: "space", width: "normal"});
                continue;
            }
            if (ch === "~") { pos++; children.push({kind: "space", width: "nobreak"}); continue; }
            if (ch === "$") {
                if (src.substr(pos, 2) === "$$") sciParseError("display math ($$) is not supported; use $...$", start);
                pos++;
                var math = parseMath("$");
                if (peek() !== "$") sciParseError("unclosed $", start);
                pos++;
                children.push({kind: "group", mode: "math", children: math});
                continue;
            }
            if (ch === "\\") {
                if (src.substr(pos, 2) === "\\(") {
                    pos += 2;
                    var inner = parseMath("\\)");
                    if (src.substr(pos, 2) !== "\\)") sciParseError("unclosed \\(", start);
                    pos += 2;
                    children.push({kind: "group", mode: "math", children: inner});
                    continue;
                }
                var cmd = readCommandName();
                if (cmd.name === ")") sciParseError("\\) without \\(", cmd.start);
                children.push(commandNode(cmd.name, cmd.start, "text"));
                continue;
            }
            if (ch === "{") {
                pos++;
                var group = parseText("}");
                if (peek() !== "}") sciParseError("unclosed brace", start);
                pos++;
                children.push({kind: "group", children: group});
                continue;
            }
            if (ch === "_" || ch === "^") sciParseError("'" + ch + "' outside math mode; LaTeX allows it only inside $...$", start);
            if (ch === "%") sciParseError("'%' starts a comment in LaTeX; write \\% for a percent sign", start);
            if (ch === "&" || ch === "#") sciParseError("'" + ch + "' is special in LaTeX; write \\" + ch, start);
            var cp = readCodepoint();
            if (cp >= 0x10000) sciParseError("character U+" + cp.toString(16).toUpperCase() + " is outside the basic " +
                                             "plane; text mode takes characters a font can set as typed", start);
            if (cp >= 0xE000 && cp <= 0xF8FF) sciParseError("private-use character U+" + cp.toString(16).toUpperCase(), start);
            children.push({kind: "text", ch: _sciChar(cp), mode: "text", cls: "ord", variant: "upright"});
        }
        return children;
    }

    var top = parseText(null);
    if (pos < src.length) sciParseError("unexpected '" + peek() + "'", pos);
    return {tree: {kind: "group", children: top}, warnings: warnings};
}

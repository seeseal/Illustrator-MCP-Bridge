/**
 * text_runs.jsx - Character runs: validate, plan, apply, read back
 * Part of Illustrator MCP SOC Framework
 *
 * A leaf library extracted from ops_text.jsx (G5a, schematic feedback plan
 * 2026-11-26), so that a raw script, and sci_text, can write per-run font, size,
 * baseline shift and fill and read them back without loading the SOC executor.
 * ops_text depends on it; the code below is the code text_create and
 * text_set_style have always used.
 *
 * Exports: resolveTextFont, _mcpTextRuns, _mcpTextRunPlan, _mcpApplyTextRuns,
 *          _mcpRecordTextRunReadback, _mcpRunFillColor
 *
 * @requires error_envelope (makeError)
 * @requires contracts (ErrorCodes)
 * @version 1.0.0
 */

/**
 * The RGBColor for a run's fill {r, g, b}. Channels are validated to 0..255 by
 * _mcpTextRuns; they are clamped and rounded exactly as ops_style's
 * _parseColorParam does for a nested fill, which this replaces here so the
 * library does not depend on ops_style (and through it on ops_core).
 */
function _mcpRunFillColor(fill) {
    function channel(v) { return v < 0 ? 0 : (v > 255 ? 255 : Math.round(v)); }
    var c = new RGBColor();
    c.red = channel(fill.r != null ? fill.r : 0);
    c.green = channel(fill.g != null ? fill.g : 0);
    c.blue = channel(fill.b != null ? fill.b : 0);
    return c;
}

// SR05: resolve all font intent before allocation or modification.
function resolveTextFont(params) {
    var requested = params.fontName || params.fontFamily || null;
    var warnings = [], faces = [], font = null, rule = null;
    function fail(message) {
        var suggestions = [];
        if (requested) {
            for (var si = 0; si < app.textFonts.length && suggestions.length < 5; si++) {
                var candidate = app.textFonts[si].name;
                if (candidate.toLowerCase().indexOf(String(requested).toLowerCase()) >= 0) suggestions.push(candidate);
            }
        }
        return {error: makeError(ErrorCodes.V_INVALID_PARAM_VALUE || "V011",
            message + " Nothing was changed." + (suggestions.length ? " Similar available fonts: " + suggestions.join(", ") : ""),
            "validate", null, {requestedFont: requested, suggestions: suggestions, availableFaces: faces.slice(0, 20)})};
    }
    function norm(value) { return String(value || "").replace(/^\s+|\s+$/g, "").toLowerCase(); }
    if (params.fontName !== undefined && params.fontFamily !== undefined)
        return fail("Use fontName or fontFamily, not both.");
    if (params.fontStyle !== undefined && !params.fontFamily)
        return fail("fontStyle requires fontFamily.");
    if (!requested) return {font: null, warnings: warnings, report: null};
    if (params.fontName) {
        try { font = app.textFonts.getByName(params.fontName); } catch (e) { font = null; }
        if (font && font.name !== params.fontName) font = null;
        rule = "exact PostScript name";
    } else {
        var matches = [], i;
        for (i = 0; i < app.textFonts.length; i++) {
            var face = app.textFonts[i];
            if (norm(face.family) === norm(params.fontFamily)) {
                matches.push(face);
                faces.push({name: face.name, style: face.style});
            }
        }
        if (!matches.length && params.fontStyle === undefined) {
            try { font = app.textFonts.getByName(params.fontFamily); } catch (e2) { font = null; }
            if (font && font.name !== params.fontFamily) font = null;
            if (font) warnings.push("Deprecated fontFamily PostScript alias; use fontName: " + font.name);
            rule = "legacy PostScript alias";
        } else if (matches.length) {
            var styles = params.fontStyle !== undefined ? [norm(params.fontStyle)] : ["regular", "roman", "book", "normal"];
            for (var rank = 0; rank < styles.length; rank++) {
                var chosen = [];
                for (i = 0; i < matches.length; i++) if (norm(matches[i].style) === styles[rank]) chosen.push(matches[i]);
                if (chosen.length > 1) return fail("Ambiguous font family/style; specify fontName. Available faces: " + JSON.stringify(faces.slice(0, 20)));
                if (chosen.length === 1) { font = chosen[0]; rule = params.fontStyle !== undefined ? "explicit style" : "Regular, Roman, Book, Normal: " + styles[rank]; break; }
            }
        }
    }
    if (!font) return fail("Font not found or no unambiguous regular-style face: '" + requested + "'. Specify fontStyle/fontName. Available faces: " + JSON.stringify(faces.slice(0, 20)));
    // Resolution identifies an installed face; it does not verify host application.
    return {font: font, warnings: warnings, report: {requested: requested, resolved: font.name, defaultStyleRule: rule, substituted: null, readbackComplete: false}};
}

// Runs use whole strings, not numeric host offsets. Resolve fonts before writes.
function _mcpTextRuns(params) {
    if (params.runs === undefined) return null;
    if (!(params.runs instanceof Array) || !params.runs.length || params.runs.length > 1000)
        throw new Error("runs must be a nonempty array of at most 1000 entries");
    var out = {text: "", runs: [], warnings: []};
    var allowed = {text: true, fontName: true, fontFamily: true, fontStyle: true, fontSize: true, baselineShift: true, fill: true};
    for (var i = 0; i < params.runs.length; i++) {
        var run = params.runs[i];
        if (!run || typeof run.text !== "string" || !run.text.length) throw new Error("Each run requires nonempty text");
        for (var key in run) if (run.hasOwnProperty(key) && !allowed[key]) throw new Error("Unknown run field: " + key);
        for (var ci = 0; ci < run.text.length; ci++) {
            var code = run.text.charCodeAt(ci);
            if (code >= 55296 && code <= 56319) {
                var next = run.text.charCodeAt(++ci);
                if (!(next >= 56320 && next <= 57343)) throw new Error("A run cannot split a UTF-16 surrogate pair");
            } else if (code >= 56320 && code <= 57343) throw new Error("Unpaired UTF-16 surrogate");
        }
        if (run.fontSize !== undefined && (typeof run.fontSize !== "number" || !isFinite(run.fontSize) || run.fontSize <= 0)) throw new Error("Run fontSize must be positive points");
        if (run.baselineShift !== undefined && (typeof run.baselineShift !== "number" || !isFinite(run.baselineShift))) throw new Error("Run baselineShift must be finite points");
        if (run.fill !== undefined) {
            if (!run.fill || typeof run.fill !== "object") throw new Error("Run fill requires r,g,b");
            var channels = ["r", "g", "b"];
            for (var ch = 0; ch < 3; ch++) {
                var value = run.fill[channels[ch]];
                if (typeof value !== "number" || !isFinite(value) || value < 0 || value > 255) throw new Error("Run fill channels must be 0..255");
            }
        }
        var font = resolveTextFont(run);
        if (font.error) throw new Error("Run " + i + " font resolution failed: " + JSON.stringify(font.error));
        out.warnings = out.warnings.concat(font.warnings);
        out.runs.push({start: out.text.length, end: out.text.length + run.text.length, style: run,
            font: font.font, fontReport: font.report});
        out.text += run.text;
    }
    if (params.contents !== undefined && params.contents !== out.text) throw new Error("contents must equal concatenated runs");
    return out;
}

function _mcpTextRunPlan(item, runs) {
    if (item.contents !== runs.text) throw new Error("Run text must exactly match existing contents; use text_set_content to replace it");
    // Read the actual host character strings and reconstruct contents. Neither
    // JS UTF-16 indexing nor Illustrator character indexing is assumed here.
    var chars = item.textRange.characters, offset = 0, ri = 0, plan = [];
    for (var i = 0; i < chars.length; i++) {
        var text = String(chars[i].contents);
        if (!text.length || runs.text.substr(offset, text.length) !== text) throw new Error("Host character indexing cannot be verified");
        while (ri < runs.runs.length && offset >= runs.runs[ri].end) ri++;
        if (ri >= runs.runs.length || offset + text.length > runs.runs[ri].end) throw new Error("Run boundary splits a host character or combining sequence");
        plan.push({character: chars[i], run: runs.runs[ri], runIndex: ri});
        offset += text.length;
    }
    if (offset !== runs.text.length) throw new Error("Host character coverage is incomplete");
    return plan;
}

function _mcpApplyTextRuns(plan, onWrite) {
    function write(attrs, key, value) {
        attrs[key] = value;
        if (onWrite) onWrite();
    }
    for (var i = 0; i < plan.length; i++) {
        var attrs = plan[i].character.characterAttributes, run = plan[i].run, style = run.style;
        if (run.font) write(attrs, "textFont", run.font);
        if (style.fontSize !== undefined) write(attrs, "size", style.fontSize);
        if (style.baselineShift !== undefined) write(attrs, "baselineShift", style.baselineShift);
        if (style.fill !== undefined) write(attrs, "fillColor", _mcpRunFillColor(style.fill));
    }
    // Read only after all writes: shaping can substitute earlier characters.
    var report = {status: "passed", checkedCharacters: plan.length, differences: [], fonts: []};
    var fontReports = {};
    for (var ci = 0; ci < plan.length; ci++) {
        var entry = plan[ci], requested = entry.run.style;
        function check(attribute, expected, actual, numeric) {
            if (numeric ? typeof actual !== "number" || !isFinite(actual) || Math.abs(expected - actual) > 0.01 : expected !== actual) {
                report.differences.push({characterIndex: ci, runIndex: entry.runIndex,
                    attribute: attribute, requested: expected, actual: actual === undefined ? null : actual});
            }
        }
        var fontReport = null;
        if (entry.run.font) {
            var fontKey = "run_" + entry.runIndex;
            if (!fontReports[fontKey]) {
                fontReports[fontKey] = {runIndex: entry.runIndex,
                    requested: entry.run.fontReport.requested,
                    resolved: entry.run.fontReport.resolved,
                    defaultStyleRule: entry.run.fontReport.defaultStyleRule,
                    actual: [], substituted: false, readbackComplete: true};
                report.fonts.push(fontReports[fontKey]);
            }
            fontReport = fontReports[fontKey];
        }
        var fontReadComplete = false;
        try {
            var observed = entry.character.characterAttributes;
            if (entry.run.font) {
                var actualFont = observed.textFont.name;
                if (typeof actualFont !== "string" || !actualFont.length) throw new Error("Font readback unavailable");
                var foundFont = false;
                for (var fi = 0; fi < fontReport.actual.length; fi++) if (fontReport.actual[fi] === actualFont) foundFont = true;
                if (!foundFont) fontReport.actual.push(actualFont);
                if (actualFont !== entry.run.font.name) fontReport.substituted = true;
                check("fontName", entry.run.font.name, actualFont, false);
                fontReadComplete = true;
            }
            if (requested.fontSize !== undefined) check("fontSize", requested.fontSize, observed.size, true);
            if (requested.baselineShift !== undefined) check("baselineShift", requested.baselineShift, observed.baselineShift, true);
            if (requested.fill !== undefined) {
                var color = observed.fillColor;
                check("fill.r", requested.fill.r, color.red, true);
                check("fill.g", requested.fill.g, color.green, true);
                check("fill.b", requested.fill.b, color.blue, true);
            }
        } catch (readError) {
            if (fontReport && !fontReadComplete) {
                fontReport.readbackComplete = false;
                if (!fontReport.substituted) fontReport.substituted = null;
            }
            report.differences.push({characterIndex: ci, runIndex: entry.runIndex,
                attribute: "readback", error: String(readError)});
        }
    }
    if (report.differences.length) report.status = "failed";
    return report;
}

function _mcpRecordTextRunReadback(plan, reports, warnings, target, onWrite) {
    var report = _mcpApplyTextRuns(plan, onWrite);
    report.target = target;
    reports.push(report);
    if (report.status !== "passed") warnings.push("Requested run attributes were substituted, changed or unreadable on " + target + "; inspect data.runVerification. Application is not verified.");
}

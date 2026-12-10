/**
 * ops_style.jsx - Style Operations
 * Part of Illustrator MCP SOC Framework
 * 
 * Provides handlers for:
 * - style_set_fill: Set fill color
 * - style_set_stroke: Set stroke color and width
 * - style_set_opacity: Set opacity
 * - style_remove_fill: Remove fill
 * - style_remove_stroke: Remove stroke
 * - style_snapshot: Read computed style from targets (read-only)
 * - style_clone: Copy style from source to targets (mutating)
 * 
 * @requires ops_core (for registerOpHandler, makeError, ErrorCodes)
 * @requires mcp_id (for extractMcpId)
 * @requires heap (for heapResolve - used by style_clone)
 * @version 1.1.0
 */

// ==================== Shared Color Helpers ====================

/**
 * Clamp an RGB channel value to 0-255 (integer).
 * @param {number} v
 * @returns {number}
 */
function _clampChannel(v) {
    if (v < 0) return 0;
    if (v > 255) return 255;
    return Math.round(v);
}

/**
 * Parse color from canonical nested or compat flat params.
 *
 * Priority:  params[key] → flat r/g/b → null
 * Sentinels: false/null = "disable" (hard off, beats compat fallback)
 * Validation: strict for nested (empty object = error), lenient for flat (default 0)
 *
 * Available to ops_text.jsx via include load order.
 *
 * @param {Object} params - handler params
 * @param {string} key - "fill" or "stroke"
 * @returns {{ color: RGBColor|null, disable: boolean, error: string|null }}
 */
function _parseColorParam(params, key) {
    var src = params[key];

    // ── Sentinel: explicit disable ──
    if (src === false || src === null) {
        return { color: null, disable: true, error: null };
    }

    // ── Canonical nested: strict validation ──
    if (src && typeof src === "object") {
        if (src.r == null && src.g == null && src.b == null) {
            return {
                color: null, disable: false,
                error: key + " object provided but missing r/g/b channels"
            };
        }
        var c = new RGBColor();
        c.red = _clampChannel(src.r != null ? src.r : 0);
        c.green = _clampChannel(src.g != null ? src.g : 0);
        c.blue = _clampChannel(src.b != null ? src.b : 0);
        return { color: c, disable: false, error: null };
    }

    // ── Compat flat: lenient (default 0) ──
    if (params.r != null || params.g != null || params.b != null) {
        var c2 = new RGBColor();
        c2.red = _clampChannel(params.r != null ? params.r : 0);
        c2.green = _clampChannel(params.g != null ? params.g : 0);
        c2.blue = _clampChannel(params.b != null ? params.b : 0);
        return { color: c2, disable: false, error: null };
    }

    return { color: null, disable: false, error: null };
}

// ==================== Style Set Fill ====================

registerOpHandler("style_set_fill", function (params, targets, ctx) {
    if (targets.length === 0) {
        return {ok:true, data:{modified:0}, warnings:["No targets to style"]};
    }
    var parsed = _parseColorParam(params, "fill");
    if (parsed.error) {
        return makeError(ErrorCodes.V_INVALID_PARAM_VALUE || "V009", parsed.error,
            "validate", null, {writesAttempted:false});
    }
    if (!parsed.disable && !parsed.color) {
        return makeError(ErrorCodes.V_MISSING_REQUIRED_PARAM,
            "Missing color: use fill:{r,g,b} or flat r,g,b", "validate", null, {writesAttempted:false});
    }
    return mcpApplyTargetWrites(targets, "set fill", function (target, write) {
        if (parsed.disable) write(target, "filled", false);
        else {
            write(target, "fillColor", parsed.color);
            write(target, "filled", true);
        }
    });
});

// ==================== Style Set Stroke ====================

registerOpHandler("style_set_stroke", function (params, targets, ctx) {
    if (targets.length === 0) {
        return {ok:true, data:{modified:0, modifiedIds:[], unnamedModified:0, failed:0},
            warnings:["No targets to style"]};
    }
    var parsed = _parseColorParam(params, "stroke");
    if (parsed.error) {
        return makeError(ErrorCodes.V_INVALID_PARAM_VALUE || "V009", parsed.error,
            "validate", null, {writesAttempted:false});
    }
    // Nested width wins over flat width; retain zero and the existing default.
    var strokeWidth = 1;
    if (params.stroke && typeof params.stroke === "object" && params.stroke.width != null) {
        strokeWidth = params.stroke.width;
    } else if (params.width != null) strokeWidth = params.width;
    return mcpApplyTargetWrites(targets, "set stroke", function (target, write) {
        if (parsed.disable) write(target, "stroked", false);
        else {
            if (parsed.color) write(target, "strokeColor", parsed.color);
            write(target, "stroked", true);
            write(target, "strokeWidth", strokeWidth);
        }
    });
});

// ==================== Style Set Opacity ====================

registerOpHandler("style_set_opacity", function (params, targets, ctx) {
    var opacity = params.opacity !== undefined ? params.opacity : 100;
    if (opacity < 0) opacity = 0;
    if (opacity > 100) opacity = 100;
    return mcpApplyTargetWrites(targets, "set opacity", function (target, write) {
        write(target, "opacity", opacity);
    });
});

// ==================== Style Remove Fill ====================

registerOpHandler("style_remove_fill", function (params, targets, ctx) {
    return mcpApplyTargetWrites(targets, "remove fill", function (target, write) {
        write(target, "filled", false);
    });
});

// ==================== Style Remove Stroke ====================

registerOpHandler("style_remove_stroke", function (params, targets, ctx) {
    return mcpApplyTargetWrites(targets, "remove stroke", function (target, write) {
        write(target, "stroked", false);
    });
});

// ==================== Style Helpers ====================

/**
 * Serialize an Illustrator color object to a portable JSON descriptor.
 * Handles RGB, CMYK, Spot, Gradient, Pattern, and NoColor.
 *
 * @param {Color} colorObj - Illustrator color object
 * @param {boolean} isFilled - Whether the item has fill/stroke enabled
 * @returns {Object} {type: "rgb"|"cmyk"|"spot"|"gradient"|"pattern"|"none", ...}
 */
function _serializeColor(colorObj, isFilled) {
    if (!isFilled || !colorObj) return { type: "none" };

    var tn = "";
    try { tn = colorObj.typename || ""; } catch (e) { return { type: "unknown" }; }

    switch (tn) {
        case "RGBColor":
            return {
                type: "rgb",
                r: Math.round(colorObj.red),
                g: Math.round(colorObj.green),
                b: Math.round(colorObj.blue)
            };
        case "CMYKColor":
            return {
                type: "cmyk",
                c: Math.round(colorObj.cyan * 10) / 10,
                m: Math.round(colorObj.magenta * 10) / 10,
                y: Math.round(colorObj.yellow * 10) / 10,
                k: Math.round(colorObj.black * 10) / 10
            };
        case "SpotColor":
            return {
                type: "spot",
                name: colorObj.spot ? colorObj.spot.name : "unknown",
                tint: Math.round(colorObj.tint * 10) / 10
            };
        case "GradientColor":
            return { type: "gradient" };
        case "PatternColor":
            return { type: "pattern" };
        case "NoColor":
            return { type: "none" };
        default:
            return { type: "unknown" };
    }
}

/**
 * Check if a TextFrame has uniform character attributes.
 * Compares first and last character's font name, font size, and fill color.
 *
 * @param {TextFrame} tf - TextFrame to check
 * @returns {boolean} true if all characters share the same style
 */
function _isTextUniform(tf) {
    try {
        var chars = tf.characters;
        if (chars.length <= 1) return true;

        var first = chars[0].characterAttributes;
        var last = chars[chars.length - 1].characterAttributes;

        // Compare font name
        if (first.textFont.name !== last.textFont.name) return false;
        // Compare font size
        if (Math.abs(first.size - last.size) > 0.01) return false;
        // Compare fill color (RGB only for simplicity)
        try {
            var fc1 = first.fillColor;
            var fc2 = last.fillColor;
            if (fc1.typename !== fc2.typename) return false;
            if (fc1.typename === "RGBColor") {
                if (Math.abs(fc1.red - fc2.red) > 1 ||
                    Math.abs(fc1.green - fc2.green) > 1 ||
                    Math.abs(fc1.blue - fc2.blue) > 1) return false;
            }
        } catch (e) { /* color comparison failed, assume uniform */ }

        return true;
    } catch (e) {
        return true; // default to uniform if inspection fails
    }
}

/**
 * Serialize text style from a TextFrame.
 * Returns full attributes if uniform, or {uniform: false} if mixed formatting.
 *
 * @param {TextFrame} tf - TextFrame to extract style from
 * @returns {Object} {uniform, fontName?, fontSize?, fill?, tracking?, leading?, justification?}
 */
function _serializeTextStyle(tf) {
    if (!_isTextUniform(tf)) {
        return { uniform: false };
    }

    var result = { uniform: true };
    try {
        var ca = tf.characters[0].characterAttributes;
        result.fontName = ca.textFont.name;
        result.fontSize = ca.size;
        result.fill = _serializeColor(ca.fillColor, true);
        try { result.tracking = ca.tracking; } catch (e) { }
        try { result.leading = ca.leading; } catch (e) { }
    } catch (e) {
        return { uniform: true, error: e.message };
    }

    // Paragraph justification (from first paragraph)
    try {
        var pj = tf.paragraphs[0].justification;
        if (pj === Justification.LEFT) result.justification = "left";
        else if (pj === Justification.CENTER) result.justification = "center";
        else if (pj === Justification.RIGHT) result.justification = "right";
        else if (pj === Justification.FULLJUSTIFYLASTLINELEFT) result.justification = "justify";
        else result.justification = "left";
    } catch (e) { }

    return result;
}

// ==================== Style Snapshot (Read-Only) ====================

/**
 * Extract computed style from targeted items.
 * Returns structured JSON with fill, stroke, opacity, and text attributes.
 *
 * v1 scope: single fill + single stroke only. Gradient/pattern fills
 * are reported but not fully serialized. Appearance stacks (multiple
 * fills/strokes) cannot be detected via scripting — we serialize what
 * .fillColor/.strokeColor return.
 */
registerOpHandler("style_snapshot", function (params, targets, ctx) {
    if (targets.length === 0) {
        return { ok: true, data: { items: [] }, warnings: ["No targets to snapshot"] };
    }

    var items = [];
    var warnings = [];

    for (var i = 0; i < targets.length; i++) {
        var item = targets[i];
        var entry = {
            type: item.typename
        };

        // Extract MCP ID
        try {
            if (typeof extractMcpId === "function" && item.note) {
                entry.id = extractMcpId(item.note);
            }
        } catch (e) { }

        // Fill
        try {
            entry.fill = _serializeColor(item.fillColor, item.filled);
            if (entry.fill.type === "gradient") {
                warnings.push("Item " + (entry.id || i) + ": gradient fill — summary only");
            }
        } catch (e) {
            entry.fill = { type: "unknown", error: e.message };
        }

        // Stroke
        try {
            entry.stroke = _serializeColor(item.strokeColor, item.stroked);
            if (item.stroked) {
                entry.strokeWidth = Math.round(item.strokeWidth * 100) / 100;
            }
            if (entry.stroke.type === "gradient") {
                warnings.push("Item " + (entry.id || i) + ": gradient stroke — summary only");
            }
        } catch (e) {
            entry.stroke = { type: "unknown", error: e.message };
        }

        // Opacity
        try { entry.opacity = Math.round(item.opacity * 100) / 100; } catch (e) { }

        // Text attributes (TextFrame only)
        if (item.typename === "TextFrame") {
            entry.text = _serializeTextStyle(item);
            if (!entry.text.uniform) {
                warnings.push("Item " + (entry.id || i) + ": mixed text formatting — text attrs omitted");
            }
        }

        items.push(entry);
    }

    return { ok: true, data: { items: items }, warnings: warnings };
});

// Clone checks every character and every attribute it copies. Snapshot's legacy
// first/last heuristic remains separate. Unknown color models are not proof of
// uniform formatting; a one-character source needs no equality comparison.
function _cloneTextStyle(source) {
    var chars = source.characters;
    if (!chars.length) return null;
    function read(ca) {
        var out = {textFont:ca.textFont, size:ca.size, fillColor:ca.fillColor, tracking:ca.tracking};
        if (!out.textFont || !out.fillColor || typeof out.size !== "number" || !isFinite(out.size)) {
            throw new Error("Source text attributes are unavailable");
        }
        return out;
    }
    function sameColor(a, b) {
        if (a === b) return true;
        if (a.typename !== b.typename) return false;
        var fields;
        switch (a.typename) {
            case "RGBColor": fields = ["red", "green", "blue"]; break;
            case "CMYKColor": fields = ["cyan", "magenta", "yellow", "black"]; break;
            case "GrayColor": fields = ["gray"]; break;
            case "LabColor": fields = ["l", "a", "b"]; break;
            case "SpotColor": return a.spot === b.spot && a.tint === b.tint;
            case "NoColor": return true;
            default: return false;
        }
        for (var k = 0; k < fields.length; k++) {
            if (typeof a[fields[k]] !== "number" || !isFinite(a[fields[k]]) || a[fields[k]] !== b[fields[k]]) return false;
        }
        return true;
    }
    var first = read(chars[0].characterAttributes);
    for (var j = 1; j < chars.length; j++) {
        var next = read(chars[j].characterAttributes);
        if (first.textFont.name !== next.textFont.name || first.size !== next.size ||
            first.tracking !== next.tracking || !sameColor(first.fillColor, next.fillColor)) return null;
    }
    return first;
}

// ==================== Style Clone (Mutating) ====================

/**
 * Copy computed style from a single source item to all targets.
 * Eyedropper tool equivalent.
 *
 * @param {Object} params.from - MCP ID of source item (required)
 * @param {Array} [params.properties] - Optional subset: ["fill","stroke","opacity","text"]
 *   Default: all compatible properties
 */
registerOpHandler("style_clone", function (params, targets, ctx) {
    function reject(message, code) {
        return makeError(code || ErrorCodes.V_INVALID_PARAM_VALUE, message,
            "validate", null, {writesAttempted:false});
    }
    if (!params.from) return reject("style_clone requires 'from' param (source MCP ID)",
        ErrorCodes.V_MISSING_REQUIRED_PARAM);
    if (targets.length === 0) {
        return {ok:true, data:{modified:0}, warnings:["No targets to clone to"]};
    }
    var source = typeof heapResolve === "function" ? heapResolve(params.from, ctx.doc) : null;
    if (!source) return reject("Source item not found: " + params.from, ErrorCodes.V_INVALID_TARGETS);

    var explicit = params.properties && params.properties.length > 0;
    var props = {}, warnings = [], p, name;
    var names = explicit ? params.properties : ["fill", "stroke", "opacity", "text"];
    for (p = 0; p < names.length; p++) {
        name = names[p];
        if (name !== "fill" && name !== "stroke" && name !== "opacity" && name !== "text") {
            return reject("Unknown property: " + name);
        }
        props[name] = true;
    }

    // Snapshot only requested groups before any target writes. Missing compatible
    // groups may be skipped by the default; throwing getters never become defaults.
    var style = {}, textAttrs = null;
    try {
        if (props.fill) {
            style.filled = source.filled;
            if (typeof style.filled !== "boolean") {
                if (explicit) return reject("Source does not support fill");
                props.fill = false;
            } else if (style.filled) {
                style.fillColor = source.fillColor;
                if (!style.fillColor) return reject("Source fill color is unavailable");
            }
        }
        if (props.stroke) {
            style.stroked = source.stroked;
            style.strokeWidth = source.strokeWidth;
            if (typeof style.stroked !== "boolean" || typeof style.strokeWidth !== "number" || !isFinite(style.strokeWidth)) {
                if (explicit) return reject("Source does not support stroke");
                props.stroke = false;
            } else if (style.stroked) {
                style.strokeColor = source.strokeColor;
                if (!style.strokeColor) return reject("Source stroke color is unavailable");
            }
        }
        if (props.opacity) {
            style.opacity = source.opacity;
            if (typeof style.opacity !== "number" || !isFinite(style.opacity)) {
                if (explicit) return reject("Source does not support opacity");
                props.opacity = false;
            }
        }
        if (props.text) {
            textAttrs = source.typename === "TextFrame" ? _cloneTextStyle(source) : null;
            if (!textAttrs) {
                if (explicit) return reject("Source text is unavailable or has mixed formatting");
                warnings.push("Source text is unavailable or has mixed formatting — text attrs skipped");
                props.text = false;
            }
        }
        if (style.fillColor && style.fillColor.typename === "GradientColor") {
            warnings.push("Source has gradient fill — clone may not reproduce exactly");
        }
        if (style.strokeColor && style.strokeColor.typename === "GradientColor") {
            warnings.push("Source has gradient stroke — clone may not reproduce exactly");
        }
        // Explicit subsets are required work. Validate predictable incompatibility
        // across all targets before changing any target.
        for (var i = 0; i < targets.length; i++) {
            var textTarget = targets[i].typename === "TextFrame";
            if (explicit && props.text && !textTarget) return reject("Target " + i + " does not support text");
            if (!props.fill && !props.stroke && !props.opacity && !(props.text && textTarget)) {
                return reject("No compatible properties for target " + i);
            }
        }
    } catch (e) {
        return reject("Failed to read clone style: " + e.message);
    }

    var out = mcpApplyTargetWrites(targets, "clone style", function (target, write) {
        if (props.fill) {
            write(target, "filled", style.filled);
            if (style.filled) write(target, "fillColor", style.fillColor);
        }
        if (props.stroke) {
            write(target, "stroked", style.stroked);
            if (style.stroked) write(target, "strokeColor", style.strokeColor);
            write(target, "strokeWidth", style.strokeWidth);
        }
        if (props.opacity) write(target, "opacity", style.opacity);
        if (props.text && target.typename === "TextFrame") {
            var attrs = target.textRange.characterAttributes;
            write(attrs, "textFont", textAttrs.textFont);
            write(attrs, "size", textAttrs.size);
            write(attrs, "fillColor", textAttrs.fillColor);
            if (textAttrs.tracking !== undefined) write(attrs, "tracking", textAttrs.tracking);
        }
    });
    out.data.total = targets.length;
    out.warnings = warnings.concat(out.warnings);
    return out;
});

// ==================== Style Set Gradient ====================

/**
 * Apply a gradient fill to targeted items.
 *
 * @param {Object} params
 * @param {string} params.type - "linear" or "radial"
 * @param {Array} params.stops - [{r,g,b,pos}, ...] — at least 2 stops required
 * @param {number} [params.angle] - Gradient angle in degrees (default 0)
 * @param {Object} [params.origin] - {x, y} gradient origin
 * @param {number} [params.length] - Gradient length
 * @param {string} [params.name] - Gradient name for reuse (same name = reuse existing)
 */
registerOpHandler("style_set_gradient", function (params, targets, ctx) {
    var doc = ctx.doc;

    // Validate: at least 2 stops required (prevents div-by-zero in rampPoint calc)
    if (!params.stops || params.stops.length < 2) {
        return makeError(ErrorCodes.V_MISSING_REQUIRED_PARAM,
            "Gradient requires at least 2 stops", "validate", null, {writesAttempted:false});
    }

    if (targets.length === 0) {
        return { ok: true, data: { modified: 0 }, warnings: ["No targets for gradient"] };
    }

    var gradType = params.type === "radial" ? GradientType.RADIAL : GradientType.LINEAR;
    var gradName = params.name || ("MCP_grad_" + generateUUID().substr(0, 8));

    // OR05. A gradient is a document resource, and this handler either makes
    // one or reuses the user's. Only the one it makes is its own: rolling back
    // a reused gradient, or the stops added to it, would undo state the
    // operation merely borrowed.
    var gradScope = mcpOwnBegin("style_set_gradient");
    var createdGradient = false;
    var resourceModified = false;
    var addedStops = [];

    // Reuse existing gradient by name (prevents document resource leak)
    var gradient = null;
    try { gradient = doc.gradients.getByName(gradName); } catch (e) { /* not found */ }
    try {
        if (!gradient) {
            gradient = doc.gradients.add();
            mcpOwnAllocate(gradScope, gradient, "gradient");
            createdGradient = true;
            gradient.name = gradName;
        }
        gradient.type = gradType;
        resourceModified = true;

        // Configure stops — add extras if needed, remove extras
        while (gradient.gradientStops.length < params.stops.length) {
            var addedStop = gradient.gradientStops.add();
            mcpOwnAllocate(gradScope, addedStop, "gradientStop");
            addedStops.push(addedStop);
        }
        // Remove excess stops (iterate in reverse)
        while (gradient.gradientStops.length > params.stops.length) {
            gradient.gradientStops[gradient.gradientStops.length - 1].remove();
        }

        for (var s = 0; s < params.stops.length; s++) {
            var c = new RGBColor();
            c.red = params.stops[s].r || 0;
            c.green = params.stops[s].g || 0;
            c.blue = params.stops[s].b || 0;
            gradient.gradientStops[s].color = c;
            gradient.gradientStops[s].rampPoint = params.stops[s].pos !== undefined
                ? params.stops[s].pos
                : Math.round(s * 100 / (params.stops.length - 1));
        }
    } catch (gradientError) {
        var gradientCleanup;
        var retained = null;
        if (createdGradient) {
            // The stops live inside the gradient, so removing it takes them:
            // one removal, and a record that says so.
            mcpOwnAbsorb(gradScope, addedStops, gradient);
            gradientCleanup = mcpOwnCleanup(gradScope);
        } else {
            // The gradient is the user's. Ownership cleanup would DELETE it,
            // and deleting a document resource this operation only looked up
            // is the one outcome that must not happen — the same rule that
            // stops a rollback destroying grouped originals.
            //
            // Borrowed resources are not restored by ownership cleanup. A
            // returned assignment establishes a write; a throwing first
            // assignment leaves uncertainty rather than proof of no change.
            gradientCleanup = { ok: true, failed: [] };
            mcpOwnRelease(gradScope);
            retained = {
                resource: "gradient",
                name: gradName,
                reused: true,
                reason: resourceModified ? "an existing gradient was left partly reconfigured; " +
                        "its previous stops and type were not restored" :
                        "a native resource assignment threw; whether it changed the gradient is unknown"
            };
        }
        var gradientFailure = makeError(ErrorCodes.R_APPLY_FAILED,
            "Failed to configure gradient '" + gradName + "': " +
            gradientError.message, "apply", null,
            retained ? { retained: retained } : null);
        if (!gradientCleanup.ok) {
            mcpSetCleanupFailures(gradientFailure, gradientCleanup.failed);
        }
        // A cleaned-up new resource is not a retained change. A borrowed one
        // may retain confirmed writes even though no target was reached.
        gradientFailure.data = {modified:0, modifiedIds:[], unnamedModified:0,
            failed:targets.length, gradientName:gradName,
            resourceModified:!createdGradient && resourceModified};
        return gradientFailure;
    }

    // Configured. A gradient this handler made is now the document's, and one
    // it reused never was.
    mcpOwnRelease(gradScope);

    var result = mcpApplyTargetWrites(targets, "apply gradient", function (target, write) {
        var gc = new GradientColor();
        gc.gradient = gradient;
        gc.angle = params.angle || 0;
        if (params.origin) gc.origin = [params.origin.x || 0, params.origin.y || 0];
        if (params.length) gc.length = params.length;
        write(target, "fillColor", gc);
        write(target, "filled", true);
    });
    result.data.gradientName = gradName;
    result.data.resourceModified = true;
    return result;
});

/**
 * ops_text.jsx - Text Operations
 * Part of Illustrator MCP SOC Framework
 * 
 * Provides handlers for:
 * - text_create: Create a text frame
 * - text_set_content: Set text content
 * - text_set_style: Set text styling (font, size, color)
 * 
 * @requires ops_core (for registerOpHandler, generateUUID)
 * @requires targets (for findLayer)
 * @requires text_runs (resolveTextFont and the character-run functions, G5a)
 * @version 1.1.0
 */

// ==================== Dependency Guard ====================

if (typeof findLayer !== "function") {
    throw new Error("ops_text.jsx requires targets.jsx (findLayer=" + typeof findLayer + ")");
}

// ==================== Text Create ====================

/**
 * Name a text target in a message.
 *
 * A loop index is meaningless to a caller who passed a set of MCP IDs: a
 * warning reading "Item 1 is not a TextFrame" gave no way to tell *which*
 * requested object was skipped. Report the stable ID when the item has one,
 * then the artwork name, and fall back to the index only when neither exists.
 */
function textTargetLabel(item, index) {
    var id = null;
    if (typeof extractMcpId === "function") {
        try { id = extractMcpId(item.note || ""); } catch (e) { id = null; }
    }
    if (id) return id;
    var nm = null;
    try { nm = item.name; } catch (e2) { nm = null; }
    if (nm) return "'" + nm + "'";
    return "index " + index;
}

// Font resolution and character runs live in text_runs.jsx (G5a).

registerOpHandler("text_create", function (params, targets, ctx) {
    var doc = ctx.doc;
    var id = params.id || generateUUID();

    var x = params.x || 0;
    var y = params.y || 0;
    var runs;
    try { runs = _mcpTextRuns(params); } catch (runError) { return makeError(ErrorCodes.V_INVALID_PARAM_VALUE || "V011", runError.message, "validate"); }
    if (!runs && params.contents === undefined && params.text === undefined) return makeError(ErrorCodes.V_INVALID_PARAM_VALUE || "V011", "contents or runs is required", "validate");
    var contents = runs ? runs.text : (params.contents || params.text || "");
    var fontSize = params.fontSize || 12;
    var resolved = resolveTextFont(params);
    if (resolved.error) return resolved.error;
    var styled = params.fontName !== undefined || params.fontFamily !== undefined ||
        params.fontStyle !== undefined || params.fontSize !== undefined || params.fill !== undefined ||
        params.r !== undefined || params.g !== undefined || params.b !== undefined;
    if (!contents && styled) return makeError(ErrorCodes.V_INVALID_PARAM_VALUE || "V011",
        "Styled empty text is not supported until host persistence is verified.", "validate");
    var name = params.name || null;

    // Resolve target layer (deterministic: params.layer > ctx.defaultLayer > activeLayer)
    var targetLayer;
    if (params.layer) {
        targetLayer = findLayer(doc, params.layer);
        if (!targetLayer) {
            return makeError(ErrorCodes.V_INVALID_PARAM_TYPE, "Layer not found: " + params.layer, "apply");
        }
    } else if (ctx && ctx.defaultLayer) {
        targetLayer = findLayer(doc, ctx.defaultLayer);
        if (!targetLayer) targetLayer = doc.activeLayer;
    } else {
        targetLayer = doc.activeLayer;
        if (ctx && ctx.warn) ctx.warn("No layer specified; using activeLayer '" + targetLayer.name + "'");
    }

    // Convert to Illustrator coordinates (artboard-relative, Y-up)
    // ops_text can be loaded independently of ops_element.
    var abRect = doc.artboards[doc.artboards.getActiveArtboardIndex()].artboardRect;
    var abTop = abRect[1];
    var abLeft = abRect[0];

    // Create text frame.
    //
    // OR05. Nothing cleaned up here: `textFrames.add()` returns an empty
    // frame, and both the position and the contents can throw against it —
    // measured, a non-numeric coordinate raises "Numeric value expected".
    // An exception left the empty frame on the page and escaped the handler.
    // The scope covers the allocation itself and every fallible step against
    // the frame, not just the two in the middle. The first version of this
    // migration left `textFrames.add()` and the naming outside the try, so a
    // rename that threw escaped the handler with the frame on the page and
    // the scope still open on the ownership stack — where the next scope
    // would have inherited it.
    var textScope = mcpOwnBegin("text_create");
    var textFrame, runVerification = [], runWarnings = [];
    try {
        textFrame = targetLayer.textFrames.add();
        mcpOwnAllocate(textScope, textFrame, "textFrame");
        textFrame.position = [abLeft + x, abTop - y];
        textFrame.contents = contents;

        // Assign ID + register in heap (H1 invariant)
        stampMcpId(textFrame, id);
        mcpOwnIdentify(textScope, textFrame, id);
        if (name) textFrame.name = name;
        if (contents) {
            textFrame.textRange.characterAttributes.size = fontSize;
            if (resolved.font) textFrame.textRange.characterAttributes.textFont = resolved.font;
            var parsedFill = _parseColorParam(params, "fill");
            if (parsedFill.color) textFrame.textRange.characterAttributes.fillColor = parsedFill.color;
            if (runs) _mcpRecordTextRunReadback(_mcpTextRunPlan(textFrame, runs), runVerification, runWarnings, id);
        }
    } catch (textError) {
        var textCleanup = mcpOwnCleanup(textScope);
        var textDetail = {};
        if (!textCleanup.ok) textDetail.cleanupFailures = textCleanup.failed;
        return makeError(ErrorCodes.R_APPLY_FAILED,
            "Failed to create/style text: " + textError.message, "apply", null, textDetail);
    }

    mcpOwnCommit(textScope);
    return {
        ok: true,
        id: id,
        warnings: resolved.warnings.concat(runs ? runs.warnings : [], runWarnings),
        data: {
            typename: "TextFrame",
            position: [x, y],
            contents: contents,
            runVerification: runVerification,
            font: resolved.report
        }
    };
});

// ==================== Text Set Content ====================

registerOpHandler("text_set_content", function (params, targets, ctx) {
    if (targets.length === 0) {
        return makeError(ErrorCodes.V_NO_SELECTION, "No text frames to modify", "apply");
    }

    var runs;
    try { runs = _mcpTextRuns(params); } catch (runError) { return makeError(ErrorCodes.V_INVALID_PARAM_VALUE || "V011", runError.message, "validate"); }
    if (!runs && params.contents === undefined && params.text === undefined) return makeError(ErrorCodes.V_INVALID_PARAM_VALUE || "V011", "contents or runs is required", "validate");
    var contents = runs ? runs.text : (params.contents || params.text || "");
    var modified = 0;
    var warnings = runs ? runs.warnings.slice(0) : [];
    warnings.push("Replacing contents uses Illustrator native formatting inheritance; prior mixed formatting is not guaranteed. Runs explicitly apply only their supplied attributes.");
    var failed = [], runVerification = [];
    var modifiedIds = [];
    var skippedIds = [];

    for (var i = 0; i < targets.length; i++) {
        var item = targets[i];
        var label = textTargetLabel(item, i);

        if (item.typename !== "TextFrame") {
            warnings.push("Target " + label + " is a " + item.typename +
                ", not a TextFrame; its content was not changed");
            skippedIds.push(label);
            continue;
        }

        try {
            item.contents = contents;
            modifiedIds.push(label);
            if (runs) _mcpRecordTextRunReadback(_mcpTextRunPlan(item, runs), runVerification, warnings, label);
            modified++;
        } catch (e) {
            warnings.push("Failed to set content on " + label + ": " + e.message);
            skippedIds.push(label);
            failed.push(label);
        }
    }

    var contentData = { modified: modified, modifiedIds: modifiedIds, runVerification: runVerification };
    if (skippedIds.length) contentData.skippedIds = skippedIds;
    if (failed.length) {
        var failure = makeError(ErrorCodes.R_APPLY_FAILED, "Content replacement or run application failed", "apply");
        failure.data = contentData;
        failure.effects = {created: [], modified: modifiedIds, deleted: [], complete: false};
        failure.warnings = warnings;
        return failure;
    }
    return { ok: true, data: contentData, warnings: warnings };
});

// ==================== Text Set Style ====================

registerOpHandler("text_set_style", function (params, targets, ctx) {
    if (targets.length === 0) {
        return { ok: true, data: { modified: 0 } };
    }

    var modified = 0;
    var warnings = [];
    var modifiedIds = [];
    var skippedIds = [];
    var applicationErrors = [];
    var partialTargets = [];

    var parsedFill = _parseColorParam(params, "fill");
    if (parsedFill.error) return makeError(ErrorCodes.V_INVALID_PARAM_VALUE,
        parsedFill.error, "validate", null, {writesAttempted:false});

    var resolved = resolveTextFont(params);
    if (resolved.error) return resolved.error;
    var resolvedFont = resolved.font;
    warnings = warnings.concat(resolved.warnings);

    var runs, runPlans = [], runVerification = [];
    try {
        runs = _mcpTextRuns(params);
        if (runs) {
            warnings = warnings.concat(runs.warnings);
            for (var pi = 0; pi < targets.length; pi++) runPlans.push(targets[pi].typename === "TextFrame" ? _mcpTextRunPlan(targets[pi], runs) : null);
        }
    } catch (runError) { return makeError(ErrorCodes.V_INVALID_PARAM_VALUE || "V011", runError.message, "validate"); }

    for (var i = 0; i < targets.length; i++) {
        var item = targets[i];

        if (item.typename !== "TextFrame") {
            warnings.push("Target " + textTargetLabel(item, i) + " is a " +
                item.typename + ", not a TextFrame; it was not styled");
            skippedIds.push(textTargetLabel(item, i));
            continue;
        }

        var touched = false;
        try {
            if (params.fontSize !== undefined) {
                item.textRange.characterAttributes.size = params.fontSize;
                touched = true;
            }

            if (resolvedFont) {
                item.textRange.characterAttributes.textFont = resolvedFont;
                touched = true;
            }

            // Color via canonical _parseColorParam (fill:{r,g,b} or flat r,g,b)
            if (parsedFill.color) {
                item.textRange.characterAttributes.fillColor = parsedFill.color;
                touched = true;
            }

            if (params.tracking !== undefined) {
                item.textRange.characterAttributes.tracking = params.tracking;
                touched = true;
            }

            if (runs) _mcpRecordTextRunReadback(runPlans[i], runVerification, warnings,
                textTargetLabel(item, i), function () {touched = true;});
            if (touched) {
                modified++;
                modifiedIds.push(textTargetLabel(item, i));
            }
        } catch (e) {
            warnings.push("Failed to style " + textTargetLabel(item, i) + ": " + e.message);
            if (touched) modifiedIds.push(textTargetLabel(item, i));
            partialTargets.push(textTargetLabel(item, i));
            applicationErrors.push(String(e));
        }
    }

    var styleData = { modified: modified, modifiedIds: modifiedIds, runVerification: runVerification };
    if (skippedIds.length) styleData.skippedIds = skippedIds;
    if (resolved.report) styleData.font = resolved.report;
    if (applicationErrors.length) {
        var failure = makeError(ErrorCodes.R_APPLY_FAILED, applicationErrors.join("; "), "apply");
        failure.data = styleData;
        failure.data.partiallyStyledTargets = partialTargets;
        failure.effects = {created: [], modified: modifiedIds, deleted: [], complete: false};
        failure.warnings = warnings;
        return failure;
    }
    return { ok: true, data: styleData, warnings: warnings };
});

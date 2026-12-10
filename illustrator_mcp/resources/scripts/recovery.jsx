/**
 * recovery.jsx - undo-backed recovery for atomic structured batches (P4).
 *
 * Native basis (docs/NATIVE_UNDO_FINDINGS.md, Illustrator 30.8.2):
 *   - one evaluation without app.redraw() before its last mutation is one
 *     undo step;
 *   - one app.undo() from a LATER evaluation restores the pre-batch state,
 *     also after a failure part-way through;
 *   - app.undo() inside the mutating evaluation also reverts the step before
 *     it, so it is never used here;
 *   - an evaluation that changed nothing made no step, and an undo would then
 *     revert an earlier, unrelated step.
 *
 * So recovery is a separate host call, guarded by a document fingerprint
 * taken before the batch: it undoes only when the document differs from that
 * fingerprint, and it reports "restored" only when the fingerprint afterwards
 * matches it. Anything else is put back (one redo) and reported honestly.
 *
 * ES3 only.
 */

/** Maximum page items a fingerprint reads. Above it, atomic is refused. */
var MCP_FINGERPRINT_MAX_ITEMS = 20000;

function _mcpFpHash(hash, text) {
    // 32-bit FNV-1a over UTF-16 code units, kept as an unsigned number.
    for (var i = 0; i < text.length; i++) {
        hash ^= text.charCodeAt(i);
        hash = (hash + ((hash << 1) + (hash << 4) + (hash << 7) + (hash << 8) + (hash << 24))) >>> 0;
    }
    return hash;
}

function _mcpFpColor(color) {
    try {
        if (!color) return "-";
        if (color.typename === "RGBColor") return "r" + Math.round(color.red) + "," + Math.round(color.green) + "," + Math.round(color.blue);
        if (color.typename === "CMYKColor") return "c" + Math.round(color.cyan) + "," + Math.round(color.magenta) + "," + Math.round(color.yellow) + "," + Math.round(color.black);
        if (color.typename === "GrayColor") return "g" + Math.round(color.gray);
        if (color.typename === "SpotColor") return "s" + color.spot.name + "@" + Math.round(color.tint);
        if (color.typename === "PatternColor") return "p" + color.pattern.name;
        if (color.typename === "GradientColor") {
            // The gradient (with its stops) and how the item uses it. The
            // document part hashes every gradient too, used or not.
            var o = color.origin;
            return "G" + _mcpFpGradient(color.gradient) + "a" + Math.round(color.angle * 100) + "l" + Math.round(color.length * 100) +
                "o" + (o ? Math.round(o[0] * 100) + "," + Math.round(o[1] * 100) : "-") +
                "h" + Math.round((color.hiliteAngle || 0) * 100) + "," + Math.round((color.hiliteLength || 0) * 100);
        }
        return color.typename || String(color);
    } catch (e) { return "?"; }
}

function _mcpFpGradient(gradient) {
    try {
        var parts = [gradient.name, String(gradient.type)];
        for (var i = 0; i < gradient.gradientStops.length; i++) {
            var stop = gradient.gradientStops[i];
            parts.push(Math.round(stop.rampPoint * 100) + "/" + Math.round(stop.midPoint * 100) + "/" +
                       Math.round((stop.opacity === undefined ? 100 : stop.opacity) * 100) + "/" + _mcpFpColor(stop.color));
        }
        return parts.join("|");
    } catch (e) { return "?"; }
}

/** Every anchor and both handles, rounded to 0.01 pt: interior edits change it. */
function _mcpFpPoints(path) {
    var out = [];
    try {
        var points = path.pathPoints;
        for (var i = 0; i < points.length; i++) {
            var p = points[i], a = p.anchor, l = p.leftDirection || a, r = p.rightDirection || a;
            out.push(Math.round(a[0] * 100) + "," + Math.round(a[1] * 100) + ";" +
                     Math.round(l[0] * 100) + "," + Math.round(l[1] * 100) + ";" +
                     Math.round(r[0] * 100) + "," + Math.round(r[1] * 100));
        }
    } catch (e) { out.push("np"); }
    return out.join(" ");
}

function _mcpFpItem(item, state) {
    state.items++;
    if (state.items > MCP_FINGERPRINT_MAX_ITEMS) { state.bounded = true; return; }
    var parts = [item.typename, item.name, item.note || ""];
    try {
        var b = item.geometricBounds;
        parts.push(Math.round(b[0] * 100), Math.round(b[1] * 100), Math.round(b[2] * 100), Math.round(b[3] * 100));
    } catch (eB) { parts.push("nb"); }
    try { parts.push(Math.round(item.opacity * 100), item.hidden ? 1 : 0, item.locked ? 1 : 0); } catch (eO) { parts.push("no"); }
    if (item.typename === "PathItem") {
        try {
            parts.push(item.filled ? _mcpFpColor(item.fillColor) : "nf",
                       item.stroked ? _mcpFpColor(item.strokeColor) + "w" + Math.round(item.strokeWidth * 100) : "ns",
                       item.pathPoints.length, item.closed ? 1 : 0, item.clipping ? 1 : 0,
                       _mcpFpPoints(item));
        } catch (eP) { parts.push("np"); }
    } else if (item.typename === "TextFrame") {
        try {
            var attrs = item.textRange.characterAttributes;
            parts.push(item.contents, Math.round(attrs.size * 100), attrs.textFont ? attrs.textFont.name : "", _mcpFpColor(attrs.fillColor));
        } catch (eT) { parts.push("nt"); }
    }
    state.hash = _mcpFpHash(state.hash, parts.join("|") + "\n");
    if (item.typename === "GroupItem") {
        state.hash = _mcpFpHash(state.hash, "{" + (item.clipped ? "c" : ""));
        for (var i = 0; i < item.pageItems.length && !state.bounded; i++) _mcpFpItem(item.pageItems[i], state);
        state.hash = _mcpFpHash(state.hash, "}");
    } else if (item.typename === "CompoundPathItem") {
        state.hash = _mcpFpHash(state.hash, "(" + item.pathItems.length);
        for (var c = 0; c < item.pathItems.length; c++) {
            var child = item.pathItems[c], appearance = "";
            try {
                appearance = (child.filled ? _mcpFpColor(child.fillColor) : "nf") + "|" +
                    (child.stroked ? _mcpFpColor(child.strokeColor) + "w" + Math.round(child.strokeWidth * 100) : "ns");
            } catch (eC) { appearance = "nc"; }
            state.hash = _mcpFpHash(state.hash, "[" + appearance + "|" + _mcpFpPoints(child) + "]");
        }
        state.hash = _mcpFpHash(state.hash, ")");
    }
}

/**
 * Structural fingerprint of a document: layers, stacking order, and for every
 * item its type, name, note, bounds, opacity, visibility, appearance and text;
 * for paths every anchor and handle (compound paths included); gradient use
 * per item; and the document's gradients (with their stops) and spot colours.
 * Layers are walked, never document.pageItems (which can be stale in the
 * evaluation that created the document).
 *
 * @returns {{hash:string, items:number, layers:number, bounded:boolean}}
 */
function mcpDocumentFingerprint(doc) {
    var state = { hash: 2166136261, items: 0, bounded: false };
    function layer(l, depth) {
        state.hash = _mcpFpHash(state.hash, "L" + depth + "|" + l.name + "|" + (l.visible ? 1 : 0) + (l.locked ? 1 : 0) + "\n");
        for (var i = 0; i < l.pageItems.length && !state.bounded; i++) _mcpFpItem(l.pageItems[i], state);
        for (var s = 0; s < l.layers.length && !state.bounded; s++) layer(l.layers[s], depth + 1);
    }
    for (var d = 0; d < doc.layers.length && !state.bounded; d++) layer(doc.layers[d], 0);
    var boards = [];
    for (var a = 0; a < doc.artboards.length; a++) {
        var r = doc.artboards[a].artboardRect;
        boards.push(Math.round(r[0] * 100) + "," + Math.round(r[1] * 100) + "," + Math.round(r[2] * 100) + "," + Math.round(r[3] * 100));
    }
    state.hash = _mcpFpHash(state.hash, "A" + boards.join(";") + "|S" + doc.symbols.length);
    // Document resources an admitted operation can rewrite in place:
    // style_set_gradient reuses a named gradient and changes its stops, which
    // changes every item using it without changing any item's own record.
    try {
        for (var g = 0; g < doc.gradients.length; g++) state.hash = _mcpFpHash(state.hash, "\nG" + _mcpFpGradient(doc.gradients[g]));
    } catch (eG) { state.hash = _mcpFpHash(state.hash, "\nG?"); }
    try {
        for (var sp = 0; sp < doc.spots.length; sp++) {
            var spot = doc.spots[sp];
            state.hash = _mcpFpHash(state.hash, "\nP" + spot.name + "|" + _mcpFpColor(spot.color));
        }
    } catch (eS) { state.hash = _mcpFpHash(state.hash, "\nP?"); }
    return { hash: state.hash.toString(16), items: state.items, layers: doc.layers.length, bounded: state.bounded };
}

/**
 * Restore the document to `before` after a failed atomic batch.
 * Runs in its own evaluation, never in the batch's.
 *
 * @param {Document} doc
 * @param {{hash:string}} before  fingerprint taken before the batch
 * @returns {{status:string, scope:string, requested:string, ...}}
 *   status is one of: not_needed, restored, failed, unknown
 */
function mcpAtomicRecover(doc, before) {
    var out = { requested: "atomic", scope: "entire structured batch", method: "undo", undone: 0 };
    if (!before || !before.hash || before.bounded) {
        out.status = "failed";
        out.reason = "no usable pre-batch fingerprint";
        return out;
    }
    var failedState = mcpDocumentFingerprint(doc);
    out.fingerprintBefore = before.hash;
    out.fingerprintAfterFailure = failedState.hash;
    if (failedState.hash === before.hash) {
        // Nothing changed, so the batch made no undo step. Undoing now would
        // revert an earlier, unrelated step.
        out.status = "not_needed";
        return out;
    }
    try { app.undo(); out.undone = 1; }
    catch (eUndo) { out.status = "failed"; out.reason = "undo threw: " + eUndo.message; return out; }
    var restored = mcpDocumentFingerprint(doc);
    out.fingerprintAfterUndo = restored.hash;
    if (restored.hash === before.hash) {
        out.status = "restored";
        out.verified = true;
        if (typeof mcpHandleInvalidateAll === "function") {
            try { out.handlesInvalidated = mcpHandleInvalidateAll("atomic_recovery").invalidated; } catch (eH) {}
        }
        if (typeof heapInvalidate === "function") { try { heapInvalidate(); } catch (eHeap) {} }
        return out;
    }
    // One undo did not reproduce the pre-batch state: the batch made more
    // than one step, or the top step was not ours. Put the step back rather
    // than leave a third state, and report that nothing was recovered.
    try { app.redo(); out.redone = 1; } catch (eRedo) { out.redoError = eRedo.message; }
    var after = mcpDocumentFingerprint(doc);
    out.fingerprintFinal = after.hash;
    if (after.hash === failedState.hash) {
        out.status = "failed";
        out.reason = "one undo did not reproduce the pre-batch state; the step was redone and the partial effects remain";
    } else {
        out.status = "unknown";
        out.reason = "the document matches neither the pre-batch nor the post-failure state";
    }
    return out;
}

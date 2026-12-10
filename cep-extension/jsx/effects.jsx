/**
 * effects.jsx - effects of a raw script by snapshot (Q6, 2026-11-13 plan). ES3.
 *
 * executeScript takes a bounded structure snapshot of the active document
 * before and after the guarded script, in the same evaluation, and reports
 * created, modified and deleted items from the difference. Only when the
 * request asks for it (request.effects = {budget}); otherwise nothing runs.
 *
 * Coverage is never exhaustive. The snapshot reads, per page item: type,
 * name, note, geometric bounds, opacity, hidden, locked, flat fill and stroke colours and stroke width, path point count
 * and closed, and text contents. It does not read path point coordinates,
 * stacking order, gradients and swatch contents, effects, per-character styling, or other
 * documents; the report lists these as not observed.
 *
 * Items are matched by PageItem.uuid. Above the budget, or if the active
 * document changed, coverage is "untracked".
 *
 * Experimental (I3b after-state, effects.rows = n): the difference also describes up to n
 * created, modified and deleted items each: bounds and the observed appearance read from the
 * second snapshot's references to the changed items only, the names of the properties that
 * changed, and for a deleted item what the first snapshot recorded. nameCount counts the
 * item's name across the after snapshot, which holds every item, so no further walk is made.
 *
 * On request (effects.tag = cap), mcpEffectsTag writes @mcp:id into the note of
 * items the difference names as created, by direct reference in the same
 * evaluation, so later calls can address them. Tagging happens after the
 * second snapshot, so the note write is not itself reported as a change.
 */

var MCP_EFFECTS_PROPERTIES = ["type", "name", "note", "bounds", "opacity", "hidden", "locked",
    "fill", "stroke", "strokeWidth", "pointCount", "closed", "contents"];
var MCP_EFFECTS_NOT_OBSERVED = ["stacking order", "path point coordinates and handles", "gradients and swatch contents",
    "appearance effects", "per-character text styling", "other documents"];
var MCP_EFFECTS_LIST_CAP = 200;

function _mcpFxColor(c) {
    try {
        if (!c) return "-";
        if (c.typename === "RGBColor") return "r" + Math.round(c.red) + "," + Math.round(c.green) + "," + Math.round(c.blue);
        if (c.typename === "CMYKColor") return "c" + Math.round(c.cyan) + "," + Math.round(c.magenta) + "," + Math.round(c.yellow) + "," + Math.round(c.black);
        if (c.typename === "GrayColor") return "g" + Math.round(c.gray);
        if (c.typename === "SpotColor") return "s" + c.spot.name + "@" + Math.round(c.tint);
        return c.typename || String(c);
    } catch (e) { return "?"; }
}

// The compared properties, by name, so a difference can say which changed. An unreadable
// group of properties is recorded under one marker, as the joined signature always did.
var MCP_EFFECTS_FIELD_ORDER = ["type", "name", "note", "bounds", "opacity", "hidden", "locked",
    "fill", "stroke", "points", "closed", "contents"];

function _mcpFxFields(item) {
    var f = { type: item.typename, name: item.name, note: item.note || "" };
    try {
        var b = item.geometricBounds;
        f.bounds = Math.round(b[0] * 100) + "|" + Math.round(b[1] * 100) + "|" + Math.round(b[2] * 100) + "|" + Math.round(b[3] * 100);
        f.rawBounds = [b[0], b[1], b[2], b[3]];
    } catch (eB) { f.bounds = "nb"; }
    try {
        var opacity = Math.round(item.opacity * 100), hidden = item.hidden ? 1 : 0, locked = item.locked ? 1 : 0;
        f.opacity = opacity; f.hidden = hidden; f.locked = locked;
    } catch (eO) { f.unreadable = "no"; }
    if (item.typename === "PathItem") {
        try {
            var fill = item.filled ? _mcpFxColor(item.fillColor) : "nf",
                stroke = item.stroked ? _mcpFxColor(item.strokeColor) + "w" + Math.round(item.strokeWidth * 100) : "ns",
                points = item.pathPoints.length, closed = item.closed ? 1 : 0;
            f.fill = fill; f.stroke = stroke; f.points = points; f.closed = closed;
        } catch (eP) { f.pathUnreadable = "np"; }
    } else if (item.typename === "TextFrame") {
        try { f.contents = item.contents; } catch (eT) { f.contents = "nt"; }
    }
    return f;
}

// Position in the parent is deliberately not part of the signature: creating
// one item shifts every sibling's index, which would read as modifying them.
// The joined form is unchanged from Q6: type|name|note|bounds|appearance|path or text parts.
function _mcpFxJoin(f) {
    var parts = [f.type, f.name, f.note, f.bounds];
    if (f.unreadable) parts.push(f.unreadable); else parts.push(f.opacity, f.hidden, f.locked);
    if (f.type === "PathItem") {
        if (f.pathUnreadable) parts.push(f.pathUnreadable); else parts.push(f.fill, f.stroke, f.points, f.closed);
    } else if (f.type === "TextFrame") {
        parts.push(f.contents);
    }
    return parts.join("|");
}

function _mcpFxSignature(item) {
    return _mcpFxJoin(_mcpFxFields(item));
}

function _mcpFxChanged(before, after) {
    var changed = [];
    if (!before || !after) return changed;
    for (var i = 0; i < MCP_EFFECTS_FIELD_ORDER.length; i++) {
        var key = MCP_EFFECTS_FIELD_ORDER[i];
        if (String(before[key]) !== String(after[key])) changed.push(key === "points" ? "pointCount" : key);
    }
    if (String(before.unreadable) !== String(after.unreadable) || String(before.pathUnreadable) !== String(after.pathUnreadable)) {
        changed.push("unreadable");
    }
    return changed;
}

function _mcpFxRound(value) {
    return typeof value === "number" ? Math.round(value * 100) / 100 : value;
}

function _mcpFxColorValue(c) {
    try {
        if (!c) return null;
        if (c.typename === "RGBColor") return [Math.round(c.red), Math.round(c.green), Math.round(c.blue)];
        if (c.typename === "GrayColor") return { gray: Math.round(c.gray) };
        if (c.typename === "CMYKColor") return { cmyk: [Math.round(c.cyan), Math.round(c.magenta), Math.round(c.yellow), Math.round(c.black)] };
        if (c.typename === "SpotColor") return { spot: c.spot.name, tint: Math.round(c.tint) };
        return { kind: c.typename || String(c) };
    } catch (e) { return { kind: "unreadable" }; }
}

/** What the after-state row says about a live item: the observed properties only. */
function _mcpFxDetail(row, item) {
    try { var b = item.geometricBounds; row.bounds = [_mcpFxRound(b[0]), _mcpFxRound(b[1]), _mcpFxRound(b[2]), _mcpFxRound(b[3])]; }
    catch (eB) { row.bounds = null; }
    if (item.typename === "PathItem") {
        try {
            row.fill = item.filled ? _mcpFxColorValue(item.fillColor) : "none";
            row.stroke = item.stroked ? _mcpFxColorValue(item.strokeColor) : "none";
            if (item.stroked) row.strokeWidth = _mcpFxRound(item.strokeWidth);
            row.pointCount = item.pathPoints.length;
        } catch (eP) { row.unreadable = true; }
    } else if (item.typename === "TextFrame") {
        try {
            var text = String(item.contents);
            row.contents = text.length > 80 ? text.substring(0, 80) : text;
            if (text.length > 80) row.contentsTruncated = true;
        } catch (eT) { row.unreadable = true; }
    }
    try {
        if (item.hidden) row.hidden = true;
        if (item.locked) row.locked = true;
        if (Math.round(item.opacity) !== 100) row.opacity = _mcpFxRound(item.opacity);
    } catch (eO) { row.unreadable = true; }
    return row;
}

function _mcpFxId(item) {
    try {
        var match = /@mcp:id=([^\s@]+)/.exec(item.note || "");
        return match ? match[1] : null;
    } catch (e) { return null; }
}

/** Bounded snapshot of the active document: {available, doc, items:{uuid: {sig, type, name, id}}, refs, count, bounded}. */
function mcpEffectsSnapshot(budget, opts) {
    // The named fields are kept only when after-state rows were asked for (opts.fields);
    // otherwise an entry holds what Q6 held (audit 2026-11-17: disabled-path cost).
    var keepFields = !!(opts && opts.fields);
    var out = { available: false, items: {}, refs: {}, count: 0, bounded: false, unkeyed: 0 };
    var doc;
    try { doc = app.activeDocument; } catch (eD) { out.reason = "no active document"; return out; }
    try { out.doc = doc.name + "|" + (doc.saved ? 1 : 0) + "|" + doc.layers.length; out.docName = doc.name; } catch (eN) { out.doc = "?"; }
    out.available = true;
    // Document.pageItems counts items at every depth, as the walk does, so a
    // document over the budget is refused before it is walked.
    try {
        if (doc.pageItems.length > budget) { out.count = doc.pageItems.length; out.bounded = true; return out; }
    } catch (eC) { }
    function visit(collection) {
        for (var i = 0; i < collection.length && !out.bounded; i++) {
            var item = collection[i];
            out.count++;
            if (out.count > budget) { out.bounded = true; return; }
            var key = null;
            try { key = item.uuid; } catch (eU) { key = null; }
            if (!key) { out.unkeyed++; } else {
                var fields = _mcpFxFields(item);
                out.items[key] = { sig: _mcpFxJoin(fields), type: item.typename, name: item.name, id: _mcpFxId(item) };
                if (keepFields) out.items[key].f = fields;
                out.refs[key] = item;
            }
            if (item.typename === "GroupItem") visit(item.pageItems);
        }
    }
    function layer(l) {
        visit(l.pageItems);
        for (var s = 0; s < l.layers.length && !out.bounded; s++) layer(l.layers[s]);
    }
    try {
        for (var d = 0; d < doc.layers.length && !out.bounded; d++) layer(doc.layers[d]);
    } catch (eW) { out.available = false; out.reason = "walk failed: " + eW.message; }
    return out;
}

function _mcpFxEntry(uuid, entry) {
    var row = { uuid: uuid, type: entry.type, name: entry.name };
    if (entry.id) row.id = entry.id;
    return row;
}

/** Difference of two snapshots, or an untracked report naming why. opts.rows: after-state rows per kind (I3b). */
function mcpEffectsDiff(before, after, opts) {
    var report = { coverage: "untracked", observed: MCP_EFFECTS_PROPERTIES, notObserved: MCP_EFFECTS_NOT_OBSERVED };
    if (!before || !before.available || !after || !after.available) {
        report.reason = (before && before.reason) || (after && after.reason) || "snapshot unavailable";
        return report;
    }
    if (before.bounded || after.bounded) { report.reason = "more items than the snapshot budget"; return report; }
    if (before.doc !== after.doc && before.docName !== after.docName) {
        report.reason = "the active document changed during the script";
        return report;
    }
    var created = [], modified = [], deleted = [], key;
    for (key in after.items) {
        if (!after.items.hasOwnProperty(key)) continue;
        if (!before.items.hasOwnProperty(key)) created.push(_mcpFxEntry(key, after.items[key]));
        else if (before.items[key].sig !== after.items[key].sig) modified.push(_mcpFxEntry(key, after.items[key]));
    }
    for (key in before.items) {
        if (before.items.hasOwnProperty(key) && !after.items.hasOwnProperty(key)) deleted.push(_mcpFxEntry(key, before.items[key]));
    }
    report.coverage = "partial";
    report.counts = { created: created.length, modified: modified.length, deleted: deleted.length };
    report.created = created.slice(0, MCP_EFFECTS_LIST_CAP);
    report.modified = modified.slice(0, MCP_EFFECTS_LIST_CAP);
    report.deleted = deleted.slice(0, MCP_EFFECTS_LIST_CAP);
    if (created.length > MCP_EFFECTS_LIST_CAP || modified.length > MCP_EFFECTS_LIST_CAP || deleted.length > MCP_EFFECTS_LIST_CAP) {
        report.listsTruncatedAt = MCP_EFFECTS_LIST_CAP;
    }
    if (before.unkeyed || after.unkeyed) report.unkeyedItems = Math.max(before.unkeyed, after.unkeyed);
    var rows = opts && typeof opts.rows === "number" && opts.rows > 0 ? opts.rows : 0;
    if (rows) _mcpFxDescribe(report, before, after, rows, opts.issue);
    return report;
}

/** I3b after-state: describe the first `rows` items of each kind, without another walk. */
function _mcpFxDescribe(report, before, after, rows, issue) {
    var names = {}, key, i;
    for (key in after.items) {
        if (after.items.hasOwnProperty(key) && after.items[key].name) {
            var n = "n:" + after.items[key].name;
            names[n] = (names[n] || 0) + 1;
        }
    }
    function count(row) { if (row.name) row.nameCount = names["n:" + row.name] || 0; }
    // A surviving item with no mcp_id and no name unique in the document gets a session handle
    // from its live reference, so the row can be addressed (audit 2026-11-17, finding 3).
    // The handle library is injected with the script and evaluated inside executeScript, so
    // its functions are not globals here: the caller passes mcpIssueHandle in as `issue`.
    function reference(row, item) {
        if (row.id || (row.name && row.nameCount === 1) || !item || typeof issue !== "function") return;
        try {
            var issued = issue(item);
            if (issued && issued.ok) { row.handle = issued.record.handle; row.handleExpiresAt = issued.record.expiresAt; }
        } catch (eH) { }
    }
    for (i = 0; i < Math.min(rows, report.created.length); i++) {
        var made = report.created[i], madeRef = after.refs[made.uuid];
        if (madeRef) _mcpFxDetail(made, madeRef);
        count(made);
        reference(made, madeRef);
    }
    for (i = 0; i < Math.min(rows, report.modified.length); i++) {
        var changed = report.modified[i], changedRef = after.refs[changed.uuid];
        if (changedRef) _mcpFxDetail(changed, changedRef);
        changed.changed = _mcpFxChanged((before.items[changed.uuid] || {}).f, (after.items[changed.uuid] || {}).f);
        count(changed);
        reference(changed, changedRef);
    }
    for (i = 0; i < Math.min(rows, report.deleted.length); i++) {
        // From the first snapshot, recorded while the item existed; the removed object is not read.
        var gone = report.deleted[i], recorded = (before.items[gone.uuid] || {}).f || {};
        if (recorded.rawBounds) {
            gone.bounds = [_mcpFxRound(recorded.rawBounds[0]), _mcpFxRound(recorded.rawBounds[1]),
                           _mcpFxRound(recorded.rawBounds[2]), _mcpFxRound(recorded.rawBounds[3])];
        }
        gone.source = "before";
    }
    report.rowsDescribed = rows;
    report.nameScope = "document";
    try {
        var doc = app.activeDocument, boards = [];
        for (i = 0; i < doc.artboards.length; i++) {
            var r = doc.artboards[i].artboardRect;
            boards.push([_mcpFxRound(r[0]), _mcpFxRound(r[1]), _mcpFxRound(r[2]), _mcpFxRound(r[3])]);
        }
        report.artboards = boards;
    } catch (eA) { report.artboards = null; }
}

/**
 * Tag the created items of a difference with @mcp:id, up to cap. Items that
 * already carry an ID keep it; locked items, items whose note cannot be
 * written and empty groups are skipped. Each tagged entry gains its id.
 */
function mcpEffectsTag(after, report, cap) {
    var out = { tagged: 0, skipped: 0, capHit: false };
    if (!report || report.coverage !== "partial" || !after || !after.refs) return out;
    var stamp = new Date().getTime(), base = Math.floor(Math.random() * 10000), seq = 0;
    for (var i = 0; i < report.created.length; i++) {
        var entry = report.created[i];
        if (entry.id) continue;
        if (out.tagged >= cap) { out.capHit = true; break; }
        var item = after.refs[entry.uuid];
        try {
            if (!item || item.locked || (item.typename === "GroupItem" && item.pageItems.length === 0)) { out.skipped++; continue; }
            var id = "mcp_" + stamp + "_" + (base + seq++);
            var note = (item.note || "").replace(/@mcp:id=[^\s@]+\s*/g, "");
            item.note = "@mcp:id=" + id + (note ? " " + note : "");
            entry.id = id;
            out.tagged++;
        } catch (eT) { out.skipped++; }
    }
    return out;
}

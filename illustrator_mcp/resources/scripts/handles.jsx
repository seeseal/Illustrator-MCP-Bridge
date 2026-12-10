/**
 * Read the document-session token out of an mcpDocBind() result.
 *
 * doc_session.jsx returns the token as `token`. This module previously read
 * `binding.documentToken`, which is always undefined — so mcpIssueHandle
 * always failed with "A document token is required" and NO handle could ever
 * be issued. Nothing caught it because the JSX harness exercises the two
 * modules separately, never together against a live document.
 *
 * `documentToken` is still accepted so an explicitly-passed token keeps
 * working.
 *
 * @param {Object} binding - result of mcpDocBind()
 * @returns {string|null}
 */
function _mcpBindingToken(binding) {
    if (!binding) return null;
    return binding.token || binding.documentToken || null;
}

/**
 * handles.jsx — Ephemeral identity for untagged Illustrator artwork (T18).
 *
 * Handles live only in the persistent ExtendScript engine. They never write
 * item.note or item.name. Resolution requires the same live document and the
 * exact retained DOM object to appear in a fresh document scan; type, bounds,
 * name, and index are evidence only and are never used as substitute identity.
 *
 * @version 1.1.0
 */

var MCP_HANDLE_VERSION = "1.1.0";
var MCP_HANDLE_RETENTION_MS = 5 * 60 * 1000;
var MCP_HANDLE_MAX_RECORDS = 500;

function _mcpHandleOwn(obj, key) {
    return Object.prototype.hasOwnProperty.call(obj, key);
}

function _mcpHandleStore() {
    var root = $.global;
    if (!root.__mcpHandleStore) {
        root.__mcpHandleStore = {
            version: MCP_HANDLE_VERSION,
            epoch: "he_" + new Date().getTime() + "_" + Math.floor(Math.random() * 1000000000),
            counter: 0,
            records: {},
            order: []
        };
    }
    return root.__mcpHandleStore;
}

function _mcpHandlePublic(record) {
    if (!record) return null;
    return {
        handle: record.handle,
        documentToken: record.documentToken,
        sessionEpoch: record.sessionEpoch,
        issuedAt: record.issuedAt,
        expiresAt: record.expiresAt,
        itemType: record.itemType,
        itemName: record.itemName,
        bounds: record.bounds,
        status: record.status || "live"
    };
}

function _mcpHandlePrune() {
    var store = _mcpHandleStore();
    var now = new Date().getTime();
    var kept = [];
    var i;
    for (i = 0; i < store.order.length; i++) {
        var key = store.order[i];
        var record = store.records[key];
        if (!record || record.expiresAt <= now || record.status === "invalid") {
            delete store.records[key];
        } else {
            kept.push(key);
        }
    }
    while (kept.length > MCP_HANDLE_MAX_RECORDS) {
        delete store.records[kept.shift()];
    }
    store.order = kept;
}

function _mcpHandleBounds(item) {
    try {
        var b = item.visibleBounds;
        return [b[0], b[1], b[2], b[3]];
    } catch (e) { return null; }
}

/**
 * Whether a retained record still refers to exactly this live item.
 *
 * A record keeps the DOM object. Once that object has been removed, even
 * comparing it throws "Object is invalid" (measured on Illustrator 30.8.2:
 * observe, remove an observed item by raw script, observe again). Such a
 * record is marked invalid so the next prune drops it.
 */
function _mcpHandleRecordIs(record, item) {
    try { return record.item === item; }
    catch (e) { record.status = "invalid"; return false; }
}

function mcpIssueHandle(item, documentToken) {
    if (!item) return { ok: false, status: "invalid", message: "Cannot issue a handle for an empty item" };
    // The item itself must be alive, or every comparison below would throw
    // and wrongly condemn the retained records.
    try { var liveType = item.typename; if (!liveType) throw new Error("no typename"); }
    catch (deadItem) { return { ok: false, status: "invalid", message: "Cannot issue a handle for removed artwork" }; }
    _mcpHandlePrune();
    var store = _mcpHandleStore();
    var binding = null;
    if (!documentToken && typeof mcpDocBind === "function") {
        try { binding = mcpDocBind({ label: "handle" }); documentToken = _mcpBindingToken(binding); }
        catch (e) { return { ok: false, status: "no_document", message: e.message || String(e) }; }
    }
    if (!documentToken) {
        return { ok: false, status: "no_document_token", message: "A document token is required" };
    }
    var now = new Date().getTime();
    var i;
    for (i = 0; i < store.order.length; i++) {
        var existing = store.records[store.order[i]];
        if (existing && existing.documentToken === documentToken && _mcpHandleRecordIs(existing, item)) {
            existing.expiresAt = now + MCP_HANDLE_RETENTION_MS;
            existing.bounds = _mcpHandleBounds(item);
            return { ok: true, status: "live", record: _mcpHandlePublic(existing) };
        }
    }
    store.counter++;
    var handle = "mcp_h_" + store.epoch + "_" + store.counter + "_" + Math.floor(Math.random() * 1000000000);
    var runtime = (typeof mcpRuntimeState === "function") ? mcpRuntimeState() : null;
    var record = {
        handle: handle,
        documentToken: documentToken,
        sessionEpoch: runtime && runtime.sessionEpoch ? runtime.sessionEpoch : store.epoch,
        issuedAt: now,
        expiresAt: now + MCP_HANDLE_RETENTION_MS,
        item: item,
        itemType: item.typename || "PageItem",
        itemName: item.name || "",
        bounds: _mcpHandleBounds(item),
        status: "live"
    };
    store.records[handle] = record;
    store.order.push(handle);
    _mcpHandlePrune();
    return { ok: true, status: "live", record: _mcpHandlePublic(record) };
}

function mcpIssueHandles(items, documentToken) {
    var out = [];
    for (var i = 0; i < items.length; i++) out.push(mcpIssueHandle(items[i], documentToken));
    return out;
}

function mcpResolveHandle(handle, doc, opts) {
    return _mcpResolveHandle(handle, doc, opts, null);
}

/** Explicit token-scoped resolution for structured cross-document operations.
 * Does not activate anything; ordinary selectors retain their active guard.
 */
function mcpResolveHandleInDocument(handle, documentToken, opts) {
    if (typeof documentToken !== "string" || !documentToken) {
        return {ok: false, status: "document_mismatch", message: "An explicit document token is required"};
    }
    return _mcpResolveHandle(handle, null, opts, documentToken);
}

function _mcpResolveHandle(handle, doc, opts, documentToken) {
    _mcpHandlePrune();
    var store = _mcpHandleStore();
    if (typeof handle !== "string" || handle.indexOf("mcp_h_") !== 0 || !_mcpHandleOwn(store.records, handle)) {
        return { ok: false, status: "unknown", message: "Unknown or expired artwork handle" };
    }
    var record = store.records[handle];
    if (documentToken && record.documentToken !== documentToken) {
        return {ok: false, status: "document_mismatch", message: "Handle belongs to a different document"};
    }
    if (typeof mcpDocValidate !== "function") {
        return { ok: false, status: "unavailable", message: "Document-session validation is unavailable" };
    }
    var validated = mcpDocValidate(record.documentToken, { requireActive: !documentToken });
    if (!validated.ok) {
        // A focus change does not delete the source object or its identity.
        if (validated.status !== "not_active") record.status = "invalid";
        return { ok: false, status: "stale", message: "Handle document is no longer current: " + validated.status };
    }
    var boundDocument;
    try { boundDocument = mcpDocReadReference(record.documentToken); }
    catch (documentError) {
        record.status = "invalid";
        return {ok: false, status: "stale", message: String(documentError)};
    }
    if (doc && doc !== boundDocument) {
        return {ok: false, status: "document_mismatch", message: "Explicit document differs from handle binding"};
    }
    doc = boundDocument;

    // Walk LAYERS, not doc.pageItems: the document-level collection is not
    // refreshed within a script run (Illustrator 30.7.0 — see
    // docs/HOST_PERSISTENCE_FINDINGS.md), so a handle to artwork created
    // earlier in the same call would resolve as stale.
    //
    // Requiring the item to be FOUND in the live tree is also what catches a
    // zombie: after app.undo() a stashed reference still reports its typename
    // and reads without throwing, but it is no longer in the document. A
    // check that only read properties off the reference would happily hand
    // back deleted artwork.
    var scan = opts && opts.scan;
    if (scan && scan.limit && scan.visited >= scan.limit) return {ok:false, status:"incomplete"};
    var located = mcpFindItemByRef(doc, record.item, {limit:scan && scan.limit ? scan.limit-scan.visited : 0});
    if (scan) scan.visited += located.scanned;
    if (located.truncated) return {ok:false, status:"incomplete"};
    if (!located.item) {
        record.status = "invalid";
        return {
            ok: false,
            status: located.matches > 1 ? "ambiguous" : "stale",
            message: "The exact artwork object can no longer be resolved",
            matches: located.matches
        };
    }
    var current = located.item;
    if ((current.typename || "PageItem") !== record.itemType) {
        record.status = "invalid";
        return { ok: false, status: "stale", message: "Artwork type changed for handle" };
    }
    record.expiresAt = new Date().getTime() + MCP_HANDLE_RETENTION_MS;
    record.bounds = _mcpHandleBounds(current);
    return { ok: true, status: "live", item: current, record: _mcpHandlePublic(record) };
}

/** Resolve many handles of ONE document in a single walk of that document.
 *
 * Resolving handles one at a time walks the whole document once per handle, so the cost is
 * handles x items. Measured on Illustrator 30.8.2 (2026-12-04, docs/evidence): one walk of a
 * 201-item document took 25.6 s while that document was not the active one, and a 100-handle
 * copy spent 304 s resolving until its handles expired. One walk also removes the visit cap
 * that 100 handles x 201 items already exceeded.
 *
 * Same rules as single resolution: the exact retained object must be found once in the live
 * tree, with its recorded type. Nothing is activated here; the caller decides which document
 * is active (the walk is fast only in the active one).
 *
 * opts.limit     most items to visit (0 or absent: all)
 * opts.deadline  epoch ms; the walk stops once it has passed (checked every 25 items)
 *
 * Returns {ok, status, results, scanned}. results[i] is {ok, status, item?, record?, message?}
 * for handles[i]. ok is true only when every handle resolved. status is "live", or the reason
 * the whole call could not answer ("document_mismatch", "unavailable", "stale", "incomplete",
 * "timeout"), or "unresolved" when the walk finished and some handles did not resolve. Handles
 * are marked invalid only on a completed walk that did not find them.
 */
function mcpResolveHandlesInDocument(handles, documentToken, opts) {
    opts = opts || {};
    var results = [], pending = [], i;
    function all(status, message) {
        for (var n = 0; n < handles.length; n++) {
            if (!results[n]) results[n] = {ok: false, status: status, message: message || null};
        }
        return {ok: false, status: status, message: message || null, results: results, scanned: 0};
    }
    if (typeof documentToken !== "string" || !documentToken) return all("document_mismatch", "An explicit document token is required");
    _mcpHandlePrune();
    var store = _mcpHandleStore();
    for (i = 0; i < handles.length; i++) {
        var handle = handles[i];
        if (typeof handle !== "string" || handle.indexOf("mcp_h_") !== 0 || !_mcpHandleOwn(store.records, handle)) {
            results[i] = {ok: false, status: "unknown", message: "Unknown or expired artwork handle"};
        } else if (store.records[handle].documentToken !== documentToken) {
            results[i] = {ok: false, status: "document_mismatch", message: "Handle belongs to a different document"};
        } else {
            pending.push({index: i, record: store.records[handle], matches: 0, found: null});
        }
    }
    if (typeof mcpDocValidate !== "function") return all("unavailable", "Document-session validation is unavailable");
    var validated = mcpDocValidate(documentToken, {requireActive: false});
    if (!validated.ok) return all("stale", "Handle document is no longer current: " + validated.status);
    var doc;
    try { doc = mcpDocReadReference(documentToken); }
    catch (documentError) { return all("stale", String(documentError)); }

    var timedOut = false, seen = 0;
    var walk = pending.length ? mcpWalkPageItems(doc, function (item) {
        if (opts.deadline && (++seen % 25) === 0 && new Date().getTime() > opts.deadline) { timedOut = true; return true; }
        for (var p = 0; p < pending.length; p++) {
            try { if (item === pending[p].record.item) { pending[p].matches++; if (!pending[p].found) pending[p].found = item; } }
            catch (deadRecord) { }
        }
        return false;
    }, {limit: opts.limit || 0}) : {visited: 0, truncated: false};
    if (timedOut || walk.truncated) {
        var early = all(timedOut ? "timeout" : "incomplete",
            timedOut ? "The document walk passed its deadline" : "The document walk reached its item limit");
        early.scanned = walk.visited;
        return early;
    }
    var now = new Date().getTime(), ok = true;
    for (i = 0; i < pending.length; i++) {
        var entry = pending[i], record = entry.record;
        if (entry.matches !== 1) {
            record.status = "invalid";
            results[entry.index] = {ok: false, status: entry.matches > 1 ? "ambiguous" : "stale",
                message: "The exact artwork object can no longer be resolved", matches: entry.matches};
        } else if ((entry.found.typename || "PageItem") !== record.itemType) {
            record.status = "invalid";
            results[entry.index] = {ok: false, status: "stale", message: "Artwork type changed for handle"};
        } else {
            record.expiresAt = now + MCP_HANDLE_RETENTION_MS;
            record.bounds = _mcpHandleBounds(entry.found);
            results[entry.index] = {ok: true, status: "live", item: entry.found, record: _mcpHandlePublic(record)};
        }
    }
    for (i = 0; i < handles.length; i++) if (!results[i].ok) ok = false;
    return {ok: ok, status: ok ? "live" : "unresolved", results: results, scanned: walk.visited};
}

function mcpHandleStatus(handle) {
    var resolved = mcpResolveHandle(handle, null);
    return {
        ok: resolved.ok,
        status: resolved.status,
        message: resolved.message || null,
        record: resolved.record || null
    };
}

function mcpHandleInvalidateAll(reason) {
    var store = _mcpHandleStore();
    var count = store.order.length;
    store.records = {};
    store.order = [];
    store.epoch = "he_" + new Date().getTime() + "_" + Math.floor(Math.random() * 1000000000);
    store.counter = 0;
    return { ok: true, invalidated: count, reason: reason || "reset", epoch: store.epoch };
}

function mcpHandleState() {
    _mcpHandlePrune();
    var store = _mcpHandleStore();
    return { version: store.version, epoch: store.epoch, retained: store.order.length, maxRecords: MCP_HANDLE_MAX_RECORDS };
}

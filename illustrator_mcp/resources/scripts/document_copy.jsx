/* Explicit cross-document copy. Destination must already be active, and is active again when
 * this returns. Owned clones are registered immediately; no menu commands.
 *
 * Source windows (measured 2026-12-04 on Illustrator 30.8.2, docs/evidence): reading a document
 * that is not the active one is slow enough to make this route unusable. One walk of a 201-item
 * source took 25.6 s while it was inactive and 4 ms while it was active, and the route used to
 * walk the source once per handle. Everything that reads the source therefore happens while the
 * source is the active document, in two short windows inside this one evaluation:
 *
 *   1. preflight: resolve every handle in ONE walk, read bounds and notes, check overlap;
 *   2. after the copies: check that the sources are unchanged.
 *
 * Each window snapshots the destination's context first and returns to the destination
 * afterwards, the pattern transient_observation.jsx uses. A destination that cannot be made
 * active again fails the call; any other difference (active layer, artboard, selection, saved
 * state) is reported in result.activation and does not fail a correct copy.
 *
 * Time limits. A running evaluation cannot be cancelled, so the call bounds itself. Both limits
 * count from the start of the call, and the caller sets them so they do not overlap: the
 * preflight may use the first third of the wait, the duplicate loop runs until two thirds, and
 * the last third is left for the final source window and the reply.
 *   - preflight_ms: the preflight must finish within it, else COPY_PREFLIGHT_TIMEOUT and nothing
 *     is copied. Handles are renewed only when they resolve, so this also keeps a long
 *     preflight from outliving them.
 *   - budget_ms: the duplicate loop stops before the next item once it has passed, commits what
 *     it copied and returns the handles it did not attempt in remainingHandles. With
 *     preflight_ms below it, the loop always has at least the difference, and whatever the
 *     preflight did not use as well. The first item is always attempted. One native duplicate()
 *     cannot be interrupted, so a single very heavy item can still overrun.
 *
 * Continuation: remainingHandles is exactly the handles from the first one not attempted; every
 * handle before it has a verified, committed copy. On any failure the owned copies are removed
 * and nothing is listed as remaining, because the whole request is unfinished. A request that
 * repeats a finished copy is refused with COPY_ALREADY_DONE (see the ledger below) unless
 * allow_repeat is true.
 */
function mcpCopyArtwork(options) {
    // Bounded by the overlap check below, which compares every pair of sources.
    var MCP_COPY_MAX_HANDLES = 200;
    // Most items one walk may visit; the deadline is what normally stops a long walk.
    var MCP_COPY_WALK_LIMIT = 100000;
    var result = {success: false, copies: [], records: [], cleanup: null,
        sourceDocumentToken: options.source_document_token,
        destinationDocumentToken: options.destination_document_token,
        allocationUncertain: false, phase: "preflight", stopped: null, remainingHandles: [], alreadyCopied: [],
        activation: {windows: 0, status: "not_needed", differences: [], notCompared: []}};
    var scope = null, sources = [], original = [], source = null, destination = null, layer;
    var started = new Date().getTime(), duplicateMs = 0, slowestMs = 0, preflightMs = 0, sourceWindowMs = 0;
    function limit(value, fallback) { return typeof value === "number" && isFinite(value) ? value : fallback; }
    var budgetMs = limit(options.budget_ms, 20000), preflightBudgetMs = limit(options.preflight_ms, 10000);
    function bounds(item) {
        var b = item.geometricBounds;
        var out = [b[0], b[1], b[2], b[3]];
        for (var n = 0; n < 4; n++) if (typeof out[n] !== "number" || !isFinite(out[n])) throw new Error("Unreadable bounds");
        return out;
    }
    function rect(doc, index) {
        if (index < 0 || index % 1 !== 0 || index >= doc.artboards.length) throw new Error("Invalid artboard index");
        var r = doc.artboards[index].artboardRect;
        for (var n = 0; n < 4; n++) if (typeof r[n] !== "number" || !isFinite(r[n])) throw new Error("Invalid artboard bounds");
        return r;
    }
    function sameBounds(a, b) {
        for (var n = 0; n < 4; n++) if (Math.abs(a[n] - b[n]) > 0.05) return false;
        return true;
    }
    function stripCopiedIds(root) {
        var queue = [root], seen = [], reads = 0;
        while (queue.length) {
            if (++reads > 20000 || seen.length >= 2000) throw new Error("Copied subtree exceeds identity-cleanup budget");
            var item = queue.pop(), duplicate = false;
            for (var s = 0; s < seen.length; s++) {
                if (++reads > 20000) throw new Error("Copied subtree exceeds identity-cleanup budget");
                if (seen[s] === item) { duplicate = true; break; }
            }
            if (duplicate) continue;
            seen.push(item);
            var ancestor = item;
            for (var d = 0; ancestor !== root; d++) {
                if (!ancestor || d >= 256) throw new Error("Copied child is not owned by clone");
                ancestor = ancestor.parent;
            }
            item.note = (item.note || "").replace(/@mcp:id=[^\s@]+/g, "");
            // Inner conditional parenthesised: ExtendScript reads a ? b : c ? d : e as
            // (a ? b : c) ? d : e, which returned a group's pathItems (2026-11-18).
            var children = item.typename === "GroupItem" ? item.pageItems :
                (item.typename === "CompoundPathItem" ? item.pathItems : null);
            if (children) for (var c = 0; c < children.length; c++) {
                if (++reads > 20000) throw new Error("Copied subtree exceeds identity-cleanup budget");
                queue.push(children[c]);
            }
        }
        return seen.length;
    }
    /* The selection as a list, or null when it cannot be compared (unreadable, or more than
     * 2000 items). Comparing it is a courtesy to the caller; it never fails a copy. */
    function selectionOf(doc) {
        try {
            var selected = doc.selection;
            if (selected === null || typeof selected === "undefined") return [];
            if (typeof selected.length !== "number" || selected.length > 2000) return null;
            var out = [];
            for (var i = 0; i < selected.length; i++) out.push(selected[i]);
            return out;
        } catch (unreadable) { return null; }
    }
    function notCompared(what) {
        for (var n = 0; n < result.activation.notCompared.length; n++) if (result.activation.notCompared[n] === what) return;
        result.activation.notCompared.push(what);
    }
    /* Run fn while the source is the active document, then return to the destination. */
    function withSourceActive(phase, fn) {
        var opened = new Date().getTime(), failure = null, value, differences = [];
        var snapshot = {layer: destination.activeLayer, board: destination.artboards.getActiveArtboardIndex(),
            saved: destination.saved, selection: selectionOf(destination)};
        result.phase = phase;
        result.activation.windows++;
        try {
            if (app.activeDocument !== source) source.activate();
            if (app.activeDocument !== source) throw new Error("Source activation could not be verified");
            value = fn();
        } catch (windowError) { failure = windowError; }
        try {
            if (app.activeDocument !== destination) destination.activate();
            if (app.activeDocument !== destination) differences.push("active_document_changed");
            else {
                if (destination.activeLayer !== snapshot.layer) differences.push("active_layer_changed");
                if (destination.artboards.getActiveArtboardIndex() !== snapshot.board) differences.push("active_artboard_changed");
                if (destination.saved !== snapshot.saved) differences.push("document_saved_state_changed");
                var current = snapshot.selection === null ? null : selectionOf(destination);
                if (current === null) notCompared("selection");
                else if (current.length !== snapshot.selection.length) differences.push("selection_changed");
                else for (var s = 0; s < current.length; s++) {
                    if (current[s] !== snapshot.selection[s]) { differences.push("selection_changed"); break; }
                }
            }
        } catch (restoreError) { differences.push("active_document_changed"); result.activation.error = String(restoreError); }
        for (var d = 0; d < differences.length; d++) result.activation.differences.push(phase + ":" + differences[d]);
        result.activation.status = result.activation.differences.length ? "partial" : "restored";
        sourceWindowMs += new Date().getTime() - opened;
        if (failure) throw failure;
        // Everything after a window assumes the destination is active again.
        for (var c = 0; c < differences.length; c++) {
            if (differences[c] === "active_document_changed") throw new Error("Destination could not be made active again after reading the source");
        }
        return value;
    }
    function preflightDeadlinePassed() { return new Date().getTime() - started > preflightBudgetMs; }
    function preflightTimeout(where) {
        return new Error("COPY_PREFLIGHT_TIMEOUT: " + where + " did not finish within " + preflightBudgetMs + " ms; nothing was copied");
    }
    // What this Illustrator session has already copied where: lives with the host, so it also
    // knows about a copy whose reply never reached the caller. An entry holds the source item
    // itself and the copy's MCP id, never a handle: handles expire five minutes after their last
    // use, and a record keyed on them stopped refusing repeats when they did (review of
    // 2026-12-05). The source is matched by object identity, the copy is found by its id.
    if (!$.global.__mcpCopyLedgerV2) $.global.__mcpCopyLedgerV2 = {entries: []};
    var book = $.global.__mcpCopyLedgerV2;
    var placement = [options.source_document_token, options.destination_document_token,
        options.source_artboard_index, options.destination_artboard_index,
        options.offset ? options.offset[0] : "", options.offset ? options.offset[1] : ""].join("|");
    /* The latest entry for this source item and placement, or -1. A dead reference never matches. */
    function ledgerIndex(item) {
        for (var e = book.entries.length - 1; e >= 0; e--) {
            if (book.entries[e].placement !== placement) continue;
            try { if (book.entries[e].sourceItem === item) return e; } catch (deadReference) { }
        }
        return -1;
    }
    try {
        if (options.source_document_token === options.destination_document_token) throw new Error("Source and destination must differ");
        if (!options.handles || !options.handles.length || options.handles.length > MCP_COPY_MAX_HANDLES || options.ids.length !== options.handles.length) throw new Error("Invalid copy request");
        source = mcpDocReadReference(options.source_document_token);
        destination = mcpDocReadReference(options.destination_document_token);
        if (destination !== app.activeDocument) throw new Error("Destination document must already be active");
        layer = destination.activeLayer;
        if (!layer || layer.locked || !layer.visible) throw new Error("Destination active layer must be visible and unlocked");
        var to = rect(destination, options.destination_artboard_index);
        var deadline = started + preflightBudgetMs;

        // Window 1: everything the preflight reads from the source, in one walk.
        var from = withSourceActive("source_preflight", function () {
            var sourceRect = rect(source, options.source_artboard_index);
            var batch = mcpResolveHandlesInDocument(options.handles, options.source_document_token,
                {limit: MCP_COPY_WALK_LIMIT, deadline: deadline});
            if (batch.status === "timeout") throw preflightTimeout("Resolving " + options.handles.length + " source handle(s)");
            if (batch.status === "incomplete") throw new Error("Source document has more than " + MCP_COPY_WALK_LIMIT + " items; handles cannot be resolved");
            for (var i = 0; i < options.handles.length; i++) {
                var resolved = batch.results[i];
                if (!resolved.ok) throw new Error("Source handle unavailable: " + resolved.status);
                sources.push(resolved.item);
                original.push({bounds: bounds(resolved.item), note: resolved.item.note});
            }
            // Reject duplicate roots and parent/child overlap before allocating.
            for (var a = 0; a < sources.length; a++) {
                if (preflightDeadlinePassed()) throw preflightTimeout("Checking the source handles for overlap");
                var parent = sources[a];
                for (var depth = 0; parent !== source; depth++) {
                    if (!parent || depth >= 256) throw new Error("Source ancestry unavailable");
                    for (var b = 0; b < sources.length; b++) if (a !== b && parent === sources[b]) throw new Error("Overlapping source handles");
                    parent = parent.parent;
                }
            }
            return sourceRect;
        });
        result.phase = "preflight";
        var dx = to[0] - from[0] + options.offset[0], dy = to[1] - from[1] - options.offset[1];
        if (!isFinite(dx) || !isFinite(dy)) throw new Error("Invalid copy offset");

        // Refuse a repeat before allocating: a handle already copied to this destination with
        // this placement, whose copy is still where it was put. That is what a retry looks like
        // (the whole request resent after a partial result, or after a timeout whose copy did
        // finish), and it would stack an identical item on the first. A copy that was moved or
        // deleted, or allow_repeat, lifts the refusal. The copies are looked up by their MCP id
        // in one walk of the destination.
        if (options.allow_repeat !== true) {
            var priors = [], wanted = {};
            for (var r = 0; r < sources.length; r++) {
                var known = ledgerIndex(sources[r]);
                if (known < 0) continue;
                priors.push({sourceHandle: options.handles[r], entry: book.entries[known]});
                wanted[book.entries[known].id] = [];
            }
            if (priors.length) {
                var timedOut = false, seen = 0;
                var found = mcpWalkPageItems(destination, function (item) {
                    if ((++seen % 25) === 0 && new Date().getTime() > deadline) { timedOut = true; return true; }
                    var note = null;
                    try { note = item.note; } catch (noNote) { return false; }
                    var id = note ? extractMcpId(note) : null;
                    if (id && Object.prototype.hasOwnProperty.call(wanted, id)) wanted[id].push(item);
                    return false;
                }, {limit: MCP_COPY_WALK_LIMIT});
                if (timedOut) throw preflightTimeout("Checking for copies already made");
                if (found.truncated) throw new Error("Destination document has more than " + MCP_COPY_WALK_LIMIT + " items; earlier copies cannot be checked");
                for (var q = 0; q < priors.length; q++) {
                    var still = false, candidates = wanted[priors[q].entry.id];
                    for (var c = 0; c < candidates.length && !still; c++) {
                        try { still = sameBounds(bounds(candidates[c]), priors[q].entry.bounds); }
                        catch (unreadable) { still = false; }
                    }
                    if (still) result.alreadyCopied.push({sourceHandle: priors[q].sourceHandle, id: priors[q].entry.id});
                }
            }
            if (result.alreadyCopied.length) throw new Error("COPY_ALREADY_DONE: " + result.alreadyCopied.length +
                " of " + options.handles.length + " source handle(s) were already copied to this destination with this placement");
        }
        if (preflightDeadlinePassed()) throw preflightTimeout("The preflight");
        preflightMs = new Date().getTime() - started;

        scope = mcpOwnBegin("cross_document_copy");
        result.phase = "duplicate";
        for (var j = 0; j < sources.length; j++) {
            if (j > 0 && new Date().getTime() - started > budgetMs) {
                result.stopped = "time_budget";
                result.remainingHandles = options.handles.slice(j);
                break;
            }
            var clone, originalItem = sources[j], duplicateStarted = new Date().getTime();
            result.phase = "duplicate";
            try { clone = mcpOwnAllocate(scope, originalItem.duplicate(layer, ElementPlacement.PLACEATEND), "cross_document_copy"); }
            catch (allocationError) { result.allocationUncertain = true; throw allocationError; }
            var tookMs = new Date().getTime() - duplicateStarted;
            duplicateMs += tookMs;
            if (tookMs > slowestMs) slowestMs = tookMs;
            if (!clone) { result.allocationUncertain = true; throw new Error("Duplicate returned no object"); }
            if (clone.parent !== layer) throw new Error("Copy destination verification failed");
            result.phase = "identity";
            var nodes = stripCopiedIds(clone);
            setMcpId(clone, options.ids[j]);
            mcpOwnIdentify(scope, clone, options.ids[j]);
            var before = bounds(clone), expected = original[j].bounds;
            result.phase = "placement";
            clone.translate(expected[0] + dx - before[0], expected[1] + dy - before[1]);
            var after = bounds(clone);
            if (!sameBounds(after, [expected[0]+dx, expected[1]+dy, expected[2]+dx, expected[3]+dy])) throw new Error("Copied bounds do not match requested placement");
            result.copies.push({sourceHandle: options.handles[j], id: options.ids[j], bounds: after, subtreeNodes: nodes, item: clone});
        }

        // Window 2: the sources that were copied are as they were.
        withSourceActive("source_verification", function () {
            for (var v = 0; v < result.copies.length; v++) {
                if (!sameBounds(bounds(sources[v]), original[v].bounds) || sources[v].note !== original[v].note) throw new Error("Source changed during copy");
            }
        });
        result.phase = "verification";
        for (var h = 0; h < result.copies.length; h++) {
            var issued = mcpIssueHandle(result.copies[h].item, options.destination_document_token);
            if (!issued.ok) throw new Error("Copied handle issuance failed: " + issued.status);
            result.copies[h].handle = issued.record;
        }
        if (app.activeDocument !== destination) throw new Error("Active document changed during copy");
        mcpOwnCommit(scope);
        result.success = true;
        result.phase = "complete";
        for (var w = 0; w < result.copies.length; w++) {
            var earlier = ledgerIndex(sources[w]);
            if (earlier >= 0) book.entries.splice(earlier, 1);
            book.entries.push({placement: placement, sourceItem: sources[w], id: result.copies[w].id, bounds: result.copies[w].bounds});
        }
        while (book.entries.length > 2000) book.entries.shift();
    } catch (error) {
        result.error = String(error);
        // Cleanup removes copies from the destination; it must be the active document for that.
        try { if (destination && app.activeDocument !== destination) destination.activate(); } catch (refocusError) { }
        if (scope) result.cleanup = mcpOwnCleanup(scope);
    }
    try { result.activation.destinationActive = !!destination && app.activeDocument === destination; }
    catch (activeError) { result.activation.destinationActive = false; }
    if (scope) result.records = mcpOwnRecords(scope);
    for (var k = 0; k < result.copies.length; k++) delete result.copies[k].item;
    if (!result.success) { result.copies = []; result.stopped = null; result.remainingHandles = []; }
    // Measured, so the cost of this route is known from use rather than assumed.
    result.copyTiming = {elapsedMs: new Date().getTime() - started, preflightMs: preflightMs,
        sourceWindowMs: sourceWindowMs, duplicateMs: duplicateMs, slowestDuplicateMs: slowestMs,
        budgetMs: budgetMs, preflightBudgetMs: preflightBudgetMs};
    return result;
}

/* One evaluation owns activation, target-local guarding and outer restoration. */
function mcpTransientObservation(options, capture) {
    var report = {ok: true, observationId: options.observationId,
        targetDocumentToken: options.targetToken, outerDocumentToken: options.outerToken,
        begin: null, preservation: {status: "unavailable"},
        restoration: {status: "not_requested"}, capture: null, phase: "preflight"};
    var outer = null, snapshot = null, attempted = false, guardStarted = false;
    function selection(doc) {
        var selected = doc.selection;
        if (selected === null) return [];
        if (!selected || typeof selected.length !== "number" || selected.length > 2000) throw new Error("Outer selection unavailable or exceeds 2000 items");
        var out = [];
        for (var i = 0; i < selected.length; i++) out.push(selected[i]);
        return out;
    }
    try {
        outer = mcpDocReadReference(options.outerToken);
        if (app.activeDocument !== outer) throw new Error("Outer document is not active");
        var target = mcpDocReadReference(options.targetToken);
        snapshot = {layer: outer.activeLayer, board: outer.artboards.getActiveArtboardIndex(),
            saved: outer.saved, selection: selection(outer)};
        if (!snapshot.layer || typeof snapshot.saved !== "boolean" || typeof snapshot.board !== "number") throw new Error("Outer context snapshot is incomplete");
        report.phase = "activation";
        attempted = true;
        if (target !== outer) target.activate();
        if (app.activeDocument !== target) throw new Error("Target activation could not be verified");
        report.phase = "target_begin";
        guardStarted = true;
        report.begin = mcpObservationBegin(options.observationId, options.maxItems,
            options.clipBox, options.exactVisibleCount, options.clipSpace, options.includeMap === true);
        if (!report.begin.ok) throw new Error("Target observation guard could not start");
        report.phase = "capture";
        report.capture = capture();
    } catch (error) {
        report.error = String(error);
    } finally {
        // The target guard must run before restoring the original document.
        if (guardStarted) {
            try { report.preservation = mcpObservationEnd(options.observationId); }
            catch (guardError) { report.preservation = {status: "unavailable", error: String(guardError)}; }
        }
        if (attempted) {
            report.restoration = {status: "partial", differences: []};
            try {
                if (app.activeDocument !== outer) outer.activate();
                var differences = report.restoration.differences;
                if (app.activeDocument !== outer) differences.push("active_document_changed");
                if (outer.activeLayer !== snapshot.layer) differences.push("active_layer_changed");
                if (outer.artboards.getActiveArtboardIndex() !== snapshot.board) differences.push("active_artboard_changed");
                if (outer.saved !== snapshot.saved) differences.push("document_saved_state_changed");
                var current = selection(outer);
                if (current.length !== snapshot.selection.length) differences.push("selection_changed");
                else for (var s = 0; s < current.length; s++) {
                    if (current[s] !== snapshot.selection[s]) { differences.push("selection_changed"); break; }
                }
                report.restoration.status = differences.length ? "partial" : "restored";
            } catch (restoreError) { report.restoration.error = String(restoreError); }
        }
    }
    return report;
}

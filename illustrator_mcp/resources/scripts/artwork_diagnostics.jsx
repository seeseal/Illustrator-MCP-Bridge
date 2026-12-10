/* Passive, bounded diagnostics. Findings are context, never cleanup advice. */
function mcpArtworkDiagnostics(doc, options) {
    options = options || {};
    var limit = options.maxItems || 10000, milliseconds = options.budgetMs || 2000;
    var started = new Date().getTime(), work = 0, seen = [], sampleLimit = 100;
    var report = {status: "complete", scan_complete: true, properties_complete: true,
        attempted: 0, unique_items: 0, duplicate_entries: 0, finding_items: 0,
        samples_truncated: false, items: [], coverage: "document.pageItems entries; no recursive membership guarantee",
        bounds_units: "pt", bounds_space: "illustrator_native_y_up", wrapper_threshold: 8,
        limits: {items: limit, budget_ms: milliseconds, work: 50000, ancestors: 64, samples: sampleLimit}};
    function step() {
        if (++work > 50000 || new Date().getTime() - started >= milliseconds) {
            report.scan_complete = false;
            throw new Error("diagnostic_budget_exhausted");
        }
    }
    function read(item, key, row) {
        try {
            step();
            var value = item[key];
            if (value === undefined || value === null) throw new Error("Property unavailable");
            return value;
        } catch (error) {
            row.unreadable.push({property: key, error: String(error)});
            return null;
        }
    }
    function readBounds(item, key, row) {
        var raw = read(item, key, row);
        if (raw === null) return null;
        try {
            step();
            if (raw.length !== 4) throw new Error("Bounds must contain four coordinates");
            var b = [raw[0], raw[1], raw[2], raw[3]];
            for (var n = 0; n < 4; n++) if (typeof b[n] !== "number" || !isFinite(b[n])) throw new Error("Non-finite bounds");
            if (b[2] < b[0] || b[1] < b[3]) row.findings.push({kind: "inverted_bounds", property: key, bounds: b});
            else if (b[2] === b[0] || b[1] === b[3]) row.findings.push({kind: "zero_extent", property: key, bounds: b});
            return b;
        } catch (error) {
            row.unreadable.push({property: key, error: String(error)});
            return null;
        }
    }
    function retain(row, item) {
        if (!row.findings.length && !row.unreadable.length) return;
        report.finding_items++;
        if (row.unreadable.length) report.properties_complete = false;
        if (report.items.length >= sampleLimit) { report.samples_truncated = true; return; }
        row.targeting = {status: "unavailable"};
        if (item && report.scan_complete) {
            try { step(); row.targeting = mcpIssueHandle(item); }
            catch (error) { row.targeting.error = String(error); }
        }
        if (!row.targeting.ok) report.properties_complete = false;
        report.items.push(row);
    }
    try {
        var ab = options.artboardRect;
        if (options.scope === "artboard") {
            if (!ab || ab.length !== 4) throw new Error("Artboard bounds unavailable");
            for (var q = 0; q < 4; q++) if (typeof ab[q] !== "number" || !isFinite(ab[q])) throw new Error("Invalid artboard bounds");
            if (ab[2] < ab[0] || ab[1] < ab[3]) throw new Error("Inverted artboard bounds");
        }
        step();
        var collection = doc.pageItems, total = collection.length;
        report.total_entries = total;
        for (var i = 0; i < total; i++) {
            if (report.attempted >= limit) { report.scan_complete = false; break; }
            step();
            report.attempted++;
            var row = {collectionIndex: i, scope: "included", findings: [], unreadable: []}, item = null;
            try {
                item = collection[i];
                if (!item) throw new Error("Collection entry unavailable");
                var duplicate = false;
                for (var s = 0; s < seen.length; s++) {
                    step();
                    if (seen[s] === item) { duplicate = true; break; }
                }
                if (duplicate) { report.duplicate_entries++; continue; }
                seen.push(item);
                report.unique_items++;
                row.name = read(item, "name", row);
                row.type = read(item, "typename", row);
                row.geometricBounds = readBounds(item, "geometricBounds", row);
                row.visibleBounds = readBounds(item, "visibleBounds", row);
                if (options.scope === "artboard") {
                    var g = row.geometricBounds;
                    if (!g || g[2] < g[0] || g[1] < g[3]) {
                        row.scope = "unknown";
                        row.unreadable.push({property: "scope", error: "Geometric center unavailable"});
                    } else {
                        var x = g[0] / 2 + g[2] / 2, y = g[1] / 2 + g[3] / 2;
                        if (x < ab[0] || x > ab[2] || y < ab[3] || y > ab[1]) continue;
                    }
                }
                // Bound ancestry independently; cycles never imply a measured depth.
                var ancestryErrors = row.unreadable.length;
                var ancestor = read(item, "parent", row), ancestors = [], depth = 0;
                while (ancestor && ancestor !== doc) {
                    step();
                    if (ancestors.length >= 64) throw new Error("Ancestry depth exceeds 64");
                    for (var p = 0; p < ancestors.length; p++) {
                        step();
                        if (ancestors[p] === ancestor) throw new Error("Cyclic ancestry");
                    }
                    ancestors.push(ancestor);
                    if (read(ancestor, "typename", row) === "GroupItem") depth++;
                    ancestor = read(ancestor, "parent", row);
                }
                if (ancestor === doc && row.unreadable.length === ancestryErrors) {
                    row.wrapperDepth = depth;
                    if (depth >= 8) row.findings.push({kind: "deep_wrappers", depth: depth});
                }
                if (row.type === "GroupItem") {
                    var children = read(item, "pageItems", row);
                    var count = children ? read(children, "length", row) : null;
                    if (count === 1) row.findings.push({kind: "single_child_group", collectionCount: 1});
                }
            } catch (error) {
                row.unreadable.push({property: "entry_or_ancestry", error: String(error)});
            }
            retain(row, item);
            if (!report.scan_complete) break;
        }
    } catch (error) {
        report.error = String(error);
        report.scan_complete = false;
    }
    if (!report.scan_complete || !report.properties_complete) report.status = "unknown";
    report.work = work;
    return report;
}

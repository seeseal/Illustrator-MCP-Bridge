/**
 * validate.jsx - Bounds validation for Illustrator MCP
 * Part of Illustrator MCP Standard Library
 *
 * Provides centralized bounds validation for artboard checking.
 * Used by: validate_bounds param, preflight_check tool, export pre-check
 */

/**
 * Check if an item's center is on the given artboard.
 *
 * @param {Array} itemBounds - Item bounds [left, top, right, bottom]
 * @param {Array} artboardRect - Artboard rect [left, top, right, bottom]
 * @returns {boolean} True if item center is within artboard
 */
function isItemCenterOnArtboard(itemBounds, artboardRect) {
    var centerX = (itemBounds[0] + itemBounds[2]) / 2;
    var centerY = (itemBounds[1] + itemBounds[3]) / 2;
    // artboardRect: [left, top, right, bottom] where top > bottom
    return (centerX >= artboardRect[0] && centerX <= artboardRect[2] &&
            centerY <= artboardRect[1] && centerY >= artboardRect[3]);
}

/**
 * Check if any ancestor layer of an item is hidden.
 *
 * @param {PageItem} item - The item to check
 * @returns {boolean} True if any ancestor layer is hidden
 */
function isLayerHidden(item) {
    try {
        var l = item.layer;
        while (l) {
            if (!l.visible) return true;
            if (l.parent && l.parent.typename === 'Layer') {
                l = l.parent;
            } else {
                break;
            }
        }
    } catch (e) {}
    return false;
}

/**
 * Count items on/off artboard with configurable policy.
 *
 * @param {Object} opts - Options object
 * @param {number|null} opts.artboardIndex - Artboard index (null = active)
 * @param {string} opts.boundsType - "visible" (default) or "geometric"
 * @param {string} opts.boundsSource - "group_visible" (default) or "clipping_path"
 * @param {string} opts.policy - "fully-contained" (default) or "intersects"
 * @param {string} opts.scope - "document" (default) or "artboard"
 * @param {boolean} opts.ignoreHidden - Skip hidden items (default: true)
 * @param {boolean} opts.ignoreLocked - Skip locked items (default: true)
 *
 * @returns {string} JSON string with counts and metadata
 *
 * boundsSource options:
 *   - "group_visible": Use group's visible/geometric bounds (default)
 *   - "clipping_path": For clipped groups, use clipping path's geometric bounds
 *
 * Policies:
 *   - "fully-contained": item must be entirely within artboard
 *   - "intersects": item must have any overlap with artboard
 *
 * Scope options:
 *   - "document": Check all items in document (default)
 *   - "artboard": Only check items whose center is on target artboard
 *
 * Counts:
 *   - items_total = on_artboard + off_artboard + skipped
 *   - items_checked = on_artboard + off_artboard
 */
function countItemsOnArtboard(opts) {
    opts = opts || {};
    var doc = app.activeDocument;

    // Resolve artboard index
    var abIdx = (opts.artboardIndex !== null && opts.artboardIndex !== undefined)
        ? opts.artboardIndex
        : doc.artboards.getActiveArtboardIndex();

    var ab = doc.artboards[abIdx].artboardRect;
    // artboardRect = [left, top, right, bottom] where top > bottom

    var boundsType = opts.boundsType || "visible";
    var boundsSource = opts.boundsSource || "group_visible";
    var policy = opts.policy || "fully-contained";
    var scope = opts.scope || "document";
    var ignoreHidden = opts.ignoreHidden !== false;  // default true
    var ignoreLocked = opts.ignoreLocked !== false;  // default true

    var on = 0, off = 0, skipped = 0;
    var offItems = [];  // Track names of off-artboard items (first 10)

    for (var i = 0; i < doc.pageItems.length; i++) {
        var item = doc.pageItems[i];

        // Defensive: some exotic PageItem types may not have hidden/locked
        var isHidden = (typeof item.hidden !== 'undefined') ? item.hidden : false;
        var isLocked = (typeof item.locked !== 'undefined') ? item.locked : false;

        // Skip hidden/locked if requested (including items on hidden layers)
        if (ignoreHidden && (isHidden || isLayerHidden(item))) { skipped++; continue; }
        if (ignoreLocked && isLocked) { skipped++; continue; }

        // Get bounds based on type and source
        var b;
        try {
            if (boundsSource === "clipping_path" &&
                item.typename === "GroupItem" &&
                item.clipped) {
                // Find clipping path within the group
                var clipPath = null;
                for (var j = 0; j < item.pathItems.length; j++) {
                    if (item.pathItems[j].clipping) {
                        clipPath = item.pathItems[j];
                        break;
                    }
                }
                if (clipPath) {
                    // Use geometric bounds for clipping path (stroke doesn't define clip area)
                    b = clipPath.geometricBounds;
                } else {
                    // Fallback to standard bounds if no clipping path found
                    b = (boundsType === "visible") ? item.visibleBounds : item.geometricBounds;
                }
            } else {
                b = (boundsType === "visible") ? item.visibleBounds : item.geometricBounds;
            }
        } catch (e) {
            // Some items may not have bounds accessible
            skipped++;
            continue;
        }

        // Scope filter: skip items whose center is not on target artboard
        if (scope === "artboard" && !isItemCenterOnArtboard(b, ab)) {
            skipped++;
            continue;
        }

        // b = [left, top, right, bottom] where top > bottom
        var isOn = false;

        if (policy === "intersects") {
            // Intersects: any overlap with artboard = on
            // No intersection if: item.right < ab.left OR item.left > ab.right
            //                  OR item.bottom > ab.top OR item.top < ab.bottom
            var noIntersection = (b[2] < ab[0] || b[0] > ab[2] || b[3] > ab[1] || b[1] < ab[3]);
            isOn = !noIntersection;
        } else {
            // Fully-contained: entire item within artboard = on
            // item.left >= ab.left AND item.right <= ab.right
            // AND item.top <= ab.top AND item.bottom >= ab.bottom
            isOn = (b[0] >= ab[0] && b[2] <= ab[2] && b[1] <= ab[1] && b[3] >= ab[3]);
        }

        if (isOn) {
            on++;
        } else {
            off++;
            // Track first 10 off-artboard items for debugging
            if (offItems.length < 10) {
                offItems.push(item.name || ("item_" + i));
            }
        }
    }

    return JSON.stringify({
        on_artboard: on,
        off_artboard: off,
        skipped: skipped,
        items_total: on + off + skipped,
        items_checked: on + off,
        artboard_index: abIdx,
        artboard_rect: ab,
        bounds_type: boundsType,
        bounds_source: boundsSource,
        policy: policy,
        scope: scope,
        off_items_sample: offItems
    });
}


// ── Text clearance geometry (G6, schematic feedback plan 2026-11-26) ──
// Pure functions in document coordinates (y up). Rectangles are [left, top, right, bottom].

/** Distance from point (px, py) to the segment (x1, y1)-(x2, y2). */
function _mcpPointSegmentDistance(px, py, x1, y1, x2, y2) {
    var dx = x2 - x1, dy = y2 - y1, len2 = dx * dx + dy * dy, t = 0;
    if (len2 > 0) t = Math.max(0, Math.min(1, ((px - x1) * dx + (py - y1) * dy) / len2));
    var cx = x1 + t * dx - px, cy = y1 + t * dy - py;
    return Math.sqrt(cx * cx + cy * cy);
}

// G6 (measured in Illustrator, 2026-11-27): these helpers run once per text-segment comparison,
// so they declare no inner function. In ExtendScript each call of a function with an inner
// function declaration cost about 1.1 ms; with two inner helpers the rectangle-segment distance
// took 6 to 9 ms a call, flat it takes about 85 us.
function _mcpOrient(px, py, qx, qy, rx, ry) { return (qx - px) * (ry - py) - (qy - py) * (rx - px); }

function _mcpSegmentsCross(a, b) {
    var d1 = _mcpOrient(b[0], b[1], b[2], b[3], a[0], a[1]), d2 = _mcpOrient(b[0], b[1], b[2], b[3], a[2], a[3]);
    var d3 = _mcpOrient(a[0], a[1], a[2], a[3], b[0], b[1]), d4 = _mcpOrient(a[0], a[1], a[2], a[3], b[2], b[3]);
    return ((d1 > 0 && d2 < 0) || (d1 < 0 && d2 > 0)) && ((d3 > 0 && d4 < 0) || (d3 < 0 && d4 > 0));
}

function _mcpPointInRect(r, x, y) { return x >= r[0] && x <= r[2] && y <= r[1] && y >= r[3]; }

/** Distance from rectangle r to segment s = [x1, y1, x2, y2]; 0 when they touch or overlap. */
function _mcpRectSegmentDistance(r, s) {
    if (_mcpPointInRect(r, s[0], s[1]) || _mcpPointInRect(r, s[2], s[3])) return 0;
    var edges = [[r[0], r[1], r[2], r[1]], [r[2], r[1], r[2], r[3]], [r[2], r[3], r[0], r[3]], [r[0], r[3], r[0], r[1]]];
    var best = Infinity;
    for (var e = 0; e < 4; e++) {
        var g = edges[e];
        if (_mcpSegmentsCross(g, s)) return 0;
        best = Math.min(best, _mcpPointSegmentDistance(s[0], s[1], g[0], g[1], g[2], g[3]),
                        _mcpPointSegmentDistance(s[2], s[3], g[0], g[1], g[2], g[3]),
                        _mcpPointSegmentDistance(g[0], g[1], s[0], s[1], s[2], s[3]),
                        _mcpPointSegmentDistance(g[2], g[3], s[0], s[1], s[2], s[3]));
    }
    return best;
}

/** Distance between rectangles a and b; 0 when they overlap. */
function _mcpRectRectDistance(a, b) {
    var dx = Math.max(0, a[0] - b[2], b[0] - a[2]), dy = Math.max(0, a[3] - b[1], b[3] - a[1]);
    return Math.sqrt(dx * dx + dy * dy);
}

/**
 * A path's points as a polyline: each Bezier segment split into `steps` straight pieces.
 * points: [{anchor:[x,y], leftDirection:[x,y], rightDirection:[x,y]}]. Returns [[x1,y1,x2,y2], ...].
 */
function _mcpFlattenPath(points, closed, steps) {
    var segs = [], n = points.length, last = closed ? n : n - 1;
    steps = steps || 8;
    for (var i = 0; i < last; i++) {
        var a = points[i], b = points[(i + 1) % n];
        var p0 = a.anchor, p1 = a.rightDirection || a.anchor, p2 = b.leftDirection || b.anchor, p3 = b.anchor;
        var straight = p1[0] === p0[0] && p1[1] === p0[1] && p2[0] === p3[0] && p2[1] === p3[1];
        var k = straight ? 1 : steps, px = p0[0], py = p0[1];
        for (var j = 1; j <= k; j++) {
            var t = j / k, u = 1 - t;
            var x = u * u * u * p0[0] + 3 * u * u * t * p1[0] + 3 * u * t * t * p2[0] + t * t * t * p3[0];
            var y = u * u * u * p0[1] + 3 * u * u * t * p1[1] + 3 * u * t * t * p2[1] + t * t * t * p3[1];
            segs.push([px, py, x, y]);
            px = x; py = y;
        }
    }
    return segs;
}

/** Bounded publication measurements. Missing host evidence stays unknown. */
function publicationPreflightScan(doc, options) {
    var p = options.publication, index = options.artboard_index;
    if (index === null || index === undefined) index = doc.artboards.getActiveArtboardIndex();
    if (index < 0 || index >= doc.artboards.length) throw new Error("Artboard index is out of range");
    var ab = doc.artboards[index].artboardRect;
    var widthMm = (ab[2]-ab[0])*25.4/72;
    var scale = p.output_width_mm === undefined ? 1 : p.output_width_mm/widthMm;
    var result = {artboard_index:index, scope:"artboard", artboard:{bounds:ab, space:"illustrator_native_y_up", units:"pt", width_mm:widthMm, height_mm:(ab[1]-ab[3])*25.4/72},
        output_scale:scale, checks:{}, issues:[], omissions:[], summary:{total_items:0, issues_found:0},
        coverage:{complete:true, scanned:0, nested_work:0, nested_cap:Math.min(options.scan_max_items*4,40000)}};
    function check(name, threshold) {
        result.checks[name] = {status:threshold === undefined ? "not_requested" : "pass", minimum:null, threshold:threshold === undefined ? null : threshold, samples:[]};
    }
    check("font",p.min_font_pt); check("stroke",p.min_stroke_pt); check("image",p.min_image_ppi);
    check("color_mode",p.expected_color_mode); check("text_clearance",p.min_text_clearance_pt);
    check("font_embedding",0);
    var clearance = p.min_text_clearance_pt !== undefined, clearTexts = [], clearPaths = [], clearCandidates = [];
    if (clearance) {
        // D4: a close pair is a place to look at (status "review"), never a failure by itself.
        result.checks.text_clearance.basis = "text frame bounds, not glyph ink; to other text frames and to the " +
            "edge of stroked paths at their nominal width";
        result.checks.text_clearance.places = 0;
    }
    result.checks.font_embedding.status = "unknown";
    result.checks.font_embedding.informational = true;
    result.omissions.push("Font embedding eligibility and font-file glyph coverage are not exposed by this scan.");
    // Each reason once: the omissions list and the check's own reasons (why it is not a pass).
    function addOnce(list, value, cap) {
        for (var k = 0; k < list.length; k++) if (list[k] === value) return;
        if (list.length < cap) list.push(value);
    }
    function unknown(name, reason) {
        var c = result.checks[name];
        if (c.status === "pass") c.status = "unknown";
        if (c.status !== "not_requested") addOnce(c.reasons || (c.reasons = []), reason, 5);
        addOnce(result.omissions, reason, 20);
    }
    // Values are rounded to 0.0001 before they are compared or reported, so the reported minimum
    // and the verdict always agree and float noise cannot fail an exact threshold (F1: a 5 pt label
    // measured 4.99999999999998 at an output scale of 0.9999999999999966 and was reported failing).
    // One sample per item, its smallest value: per character, a frame repeated itself 10 times.
    var currentName = null;
    function round4(v) { return Math.round(v * 10000) / 10000; }
    function measured(name, value, itemIndex, extra) {
        var c = result.checks[name];
        if (!isFinite(value) || value < 0) { unknown(name,"Invalid " + name + " measurement"); return; }
        value = round4(value);
        if (c.minimum === null || value < c.minimum) c.minimum = value;
        var byItem = c.byItem || (c.byItem = {}), key = "i" + itemIndex;
        if (!byItem[key] || value < byItem[key].value)
            byItem[key] = {item_index:itemIndex, name:currentName, value:value, detail:extra || null};
        if (value < c.threshold) c.status = "fail";
    }
    function finishSamples() {
        for (var name in result.checks) {
            var c = result.checks[name], list = [];
            if (!c.byItem) continue;
            for (var k in c.byItem) list.push(c.byItem[k]);
            list.sort(function (a, b) { return a.value - b.value; });
            c.items_measured = list.length;
            c.samples = list.slice(0, 20);
            delete c.byItem;
        }
    }
    var started = new Date().getTime(), exhausted = false;
    function budget(nested) {
        if (nested) result.coverage.nested_work++;
        if (new Date().getTime()-started >= options.scan_budget_ms || result.coverage.nested_work > result.coverage.nested_cap) {
            exhausted = true; return false;
        }
        return true;
    }
    // K2.4: text clearance spends its own counter, never the walk's. Collecting a dense data trace's
    // points or comparing hundreds of labels used to exhaust the nested cap and leave font, stroke
    // and image unknown although they had been measured. Time stays one budget for the whole scan.
    // The cap follows scan_max_items, so raising it does help. Measured in Illustrator (G6,
    // 2026-11-27, docs/evidence/g6-clearance-20261127.json): a comparison costs about 0.1 to 0.4 ms
    // and a point read 0.2 to 3.5 ms, so the clock binds long before the cap; the cap is a
    // backstop for a raised scan_budget_ms. Points are read after the walk, so neither can
    // spend the walk's time.
    var clearWork = 0, clearCap = Math.min(options.scan_max_items * 50, 500000), clearOut = null;
    function clearBudget() {
        clearWork++;
        if (clearWork > clearCap) { clearOut = "cap"; return false; }
        if (new Date().getTime()-started >= options.scan_budget_ms) { clearOut = "time"; return false; }
        return true;
    }
    // How far a plain stroke can reach beyond the path's geometry: half the width for the stroke
    // itself and its caps, the full width for an outside-aligned stroke, and half the width times
    // the miter limit at a mitred corner. Visible bounds beyond that come from something that is
    // not the nominal stroke (an art brush, a width profile, arrowheads, an effect).
    function plainReach(item, width) {
        var limit = 0;
        try { if (String(item.strokeJoin).indexOf("MITER") >= 0) limit = item.strokeMiterLimit || 0; } catch (joinError) { }
        return width * Math.max(1, limit / 2);
    }
    function extension(item) {
        var vb = item.visibleBounds, gb = item.geometricBounds;
        if (!vb || !gb) return null;
        return Math.max(gb[0] - vb[0], vb[1] - gb[1], vb[2] - gb[2], gb[3] - vb[3]);
    }
    // A group appearance (a stroke or effect on the group itself) shows as visible bounds beyond
    // the union of its direct children's. Group contents are measured as items of their own.
    function groupWidened(group) {
        var kids = group.pageItems, u = null;
        for (var g = 0; g < kids.length; g++) {
            if (!budget(true)) return null;
            var kb = kids[g].visibleBounds;
            u = u ? [Math.min(u[0], kb[0]), Math.max(u[1], kb[1]), Math.max(u[2], kb[2]), Math.min(u[3], kb[3])] : [kb[0], kb[1], kb[2], kb[3]];
        }
        if (!u) return false;
        var vb = group.visibleBounds;
        return Math.max(u[0] - vb[0], vb[1] - u[1], vb[2] - u[2], u[3] - vb[3]) > 0.01;
    }
    function textStroke(attrs, itemIndex) {
        try {
            var sc = attrs.strokeColor, weight = attrs.strokeWeight;
            if (sc && sc.typename !== "NoColor" && weight > 0)
                measured("stroke", weight * scale, itemIndex, {nominal_pt:weight, basis:"text stroke"});
        } catch (strokeError) { unknown("stroke","Text stroke unavailable"); }
    }
    // Check inherited visibility without an unbounded parent walk. The layer
    // chain is checked separately because some host collections expose layer
    // membership even when their parent chain is unavailable.
    function inheritedHidden(item) {
        try {
            var ancestor = item.parent;
            while (ancestor && ancestor.typename !== "Document") {
                if (!budget(true)) return null;
                if (ancestor.typename === "Layer") {
                    if (!ancestor.visible) return true;
                } else if (ancestor.hidden) return true;
                ancestor = ancestor.parent;
            }
            ancestor = item.layer;
            while (ancestor && ancestor.typename !== "Document") {
                if (!budget(true)) return null;
                if (!ancestor.visible) return true;
                ancestor = ancestor.parent;
            }
            return false;
        } catch (visibilityError) { return null; }
    }
    if (p.expected_color_mode !== undefined) {
        try {
            var mode = String(doc.documentColorSpace);
            // No chained ?: in ExtendScript: it reads a ? b : c ? d : e as (a ? b : c) ? d : e
            // (reproduced 2026-11-18), which made every CMYK document read as RGB here.
            if (mode.indexOf("CMYK") >= 0) mode = "CMYK";
            else if (mode.indexOf("RGB") >= 0) mode = "RGB";
            else mode = null;
            result.checks.color_mode.measured = mode;
            if (mode === null) result.checks.color_mode.status = "unknown";
            else result.checks.color_mode.status = mode === p.expected_color_mode ? "pass" : "fail";
        } catch (colorError) { unknown("color_mode","Document colour mode unavailable"); }
    }
    for (var i = 0; i < doc.pageItems.length; i++) {
        if (i >= options.scan_max_items || !budget(false)) { exhausted = true; break; }
        result.coverage.scanned++;
        var item = doc.pageItems[i], b;
        try { currentName = item.name || null; } catch (nameError) { currentName = null; }
        try {
            if (item.hidden || item.guides) continue;
            var hidden = inheritedHidden(item);
            if (hidden === true) continue;
            if (hidden === null) {
                result.coverage.complete = false;
                unknown("font", "Ancestor visibility could not be established");
                unknown("stroke", "Ancestor visibility could not be established");
                unknown("image", "Ancestor visibility could not be established");
                // K2.5: a skipped item may be a label too close to a line; clearance alone passed.
                if (clearance) unknown("text_clearance", "Ancestor visibility could not be established");
                continue;
            }
            b = item.visibleBounds;
            if (b[2] < ab[0] || b[0] > ab[2] || b[3] > ab[1] || b[1] < ab[3]) continue;
            result.summary.total_items++;
            // These containers/foreign appearances are not recursively inspected.
            // A readable sibling cannot establish coverage of their contents. A GroupItem is not
            // opaque: doc.pageItems lists its contents, which are measured as items of their own.
            if (item.typename !== "TextFrame" && item.typename !== "PathItem" && item.typename !== "RasterItem"
                && item.typename !== "GroupItem") {
                unknown("font", "Uninspected " + item.typename + " contents may contain text");
                unknown("image", "Uninspected " + item.typename + " contents may contain images");
            }
            if (clearance && clearOut === null) {
                if (item.typename === "TextFrame") {
                    clearTexts.push({index:i, name:currentName, rect:[b[0], b[1], b[2], b[3]]});
                } else if (item.typename === "PathItem" && item.stroked && !item.clipping && item.strokeWidth > 0) {
                    // Only noted here; its points are read after the walk, and only when a label
                    // is within reach (G6: reading points is the costly part, 0.2 to 3.5 ms a point
                    // in Illustrator, and inside the walk it spent the walk's time).
                    clearCandidates.push({item:item, index:i, name:currentName, half:item.strokeWidth / 2,
                                          bbox:item.geometricBounds, closed:item.closed});
                } else if (item.typename === "CompoundPathItem") {
                    addOnce(result.omissions, "Text clearance does not measure compound paths.", 20);
                }
            }
            if (item.typename === "TextFrame" && (p.min_font_pt !== undefined || p.min_stroke_pt !== undefined)) {
                for (var ci = 0; ci < item.characters.length; ci++) {
                    if (!budget(true)) break;
                    var attrs = item.characters[ci].characterAttributes;
                    if (p.min_stroke_pt !== undefined) textStroke(attrs, i);
                    if (p.min_font_pt === undefined) continue;
                    var normal = false;
                    try { normal = attrs.baselinePosition === FontBaselineOption.NORMALBASELINE && attrs.openTypePosition === FontOpenTypePositionOption.OPENTYPEDEFAULT; } catch (nativeError) { }
                    if (!normal) { unknown("font","Native/OpenType script positioning has unknown rendered size"); continue; }
                    var vertical = attrs.verticalScale;
                    var matrix = item.matrix;
                    if (typeof vertical !== "number" || !isFinite(vertical) || vertical <= 0 || !matrix ||
                        !isFinite(matrix.mValueA) || !isFinite(matrix.mValueB) || !isFinite(matrix.mValueC) || !isFinite(matrix.mValueD) ||
                        Math.abs(matrix.mValueA*matrix.mValueA+matrix.mValueB*matrix.mValueB-1) > 0.000001 ||
                        Math.abs(matrix.mValueC*matrix.mValueC+matrix.mValueD*matrix.mValueD-1) > 0.000001 ||
                        Math.abs(matrix.mValueA*matrix.mValueC+matrix.mValueB*matrix.mValueD) > 0.000001) {
                        unknown("font","Missing metrics or nonuniform/transformed text requires rendered review"); continue;
                    }
                    measured("font",attrs.size*vertical/100*scale,i,{nominal_pt:attrs.size,vertical_scale_pct:vertical,baseline_shift_pt:attrs.baselineShift});
                }
            }
            // A plain stroke passes on its nominal width; anything that draws beyond what a plain
            // stroke can reach (brush, profile, appearance) leaves the check unknown.
            if (p.min_stroke_pt !== undefined) {
                if (item.typename === "PathItem") {
                    if (!budget(true)) break;
                    if (item.stroked) {
                        var w = item.strokeWidth, reach = extension(item);
                        measured("stroke", w * scale, i, {nominal_pt:w, basis:"nominal"});
                        if (reach === null || reach > plainReach(item, w) + 0.01)
                            unknown("stroke","Artwork reaches beyond its nominal stroke (brush, variable width or appearance); width not certified");
                        else addOnce(result.omissions, "Stroke widths are nominal: a brush or effect that stays within a plain stroke's reach is not detected.", 20);
                    }
                } else if (item.typename === "RasterItem" || item.typename === "PlacedItem") {
                    var imageReach = extension(item);
                    if (imageReach === null || imageReach > 0.01) unknown("stroke","An appearance widens this image; its stroke width is not certified");
                } else if (item.typename === "GroupItem") {
                    var widened = groupWidened(item);
                    if (widened !== false) unknown("stroke","A group appearance widens its contents; its stroke width is not certified");
                } else if (item.typename !== "TextFrame") {
                    unknown("stroke","Non-path stroke appearances are not inspectable by the nominal path-width check");
                }
            }
            if (item.typename === "PlacedItem" && p.min_image_ppi !== undefined)
                unknown("image","Linked image: its pixel size is not exposed to scripts; embed it to measure its resolution");
            // An embedded raster's matrix maps its pixel grid at 72 ppi (scale 1) into the document,
            // whatever groups or transforms it sits under; the lower axis is the effective resolution.
            if (item.typename === "RasterItem" && p.min_image_ppi !== undefined) {
                var rm = null;
                try { rm = item.matrix; } catch (matrixError) { rm = null; }
                var sx = rm ? Math.sqrt(rm.mValueA * rm.mValueA + rm.mValueB * rm.mValueB) : NaN;
                var sy = rm ? Math.sqrt(rm.mValueC * rm.mValueC + rm.mValueD * rm.mValueD) : NaN;
                if (!(sx > 0) || !(sy > 0) || !isFinite(sx) || !isFinite(sy) || !(scale > 0)) {
                    unknown("image","Raster transform unavailable; resolution not established");
                } else {
                    var ppiX = 72 / (sx * scale), ppiY = 72 / (sy * scale);
                    measured("image", Math.min(ppiX, ppiY), i, {ppi_x:round4(ppiX), ppi_y:round4(ppiY), basis:"embedded raster matrix"});
                }
            }
        } catch (itemError) {
            unknown("font","Item properties unavailable"); unknown("stroke","Item properties unavailable"); unknown("image","Item properties unavailable");
            if (clearance) unknown("text_clearance","Item properties unavailable");
        }
        if (exhausted) break;
    }
    if (exhausted) {
        result.coverage.complete = false;
        unknown("font","Scan budget exhausted"); unknown("stroke","Scan budget exhausted"); unknown("image","Scan budget exhausted");
        if (clearance) unknown("text_clearance","Scan budget exhausted");
        result.nextStep = "Narrow scope or raise scan_max_items/scan_budget_ms";
    }
    finishSamples();
    // Text clearance, after the walk: each text frame against nearby stroke segments and other
    // frames. Pairs are pruned by expanded bounds, free; every comparison made is counted against
    // the clearance budget, and running out leaves this check unknown (the walk's own checks are
    // complete).
    if (clearance) {
        result.coverage.clearance_cap = clearCap;
    }
    if (clearance && !exhausted) {
        var tc = result.checks.text_clearance, near = p.min_text_clearance_pt / scale, findings = [];
        // A stroked path's points are read only if some label is within reach of its bounds
        // (pruned paths are free); each point read is counted against the clearance budget.
        for (var ci2 = 0; ci2 < clearCandidates.length && clearOut === null; ci2++) {
            if (new Date().getTime() - started >= options.scan_budget_ms) { clearOut = "time"; break; }
            var cand = clearCandidates[ci2], cr = near + cand.half, cb = cand.bbox, wanted = false;
            for (var tk = 0; tk < clearTexts.length && !wanted; tk++) {
                var tr = clearTexts[tk].rect;
                wanted = !(cb[0] - cr > tr[2] || cb[2] + cr < tr[0] || cb[3] - cr > tr[1] || cb[1] + cr < tr[3]);
            }
            if (!wanted) continue;
            var flat = [];
            try {
                // Three pts[pi] lookups: holding the PathPoint in a variable measured slower in
                // Illustrator (G6, 2026-11-27: 4.0-4.6 ms against 2.6-2.9 ms a point).
                var pts = cand.item.pathPoints;
                for (var pi = 0; pi < pts.length; pi++) {
                    if (!clearBudget()) break;
                    flat.push({anchor:pts[pi].anchor, leftDirection:pts[pi].leftDirection, rightDirection:pts[pi].rightDirection});
                }
            } catch (pointsError) {
                unknown("text_clearance", "Path points unavailable");
                result.coverage.complete = false;
                continue;
            }
            if (clearOut === null && flat.length >= 2) {
                clearPaths.push({index:cand.index, name:cand.name, half:cand.half, bbox:cb,
                                 segs:_mcpFlattenPath(flat, cand.closed, 8)});
            }
        }
        var pad = Math.max(4, 2 * near), out = clearOut !== null;
        // Function expressions, not declarations: a declaration inside a block is not ES3.
        var clipBox = function (r) {
            return [round4(r[0] - pad - ab[0]), round4(ab[1] - r[1] - pad), round4(r[2] + pad - ab[0]), round4(ab[1] - r[3] + pad)];
        };
        var record = function (t, other, kind, value) {
            value = round4(value * scale);
            if (tc.minimum === null || value < tc.minimum) tc.minimum = value;
            if (value < tc.threshold) {
                findings.push({item_index:t.index, name:t.name, other_index:other.index, other_name:other.name,
                               other_kind:kind, value:value, clip_box:clipBox(t.rect)});
            }
        }
        for (var ti = 0; ti < clearTexts.length && !out; ti++) {
            var t = clearTexts[ti], r = t.rect;
            for (var pj = 0; pj < clearPaths.length && !out; pj++) {
                var path = clearPaths[pj], reach = near + path.half, bb = path.bbox;
                if (bb[0] - reach > r[2] || bb[2] + reach < r[0] || bb[3] - reach > r[1] || bb[1] + reach < r[3]) continue;
                var best = Infinity;
                for (var sj = 0; sj < path.segs.length; sj++) {
                    if (!clearBudget()) { out = true; break; }
                    best = Math.min(best, _mcpRectSegmentDistance(r, path.segs[sj]));
                    if (best === 0) break;
                }
                if (!out && best !== Infinity) record(t, path, "path", Math.max(0, best - path.half));
            }
            for (var tj = ti + 1; tj < clearTexts.length && !out; tj++) {
                var u = clearTexts[tj];
                if (u.rect[0] - near > r[2] || u.rect[2] + near < r[0] || u.rect[3] - near > r[1] || u.rect[1] + near < r[3]) continue;
                if (!clearBudget()) { out = true; break; }
                record(t, u, "text", _mcpRectRectDistance(r, u.rect));
            }
        }
        findings.sort(function (a, b) { return a.value - b.value; });
        tc.places = findings.length;
        tc.items_measured = clearTexts.length;
        tc.samples = findings.slice(0, 20);
        result.coverage.clearance_work = clearWork;
        if (out) {
            result.coverage.complete = false;
            unknown("text_clearance", clearOut === "time" ? "Scan time ran out during the text clearance pass"
                : "Text clearance comparison budget exhausted");
            // Only what helps: the other checks are complete either way.
            result.nextStep = (clearOut === "time" ? "Raise scan_budget_ms" : "Raise scan_max_items (text clearance "
                + "gets 50 comparisons per item, up to 500000)") + " to finish text clearance, or check the "
                + "closest labels visually; font, stroke and image were measured in full.";
        } else if (findings.length && tc.status === "pass") {
            tc.status = "review";
        }
    }
    if (p.min_font_pt !== undefined && result.checks.font.minimum === null)
        unknown("font","No live text size established; outlined text has no inspectable font size");
    result.coverage.elapsed_ms = new Date().getTime()-started;
    // The summary names every requested check by outcome, so an unknown check can never read as a
    // pass: result is "pass" only when no requested check failed or stayed unknown. Font embedding is
    // informational and never counted.
    var failed = [], unknownChecks = [], passed = [], review = [];
    for (var key in result.checks) {
        var st = result.checks[key].status;
        if (st === "fail") result.issues.push({type:key,message:key+" fails the supplied publication threshold"});
        if (result.checks[key].informational || st === "not_requested") continue;
        if (st === "fail") failed.push(key);
        else if (st === "pass") passed.push(key);
        else if (st === "review") review.push(key);
        else unknownChecks.push(key);
    }
    result.summary.issues_found = result.issues.length;
    result.summary.checks_failed = failed;
    result.summary.checks_unknown = unknownChecks;
    result.summary.checks_passed = passed;
    if (review.length) result.summary.checks_review = review;
    // A place to inspect is not a pass (D4: nor is it a failure).
    if (failed.length) result.summary.result = "fail";
    else if (unknownChecks.length) result.summary.result = "incomplete";
    else if (review.length) result.summary.result = "review";
    else result.summary.result = "pass";
    return result;
}
/**
 * Classify path degeneracy separately from containment bounds options.
 * @param {PageItem} item Path, compound path or another bounded page item.
 * @param {Object} budget Shared remaining work and absolute deadline in ms.
 * @returns {Object} valid/degenerate/unknown, reason and evidence sources.
 */
function preflightPathDegeneracy(item, budget) {
    function verdict(status, reason) {
        return {status:status, reason:reason, bounds_source:"geometricBounds",
            appearance_source:"visibleBounds_and_stroke"};
    }
    function finiteArray(value, size) {
        if (!value || value.length !== size) return false;
        for (var k=0;k<size;k++) if (typeof value[k] !== "number" || !isFinite(value[k])) return false;
        return true;
    }
    function spend() {
        if (budget.remaining <= 0 || new Date().getTime() > budget.deadline) return false;
        budget.remaining--; return true;
    }
    try {
        var b=item.geometricBounds;
        if (!finiteArray(b,4)) return verdict("unknown", "geometric_bounds_unavailable");
        var w=Math.abs(b[2]-b[0]), h=Math.abs(b[1]-b[3]);
        // Ordinary artwork needs no point/child inspection or geometry budget.
        if (w > 0 && h > 0) return verdict("valid", "nonzero_geometric_extent");
        if (!spend()) return verdict("unknown", "geometry_budget_exhausted");
        if (item.typename === "CompoundPathItem") {
            var children = item.pathItems;
            if (!children.length) return verdict("unknown", "empty_compound");
            if (children.length > 256) return verdict("unknown", "compound_child_limit");
            var ambiguous = false, interrupted = false;
            for (var ci=0;ci<children.length;ci++) {
                if (children[ci].hidden || children[ci].guides) { ambiguous=true; continue; }
                var child = preflightPathDegeneracy(children[ci], budget);
                if (child.status === "valid") return verdict("valid", "compound_has_geometry_or_mark");
                if (child.status !== "degenerate") ambiguous=true;
                if (child.reason === "geometry_budget_exhausted") interrupted=true;
            }
            return verdict(ambiguous ? "unknown" : "degenerate",
                interrupted ? "geometry_budget_exhausted" : (ambiguous ? "compound_child_inconclusive" : "collapsed_non_rendering_compound"));
        }
        if (item.typename !== "PathItem") return verdict("unknown", "unsupported_zero_extent_item");
        var points=item.pathPoints;
        if (!points.length || points.length > 1024) return verdict("unknown", "path_point_limit_or_empty");
        var origin=points[0].anchor, hasGeometry=false, zeroArea=true;
        if (!finiteArray(origin,2)) return verdict("unknown", "path_geometry_unavailable");
        for (var pi=0;pi<points.length;pi++) {
            if (!spend()) return verdict("unknown", "geometry_budget_exhausted");
            var coords=[points[pi].anchor,points[pi].leftDirection,points[pi].rightDirection];
            for (var di=0;di<3;di++) {
                if (!finiteArray(coords[di],2)) return verdict("unknown", "path_geometry_unavailable");
                if (coords[di][0] !== origin[0] || coords[di][1] !== origin[1]) hasGeometry=true;
                if ((w === 0 && coords[di][0] !== origin[0]) || (h === 0 && coords[di][1] !== origin[1])) zeroArea=false;
            }
        }
        var vb=item.visibleBounds;
        if (!finiteArray(vb,4)) return verdict("unknown", "visible_bounds_unavailable");
        var visibleArea=Math.abs(vb[2]-vb[0]) > 0 && Math.abs(vb[1]-vb[3]) > 0;
        var stroke=item.stroked === true && typeof item.strokeWidth === "number" && item.strokeWidth > 0;
        if (hasGeometry) {
            if ((w > 0 || h > 0) && stroke && visibleArea) return verdict("valid", "stroked_axis");
            if ((w > 0 || h > 0) && zeroArea && item.stroked === false && !visibleArea)
                return verdict("degenerate", "unstroked_zero_area_path");
            return verdict("unknown", "geometry_or_appearance_inconclusive");
        }
        if (w > 0 || h > 0) return verdict("unknown", "bounds_geometry_disagree");
        var cap=String(item.strokeCap);
        if (stroke && visibleArea && (cap === "StrokeCap.ROUNDENDCAP" || cap === "StrokeCap.PROJECTINGENDCAP"))
            return verdict("valid", "stroked_point_mark");
        if (visibleArea) return verdict("unknown", "unclassified_visible_appearance");
        if (item.stroked === false || (stroke && cap === "StrokeCap.BUTTENDCAP"))
            return verdict("degenerate", "collapsed_non_rendering_path");
        return verdict("unknown", "stroke_appearance_inconclusive");
    } catch (e) { return verdict("unknown", "geometry_property_unavailable"); }
}

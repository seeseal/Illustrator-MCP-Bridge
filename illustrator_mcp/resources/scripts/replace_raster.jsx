/**
 * replace_raster.jsx — replace a placed or raster image in place (F7 of the
 * 2026-11-19 figure-edit plan).
 *
 * Order: place the new file in the old item's container, match the old item's
 * geometric bounds and stacking position, embed if asked, find the new item
 * again after embed() (embedding replaces the PlacedItem with a RasterItem, so
 * the placed reference dies), and only then remove the old item.
 *
 * Failure contract: if placing, sizing, embedding or the lookup after embedding
 * fails, the original item is untouched and any partially placed artwork is
 * removed. The report names the step that failed. Nothing throws; the caller
 * decides whether to fail the call (mcpFail) from the report.
 *
 * Depends on ownership.jsx for the new artwork's lifetime.
 *
 * @exports mcpReplaceRaster, MCP_REPLACE_RASTER_VERSION
 * @version 1.0.0
 */

var MCP_REPLACE_RASTER_VERSION = "1.0.0";

function _mcpRasterKind(item) {
    try { return item && (item.typename === "PlacedItem" || item.typename === "RasterItem"); }
    catch (e) { return false; }
}

/** Find a direct child of container by its exact name, or null. */
function _mcpFindByName(container, name) {
    var items = container.pageItems;
    for (var i = 0; i < items.length; i++) {
        try { if (items[i].name === name) return items[i]; } catch (e) { }
    }
    return null;
}

/**
 * Replace oldItem with the image at filePath.
 *
 * @param {PlacedItem|RasterItem} oldItem
 * @param {string} filePath
 * @param {Object} [options] - {embed: boolean}
 * @returns {Object} {ok, step, item?, embedded, error?, cleanup?}
 *   step on failure: validate | place | size | stack | embed | lookup | remove_old
 */
function mcpReplaceRaster(oldItem, filePath, options) {
    options = options || {};
    var embed = options.embed === true;
    var report = { ok: false, step: "validate", embedded: false };
    if (!_mcpRasterKind(oldItem)) {
        report.error = "oldItem must be a PlacedItem or RasterItem";
        return report;
    }
    var file = new File(filePath);
    if (!file.exists) {
        report.error = "File not found: " + filePath;
        return report;
    }
    var container = oldItem.parent;
    var bounds = oldItem.geometricBounds;   // [left, top, right, bottom], Y up
    var oldName = "";
    try { oldName = oldItem.name; } catch (eName) { }
    var marker = "__mcp_replace_raster_" + new Date().getTime() + "_" + Math.floor(Math.random() * 1e6);
    var placed = null;
    // The new artwork belongs to this scope from the moment it exists, so a
    // failure at any later step can remove it (ownership.jsx).
    var scope = mcpOwnBegin("mcpReplaceRaster");

    function cleanup() {
        // Remove only what this call created; the original is never touched here.
        var removed = false, error = null;
        if (placed) {
            var owned = mcpOwnCleanup(scope);
            removed = owned.ok;
            if (!owned.ok) error = "owned cleanup failed";
        } else {
            mcpOwnCleanup(scope);
            // After embed() the placed reference is dead; find the embedded image by its marker.
            try {
                var target = _mcpFindByName(container, marker);
                if (target) { target.remove(); removed = true; }
            } catch (eRemove) { error = String(eRemove); }
        }
        return { removed: removed, error: error };
    }
    function fail(step, error) {
        report.step = step;
        report.error = String(error);
        report.cleanup = cleanup();
        return report;
    }

    try {
        report.step = "place";
        placed = mcpOwnAllocate(scope, container.placedItems.add(), "replace_raster");
        placed.name = marker;
        placed.file = file;
    } catch (ePlace) { return fail("place", ePlace); }

    try {
        placed.width = bounds[2] - bounds[0];
        placed.height = bounds[1] - bounds[3];
        placed.position = [bounds[0], bounds[1]];
    } catch (eSize) { return fail("size", eSize); }

    try { placed.move(oldItem, ElementPlacement.PLACEBEFORE); }
    catch (eStack) { return fail("stack", eStack); }

    var result = placed;
    if (embed) {
        try { placed.embed(); }
        catch (eEmbed) { return fail("embed", eEmbed); }
        placed = null;   // the placed reference is dead after embed()
        result = _mcpFindByName(container, marker);
        if (!result) return fail("lookup", "the embedded image could not be found again after embed()");
        report.embedded = true;
    }
    mcpOwnRelease(scope);   // the new image is the caller's from here on

    try { result.name = oldName; } catch (eRename) { }
    try { oldItem.remove(); }
    catch (eOld) {
        // The new image is in place and the old one is still there: report it, keep both.
        report.step = "remove_old";
        report.error = String(eOld);
        report.item = { typename: result.typename, name: oldName };
        return report;
    }
    report.ok = true;
    report.step = "done";
    var finalBounds = null;
    try { finalBounds = result.geometricBounds; } catch (eBounds) { }
    report.item = { typename: result.typename, name: oldName, bounds: finalBounds };
    return report;
}

/**
 * ExtendScript Host for Illustrator MCP
 *
 * This script runs in the Illustrator ExtendScript context and provides
 * the bridge between the CEP panel JavaScript and Illustrator's DOM.
 */

// Quote a string as JSON. ExtendScript's global regex replace is quadratic in
// the string length (Q5 stage probe: 33 ms at 25 KB, 363 ms at 100 KB, minutes
// at 1 MB), so long strings are escaped in 1 KB pieces and joined, which is
// linear (0.4 s at 1.6 MB). No escape spans two characters, so pieces never
// split one; a surrogate pair split across pieces is rejoined by the join.
function _mcpJsonQuote(str) {
    function escape(piece) {
        return piece.replace(/\\/g, '\\\\').replace(/"/g, '\\"').replace(/\n/g, '\\n').replace(/\r/g, '\\r').replace(/\t/g, '\\t');
    }
    if (str.length <= 1024) return '"' + escape(str) + '"';
    var parts = [];
    for (var at = 0; at < str.length; at += 1024) parts.push(escape(str.substring(at, at + 1024)));
    return '"' + parts.join('') + '"';
}

// JSON polyfill for ExtendScript (which lacks native JSON support)
if (typeof JSON === 'undefined') {
    JSON = {
        stringify: function (obj) {
            var t = typeof obj;
            if (t !== 'object' || obj === null) {
                if (t === 'string') return _mcpJsonQuote(obj);
                if (t === 'number' || t === 'boolean') return String(obj);
                if (obj === null) return 'null';
                return undefined;
            }
            var n, v, json = [], arr = (obj instanceof Array);
            for (n in obj) {
                if (!obj.hasOwnProperty(n)) continue;
                v = obj[n];
                t = typeof v;
                if (t === 'undefined' || t === 'function') continue;
                if (t === 'string') v = _mcpJsonQuote(v);
                else if (t === 'object' && v !== null) v = JSON.stringify(v);
                else if (t === 'number' || t === 'boolean') v = String(v);
                else if (v === null) v = 'null';
                json.push((arr ? '' : '"' + n + '":') + v);
            }
            return (arr ? '[' : '{') + json.join(',') + (arr ? ']' : '}');
        },
        parse: function (str) {
            return eval('(' + str + ')');
        }
    };
}

/**
 * Wrap a user script with an iteration safety guard.
 *
 * Injects:
 *   __mcp_ops        – running operation counter
 *   __MCP_MAX_OPS    – hard op limit (default 500 000, overridable by Python)
 *   __mcp_start      – timestamp at script start
 *   __MCP_MAX_MS     – hard wall-clock limit in ms (default 25 000, overridable)
 *   __mcp_check()    – call inside loops; throws when either limit exceeded
 *   __mcp_snapshot(collection) – snapshot a live Illustrator collection to Array
 *   __mcp_forEachSnapshot(collection, fn) – safe iteration with built-in check
 *
 * COVERAGE NOTE:
 *   This is an opt-in guard. Scripts that never call __mcp_check() (e.g. bare
 *   while(true){}) are NOT protected. The only robust fix for non-cooperative
 *   loops is chunked execution via app.scheduleTask() (future P2 work).
 *   The helpers here solve the most common real-world crash class: iterating
 *   a live collection while adding/removing items.
 *
 * @param {string} scriptStr - The raw user script
 * @returns {string} - Script with safety preamble prepended
 */
function wrapWithSafetyGuard(scriptStr) {
    // Do not double-wrap (idempotent)
    if (scriptStr.indexOf('__mcp_ops') >= 0) return scriptStr;

    var preamble =
        '// MCP safety guard \u2013 injected by host.jsx\n' +
        'var __mcp_ops = 0;\n' +
        'var __mcp_start = +new Date();\n' +
        'if (typeof __MCP_MAX_OPS === "undefined") var __MCP_MAX_OPS = 500000;\n' +
        'if (typeof __MCP_MAX_MS  === "undefined") var __MCP_MAX_MS  = 25000;\n' +
        'function __mcp_check() {\n' +
        '  if (++__mcp_ops > __MCP_MAX_OPS)\n' +
        '    throw new Error("MCP_SAFETY: Exceeded " + __MCP_MAX_OPS + " ops. Possible infinite loop.");\n' +
        '  if (__mcp_ops % 1000 === 0 && (+new Date() - __mcp_start) > __MCP_MAX_MS)\n' +
        '    throw new Error("MCP_SAFETY: Exceeded " + __MCP_MAX_MS + "ms wall-clock limit.");\n' +
        '}\n' +
        'function __mcp_snapshot(col) {\n' +
        '  var out = [];\n' +
        '  for (var _i = 0; _i < col.length; _i++) out.push(col[_i]);\n' +
        '  return out;\n' +
        '}\n' +
        'function __mcp_forEachSnapshot(col, fn) {\n' +
        '  var snap = __mcp_snapshot(col);\n' +
        '  for (var _i = 0; _i < snap.length; _i++) { __mcp_check(); fn(snap[_i], _i); }\n' +
        '}\n\n';

    return preamble + scriptStr;
}

/**
 * Execute a JavaScript script string in Illustrator context
 * @param {string} scriptStr - The JavaScript code to execute
 * @returns {string} - JSON string of the result
 */
function executeScript(scriptStr, transport, effects) {
    // Q6: effects by snapshot, only when the request asks (effects.jsx). The
    // snapshots surround the guarded script, so its loop guard stays in place.
    var fxBefore = null, fxAfter = null;
    var fxBudget = effects && typeof effects.budget === "number" && typeof mcpEffectsSnapshot === "function"
        ? effects.budget : 0;
    var fxTag = fxBudget > 0 && typeof effects.tag === "number" ? effects.tag : 0;
    // I3b (experimental): after-state rows for the changed items, from the same two snapshots.
    var fxRows = fxBudget > 0 && typeof effects.rows === "number" ? effects.rows : 0;
    function withFacts(text) {
        var ownership = typeof mcpOwnAllRecords === "function";
        if (!ownership && !fxBefore) return text;
        var envelope = JSON.parse(text);
        if (ownership) envelope.hostFacts = {ownership:mcpOwnAllRecords()};
        if (fxBefore) {
            // Library functions evaluated with the script are visible in this scope only.
            var fxIssue = typeof mcpIssueHandle === "function" ? mcpIssueHandle : null;
            try { fxAfter = fxAfter || mcpEffectsSnapshot(fxBudget, fxRows ? {fields: true} : null); envelope.hostEffects = mcpEffectsDiff(fxBefore, fxAfter, fxRows ? {rows: fxRows, issue: fxIssue} : null); }
            catch (eFx) { envelope.hostEffects = {coverage:"untracked", reason:"snapshot failed: " + eFx.message}; }
            if (fxTag > 0 && envelope.hostEffects.coverage === "partial" && typeof mcpEffectsTag === "function") {
                try { envelope.hostEffects.tagging = mcpEffectsTag(fxAfter, envelope.hostEffects, fxTag); }
                catch (eTag) { envelope.hostEffects.tagging = {tagged:0, error:String(eTag.message || eTag)}; }
            }
        }
        return JSON.stringify(envelope);
    }
    try {
        if (transport) {
            // Use the existing document identity rule. Its source is supplied
            // by the Python library resolver, never a second name-based rule.
            eval(transport.bindingPrelude);
            transport.documentId = mcpDocBind({ label: "payload" }).token || "none";
            if (transport.expectedDocumentId && transport.expectedDocumentId !== transport.documentId) {
                throw new Error("MCP_PAYLOAD_DOCUMENT_MISMATCH");
            }
        }
        // Wrap with safety guard to prevent infinite-loop crashes
        var safeScript = wrapWithSafetyGuard(scriptStr);

        if (fxBudget > 0) {
            try { fxBefore = mcpEffectsSnapshot(fxBudget, fxRows ? {fields: true} : null); } catch (eFx0) { fxBefore = null; }
        }
        // Execute the script
        var result = eval(safeScript);
        if (fxBefore) {
            try { fxAfter = mcpEffectsSnapshot(fxBudget, fxRows ? {fields: true} : null); } catch (eFx1) { fxAfter = null; }
        }

        // Contract-validated passthrough: if the script already returned
        // a JSON string matching the internal envelope contract, pass it
        // through directly. This eliminates double-serialization for
        // wrap_script() results and SOC batch reports.
        if (typeof result === 'string') {
            try {
                var parsed = JSON.parse(result);
                if (typeof parsed === 'object' && parsed !== null) {
                    var isEnvelope =
                        (parsed.ok === true && 'data' in parsed) ||
                        (parsed.ok === false && 'error' in parsed);
                    if (isEnvelope) return withFacts(result);
                }
            } catch (pe) { /* not JSON, fall through */ }
        }

        // Bare return value — wrap in standard envelope.
        // T11: a null/undefined result is a VALID outcome (a script that only
        // performs side effects), not a failure, so it is reported as data:null
        // rather than being conflated with an error.
        if (result === undefined) result = null;

        // Geometry extractors already serialize once to a JSON string. Preserve
        // it exactly when the result travels by file handoff; serialization
        // limits remain disclosed for transport-less requests and DOM objects.
        var serialized = transport && typeof result === "string" ?
            { value: result, truncated: false } : mcpSerializeResult(result);
        var envelope = { ok: true, data: serialized.value };
        // Any limit that was applied is disclosed, never applied silently.
        if (serialized.truncated) {
            envelope.truncation = serialized.truncation;
        }
        return withFacts(JSON.stringify(envelope));

    } catch (e) {
        // Matches required internal fields; name is extra (useful signal)
        // thrown:true tells the server this envelope came from the catch
        // block, so a thrown script is never mistaken for a returned value.
        return withFacts(JSON.stringify({
            ok: false,
            thrown: true,
            error: { message: e.message, line: e.line || null, name: e.name || null }
        }));
    }
}

/**
 * Safe dispatcher for MCP commands (No text concatenation)
 * @param {string} command - The command name
 * @param {object} payload - The arguments object
 * @returns {string} - JSON string of the result
 */
function mcp_dispatch(command, payload) {
    try {
        // Dispatch logic here. For now, we only have simple commands,
        // but this extensibility point allows for mapping string commands
        // to specific functions without 'eval'

        switch (command) {
            case 'ping':
                return ping();
            case 'execute_script':
                // For 'execute_script', we sadly still need eval for arbitrary code,
                // but at least the envelope was safely unpacked
                return executeScript(payload.script);
            default:
                return JSON.stringify({ error: "Unknown command: " + command });
        }
    } catch (e) {
        return JSON.stringify({ error: e.message });
    }
}

/**
 * Handle a full MCP request envelope
 * @param {object} request - The full request object {id, script, command...}
 * @returns {string} - JSON result
 */
function mcp_handle_request(request) {
    if (request.transport && request.transport.handoff === MCP_TRANSPORT.fileHandoff.version) {
        return mcp_file_execute(request);
    }
    // File handoff is the only result transport; paging (payload-v1) was removed.
    if (request.transport) return JSON.stringify({payloadError: "unsupported_transport"});
    // A request without transport (from services before 4.1): the result
    // travels in the completion frame.
    if (request.script) {
        return executeScript(request.script, null, request.effects);
    }
    // Future: handle structured commands safely
    return JSON.stringify({ error: "No script provided" });
}

/* Identifies this Illustrator session; a frame from an earlier one is stale. */
function _mcpHostSession() {
    if (!$.global.__mcpHostSessionV1) {
        $.global.__mcpHostSessionV1 = "host_" + (+new Date()).toString(16) + "_" + Math.floor(Math.random() * 0x7fffffff).toString(16);
    }
    return $.global.__mcpHostSessionV1;
}

/* Q5 file handoff: publish the result as a request-owned UTF-8 file.
 * Written to <name>.tmp, closed, then renamed. Rename never replaces a file
 * (probe C4), and an existing final name is refused before the script runs,
 * so a name is published at most once. The frame carries only the length and
 * the correlation; the server reads, settles, deletes, then acknowledges.
 */
function mcp_file_execute(request) {
    var options = request.transport, tmp = null;
    try {
        if (typeof request.id !== 'number' || request.id % 1 !== 0 || request.id < 1 || request.id > 9007199254740991) throw new Error('invalid_request_identity');
        var identities = [request.jobId, request.requestToken, options.sessionId];
        for (var i = 0; i < identities.length; i++) {
            if (!_mcpIdentity(identities[i])) throw new Error("invalid_payload_identity");
        }
        if (options.hostSession && options.hostSession !== _mcpHostSession()) throw new Error("stale_host_session");
        if (typeof options.fileName !== 'string' || !/^r-[a-f0-9]{40}\.json$/.test(options.fileName)) throw new Error("invalid_file_name");
        var dir = new Folder(options.handoffDir);
        if (!dir.exists) throw new Error("handoff_dir_missing");
        if (new File(dir.fsName + "/" + options.fileName).exists) throw new Error("handoff_file_exists");
        var text = executeScript(request.script, options, request.effects);
        tmp = new File(dir.fsName + "/" + options.fileName + ".tmp");
        tmp.encoding = "UTF-8";
        tmp.lineFeed = "Unix";
        if (!tmp.open("w")) throw new Error("handoff_open_failed: " + tmp.error);
        var wrote = tmp.write(text);
        tmp.close();
        if (!wrote) throw new Error("handoff_write_failed: " + tmp.error);
        var length = new File(tmp.fsName).length;
        if (length > MCP_TRANSPORT.fileHandoff.maxBytes) throw new Error("payload_size_limit");
        if (!tmp.rename(options.fileName)) throw new Error("handoff_rename_failed: " + tmp.error);
        tmp = null;
        return JSON.stringify({fileHandoff:{version:MCP_TRANSPORT.fileHandoff.version, jobId:request.jobId,
            requestId:request.id, requestToken:request.requestToken, sessionId:options.sessionId,
            hostSession:_mcpHostSession(), documentId:options.documentId || "none",
            fileName:options.fileName, byteLength:length}});
    } catch (e) {
        if (tmp && tmp.exists) { try { tmp.remove(); } catch (ignored) {} }
        return JSON.stringify({payloadError:String(e.message || e)});
    }
}

/* An opaque identity: a nonempty string of at most 256 UTF-16 units, no unpaired surrogate. */
function _mcpIdentity(value) {
    if (typeof value !== 'string' || !value || value.length > 256) return false;
    for (var i = 0; i < value.length; i++) {
        var code = value.charCodeAt(i);
        if (code >= 0xD800 && code <= 0xDBFF) {
            var next = value.charCodeAt(++i);
            if (!(next >= 0xDC00 && next <= 0xDFFF)) return false;
        } else if (code >= 0xDC00 && code <= 0xDFFF) return false;
    }
    return true;
}

function ping() {
    return JSON.stringify({
        pong: true,
        app: app.name,
        version: app.version,
        libs: ["host.jsx"]
    });
}

/* ==================== Result serialisation (T11) ====================
 *
 * Ordinary JavaScript values returned by a script must survive intact.
 *
 * The previous implementation routed EVERY object through an Illustrator DOM
 * property whitelist, so a plain result was destroyed on the way out:
 *   ({answer: 42, items: [1,2,3]})  ->  "[object Object]"
 * because none of the whitelisted DOM properties existed and the fallback was
 * String(obj). Arrays were silently cut to 100 elements with no indication,
 * and depth > 5 became the literal string '[Max depth reached]'. That is why
 * so many scripts hand-roll JSON.stringify — and why measurement results
 * arrived empty.
 *
 * The fix is to tell the two kinds of value apart. Measured in Illustrator
 * 30.7.0:
 *
 *   plain object  reflect.name === "Object",   typeof typename === "undefined"
 *   plain array   reflect.name === "Array",    obj instanceof Array
 *   DOM item      reflect.name === "PathItem", typename === "PathItem"
 *
 * Plain values are preserved losslessly; host objects keep the whitelist
 * extraction, which is genuinely useful for them. Limits still exist, but
 * every one of them is now REPORTED rather than applied silently.
 */

var MCP_SER_MAX_DEPTH = 12;      /* plain JSON legitimately nests */
var MCP_SER_MAX_NODES = 20000;   /* total values across the whole result */
var MCP_SER_MAX_ARRAY = 5000;    /* elements per array */
var MCP_SER_MAX_KEYS = 1000;     /* keys per object */
var MCP_SER_MAX_STRING = 100000; /* characters per string */

/** Collected truncation notes for the serialisation currently in progress. */
var _mcpSerNotes = [];
var _mcpSerNodes = 0;

function _mcpSerNote(path, reason, kept, total) {
    if (_mcpSerNotes.length >= 50) return;
    var note = { path: path || '$', reason: reason };
    if (kept !== undefined) note.kept = kept;
    if (total !== undefined) note.total = total;
    _mcpSerNotes.push(note);
}

/**
 * Is this a plain JSON-ish value rather than an Illustrator host object?
 */
function _mcpIsPlainObject(obj) {
    try {
        if (obj.reflect && obj.reflect.name === 'Object') return true;
    } catch (e) { /* reflect may be unavailable */ }
    try {
        if (typeof obj.typename === 'string') return false;
    } catch (e) { /* host objects can throw on property access */ }
    try {
        if (obj.constructor === Object) return true;
    } catch (e) { }
    return false;
}

function _mcpIsPlainArray(obj) {
    if (obj instanceof Array) return true;
    try {
        if (obj.reflect && obj.reflect.name === 'Array') return true;
    } catch (e) { }
    return false;
}

/* Properties worth extracting from an Illustrator DOM object. */
var MCP_DOM_PROPS = ['name', 'typename', 'width', 'height', 'left', 'top',
    'bounds', 'geometricBounds', 'visibleBounds', 'visible', 'hidden', 'locked',
    'selected', 'opacity', 'fillColor', 'strokeColor', 'strokeWidth',
    'contents', 'note', 'length', 'index'];

/**
 * Convert a value for transport.
 *
 * @param {*} obj - value to convert
 * @param {number} depth - current recursion depth
 * @param {string} path - JSON-path-ish location, used in truncation notes
 * @returns {*} - a JSON-serialisable value
 */
function convertToPlainObject(obj, depth, path) {
    if (depth === undefined) depth = 0;
    if (path === undefined) path = '$';

    if (obj === null || obj === undefined) return null;

    var t = typeof obj;
    if (t === 'function') return undefined;

    if (t === 'string') {
        if (obj.length > MCP_SER_MAX_STRING) {
            _mcpSerNote(path, 'string_truncated', MCP_SER_MAX_STRING, obj.length);
            return obj.substring(0, MCP_SER_MAX_STRING);
        }
        return obj;
    }

    if (t === 'number' || t === 'boolean') {
        /* NaN/Infinity are not representable in JSON — say so rather than
         * emitting a token that parses as null on the other side. */
        if (t === 'number' && !isFinite(obj)) {
            _mcpSerNote(path, 'non_finite_number');
            return null;
        }
        return obj;
    }

    if (t !== 'object') return String(obj);

    if (++_mcpSerNodes > MCP_SER_MAX_NODES) {
        _mcpSerNote(path, 'node_budget_exhausted', MCP_SER_MAX_NODES);
        return null;
    }

    if (depth > MCP_SER_MAX_DEPTH) {
        _mcpSerNote(path, 'max_depth', MCP_SER_MAX_DEPTH);
        return null;
    }

    /* --- Dates serialise as ISO-ish strings --- */
    try {
        if (obj instanceof Date) return obj.toString();
    } catch (e) { }

    /* --- Arrays (plain, or an Illustrator collection) --- */
    if (_mcpIsPlainArray(obj) ||
        (obj.length !== undefined && typeof obj.length === 'number' &&
         !_mcpIsPlainObject(obj))) {
        var out = [];
        var total = obj.length;
        var len = total < MCP_SER_MAX_ARRAY ? total : MCP_SER_MAX_ARRAY;
        for (var i = 0; i < len; i++) {
            try {
                out.push(convertToPlainObject(obj[i], depth + 1, path + '[' + i + ']'));
            } catch (e) {
                out.push(null);
                _mcpSerNote(path + '[' + i + ']', 'read_error: ' + e.message);
            }
        }
        if (total > len) {
            _mcpSerNote(path, 'array_truncated', len, total);
        }
        return out;
    }

    /* --- Plain object: preserve every own property --- */
    if (_mcpIsPlainObject(obj)) {
        var plain = {};
        var keys = 0;
        for (var k in obj) {
            if (!obj.hasOwnProperty(k)) continue;
            if (keys >= MCP_SER_MAX_KEYS) {
                _mcpSerNote(path, 'object_truncated', MCP_SER_MAX_KEYS);
                break;
            }
            try {
                var v = convertToPlainObject(obj[k], depth + 1, path + '.' + k);
                if (v !== undefined) { plain[k] = v; keys++; }
            } catch (e) {
                _mcpSerNote(path + '.' + k, 'read_error: ' + e.message);
            }
        }
        return plain;
    }

    /* --- Illustrator host object: whitelist extraction --- */
    var result = {};
    var extracted = 0;
    for (var p = 0; p < MCP_DOM_PROPS.length; p++) {
        var prop = MCP_DOM_PROPS[p];
        try {
            var val = obj[prop];
            if (val === undefined || typeof val === 'function') continue;
            result[prop] = convertToPlainObject(val, depth + 1, path + '.' + prop);
            extracted++;
        } catch (e) {
            /* Property not readable on this object type — expected, skip. */
        }
    }

    if (extracted === 0) {
        _mcpSerNote(path, 'unrecognised_object');
        try { return String(obj); } catch (e) { return '[Object]'; }
    }
    return result;
}

/**
 * Serialise a script result, reporting any truncation explicitly.
 *
 * @param {*} value
 * @returns {Object} {value, truncated, truncation}
 */
function mcpSerializeResult(value) {
    _mcpSerNotes = [];
    _mcpSerNodes = 0;
    var converted;
    try {
        converted = convertToPlainObject(value, 0, '$');
    } catch (e) {
        _mcpSerNote('$', 'serialisation_failed: ' + e.message);
        converted = null;
    }
    return {
        value: converted === undefined ? null : converted,
        truncated: _mcpSerNotes.length > 0,
        truncation: _mcpSerNotes
    };
}

/**
 * Helper function to get document info
 * @returns {string} - JSON string with document information
 */
function getDocumentInfo() {
    try {
        if (app.documents.length === 0) {
            return JSON.stringify({ error: 'No documents open' });
        }

        var doc = app.activeDocument;
        return JSON.stringify({
            name: doc.name,
            path: doc.path ? doc.path.fsName : '',
            width: doc.width,
            height: doc.height,
            artboards: doc.artboards.length,
            layers: doc.layers.length
        });
    } catch (e) {
        return JSON.stringify({ error: e.message });
    }
}

/**
 * Test function to verify ExtendScript is working
 * @returns {string} - Test result
 */
function testConnection() {
    return JSON.stringify({
        ok: true,
        data: {
            app: app.name,
            version: app.version,
            documentsOpen: app.documents.length
        },
        operation: "test_connection"
    });
}

/**
 * The per-session secret the Python bridge requires on the panel socket.
 *
 * The server writes `~/.illustrator-mcp/panel-token-<port>.json` when it starts listening
 * and deletes it when it stops. Reading it proves the panel runs as the same local user;
 * a web page can open a socket to 127.0.0.1 but cannot read that file. The token travels
 * as the WebSocket subprotocol `mcp.token.<secret>`, which the server echoes back.
 *
 * Read on every connection attempt, so a restarted server's new token is picked up
 * without reloading the panel.
 */
export const TOKEN_PROTOCOL_PREFIX = 'mcp.token.';

interface NodeRuntime {
    __adobe_cep__?: unknown;
    cep_node?: { require: (name: string) => any };
    require?: (name: string) => any;
}

export function tokenFilePath(endpoint: string, join: (...parts: string[]) => string, home: string): string | null {
    const match = /:(\d{1,5})\/?$/.exec(endpoint);
    return match ? join(home, '.illustrator-mcp', `panel-token-${match[1]}.json`) : null;
}

/** Parse the token file; returns null for anything that is not `{"token": "<url-safe>"}`. */
export function parseTokenFile(text: string): string | null {
    try {
        const data: unknown = JSON.parse(text.replace(/^﻿/, ''));
        if (data && typeof data === 'object' && 'token' in data) {
            const token = (data as { token: unknown }).token;
            if (typeof token === 'string' && /^[A-Za-z0-9_-]{16,128}$/.test(token)) return token;
        }
    } catch { /* fall through */ }
    return null;
}

/** Subprotocols to offer for `endpoint`: the token when the file exists, otherwise none. */
export function panelTokenProtocols(runtime: NodeRuntime, endpoint: string): string[] {
    if (!runtime.__adobe_cep__) return [];
    try {
        const nodeRequire = runtime.cep_node?.require || runtime.require;
        if (typeof nodeRequire !== 'function') return [];
        const fs = nodeRequire('fs');
        const path = nodeRequire('path');
        const os = nodeRequire('os');
        const file = tokenFilePath(endpoint, path.join, os.homedir());
        if (!file) return [];
        const token = parseTokenFile(fs.readFileSync(file, 'utf8'));
        return token ? [TOKEN_PROTOCOL_PREFIX + token] : [];
    } catch {
        // Missing file: the server is not running yet, or runs with PANEL_TOKEN=off.
        return [];
    }
}

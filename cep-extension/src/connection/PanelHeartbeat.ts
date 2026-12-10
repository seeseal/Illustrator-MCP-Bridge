/**
 * A heartbeat file the server can read without a socket: `~/.illustrator-mcp/panel-heartbeat.json`.
 *
 * It lets `illustrator_verify_connection` tell "the panel is not loaded" (no file, or a stale one)
 * apart from "the panel is loaded but cannot reach the server" (a fresh file whose status is not
 * connected), and say which of the two the user has to fix. Written on every connection change
 * and every few seconds; the write is atomic (temporary file, then rename).
 */

export interface HeartbeatState {
    status: string;
    endpoint: string;
    failure?: string | null;
    failures?: number;
    closeCode?: number | null;
    detail?: string;
}

interface NodeRuntime {
    __adobe_cep__?: unknown;
    cep_node?: { require: (name: string) => any };
    require?: (name: string) => any;
}

export const HEARTBEAT_INTERVAL_MS = 5000;

export function heartbeatRecord(state: HeartbeatState, now: number, pid: number | null, version: string | null) {
    return {
        writtenAt: new Date(now).toISOString(), writtenAtMs: now, intervalMs: HEARTBEAT_INTERVAL_MS,
        status: state.status, endpoint: state.endpoint, failure: state.failure ?? null,
        failures: state.failures ?? 0, closeCode: state.closeCode ?? null, detail: state.detail ?? null,
        pid, hostVersion: version,
    };
}

/** A writer bound to the CEP Node runtime, or null outside CEP (browser preview, tests). */
export function heartbeatWriter(runtime: NodeRuntime, hostVersion: () => string | null):
        ((state: HeartbeatState) => void) | null {
    if (!runtime.__adobe_cep__) return null;
    const nodeRequire = runtime.cep_node?.require || runtime.require;
    if (typeof nodeRequire !== 'function') return null;
    let fs: any, path: any, os: any;
    try { fs = nodeRequire('fs'); path = nodeRequire('path'); os = nodeRequire('os'); } catch { return null; }
    const dir = path.join(os.homedir(), '.illustrator-mcp');
    const file = path.join(dir, 'panel-heartbeat.json');
    const pid = typeof (globalThis as any).process?.pid === 'number' ? (globalThis as any).process.pid : null;
    return state => {
        try {
            if (!fs.existsSync(dir)) fs.mkdirSync(dir, { recursive: true });
            const tmp = file + '.tmp';
            fs.writeFileSync(tmp, JSON.stringify(heartbeatRecord(state, Date.now(), pid, hostVersion()), null, 2));
            fs.renameSync(tmp, file);
        } catch { /* diagnostics only: never break the panel over a file write */ }
    };
}

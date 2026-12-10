import { ConnectionSnapshot, selectConnectionControl } from '../connection/ConnectionController';

export interface LogEntry {
    id: string;
    /** Time the row was opened; a settled connection row carries the time it settled. */
    timestamp: string;
    message: string;
    type: 'info' | 'success' | 'error' | 'warning' | 'debug';
    kind: 'note' | 'connection' | 'command';
    /** Secondary text, shown on demand. */
    detail?: string;
    /** Commands only. */
    state?: 'running' | 'ok' | 'failed';
    durationMs?: number;
}
type Draft = Pick<LogEntry, 'message' | 'type'> & Partial<Pick<LogEntry, 'kind' | 'detail' | 'state' | 'durationMs'>>;

/**
 * The rows the panel shows. A row is revised in place while its subject is
 * still in progress, so one outage or one command occupies one row however
 * long it lasts.
 */
export class ActivityLog {
    entries: readonly LogEntry[] = [];
    private sequence = 0;
    /** The connection attempt series that has not yet been admitted or abandoned. */
    private series: {id: string; since: string; lost: boolean} | null = null;

    constructor(
        private readonly now: () => number,
        private readonly endpoint: string | null,
        private readonly logger?: (message: string, type: LogEntry['type']) => void,
    ) {}

    private stamp() {
        return new Date(this.now()).toLocaleTimeString('en-US', {
            hour12:false, hour:'2-digit', minute:'2-digit', second:'2-digit'});
    }
    add(draft: Draft): string {
        const id = String(++this.sequence);
        this.entries = [...this.entries, {kind:'note' as const, ...draft, id, timestamp:this.stamp()}].slice(-100);
        this.logger?.(draft.message, draft.type);
        return id;
    }
    revise(id: string, patch: Partial<Omit<LogEntry, 'id' | 'kind'>>) {
        this.entries = this.entries.map(entry => entry.id === id ? {...entry, ...patch} : entry);
        const revised = this.entries.find(entry => entry.id === id);
        if (revised && (patch.message !== undefined || patch.state !== undefined)) {
            this.logger?.(revised.state ? `${revised.message} [${revised.state}]` : revised.message, revised.type);
        }
    }

    private progress(draft: Draft, lost = false) {
        if (this.series) this.revise(this.series.id, draft);
        else this.series = {id:this.add({...draft, kind:'connection'}), since:this.stamp(), lost};
    }
    private settle(draft: Draft) {
        if (this.series) this.revise(this.series.id, {...draft, timestamp:this.stamp()});
        else this.add({...draft, kind:'connection'});
        this.series = null;
    }

    /** Narrate one transport transition. Returns whether any row changed. */
    connection(previous: ConnectionSnapshot, next: ConnectionSnapshot): boolean {
        const before = this.entries;
        const at = this.endpoint ?? 'the configured endpoint';
        if (next.failure) {
            const repeated = previous.failure === next.failure && previous.detail === next.detail
                && previous.attempt === next.attempt;
            if (!repeated) {
                const control = selectConnectionControl(next);
                this.settle({message:control.statusLabel, detail:control.statusText,
                    type:next.failure === 'conflict' ? 'warning' : 'error'});
            }
        } else if (next.status === 'connected') {
            if (previous.status !== 'connected') {
                const lost = this.series?.lost === true;
                // After a loss, the loss itself is the first counted failure.
                const attempts = lost ? previous.failures : previous.failures + 1;
                const outage = previous.failures > 0 && this.series ? `, unreachable since ${this.series.since}` : '';
                this.settle({message:`${lost ? 'Reconnected' : 'Connected'}${attempts > 1 ? ` after ${attempts} attempts` : ''}`,
                    detail:`${at}${outage}`, type:'success'});
            }
        } else if (!next.wanted) {
            if (previous.wanted) {
                this.settle({message:'Disconnected', type:'info',
                    detail:'Automatic reconnect is paused. Running Illustrator requests continue.'});
            }
        } else {
            const lost = previous.status === 'connected' || this.series?.lost === true;
            const connecting = next.status === 'connecting';
            let message = 'Connecting…';
            if (lost) {
                const retries = connecting ? next.failures : next.failures - 1;
                message = retries > 0 ? `Connection lost · reconnect attempt ${retries}` : 'Connection lost · reconnecting';
            } else if (next.failures > 0) {
                message = `Waiting for server · attempt ${connecting ? next.failures + 1 : next.failures}`;
            }
            const code = next.closeCode === null ? '' : ` Last close code ${next.closeCode}.`;
            const detail = next.failures > 0
                ? `Server not reachable at ${at}. Retrying every 3 seconds.${code}` : at;
            this.progress({message, detail, type:'info'}, lost);
        }
        return this.entries !== before;
    }
}

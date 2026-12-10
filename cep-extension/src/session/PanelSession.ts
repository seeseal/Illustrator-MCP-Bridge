import { ConnectionController, ConnectionOptions, ConnectionSnapshot, selectConnectionControl } from '../connection/ConnectionController';
import type { EndpointConfig } from '../connection/EndpointConfig';
import { TRANSPORT } from '../transport/constants';
import { fileHandoffProblem } from '../transport/fileHandoff';
import { validateInbound } from '../transport/inbound';
import { ControlStatus, CONTROL_CAPABILITY, CONTROL_RESPONSE, EXECUTION_CAPABILITY } from './ControlStatus';
import { ActivityLog, LogEntry } from './ActivityLog';

export type { LogEntry } from './ActivityLog';

export type ConnectionStatus = ConnectionSnapshot['status'];

/** The CEP host: `CSInterface.evalScript`. */
export interface HostEvaluator {
    evalScript(script: string, callback?: (result: string) => void): void;
}

// Response types for streaming
interface ProgressResponse {
    id: number;
    type: typeof TRANSPORT.frames.progress;
    index: number;
    total?: number;
    message?: string;
    requestToken?: string;
}

interface CompleteResponse {
    id: number;
    type: typeof TRANSPORT.frames.complete;
    command: string;
    result?: any;
    error?: string;
    payloadError?: string;
    duration: number;
    requestToken?: string;
    jobId?: string;
    connectionGeneration?: number;
    fileHandoff?: any; // Q5: length and correlation of a published result file.
    evaluationEvidence?: any;
    evaluationRevision?: number;
}


export type SessionClock = ConnectionOptions['clock'] & {
    now(): number;
    monotonicNow(): number;
}
export type SessionTransport = Pick<ConnectionController, 'getSnapshot' | 'subscribe' | 'connect' | 'disconnect' | 'dispose' | 'send'>;
export interface PanelSessionOptions {
    endpointConfig: EndpointConfig;
    host: HostEvaluator | null;
    clock: SessionClock;
    createTransport(options: Omit<ConnectionOptions, 'createSocket'>): SessionTransport;
    logger?: (message: string, type: LogEntry['type']) => void;
}
export interface PanelSnapshot {
    status: ConnectionStatus;
    endpointConfig: EndpointConfig;
    connectionControl: ReturnType<typeof selectConnectionControl>;
    logs: readonly LogEntry[];
    /**
     * What Illustrator is occupied with. `delivering` means the script has
     * returned but the server has not yet acknowledged its result, which
     * still blocks the next request.
     */
    work: {state: 'idle' | 'running' | 'delivering'; command: string | null};
}

/** Host work and its unacknowledged completions belong to the panel lifetime. */
export class PanelSession {
    private controller: SessionTransport;
    private host: HostEvaluator | null;
    private isExecuting = false;
    private activeRequestId: number | null = null;
    private activeCommand: string | null = null;
    private connectedAt = 0;
    private completions = new Map<string, CompleteResponse>();
    private connection: ConnectionSnapshot = {status:'disconnected', wanted:false, failure:null, attempt:0, failures:0, closeCode:null};
    private activity: ActivityLog;
    private listeners = new Set<() => void>();
    private snapshot: PanelSnapshot;
    private unsubscribeTransport: () => void;
    private disposed = false;
    private controlStatus: ControlStatus;

    constructor(private readonly options: PanelSessionOptions) {
        this.host = options.host;
        this.controlStatus = new ControlStatus(() => options.clock.monotonicNow());
        this.activity = new ActivityLog(() => options.clock.now(), options.endpointConfig.endpoint, options.logger);
        this.snapshot = this.makeSnapshot();
        this.controller = options.createTransport({
            endpointConfig: options.endpointConfig, clock: options.clock,
            log: this.addLog, onMessage: this.onMessage, heartbeat: this.heartbeat,
            onConnected: () => {
                this.connectedAt = options.clock.now();
                this.controller.send(this.heartbeat());
                this.completions.forEach(this.submitCompletion);
            },
        });
        this.unsubscribeTransport = this.controller.subscribe(connection => {
            const previous = this.connection;
            this.connection = connection;
            this.activity.connection(previous, connection);
            this.publish();
        });
        this.addLog(`Endpoint configuration: ${options.endpointConfig.source}`, 'info');
    }

    private makeSnapshot(): PanelSnapshot {
        return {status:this.connection.status, endpointConfig:this.options.endpointConfig,
            connectionControl:selectConnectionControl(this.connection), logs:this.activity.entries,
            work:{state:this.isExecuting ? 'running' : this.completions.size ? 'delivering' : 'idle',
                command:this.activeCommand}};
    }
    private publish = () => {
        this.snapshot = this.makeSnapshot();
        this.listeners.forEach(listener => listener());
    };
    getSnapshot = () => this.snapshot;
    subscribe = (listener: () => void) => {
        if (!this.disposed) this.listeners.add(listener);
        return () => {this.listeners.delete(listener);};
    };
    connect = () => this.controller.connect();
    disconnect = () => this.controller.disconnect();
    // Panel shutdown only. React subscribers must never dispose this owner.
    dispose = () => {
        if (this.disposed) return;
        this.disposed = true;
        this.unsubscribeTransport();
        this.controller.dispose();
        this.listeners.clear();
    };
    private addLog = (message: string, type: LogEntry['type'] = 'info') => {
        this.activity.add({message, type});
        this.publish();
    };
    private submitCompletion = (response: CompleteResponse) => {
        const transport = this.controller;
        const attempt = transport.getSnapshot().attempt;
        try {
            if (transport.getSnapshot().attempt === attempt) transport.send(JSON.stringify(response));
        } catch (_) { /* Serialization failure retains the completion. */ }
    };
    private sendCompletion = (request: any, response: CompleteResponse) => {
        response.requestToken = request.requestToken;
        response.jobId = request.jobId;
        response.connectionGeneration = request.connectionGeneration;
        if (request.requestToken) this.completions.set(request.requestToken, response);
        this.submitCompletion(response);
    };
    private heartbeat = () => JSON.stringify({type:TRANSPORT.frames.heartbeat,
        busy:this.isExecuting || this.completions.size > 0, activeRequestId:this.activeRequestId,
        uptimeMs:this.options.clock.now() - this.connectedAt, panelSession:this.controlStatus.panelSession,
        capabilities:[TRANSPORT.fileHandoff.capability, CONTROL_CAPABILITY, EXECUTION_CAPABILITY]});
    executeScript = (script: string) => {
        if (this.disposed || this.isExecuting || this.completions.size) return;
        if (this.host) {
            this.isExecuting = true;
            this.activeCommand = 'panel script';
            this.publish();
            this.host.evalScript(script, () => {this.isExecuting = false; this.publish();});
        } else {
            this.addLog(`Mock execution: ${script}`, 'debug');
        }
    };
    // Safe dispatcher
    mcpDispatch = (command: string, payload: any) => {
        const payloadStr = JSON.stringify(payload)
            .replace(/\\/g, '\\\\')
            .replace(/'/g, "\\'")
            .replace(/"/g, '\\"');

        const script = `mcp_dispatch("${command}", JSON.parse("${payloadStr}"))`;
        this.executeScript(script);
    };


    private onMessage = (serialized: string) => {
        if (this.disposed) return;
        try {
            const data = JSON.parse(serialized);
            const kind = validateInbound(data);
            if (kind === 'control') {
                this.controller.send(JSON.stringify({type:CONTROL_RESPONSE, controlToken:data.controlToken,
                    snapshot:this.controlStatus.snapshot(this.isExecuting || this.completions.size > 0)}));
                return;
            }
            if (kind === 'ack') {
                const retained = this.completions.get(data.requestToken);
                // An ACK for the timed-out delivery must not discard a newer
                // completion that proves the outstanding callback arrived.
                if (retained?.evaluationRevision !== undefined && data.evaluationRevision !== retained.evaluationRevision) {
                    this.controller.send(this.heartbeat());
                    return;
                }
                this.completions.delete(data.requestToken);
                this.controlStatus.acknowledge(data.requestToken);
                this.controller?.send(this.heartbeat());
                this.publish();
                return;
            }

            // Handle script execution requests
            if (data.script && data.id) {
                // Busy guard: reject if already executing
                if (this.isExecuting || this.completions.size) {
                    if (this.controller) {
                        this.controller?.send(JSON.stringify({
                            id: data.id,
                            requestToken: data.requestToken,
                            jobId:data.jobId, connectionGeneration:data.connectionGeneration,
                            evaluationEvidence:data.executionEvidenceVersion === 1 ? {
                                version:1, panelSession:this.controlStatus.panelSession, kind:'refused',
                                originalCallback:false, outstandingTransport:[],
                            } : undefined,
                            type: TRANSPORT.frames.complete,
                            error: `BUSY: Script ${this.activeRequestId} still executing`,
                        }));
                        this.addLog(`Rejected request ${data.id}: busy`, 'warning');
                    }
                    return;
                }

                this.isExecuting = true;
                this.activeRequestId = data.id;
                const evaluation = this.controlStatus.begin(data);

                const cmdType = data.command?.type || 'script';
                const isStreaming = data.streaming === true;

                // One row per command: opened here, revised when it ends.
                this.activeCommand = cmdType;
                const row = this.activity.add({kind:'command', state:'running', type:'info',
                    message:cmdType, detail:isStreaming ? 'Streaming' : undefined});
                this.publish();

                // Measure execution time
                const startTime = this.options.clock.monotonicNow();

                // Execute via host script
                const script = `mcp_handle_request(${JSON.stringify(data)})`;

                if (this.host) {
                    let callbackAccepted = false;
                    this.host.evalScript(script, (result: string) => {
                        // A repeated callback must not clear a newer request's
                        // admission fence or publish an old result again.
                        if (callbackAccepted) return;
                        callbackAccepted = true;
                        this.controlStatus.originalEnded(evaluation);
                        const duration = Math.round(this.options.clock.monotonicNow() - startTime);
                        let parsedResult: any;
                        try { parsedResult = JSON.parse(result); }
                        catch (_) { parsedResult = {result}; }
                        const finish = (response: CompleteResponse) => {
                            this.isExecuting = false;
                            this.activeRequestId = null;
                            if (data.executionEvidenceVersion === 1) {
                                // No transport evaluation follows the script, so
                                // the first revision is the only one.
                                response.evaluationEvidence = this.controlStatus.evidence(evaluation);
                                response.evaluationRevision = 0;
                            }
                            this.controlStatus.retained(evaluation);
                            this.sendCompletion(data, response);
                            this.controller.send(this.heartbeat());
                            this.activity.revise(row, response.error
                                ? {state:'failed', type:'error', durationMs:duration, detail:String(response.error)}
                                : {state:'ok', type:'success', durationMs:duration});
                            this.publish();
                        };
                        if (data.transport?.handoff !== undefined) {
                            // Q5: the host published the result as a file. The
                            // completion carries only its length and correlation,
                            // and is retained and replayed like any other.
                            const problem = fileHandoffProblem(parsedResult.fileHandoff, data);
                            if (problem) {
                                finish({id:data.id, type:TRANSPORT.frames.complete, command:cmdType, duration,
                                    payloadError:parsedResult.payloadError || problem,
                                    error:`File handoff unavailable: ${parsedResult.payloadError || problem}`});
                                return;
                            }
                            finish({id:data.id, type:TRANSPORT.frames.complete, command:cmdType, duration,
                                fileHandoff:parsedResult.fileHandoff});
                            return;
                        }
                        if (isStreaming && Array.isArray(parsedResult.progress)) {
                            parsedResult.progress.forEach((update: any) => {
                                const progress: ProgressResponse = {id:data.id, requestToken:data.requestToken,
                                    type:TRANSPORT.frames.progress, index:update.index || 0, total:update.total, message:update.message};
                                this.controller?.send(JSON.stringify(progress));
                            });
                        }
                        finish({id:data.id, type:TRANSPORT.frames.complete, command:cmdType, duration,
                            result:parsedResult.result ?? parsedResult, error:parsedResult.error});
                    });
                } else {
                    this.addLog(`Simulated execution: ${data.script}`, 'debug');
                    // Follow the same completion/ACK lifecycle in browser previews.
                    this.options.clock.setTimeout(() => {
                        this.isExecuting = false;
                        this.activeRequestId = null;
                        this.controlStatus.originalEnded(evaluation);
                        this.controlStatus.retained(evaluation);
                        this.sendCompletion(data, {id:data.id, type:TRANSPORT.frames.complete, command:cmdType,
                            result:'Mock Success', duration:500});
                        this.activity.revise(row, {state:'ok', type:'success', durationMs:500});
                        this.publish();
                    }, 500);
                }
            }

        } catch (e) {
            this.addLog(`Error parsing message: ${e}`, 'error');
        }
    };

}

export const CONTROL_CAPABILITY = 'panel_control_status_v1';
export const CONTROL_REQUEST = 'control_status_request';
export const CONTROL_RESPONSE = 'control_status_response';
export const EXECUTION_CAPABILITY = 'execution_evidence_v1';

/**
 * Callback accounting only. This module cannot release execution admission.
 *
 * Results arrive by file handoff, so no transport evaluation follows a
 * script: `outstandingTransport` is always empty. The field stays on the wire
 * because services read it as part of execution evidence.
 */
export class ControlStatus {
    readonly panelSession = `${Date.now()}-${Math.random().toString(36).slice(2)}`;
    private requests = new Set<any>();
    constructor(private now: () => number) {}

    begin(request: any) {
        const state = {requestId:request.id, requestToken:request.requestToken ?? null,
            jobId:request.jobId ?? null, connectionGeneration:request.connectionGeneration ?? null,
            originalEvaluation:'pending', started:this.now(), retainedCompletion:false,
            acknowledged:false};
        this.requests.add(state);
        return state;
    }
    originalEnded(state: any) { state.originalEvaluation = 'callback_received'; }
    retained(state: any) { state.retainedCompletion = true; state.acknowledged = false; }
    evidence(_state: any) {
        return {version:1, panelSession:this.panelSession, kind:'callback', originalCallback:true,
            outstandingTransport:[]};
    }
    acknowledge(token: string) {
        this.requests.forEach(state => {
            if (state.requestToken !== token) return;
            state.retainedCompletion = false;
            state.acknowledged = true;
            this.prune(state);
        });
    }
    private prune(state: any) {
        if (state.acknowledged && state.originalEvaluation === 'callback_received') {
            this.requests.delete(state);
        }
    }
    snapshot(busy: boolean) {
        const now = this.now();
        return {version:1, panelSession:this.panelSession, busy,
            automaticRecovery:'unsupported_unqualified',
            manualRecovery:'docs/P0_HOST_LIFETIME.md#manual-recovery-when-callbacks-are-lost',
            truncated:this.requests.size > 128,
            requests:[...this.requests.values()].slice(0, 128).map(state => ({
                requestId:state.requestId, requestToken:state.requestToken, jobId:state.jobId,
                connectionGeneration:state.connectionGeneration,
                originalEvaluation:state.originalEvaluation, ageMs:Math.max(0, now - state.started),
                retainedCompletion:state.retainedCompletion,
                fenceReason:state.originalEvaluation === 'pending' ? 'original_callback_pending'
                    : state.retainedCompletion ? 'completion_ack_pending' : null,
                outstandingTransport:[],
            }))};
    }
}

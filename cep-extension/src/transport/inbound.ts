import { TRANSPORT } from './constants';
import { validIdentity as identity } from './fileHandoff';
import { CONTROL_REQUEST } from '../session/ControlStatus';

/** Reject malformed frames before they can change admission or reach the host. */
export function validateInbound(value: any): 'ack' | 'request' | 'control' {
    if (!value || typeof value !== 'object' || Array.isArray(value)) throw new Error('invalid frame');
    if (value.type === CONTROL_REQUEST) {
        if (!identity(value.controlToken) || Object.keys(value).length !== 2) throw new Error('invalid control request');
        return 'control';
    }
    if (value.type === TRANSPORT.frames.ack) {
        if (!identity(value.requestToken)) throw new Error('invalid completion ACK');
        if (value.evaluationRevision != null && (!Number.isSafeInteger(value.evaluationRevision) || value.evaluationRevision < 0)) {
            throw new Error('invalid evidence ACK revision');
        }
        return 'ack';
    }
    if (value.type != null || !Number.isSafeInteger(value.id) || value.id < 1 ||
        typeof value.script !== 'string' || !value.script) throw new Error('invalid host request');
    for (const key of ['requestToken', 'jobId']) {
        if (value[key] != null && !identity(value[key])) throw new Error('invalid request identity');
    }
    if (value.streaming != null && typeof value.streaming !== 'boolean') throw new Error('invalid streaming flag');
    if (value.executionEvidenceVersion != null && value.executionEvidenceVersion !== 1) throw new Error('invalid execution evidence version');
    if (value.transport != null) {
        // Q5 file handoff, the only result transport: the host writes into a
        // server-named directory under a name derived from the request token.
        // A request without transport (from services before 4.1) is answered
        // with its result in the complete frame.
        const transfer = value.transport;
        if (typeof transfer !== 'object' || Array.isArray(transfer) || transfer.handoff !== TRANSPORT.fileHandoff.version ||
            transfer.version !== undefined || transfer.payloadId !== undefined ||
            !identity(value.requestToken) || !identity(value.jobId) || !identity(transfer.sessionId) ||
            typeof transfer.handoffDir !== 'string' || !transfer.handoffDir || transfer.handoffDir.length > 1024 ||
            typeof transfer.fileName !== 'string' || !/^r-[a-f0-9]{40}\.json$/.test(transfer.fileName)) {
            throw new Error('invalid file handoff request');
        }
        for (const key of ['hostSession', 'expectedDocumentId']) {
            if (transfer[key] != null && !identity(transfer[key])) throw new Error('invalid transport identity');
        }
        if (transfer.bindingPrelude != null && typeof transfer.bindingPrelude !== 'string') {
            throw new Error('invalid binding prelude');
        }
    }
    return 'request';
}

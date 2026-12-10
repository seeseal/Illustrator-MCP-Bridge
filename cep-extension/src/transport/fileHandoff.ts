import { TRANSPORT } from './constants';

/** An opaque identity: a nonempty string of at most 256 UTF-16 units, no unpaired surrogate. */
export function validIdentity(value: unknown): value is string {
    if (typeof value !== 'string' || !value || value.length > 256) return false;
    for (let i = 0; i < value.length; i++) {
        const code = value.charCodeAt(i);
        if (code >= 0xD800 && code <= 0xDBFF) {
            const next = value.charCodeAt(++i);
            if (!(next >= 0xDC00 && next <= 0xDFFF)) return false;
        } else if (code >= 0xDC00 && code <= 0xDFFF) return false;
    }
    return true;
}

const FIELDS = ['version', 'jobId', 'requestId', 'requestToken', 'sessionId', 'hostSession',
    'documentId', 'fileName', 'byteLength'];

/**
 * Q5: check the host's file-handoff descriptor against the request it answers.
 * Returns null when it is usable, otherwise a short reason. The server repeats
 * every check and also reads the file; this only stops a malformed or foreign
 * descriptor from being retained and replayed as this request's completion.
 */
export function fileHandoffProblem(value: any, request: any): string | null {
    if (!value || typeof value !== 'object' || Array.isArray(value) ||
        Object.keys(value).length !== FIELDS.length ||
        FIELDS.some(key => !Object.prototype.hasOwnProperty.call(value, key))) return 'invalid_file_handoff';
    if (value.version !== TRANSPORT.fileHandoff.version) return 'unsupported_file_handoff';
    if (!Number.isInteger(value.byteLength) || value.byteLength < 0 ||
        value.byteLength > TRANSPORT.fileHandoff.maxBytes) return 'payload_size_limit';
    for (const key of ['jobId', 'requestToken', 'sessionId', 'hostSession', 'documentId']) {
        if (!validIdentity(value[key])) return 'invalid_identity';
    }
    const expected: Record<string, unknown> = {jobId:request.jobId, requestId:request.id,
        requestToken:request.requestToken, sessionId:request.transport?.sessionId,
        hostSession:request.transport?.hostSession, documentId:request.transport?.expectedDocumentId,
        fileName:request.transport?.fileName};
    for (const [key, wanted] of Object.entries(expected)) {
        if (wanted != null && value[key] !== wanted) return 'identity_mismatch';
    }
    return null;
}

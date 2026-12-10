import { createRoot } from "react-dom/client";
import App from "./App.tsx";
import { PanelSessionContext } from './hooks/useMCP';
import { PanelSession } from './session/PanelSession';
import type { HostEvaluator } from './session/PanelSession';
import { ConnectionController } from './connection/ConnectionController';
import { loadEndpointConfig } from './connection/EndpointConfig';
import { panelTokenProtocols } from './connection/PanelToken';
import { heartbeatWriter, HEARTBEAT_INTERVAL_MS } from './connection/PanelHeartbeat';

declare global {
    interface Window {
        __adobe_cep__: any;
        CSInterface: new () => HostEvaluator;
    }
}

// The page owns this instance, independently of React remounts or StrictMode.
const session = new PanelSession({
    endpointConfig: loadEndpointConfig(window),
    host: window.__adobe_cep__ ? new window.CSInterface() : null,
    clock: {
        now: () => Date.now(), monotonicNow: () => performance.now(),
        setTimeout: (fn, ms) => window.setTimeout(fn, ms),
        clearTimeout: id => window.clearTimeout(id),
        setInterval: (fn, ms) => window.setInterval(fn, ms),
        clearInterval: id => window.clearInterval(id),
    },
    createTransport: options => new ConnectionController({...options,
        createSocket: endpoint => new WebSocket(endpoint, panelTokenProtocols(window, endpoint))}),
    logger: () => {},
});
session.connect();

// Heartbeat file for illustrator_verify_connection (see PanelHeartbeat.ts).
const writeHeartbeat = heartbeatWriter(window, () => {
    try { return JSON.parse(window.__adobe_cep__.getHostEnvironment()).appVersion ?? null; } catch { return null; }
});
if (writeHeartbeat) {
    const beat = () => {
        const s = session.getSnapshot();
        writeHeartbeat({status: s.status, endpoint: s.endpointConfig.endpoint ?? "unconfigured"});
    };
    beat();
    session.subscribe(beat);
    const timer = window.setInterval(beat, HEARTBEAT_INTERVAL_MS);
    window.addEventListener('unload', () => {
        window.clearInterval(timer);
        writeHeartbeat({status: 'unloaded', endpoint: session.getSnapshot().endpointConfig.endpoint ?? "unconfigured"});
    }, {once:true});
}
window.addEventListener('unload', session.dispose, {once:true});
createRoot(document.getElementById("root")!).render(
    <PanelSessionContext.Provider value={session}><App /></PanelSessionContext.Provider>
);

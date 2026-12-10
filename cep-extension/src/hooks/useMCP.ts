import { createContext, useContext, useSyncExternalStore } from 'react';
import { PanelSession } from '../session/PanelSession';

export type { LogEntry, ConnectionStatus } from '../session/PanelSession';
export const PanelSessionContext = createContext<PanelSession | null>(null);

/** Subscribe only: host work outlives React mounting and subscription changes. */
export function useMCP() {
    const session = useContext(PanelSessionContext);
    if (!session) throw new Error('PanelSession provider is missing');
    const snapshot = useSyncExternalStore(session.subscribe, session.getSnapshot);
    return {...snapshot, connect:session.connect, disconnect:session.disconnect,
        executeScript:session.executeScript, mcpDispatch:session.mcpDispatch};
}

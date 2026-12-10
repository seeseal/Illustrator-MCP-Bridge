import { useSyncExternalStore } from 'react';
import { DEFAULT_SKIN, HostSkin, Palette, paletteFor, skinFromHostEnvironment } from './palette';

const THEME_CHANGED = 'com.adobe.csxs.events.ThemeColorChanged';
export interface HostTheme { palette: Palette; fontFamily: string; fontSize: number; }

const toTheme = (skin: HostSkin): HostTheme => ({
    palette:paletteFor(skin.background),
    fontFamily:[skin.fontFamily && `"${skin.fontFamily.replace(/"/g, '')}"`,
        '"Adobe Clean"', '"Segoe UI"', '-apple-system', 'system-ui', 'sans-serif'].filter(Boolean).join(', '),
    fontSize:skin.fontSize ?? 11,
});
const read = (): HostTheme => toTheme(window.__adobe_cep__
    ? skinFromHostEnvironment(window.__adobe_cep__.getHostEnvironment()) : DEFAULT_SKIN);

let current: HostTheme | null = null;
let listening = false;
const listeners = new Set<() => void>();
const getSnapshot = () => current ??= read();
function subscribe(listener: () => void) {
    listeners.add(listener);
    // The host keeps one registration for the page lifetime, like the session itself.
    if (!listening && window.__adobe_cep__) {
        listening = true;
        window.__adobe_cep__.addEventListener(THEME_CHANGED, () => {
            current = read();
            listeners.forEach(notify => notify());
        }, null);
    }
    return () => { listeners.delete(listener); };
}

/** Follows Edit > Preferences > User Interface > Brightness while the panel is open. */
export const useHostTheme = () => useSyncExternalStore(subscribe, getSnapshot);

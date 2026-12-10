/** Colours derived from the host panel background, so the panel follows Illustrator's UI brightness. */
export interface Palette {
    dark: boolean;
    background: string;
    text: string;
    textSecondary: string;
    textMuted: string;
    border: string;
    hover: string;
    success: string;
    accent: string;
    warning: string;
    danger: string;
}
export interface HostSkin {
    background: readonly [number, number, number];
    fontFamily?: string;
    fontSize?: number;
}

/** Illustrator's default "Medium Dark" brightness, used outside CEP. */
export const DEFAULT_SKIN: HostSkin = {background:[83, 83, 83]};

export function paletteFor([red, green, blue]: HostSkin['background']): Palette {
    const dark = (0.2126 * red + 0.7152 * green + 0.0722 * blue) / 255 < 0.5;
    const ink = dark ? '255,255,255' : '0,0,0';
    return {
        dark, background:`rgb(${red},${green},${blue})`,
        text:`rgba(${ink},${dark ? 0.92 : 0.87})`,
        textSecondary:`rgba(${ink},${dark ? 0.66 : 0.64})`,
        textMuted:`rgba(${ink},${dark ? 0.44 : 0.46})`,
        border:`rgba(0,0,0,${dark ? 0.28 : 0.16})`,
        hover:`rgba(${ink},0.07)`,
        // Status colours mark icons and dots only; they are tuned to stay
        // legible on the mid-grey themes, where saturated colours wash out.
        ...(dark ? {success:'#5fd08f', accent:'#6cb1ff', warning:'#f2b04a', danger:'#ff8078'}
            : {success:'#0a5c3d', accent:'#0a4aa0', warning:'#7a4500', danger:'#a31b22'}),
    };
}

/** Read `appSkinInfo` from a CEP host environment; anything unexpected falls back to the default. */
export function skinFromHostEnvironment(serialized: unknown): HostSkin {
    try {
        const skin = JSON.parse(String(serialized)).appSkinInfo;
        const color = skin.panelBackgroundColor.color;
        const channels = [color.red, color.green, color.blue].map(Number);
        if (channels.some(value => !Number.isFinite(value) || value < 0 || value > 255)) return DEFAULT_SKIN;
        const [red, green, blue] = channels.map(Math.round);
        return {background:[red, green, blue],
            fontFamily:typeof skin.baseFontFamily === 'string' && skin.baseFontFamily ? skin.baseFontFamily : undefined,
            fontSize:Number.isFinite(skin.baseFontSize) && skin.baseFontSize >= 9 && skin.baseFontSize <= 16
                ? skin.baseFontSize : undefined};
    } catch (_) { return DEFAULT_SKIN; }
}

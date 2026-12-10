import React, { useEffect, useMemo, useRef, useState } from 'react';
import { Zap, Activity } from 'lucide-react';
import { LogEntry, useMCP } from '../hooks/useMCP';
import { useHostTheme } from '../theme/useHostTheme';
import { Palette, paletteFor } from '../theme/palette';

// The message area keeps its own black terminal look whatever the host brightness.
const log = paletteFor([9, 9, 11]);
const MONO = '"SF Mono", "Fira Code", Menlo, Monaco, Consolas, monospace';

interface Row extends LogEntry { count: number; }

/** Repeated identical notes share a row; connection and command rows are already one row each. */
function groupRows(logs: readonly LogEntry[]): Row[] {
  const rows: Row[] = [];
  for (const log of logs) {
    const last = rows[rows.length - 1];
    if (last && log.kind === 'note' && last.kind === 'note' && last.message === log.message && last.type === log.type) {
      rows[rows.length - 1] = { ...last, count: last.count + 1, timestamp: log.timestamp };
    } else rows.push({ ...log, count: 1 });
  }
  return rows;
}

const formatDuration = (ms: number) => ms < 1000 ? `${ms} ms` : ms < 60000 ? `${(ms / 1000).toFixed(1)} s`
  : `${Math.floor(ms / 60000)} min ${Math.round((ms % 60000) / 1000)} s`;

function Spinner({ color }: { color: string }) {
  return <span aria-hidden className="mcp-spin" style={{
    display: 'inline-block', width: 8, height: 8, borderRadius: '50%',
    border: `1.5px solid ${color}`, borderTopColor: 'transparent', boxSizing: 'border-box',
  }} />;
}

function Marker({ row, palette }: { row: Row; palette: Palette }) {
  const color = { success: palette.success, error: palette.danger, warning: palette.warning,
    debug: palette.accent, info: palette.textMuted }[row.type];
  if (row.state === 'running') return <Spinner color={palette.accent} />;
  if (row.state === 'ok') return <span aria-label="Succeeded" style={{ color: palette.success, fontWeight: 700 }}>✓</span>;
  if (row.state === 'failed') return <span aria-label="Failed" style={{ color: palette.danger, fontWeight: 700 }}>✕</span>;
  return <span aria-hidden style={{ display: 'inline-block', width: 5, height: 5, borderRadius: '50%', backgroundColor: color }} />;
}

export function MCPControlPanel() {
  const { status, endpointConfig, connectionControl, logs, work, connect, disconnect } = useMCP();
  const { palette, fontFamily, fontSize } = useHostTheme();
  const listRef = useRef<HTMLElement>(null);
  const follow = useRef(true);
  // A failed command opens by default; a click overrides either way.
  const [toggled, setToggled] = useState<Record<string, boolean>>({});
  const rows = useMemo(() => groupRows(logs), [logs]);

  // Rows are revised in place every few seconds while waiting; only follow
  // the tail when the user has not scrolled up to read something.
  useEffect(() => {
    const list = listRef.current;
    if (list && follow.current) list.scrollTop = list.scrollHeight;
  }, [rows]);
  const onScroll = (event: React.UIEvent<HTMLElement>) => {
    const list = event.currentTarget;
    follow.current = list.scrollHeight - list.scrollTop - list.clientHeight < 24;
  };

  const toneColor = { success: palette.success, active: palette.accent, waiting: palette.textSecondary,
    idle: palette.textMuted, error: palette.danger }[connectionControl.tone];
  const pending = connectionControl.tone === 'active' || connectionControl.tone === 'waiting';
  const explanation = connectionControl.statusText !== connectionControl.statusLabel ? connectionControl.statusText : null;
  const command = work.command ?? 'script';
  const small = Math.max(9, fontSize - 1);

  return (
    <div style={{
      width: '100%', height: '100%', display: 'flex', flexDirection: 'column', overflow: 'hidden',
      backgroundColor: palette.background, color: palette.text, fontFamily, fontSize, lineHeight: 1.45,
    }}>
      <header style={{ flexShrink: 0, padding: '6px 8px', borderBottom: `1px solid ${palette.border}` }}>
        <div style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
          <span aria-hidden className={pending ? 'mcp-pulse' : undefined} style={{
            flexShrink: 0, width: 7, height: 7, borderRadius: '50%', backgroundColor: toneColor,
          }} />
          <span role="status" style={{ flex: 1, minWidth: 0, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>
            {connectionControl.statusLabel}
          </span>
          <button className="mcp-button" onClick={connectionControl.action === 'disconnect' ? disconnect : connect}
            disabled={!connectionControl.enabled} aria-label={connectionControl.label}
            style={{ color: status === 'connected' ? palette.success : palette.textSecondary }}
            title={connectionControl.action === 'disconnect'
              ? 'Disconnect. Running Illustrator requests continue.'
              : `${connectionControl.label}. ${connectionControl.statusText}`}>
            {status === 'connected' ? <Activity size={15} /> : <Zap size={15} />}
          </button>
        </div>
        {explanation && (
          <div style={{ marginTop: 4, color: connectionControl.tone === 'error' ? palette.danger : palette.textSecondary, overflowWrap: 'break-word', wordBreak: 'break-word' }}>
            {explanation}
          </div>
        )}
        {work.state !== 'idle' && (
          <div role="status" style={{ marginTop: 4, display: 'flex', alignItems: 'baseline', gap: 6, overflowWrap: 'break-word', wordBreak: 'break-word' }}>
            <Spinner color={palette.accent} />
            {work.state === 'running'
              ? <span>Running <b>{command}</b> <span style={{ color: palette.textSecondary }}>· leave the document alone until it finishes</span></span>
              : <span>Delivering the result of <b>{command}</b> <span style={{ color: palette.textSecondary }}>· the next request waits for the server to confirm it</span></span>}
          </div>
        )}
      </header>

      <main ref={listRef} onScroll={onScroll} style={{
        flex: 1, minHeight: 0, overflowY: 'auto', padding: '6px 0',
        backgroundColor: log.background, color: log.text, fontFamily: MONO, fontSize: 11, lineHeight: '18px',
      }}>
        {rows.length === 0 && <div style={{ color: log.textMuted, padding: '0 8px' }}>Waiting for activity...</div>}
        {rows.map(row => {
          const expandable = Boolean(row.detail);
          const open = expandable && (toggled[row.id] ?? row.state === 'failed');
          const toggle = () => setToggled(state => ({ ...state, [row.id]: !open }));
          return (
            <div key={row.id} className={expandable ? 'mcp-row mcp-row-expandable' : 'mcp-row'}
              {...(expandable ? {
                role: 'button', tabIndex: 0, 'aria-expanded': open, onClick: toggle,
                title: open ? undefined : row.detail,
                onKeyDown: (event: React.KeyboardEvent) => {
                  if (event.key === 'Enter' || event.key === ' ') { event.preventDefault(); toggle(); }
                },
              } : {})}
              style={{ display: 'flex', alignItems: 'baseline', gap: 6, padding: '0 8px' }}>
              <span style={{ flexShrink: 0, width: 10, textAlign: 'center' }}><Marker row={row} palette={log} /></span>
              <span style={{ flexShrink: 0, color: log.textMuted, fontVariantNumeric: 'tabular-nums' }}>
                {row.timestamp}
              </span>
              <span style={{ flex: 1, minWidth: 0, overflowWrap: 'break-word', wordBreak: 'break-word' }}>
                <span style={{ color: row.kind === 'command' ? log.text : log.textSecondary,
                  fontWeight: row.kind === 'command' ? 600 : 400 }}>
                  {row.message}
                </span>
                {row.count > 1 && <span style={{ color: log.textMuted }}> ×{row.count}</span>}
                {open && (
                  <span style={{ display: 'block', whiteSpace: 'pre-wrap',
                    color: row.state === 'failed' ? log.danger : log.textMuted }}>
                    {row.detail}
                  </span>
                )}
              </span>
              {row.durationMs !== undefined && (
                <span style={{ flexShrink: 0, color: log.textMuted, fontVariantNumeric: 'tabular-nums' }}>
                  {formatDuration(row.durationMs)}
                </span>
              )}
            </div>
          );
        })}
      </main>

      <footer style={{
        flexShrink: 0, display: 'flex', justifyContent: 'space-between', gap: 8, padding: '3px 8px',
        borderTop: `1px solid ${palette.border}`, fontSize: small, color: palette.textMuted,
      }}>
        <span title={endpointConfig.error || endpointConfig.source}
          style={{ overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>
          {endpointConfig.endpoint || 'Invalid endpoint configuration'}
        </span>
        <span style={{ flexShrink: 0 }}>v{__APP_VERSION__}</span>
      </footer>

      <style>{`
        .mcp-button {
          flex-shrink: 0; display: flex; align-items: center; justify-content: center;
          width: 28px; height: 28px; padding: 0; border-radius: 6px; cursor: pointer;
          background: transparent; border: 1px solid ${palette.border}; transition: background 0.15s;
        }
        .mcp-button:hover:not(:disabled) { background: ${palette.hover}; }
        .mcp-button:focus-visible, .mcp-row:focus-visible { outline: 1px solid ${palette.accent}; outline-offset: -1px; }
        .mcp-button:disabled { opacity: 0.45; cursor: default; }
        .mcp-row-expandable { cursor: pointer; }
        .mcp-row-expandable:hover { background: ${log.hover}; }
        .mcp-spin { animation: mcp-spin 0.9s linear infinite; }
        .mcp-pulse { animation: mcp-pulse 1.6s ease-in-out infinite; }
        @keyframes mcp-spin { to { transform: rotate(360deg); } }
        @keyframes mcp-pulse { 50% { opacity: 0.35; } }
        ::-webkit-scrollbar { width: 8px; }
        ::-webkit-scrollbar-track { background: transparent; }
        ::-webkit-scrollbar-thumb { background: ${log.hover}; border-radius: 4px; }
        ::-webkit-scrollbar-thumb:hover { background: ${log.textMuted}; }
      `}</style>
    </div>
  );
}

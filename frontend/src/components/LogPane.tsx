import { useEffect, useRef, useState } from 'react';
import getApiUrl from '../configuration/getApiUrl';
import getFetchCredentials from '../configuration/getFetchCredentials';

/**
 * PHY6: live log pane for the Downloads page.
 *
 * Polls /api/logs/ (session-cookie authenticated) and shows the tail of the app +
 * celery worker log. Everything is selectable and there is an explicit copy button,
 * because the point is to grab an error and paste it somewhere else.
 */
const LogPane = ({ open, onClose }: { open: boolean; onClose: () => void }) => {
  const [text, setText] = useState('');
  const [lineCount, setLineCount] = useState(2000);
  const [paused, setPaused] = useState(false);
  const [follow, setFollow] = useState(true);
  const [filter, setFilter] = useState('');
  const [status, setStatus] = useState('');
  const [copied, setCopied] = useState(false);
  const preRef = useRef<HTMLPreElement>(null);

  useEffect(() => {
    if (!open) return;

    let cancelled = false;
    let timer: number | undefined;

    const poll = async () => {
      if (paused) return;
      try {
        const response = await fetch(`${getApiUrl()}/api/logs/?lines=${lineCount}`, {
          credentials: getFetchCredentials(),
        });

        if (!response.ok) {
          setStatus(`HTTP ${response.status}`);
          return;
        }

        const body = await response.text();
        if (!cancelled) {
          setText(body);
          setStatus(new Date().toLocaleTimeString());
        }
      } catch {
        if (!cancelled) {
          setStatus('offline');
        }
      }
    };

    poll();
    timer = window.setInterval(poll, 3000);

    return () => {
      cancelled = true;
      if (timer) window.clearInterval(timer);
    };
  }, [open, lineCount, paused]);

  useEffect(() => {
    if (follow && preRef.current) {
      preRef.current.scrollTop = preRef.current.scrollHeight;
    }
  }, [text, follow]);

  if (!open) return null;

  const needle = filter.trim().toLowerCase();
  const visible = needle
    ? text
        .split('\n')
        .filter(line => line.toLowerCase().includes(needle))
        .join('\n')
    : text;

  const copyAll = async () => {
    try {
      await navigator.clipboard.writeText(visible);
      setCopied(true);
      window.setTimeout(() => setCopied(false), 1200);
    } catch {
      // clipboard blocked (http origin on some browsers) - select it instead
      const range = document.createRange();
      if (preRef.current) {
        range.selectNodeContents(preRef.current);
        const selection = window.getSelection();
        selection?.removeAllRanges();
        selection?.addRange(range);
      }
      setCopied(false);
    }
  };

  return (
    <aside
      style={{
        position: 'fixed',
        top: 0,
        right: 0,
        bottom: 0,
        width: 'min(620px, 92vw)',
        display: 'flex',
        flexDirection: 'column',
        background: 'var(--main-bg, #16181d)',
        color: 'var(--accent-font-light, #d8dee9)',
        borderLeft: '1px solid var(--accent-font-dark, #2b303b)',
        boxShadow: '-8px 0 24px rgba(0,0,0,.45)',
        zIndex: 9999,
      }}
    >
      <div
        style={{
          display: 'flex',
          gap: 8,
          flexWrap: 'wrap',
          alignItems: 'center',
          padding: '8px 10px',
          borderBottom: '1px solid var(--accent-font-dark, #2b303b)',
        }}
      >
        <strong style={{ marginRight: 6 }}>LOGS</strong>
        <button onClick={() => setPaused(!paused)}>{paused ? 'Resume' : 'Pause'}</button>
        <button onClick={() => setFollow(!follow)} style={{ opacity: follow ? 1 : 0.5 }}>
          Follow
        </button>
        <select value={lineCount} onChange={e => setLineCount(Number(e.target.value))}>
          <option value={500}>500</option>
          <option value={1000}>1000</option>
          <option value={2000}>2000</option>
          <option value={5000}>5000</option>
        </select>
        <input
          placeholder="filter"
          value={filter}
          onChange={e => setFilter(e.target.value)}
          style={{ width: 110 }}
        />
        <button onClick={copyAll}>{copied ? 'Copied' : 'Copy'}</button>
        <span style={{ marginLeft: 'auto', opacity: 0.6, fontSize: 11 }}>{status}</span>
        <button onClick={onClose}>Close</button>
      </div>

      <pre
        ref={preRef}
        style={{
          margin: 0,
          padding: '8px 10px',
          flex: 1,
          overflow: 'auto',
          fontFamily: 'ui-monospace, SFMono-Regular, Menlo, Consolas, monospace',
          fontSize: 12,
          lineHeight: 1.45,
          whiteSpace: 'pre-wrap',
          wordBreak: 'break-word',
          userSelect: 'text',
        }}
      >
        {visible || '(no log output yet)'}
      </pre>
    </aside>
  );
};

export default LogPane;

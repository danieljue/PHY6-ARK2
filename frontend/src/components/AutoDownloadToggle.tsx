import { useCallback, useEffect, useRef, useState } from 'react';
import loadAutoDownload from '../api/loader/loadAutoDownload';
import updateAutoDownload from '../api/actions/updateAutoDownload';

/**
 * The one control that decides whether this archive works while nobody is watching.
 *
 * Shape of the thing, and why:
 *
 * - The knob moves on click, before the request. A switch that waits for a round trip
 *   reads as broken on a slow link, and the request is a single key write -- if it
 *   fails, the knob snaps back and says so, which is cheaper than making everyone pay
 *   a spinner for the happy path.
 * - It polls, slowly. The value can change underneath us: a second tab, a script, a
 *   settings restore. Twenty seconds is fast enough to notice and slow enough to leave
 *   the worker alone; the page also re-reads on focus, which is when a stale reading
 *   would actually mislead.
 * - OFF is not "stopped". It means the *scheduler* will not start a run. A run already
 *   in flight is the Stop button's business, and a manual Start still works -- so the
 *   copy says "automatic", never just "downloads".
 */
const AutoDownloadToggle = () => {
  const [enabled, setEnabled] = useState<boolean | null>(null);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [started, setStarted] = useState(false);

  const mounted = useRef(true);
  // The poll reads this instead of `saving`, so the interval is created once: a
  // dependency on `saving` would tear it down and rebuild it on every flip.
  const savingRef = useRef(false);

  const read = useCallback(async () => {
    const response = await loadAutoDownload();
    const { status, data } = response ?? {};
    if (!mounted.current) return;
    if (status === 200 && typeof data?.enabled === 'boolean') {
      setEnabled(data.enabled);
    }
  }, []);

  useEffect(() => {
    mounted.current = true;

    // Scheduled, not called inline. An effect that sets state while it is still
    // running is the cascading render this rule exists to prevent, and the answer
    // comes from the network anyway -- so nothing is lost by asking one tick later.
    const firstRead = window.setTimeout(() => {
      read().catch(() => undefined);
    }, 0);

    const poll = window.setInterval(() => {
      // Never overwrite what the operator is in the middle of changing.
      if (!savingRef.current) read().catch(() => undefined);
    }, 20000);

    const onFocus = () => {
      read().catch(() => undefined);
    };
    window.addEventListener('focus', onFocus);

    return () => {
      mounted.current = false;
      window.clearTimeout(firstRead);
      window.clearInterval(poll);
      window.removeEventListener('focus', onFocus);
    };
  }, [read]);

  const flip = async () => {
    if (enabled === null || saving) return;

    const next = !enabled;
    setEnabled(next); // optimistic: the knob answers the click, not the network
    savingRef.current = true;
    setSaving(true);
    setError(null);
    setStarted(false);

    try {
      const response = await updateAutoDownload(next);
      const { status, data } = response ?? {};
      if (status !== 200) {
        setEnabled(!next);
        setError('The server did not take that change.');
        return;
      }
      if (typeof data?.enabled === 'boolean') setEnabled(data.enabled);
      setStarted(Boolean(next && data?.started_task));
    } catch {
      setEnabled(!next);
      setError('Could not reach the archive. The switch is unchanged.');
    } finally {
      savingRef.current = false;
      if (mounted.current) setSaving(false);
    }
  };

  const on = enabled === true;
  const label = enabled === null ? 'unknown' : on ? 'ON' : 'OFF';

  return (
    <div className={`auto-download ${on ? 'is-on' : 'is-off'}`}>
      <div className="auto-download-line">
        <span className="auto-download-label">Automatic downloads</span>
        <button
          type="button"
          role="switch"
          aria-checked={on}
          aria-label="Automatic downloads"
          className="auto-download-switch"
          onClick={flip}
          disabled={enabled === null || saving}
        >
          <span className="auto-download-knob" />
        </button>
      </div>

      <p className="auto-download-state">
        <strong>{label}</strong>
        {enabled === null && <span className="auto-download-hint"> reading switch…</span>}
        {saving && <span className="auto-download-hint"> saving…</span>}
      </p>

      <p className="auto-download-hint">
        {on
          ? 'The scheduler starts a run every 20 minutes and drains the queue within the hourly ceiling.'
          : 'Paused. Nothing starts on its own; a Start download still runs, and anything already running is untouched.'}
      </p>

      {started && <p className="auto-download-hint">Run dispatched — check the tasks list.</p>}
      {error && <p className="auto-download-error">{error}</p>}
    </div>
  );
};

export default AutoDownloadToggle;

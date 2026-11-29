/* The shell's only script.
 *
 * Four rules hold it to being a script and not a framework. They are the whole reason this
 * file can be maintained by one person in five years:
 *
 *   1. NO BUILD. Browsers load it as a module; there is no bundler, no transpiler, no lockfile,
 *      no npm. There is no toolchain to drift out of sync because there is no toolchain.
 *   2. NO STATE, NO RENDERING. Every URL, token and id comes from the DOM, rendered by the
 *      server. This file only reports a fact back (where playback got to). It never builds
 *      markup, never fetches something it then displays, never keeps a cache. The server stays
 *      the single source of truth, so the two cannot disagree.
 *   3. INERT UNLESS INVITED. It does nothing at all unless the page carries
 *      `data-progress-url` on a <video>. A page that does not want the behaviour cannot get it
 *      by accident, and this file never needs to know which page it is on.
 *   4. OPTIONAL. With JS disabled the page still plays, seeks, captions and cites; the only
 *      loss is that the position is not remembered between visits.
 *
 * What it replaces: the SPA POSTed progress on timeupdate. Without this, continue-watching
 * silently freezes at the last session that ran the old UI.
 */
(() => {
  "use strict";

  // How much *playback* between reports. Ten seconds of video, not ten seconds of wall clock:
  // a paused tab reports nothing, which is the correct answer.
  const EVERY_SECONDS = 10;

  const player = document.querySelector("video[data-progress-url]");
  if (!player) return;

  const url = player.dataset.progressUrl;
  const csrf = player.dataset.csrf || "";
  let reported = 0;

  function report(position) {
    if (!(position > 0)) return;
    // Form-encoded, so the same body works for fetch and for sendBeacon, and Django's CSRF
    // middleware finds csrfmiddlewaretoken where it expects it in both cases.
    const body = new URLSearchParams({ position: String(Math.round(position)) });
    if (csrf) body.set("csrfmiddlewaretoken", csrf);

    // pagehide is the one path where the fetch may be cancelled mid-flight.
    if (document.visibilityState === "hidden" && navigator.sendBeacon) {
      navigator.sendBeacon(url, body);
      return;
    }
    fetch(url, {
      method: "POST",
      body,
      credentials: "same-origin",
      keepalive: true,
      headers: csrf ? { "X-CSRFToken": csrf } : {},
    }).catch(() => {
      /* A lost heartbeat is not worth a message: the next one carries a later position. */
    });
  }

  player.addEventListener("timeupdate", () => {
    const now = player.currentTime;
    if (now - reported < EVERY_SECONDS) return;
    reported = now;
    report(now);
  });

  // Leaving: tab hidden, page unloaded, or the browser restoring a bfcache entry.
  const flush = () => report(player.currentTime);
  window.addEventListener("pagehide", flush);
  document.addEventListener("visibilitychange", () => {
    if (document.visibilityState === "hidden") flush();
  });
})();

/* The shell's only script. Three behaviours, each inert unless its attribute invites it:
 *
 *   1. PLAYBACK PROGRESS. <video data-progress-url> reports its position every ten seconds
 *      of playback (a paused tab reports nothing) and on pagehide.
 *   2. LIVE POLLING. An element carrying data-poll-ms re-fetches data-poll-url and swaps the
 *      one element named in data-poll-region (an id present in both the live page and the
 *      re-fetched one), keeping scroll. Paused while the tab is hidden -- a hidden tick
 *      neither fetches nor spends a refresh -- and stops for good after data-poll-max
 *      refreshes (default 30) so a forgotten tab cannot hammer the server. URL and region
 *      are server-rendered; the script never builds one.
 *   3. DESTRUCTIVE CONFIRM. <form data-confirm="sentence"> asks with the browser's own
 *      confirm() before submitting. No library, no modal.
 *   4. AUTOSUBMIT. A <select> inside <form data-autosubmit> submits its form on change,
 *      so a dropdown applies itself the way the chips it replaced did with one click.
 *      The form is a real form: with scripting off it still has its submit button.
 *
 * Four rules hold this to being a script and not a framework: no build (loaded as written);
 * no state, no rendering (every URL, token and id comes from the DOM the server rendered;
 * markup is only ever parsed from the server's own response); inert unless invited;
 * optional (with JS off the pages still play, refresh and post).
 */
(() => {
  "use strict";

  /* ---- 1. playback progress --------------------------------------------- */
  const player = document.querySelector("video[data-progress-url]");
  if (player) {
    const url = player.dataset.progressUrl;
    const csrf = player.dataset.csrf || "";
    let reported = 0;

    const report = (position) => {
      if (!(position > 0)) return;
      // Form-encoded, so the same body works for fetch and sendBeacon, and Django's CSRF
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
    };

    player.addEventListener("timeupdate", () => {
      const now = player.currentTime;
      if (now - reported < 10) return;
      reported = now;
      report(now);
    });
    const flush = () => report(player.currentTime);
    window.addEventListener("pagehide", flush);
    document.addEventListener("visibilitychange", () => {
      if (document.visibilityState === "hidden") flush();
    });
  }

  /* ---- 2. polling ------------------------------------------------------- */
  const live = document.querySelector("[data-poll-url][data-poll-ms]");
  if (live) startPoll(live);

  function startPoll(el) {
    const regionId = el.dataset.pollRegion;
    let target = regionId ? document.getElementById(regionId) : null;
    if (!target) return;
    const url = el.dataset.pollUrl;
    let left = Number(el.dataset.pollMax) || 30;

    const timer = setInterval(tick, Number(el.dataset.pollMs));
    function tick() {
      if (document.hidden) return; // hidden: neither fetch nor spend a refresh
      if (left-- <= 0) return clearInterval(timer); // forgotten tab stops for good
      fetch(url, { credentials: "same-origin" })
        .then((r) => (r.ok ? r.text() : null))
        .then((text) => {
          if (!text) return;
          const fresh = new DOMParser().parseFromString(text, "text/html").getElementById(regionId);
          if (!fresh || fresh.isEqualNode(target)) return;
          const y = scrollY;
          target.replaceWith(fresh);
          target = fresh;
          scrollTo(0, y);
        })
        .catch(() => {
          /* A failed poll is not worth a message: the next tick retries. */
        });
    }
  }

  /* ---- 3. confirmation -------------------------------------------------- */
  document.querySelectorAll("form[data-confirm]").forEach((form) => {
    form.addEventListener("submit", (event) => {
      if (!window.confirm(form.dataset.confirm)) event.preventDefault();
    });
  });

  /* ---- 4. autosubmit ---------------------------------------------------- */
  function autoSubmit(scope) {
    scope.querySelectorAll("form[data-autosubmit] select").forEach((select) => {
      select.addEventListener("change", () => select.form.submit());
    });
  }
  autoSubmit(document);
})();

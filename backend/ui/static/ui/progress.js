/* The queue page's live download bar -- the shell's third behaviour, its one extra
 * script: a bar that moves needs a client. Without it the page still shows the
 * server's snapshot ("as of HH:MM:SS"). Polls the queue's live JSON endpoint every
 * 3 s; updates each row's bar, caption and badge, and the rail's "Now downloading"
 * blocks, created and removed as rows appear and vanish, cloned from a <template>
 * the server rendered once. The endpoint is the script tag's data-endpoint; the
 * video links are the endpoint's own rows. No imports; polling stops while the
 * document is hidden and on pagehide; the only inline style is the width.
 */
(() => {
  "use strict";
  /* document.currentScript is null inside a module -- and this file is loaded as
   * one, so reading the endpoint from it made the whole poller a no-op that threw
   * nothing and logged nothing. Ask the document for the tag that carries it. */
  const me = document.querySelector("script[data-endpoint]");
  if (!me || !me.dataset.endpoint) return;
  const url = me.dataset.endpoint;
  const rowCells = () => Array.from(document.querySelectorAll("td[data-row]"));
  const blocks = () => document.querySelector("[data-live-blocks]");

  /* The caption sentence the server builds for its snapshot, rebuilt here. */
  const sentence = (row) => {
    const parts = [row.status];
    if (row.status === "downloading" && row.phase !== "unknown") {
      /* two shapes, the same two as ui/src/live.py: an overall figure with the
       * stream after it, or the stream's own figure with its name before it */
      if (row.overall) {
        if (row.pct != null) parts.push(row.pct + "%");
        parts.push(row.phase);
      } else {
        const share = row.stream_pct != null ? row.stream_pct : row.pct;
        if (share != null) parts.push(row.phase + " " + share + "%");
      }
    } else if (row.pct != null) parts.push(row.pct + "%");
    if (row.speed_human) parts.push(row.speed_human);
    if (row.eta_human) parts.push("eta " + row.eta_human);
    if (row.frag) parts.push("fragment " + row.frag);
    return parts.join(" · ");
  };

  const setBar = (bar, row) => {
    const pct = row.pct == null ? 0 : Math.max(0, Math.min(100, row.pct));
    bar.setAttribute("data-live", row.id);
    bar.setAttribute("aria-valuenow", String(pct));
    bar.firstElementChild.style.width = pct + "%";
  };
  const setCaption = (el, row) => {
    el.setAttribute("data-live-caption", row.id);
    el.textContent = sentence(row);
  };

  /* One rail block per live row, cloned from #live-tpl. */
  const updateBlock = (row) => {
    const box = blocks();
    if (!box) return;
    let block = box.querySelector('[data-live-block="' + row.id + '"]');
    if (!block) {
      const tpl = document.getElementById("live-tpl");
      if (!tpl) return;
      block = tpl.content.firstElementChild.cloneNode(true);
      block.setAttribute("data-live-block", row.id);
      const link = block.querySelector("[data-live-title]");
      if (link) {
        link.setAttribute("href", row.href || "");
        link.textContent = row.title || row.id;
      }
      const channel = block.querySelector("[data-live-channel]");
      if (channel) channel.textContent = row.channel || "—";
      box.appendChild(block);
    }
    setBar(block.querySelector("[data-live]"), row);
    setCaption(block.querySelector("[data-live-caption]"), row);
  };

  /* A queue row's badge, bar and caption, cloned from #live-row-tpl. */
  const updateRow = (row) => {
    const cell = rowCells().find((c) => c.getAttribute("data-row") === row.id);
    if (!cell) return;
    if (!cell.querySelector("[data-live]")) {
      const tpl = document.getElementById("live-row-tpl");
      if (!tpl) return;
      cell.appendChild(tpl.content.cloneNode(true));
    }
    const badge = cell.querySelector("[data-live-badge]");
    if (badge) {
      badge.setAttribute("data-live-badge", row.id);
      badge.textContent = row.status;
    }
    setBar(cell.querySelector("[data-live]"), row);
    setCaption(cell.querySelector("[data-live-caption]"), row);
  };

  const sweep = (live) => {
    const ids = new Set(live.rows.map((r) => r.id));
    const box = blocks();
    if (box) {
      box.querySelectorAll("[data-live-block]").forEach((block) => {
        if (!ids.has(block.getAttribute("data-live-block"))) block.remove();
      });
    }
    /* The sentence is only true while it is empty; the poller is what keeps it so. */
    const empty = document.querySelector("[data-live-empty]");
    if (empty) empty.hidden = live.rows.length > 0;
    live.rows.forEach(updateBlock);
    live.rows.forEach(updateRow);
    rowCells().forEach((cell) => {
      if (!ids.has(cell.getAttribute("data-row")))
        cell
          .querySelectorAll("[data-live-badge],[data-live],[data-live-caption]")
          .forEach((el) => el.remove());
    });
  };

  let timer = null;
  const stop = () => {
    if (timer) clearInterval(timer);
    timer = null;
  };
  const start = () => {
    if (timer) return;
    timer = setInterval(tick, 3000);
  };
  const tick = () => {
    if (document.hidden) return;
    fetch(url, { credentials: "same-origin" })
      .then((r) => (r.ok ? r.json() : null))
      .then((live) => {
        if (live) sweep(live);
      })
      .catch(() => {
        /* A failed poll is not worth a message: the next one carries the truth. */
      });
  };
  document.addEventListener("visibilitychange", () =>
    document.hidden ? stop() : start(),
  );
  window.addEventListener("pagehide", stop);
  start();
})();

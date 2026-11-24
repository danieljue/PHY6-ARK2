"""Generate deploy/ops/backlog-budget.html from the verified channel ledger CSV."""

import logging
import csv, json, io, os, sys

logger = logging.getLogger(__name__)

HERE = os.path.dirname(os.path.abspath(__file__))
SRC = sys.argv[1] if len(sys.argv) > 1 else os.path.join(HERE, "data", "backlog_channels.csv")
OUT = r"./deploy/ops/backlog-budget.html"

rows = []
with open(SRC, newline="", encoding="utf-8") as f:
    for r in csv.DictReader(f):
        try:
            items = int(r["items"]); secs = int(r["seconds"]); gb = float(r["gigabytes"])
        except (TypeError, ValueError):
            continue
        rows.append({"n": r["channel"], "i": items, "s": secs, "g": gb})

rows.sort(key=lambda x: -x["g"])
data = json.dumps(rows, ensure_ascii=False, separators=(",", ":"))

HTML = """<!doctype html>
<html><head><meta charset="utf-8"><title>PHY6 backlog budget</title>
<style>
*{box-sizing:border-box}
html{background:var(--card, #12151b)}
body{font-family:inherit;color:var(--foreground, #e8ebf2);margin:0;font-size:13px}
h1{font-size:16px;margin:0 0 2px;font-weight:650;letter-spacing:-.01em}
.sub{color:var(--muted-foreground, #98a1b3);font-size:12px;margin-bottom:14px;line-height:1.5}
.kpis{display:flex;gap:0;border:1px solid var(--border, #2b313c);border-radius:8px;overflow:hidden;margin-bottom:14px}
.kpi{flex:1;padding:9px 11px;border-right:1px solid var(--border, #2b313c)}
.kpi:last-child{border-right:0}
.kpi .l{color:var(--muted-foreground, #98a1b3);font-size:10.5px;text-transform:uppercase;letter-spacing:.06em}
.kpi .v{font-size:15px;font-weight:640;font-variant-numeric:tabular-nums;margin-top:2px}
.bar{height:26px;border:1px solid var(--border, #2b313c);border-radius:7px;position:relative;overflow:hidden;background:var(--card, #171b23);margin-bottom:5px}
.fill{height:100%;width:0;background:var(--accent, #5b8dd6);transition:width .16s ease;opacity:.9}
.fill.over{background:#d64545}
.mark{position:absolute;top:0;bottom:0;width:1px;background:var(--muted-foreground, #98a1b3);opacity:.55}
.barTxt{position:absolute;inset:0;display:flex;align-items:center;justify-content:center;
  font-variant-numeric:tabular-nums;font-size:11.5px;font-weight:600;letter-spacing:.01em}
.verdict{font-size:12px;margin-bottom:12px;font-weight:600;min-height:17px}
.verdict.ok{color:var(--muted-foreground, #98a1b3)}
.verdict.no{color:#d64545}
.ctrl{display:flex;gap:7px;margin-bottom:9px;flex-wrap:wrap;align-items:center}
input[type=text],input[type=number]{background:transparent;border:1px solid var(--border, #2b313c);color:var(--foreground, #e8ebf2);
  border-radius:6px;padding:5px 8px;font-family:inherit;font-size:12px}
input[type=text]{flex:1;min-width:150px}
input[type=number]{width:76px;font-variant-numeric:tabular-nums}
button{background:transparent;border:1px solid var(--border, #2b313c);color:var(--foreground, #e8ebf2);border-radius:6px;
  padding:5px 10px;font-family:inherit;font-size:12px;cursor:pointer}
button:hover{border-color:var(--accent, #5b8dd6)}
button.on{background:var(--accent, #5b8dd6);border-color:var(--accent, #5b8dd6);color:var(--card, #171b23);font-weight:600}
table{width:100%;border-collapse:collapse;font-variant-numeric:tabular-nums}
thead th{position:sticky;top:0;background:var(--card, #171b23);text-align:left;font-size:10.5px;color:var(--muted-foreground, #98a1b3);
  text-transform:uppercase;letter-spacing:.06em;padding:5px 6px;border-bottom:1px solid var(--border, #2b313c);
  cursor:pointer;user-select:none;z-index:2}
thead th.r{text-align:right}
tbody td{padding:4px 6px;border-bottom:1px solid var(--border, #2b313c)}
tbody tr:hover{background:var(--card, #171b23)}
td.r{text-align:right}
td.n{max-width:340px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
tbody tr.pick td{font-weight:600}
tbody tr.pick{background:var(--card, #171b23)}
.dot{display:inline-block;width:9px;height:9px;border-radius:2px;border:1px solid var(--border, #2b313c);margin-right:6px;vertical-align:-1px}
tr.pick .dot{background:var(--accent, #5b8dd6);border-color:var(--accent, #5b8dd6)}
.wrap{max-height:430px;overflow:auto;border:1px solid var(--border, #2b313c);border-radius:8px}
.scen{margin-top:14px;border:1px solid var(--border, #2b313c);border-radius:8px;padding:10px 12px}
.scen h2{font-size:11px;margin:0 0 7px;text-transform:uppercase;letter-spacing:.06em;color:var(--muted-foreground, #98a1b3);font-weight:600}
.scen table{table-layout:fixed}
.scen td:nth-child(2){width:92px}
.scen td:nth-child(3){width:112px}
.scen td:nth-child(1){width:340px}
.scen td:nth-child(4){width:auto}
.scen table{border-collapse:collapse;width:100%}
.scen td{padding:2.5px 6px;border:0;font-size:12px}
.scen td.r{text-align:right;font-variant-numeric:tabular-nums}
.fit{color:#2e9e5b;font-weight:600}
.no{color:#d64545;font-weight:600}
.foot{color:var(--muted-foreground, #98a1b3);font-size:11px;margin-top:11px;line-height:1.6}
code{background:var(--card, #171b23);padding:1px 4px;border-radius:3px;font-size:11px}
</style></head><body>
<h1>Backlog budget planner</h1>
<div class="sub">Every number below came from a full read-only scan of all 242,331 pending rows in
<code>ta_download_v2</code> &mdash; 242,168 carry a duration and can be priced (163 say <code>NA</code>) &mdash;
priced at <b>10.19 MB/min</b> calibrated from the 237,268 videos already on disk. Nothing here is a sample.</div>

<div class="kpis">
  <div class="kpi"><div class="l">Pending items</div><div class="v">242,331</div></div>
  <div class="kpi"><div class="l">Runtime</div><div class="v">63,245 h <span style="opacity:.55">7.2 yr</span></div></div>
  <div class="kpi"><div class="l">Total demand</div><div class="v">38.68 TB</div></div>
  <div class="kpi"><div class="l">Free now</div><div class="v">2.75 TB</div></div>
  <div class="kpi"><div class="l">Usable budget</div><div class="v" id="kBudget">2.25 TB</div></div>
</div>

<div class="bar" id="bar"><div class="fill" id="fill"></div><div class="barTxt" id="barTxt"></div></div>
<div class="verdict ok" id="verdict"></div>

<div class="ctrl">
  <input type="text" id="q" placeholder="filter 780 channels…">
  <label style="color:var(--muted-foreground, #98a1b3);font-size:12px">budget&nbsp;TB
    <input type="number" id="bud" value="2.25" step="0.25" min="0.25"></label>
  <button id="clear">Clear</button>
</div>

<div class="wrap"><table>
<thead><tr>
  <th data-k="n" style="width:56%">Channel</th>
  <th data-k="i" class="r" style="width:15%">Items</th>
  <th data-k="s" class="r" style="width:14%">Hours</th>
  <th data-k="g" class="r" style="width:15%">GB</th>
</tr></thead><tbody id="tb"></tbody></table></div>

<div class="scen">
<h2>What a budget actually buys &nbsp;·&nbsp; verified scenarios</h2>
<table>
<tr><td>All 26,932 shorts</td><td class="r">0.17 TB</td><td class="r fit">fits</td><td class="r" style="opacity:.6">2.08 TB of headroom left</td></tr>
<tr><td>All videos ≤ 5 min</td><td class="r">1.87 TB</td><td class="r fit">92,245 items fit</td><td class="r" style="opacity:.6">38% of the backlog by count</td></tr>
<tr><td>Videos ≤ 10 min</td><td class="r">5.47 TB</td><td class="r no">2.4× over</td><td class="r" style="opacity:.6">139,908 items</td></tr>
<tr><td>All streams</td><td class="r">6.14 TB</td><td class="r no">2.7× over</td><td class="r" style="opacity:.6">7,646 items, 803 MB each</td></tr>
<tr><td>Everything published 2024</td><td class="r">2.92 TB</td><td class="r no">1.3× over</td><td class="r" style="opacity:.6">17,907 items</td></tr>
<tr><td>Everything 2023 + 2024</td><td class="r">8.49 TB</td><td class="r no">3.8× over</td><td class="r" style="opacity:.6">52,563 items</td></tr>
<tr><td>Cheapest-first fill (shortest durations)</td><td class="r">2.25 TB</td><td class="r fit">99,256 items</td><td class="r" style="opacity:.6">the hard ceiling on item count</td></tr>
</table>
</div>

<div class="foot">
<b>Read the shape, not just the total.</b> The budget buys <i>count</i> if you pick short, and <i>runtime</i> if you
pick long — both fit 2.25 TB. Picking 242k items one at a time is 33 hours of clicking at 2/second, so the unit of
decision here is the <b>channel</b>, and the escape hatch is the <b>duration cut</b>.<br>
Tick a channel to add its whole cost. Refusing to go over is the point of the exercise.
</div>

<div id="more" class="foot"></div>
<script>
const DATA = __DATA__;
const BUDGET = () => parseFloat(document.getElementById('bud').value) || 2.25;
const pick = new Set();
let sortKey = 'g', sortDir = -1;
const fmt = n => n.toLocaleString('en-US', {maximumFractionDigits: 0});
const gb = g => g >= 1000 ? (g/1000).toFixed(2)+' TB' : g.toFixed(0)+' GB';

function render(){
  const q = document.getElementById('q').value.toLowerCase().trim();
  let rows = DATA.filter(r => !q || r.n.toLowerCase().includes(q));
  rows = rows.slice().sort((a,b) => (a[sortKey] > b[sortKey] ? 1 : a[sortKey] < b[sortKey] ? -1 : 0) * sortDir);
  const tb = document.getElementById('tb');
  tb.innerHTML = rows.slice(0, 400).map(r => {
    const on = pick.has(r.n);
    return `<tr class="${on?'pick':''}" data-n="${r.n.replace(/"/g,'&quot;')}">
      <td class="n"><span class="dot"></span>${r.n}</td>
      <td class="r">${fmt(r.i)}</td>
      <td class="r">${fmt(r.s/3600)}</td>
      <td class="r">${gb(r.g)}</td></tr>`;
  }).join('') || '<tr><td colspan="4" style="color:var(--muted-foreground, #98a1b3);padding:10px">no match</td></tr>';
  tb.querySelectorAll('tr[data-n]').forEach(tr => tr.onclick = () => {
    const n = tr.dataset.n;
    pick.has(n) ? pick.delete(n) : pick.add(n);
    render();
  });
  const more = document.getElementById('more');
  if (more) more.textContent = rows.length > 400 ? `showing the ${fmt(400)} biggest of ${fmt(rows.length)} channels — search to narrow` : '';
  update();
}

function update(){
  let g = 0, i = 0, s = 0;
  DATA.forEach(r => { if (pick.has(r.n)) { g += r.g; i += r.i; s += r.s; } });
  const budget = BUDGET() * 1000;
  const pct = Math.min(100, 100 * g / budget);
  const over = g > budget;
  const fill = document.getElementById('fill');
  fill.style.width = pct + '%';
  fill.className = 'fill' + (over ? ' over' : '');
  document.getElementById('barTxt').textContent = pick.size
    ? `${(g/1000).toFixed(2)} TB of ${BUDGET().toFixed(2)} TB · ${fmt(i)} items · ${fmt(s/3600)} h`
    : `0 of ${BUDGET().toFixed(2)} TB · nothing nominated`;
  const v = document.getElementById('verdict');
  if (!pick.size) { v.className = 'verdict ok'; v.textContent = 'nothing selected — the archive is not touched by looking'; }
  else if (over) { v.className = 'verdict no'; v.textContent =
    `REFUSED — ${(g/1000 - BUDGET()).toFixed(2)} TB over budget. This nomination must be rejected, not warned.`; }
  else { v.className = 'verdict ok'; v.textContent =
    `fits · ${(budget - g)/1000 >= 0.999 ? ((budget-g)/1000).toFixed(2) : fmt(budget-g)} ${(budget-g)/1000 >= 0.999 ? 'TB' : 'GB'} left${pick.size === 1 ? ' · 1 channel' : ' · ' + pick.size + ' channels'}`; }
  document.getElementById('kBudget').textContent = BUDGET().toFixed(2) + ' TB';
}

document.getElementById('q').addEventListener('input', render);
document.getElementById('bud').addEventListener('input', render);
document.getElementById('clear').onclick = () => { pick.clear(); document.getElementById('q').value = ''; render(); };
document.querySelectorAll('thead th').forEach(th => th.onclick = () => {
  const k = th.dataset.k;
  sortDir = (sortKey === k) ? -sortDir : -1;
  sortKey = k;
  render();
});
render();
</script>
</body></html>
"""
html = HTML.replace("__DATA__", data)
open(OUT, "w", encoding="utf-8", newline="\n").write(html)
logger.info("wrote", OUT, len(html), "bytes; channels:", len(rows),
      "; total GB:", round(sum(r['g'] for r in rows), 1))

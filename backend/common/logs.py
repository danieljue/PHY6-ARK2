"""PHY6: file-backed logging plus an in-UI log viewer.

Why this exists
---------------
`docker logs` is unavailable when the client has no Docker access, and container
stdout is lost on every recreate. A rotating file under /cache makes the log both
durable and readable from the web UI.

Two writers feed it:
  * Django (this process) via the `file` handler in settings.LOGGING
  * the Celery worker via the `after_setup_logger` signal below - the worker
    hijacks the root logger, so Django's LOGGING never reaches it on its own
    (celery also routes a task's stdout through its logger, which is how a
    third-party library that still prints lands in this file)

Nothing here writes outside LOG_FILE, and the view exposes no path parameter.

Auth: /api/user/login/ answers **204 with an empty body** and calls Django's
login(), i.e. it authenticates by setting the `sessionid` cookie - there is no
token in the response. The viewer therefore relies on the session cookie
(`credentials: same-origin`), which also means it works silently when the browser
is already logged into TubeArchivist.
"""

import logging
import os
import sys
from collections import deque
from logging.handlers import RotatingFileHandler

LOG_FILE = os.environ.get("TA_LOG_FILE", "/cache/logs/ta.log")
MAX_BYTES = 10 * 1024 * 1024
BACKUP_COUNT = 3

LOG_FORMAT = "%(asctime)s %(levelname)s %(name)s %(message)s"


def get_file_handler():
    """Rotating handler to LOG_FILE; raises OSError if the dir is unwritable."""
    log_dir = os.path.dirname(LOG_FILE)
    if log_dir:
        os.makedirs(log_dir, exist_ok=True)
    handler = RotatingFileHandler(
        LOG_FILE, maxBytes=MAX_BYTES, backupCount=BACKUP_COUNT, encoding="utf-8"
    )
    handler.setFormatter(logging.Formatter(LOG_FORMAT))
    return handler


def attach_file_handler(logger):
    """Attach the file handler once. Safe to call from multiple signals."""
    if logger is None:
        return
    for handler in logger.handlers:
        if getattr(handler, "_phy6_file", False):
            return
    try:
        handler = get_file_handler()
    except OSError as err:  # read-only cache, full disk, etc. - never fatal
        # the file handler is what failed, so this cannot go through logging
        sys.stderr.write(f"log file disabled: {err}\n")
        return
    handler._phy6_file = True  # pylint: disable=protected-access
    logger.addHandler(handler)


class DropNoise(logging.Filter):
    """Keep repetitive upstream chatter out of the durable log.

    apprise logs "Language set to en" on nearly every call at DEBUG, which floods a
    tail-based viewer and rotates the useful lines away. The console still gets it.
    """

    NOISE = ("Language set to en",)

    def filter(self, record):
        try:
            message = record.getMessage()
        except (TypeError, ValueError):
            return True
        return not any(noise in message for noise in self.NOISE)


def tail_log(num_lines: int = 300) -> str:
    """Last num_lines of LOG_FILE, newest last. Missing file is not an error."""
    try:
        with open(LOG_FILE, "r", encoding="utf-8", errors="replace") as logfile:
            return "".join(deque(logfile, maxlen=max(1, num_lines)))
    except FileNotFoundError:
        return (
            f"(no log file yet at {LOG_FILE})\n"
            "It appears on the first log line written after startup.\n"
        )
    except OSError as err:
        return f"(cannot read {LOG_FILE}: {err})\n"


PAGE_HTML = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>PHY6 ARK2 — logs</title>
<style>
  :root { color-scheme: dark; }
  * { box-sizing: border-box; }
  body { margin: 0; background: #14161a; color: #d8dee9;
         font: 13px/1.45 ui-monospace, SFMono-Regular, Menlo, Consolas, monospace; }
  header { position: sticky; top: 0; z-index: 2; display: flex; gap: 10px; flex-wrap: wrap;
           align-items: center; padding: 10px 14px; background: #1b1e24;
           border-bottom: 1px solid #2b303b; }
  h1 { font-size: 13px; font-weight: 600; margin: 0 12px 0 0;
           color: #8fbcbb; letter-spacing: .04em; }
  button, input, select { font: inherit; color: inherit; background: #232833;
           border: 1px solid #333a47; border-radius: 5px; padding: 5px 9px; }
  button { cursor: pointer; }
  button:hover { background: #2c3341; }
  button.on { background: #3b6ea5; border-color: #3b6ea5; }
  #status { margin-left: auto; color: #7d8799; }
  pre { margin: 0; padding: 12px 14px 40vh; white-space: pre-wrap; word-break: break-word; }
  .warn { color: #ebcb8b; } .err { color: #bf616a; } .t { color: #6b7a8f; }
  #login { max-width: 320px; margin: 12vh auto; padding: 20px; background: #1b1e24;
           border: 1px solid #2b303b; border-radius: 8px; }
  #login input { width: 100%; margin: 6px 0; }
  #login button { width: 100%; margin-top: 10px; }
  #msg { color: #bf616a; min-height: 1.4em; }
</style>
</head>
<body>
<header id="bar" hidden>
  <h1>ARK2 LOGS</h1>
  <button id="pause">Pause</button>
  <button id="follow" class="on">Follow</button>
  <select id="lines">
    <option>200</option><option selected>400</option><option>800</option><option>2000</option>
  </select>
  <input id="filter" placeholder="filter (text)" size="18">
  <button id="onlywarn">Warnings+</button>
  <span id="status"></span>
</header>

<form id="login">
  <h1 style="margin-bottom:14px">ARK2 LOGS</h1>
  <input id="u" placeholder="username" autocomplete="username" required>
  <input id="p" type="password" placeholder="password" autocomplete="current-password" required>
  <button type="submit">Connect</button>
  <div id="msg"></div>
</form>

<pre id="out" hidden></pre>

<script>
const $ = (id) => document.getElementById(id);
let paused = false, timer = null, neverFetched = true;

function showLogin(msg) {
  $("bar").hidden = true; $("out").hidden = true; $("login").hidden = false;
  if (msg) $("msg").textContent = msg;
}

$("login").addEventListener("submit", async (ev) => {
  ev.preventDefault();
  $("msg").textContent = "";
  try {
    // /api/user/login/ answers 204 with an EMPTY body (no token) and calls Django's
    // login(), which sets the sessionid cookie. Everything after this is cookie-based.
    const res = await fetch("/api/user/login/", {
      method: "POST", credentials: "same-origin",
      headers: {"Content-Type": "application/json"},
      body: JSON.stringify({username: $("u").value, password: $("p").value})
    });
    if (!res.ok) {
      $("msg").textContent = res.status === 400
        ? "Invalid credentials" : ("Login failed (HTTP " + res.status + ")");
      return;
    }
    $("p").value = ""; $("msg").textContent = "";
    start();
  } catch (e) { $("msg").textContent = "Error: " + e.message; }
});

function colour(line) {
  const esc = line.replace(/&/g,"&amp;").replace(/</g,"&lt;").replace(/>/g,"&gt;");
  if (/\\b(ERROR|CRITICAL|Traceback)\\b/.test(line)) return '<span class="err">' + esc + "</span>";
  if (/\\bWARNING\\b/.test(line)) return '<span class="warn">' + esc + "</span>";
  return esc;
}

async function poll() {
  if (paused) return;
  const n = $("lines").value;
  try {
    const res = await fetch("/api/logs/?lines=" + n, {credentials: "same-origin"});
    if (res.status === 401 || res.status === 403) {
      clearInterval(timer); timer = null;
      showLogin(neverFetched ? "" : "Session expired - log in again");
      return;
    }
    if (!res.ok) { $("status").textContent = "HTTP " + res.status; return; }
    neverFetched = false;
    let text = await res.text();
    const f = $("filter").value.trim();
    if (f)
      text = text.split("\\n")
        .filter((l) => l.toLowerCase().includes(f.toLowerCase())).join("\\n");
    if ($("onlywarn").classList.contains("on"))
      text = text.split("\\n")
        .filter((l) => /WARNING|ERROR|CRITICAL|Traceback/.test(l)).join("\\n");
    const out = $("out");
    out.innerHTML = colour(text);
    if ($("follow").classList.contains("on")) window.scrollTo(0, document.body.scrollHeight);
    $("status").textContent = "updated " + new Date().toLocaleTimeString();
  } catch (e) { $("status").textContent = "offline"; }
}

function start() {
  $("login").hidden = true; $("bar").hidden = false; $("out").hidden = false;
  poll(); clearInterval(timer); timer = setInterval(poll, 3000);
}

$("pause").addEventListener("click", () => {
  paused = !paused;
  $("pause").textContent = paused ? "Resume" : "Pause";
  $("pause").classList.toggle("on", paused);
  if (!paused) poll();
});
$("follow").addEventListener("click", () => $("follow").classList.toggle("on"));
$("onlywarn").addEventListener("click", () => { $("onlywarn").classList.toggle("on"); poll(); });
$("lines").addEventListener("change", poll);
$("filter").addEventListener("input", () => { if (!paused) poll(); });

// Try immediately: if this browser is already logged into TubeArchivist, the session
// cookie authenticates the request and no login form is ever shown.
start();
</script>
</body>
</html>
"""


class LogPageView:
    """Callable view: serves the self-contained viewer page."""

    def __call__(self, request):
        from django.http import HttpResponse

        return HttpResponse(PAGE_HTML, content_type="text/html; charset=utf-8")

    def as_view(self):
        return self.__call__

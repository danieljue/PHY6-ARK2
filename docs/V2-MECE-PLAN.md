# /v2/ completion: MECE work packages

Companion to `V2-COMPLETES-THE-UI.md` (the why and the measured pros/cons). This file is the
*who owns what*, and it is written to be executed by parallel agents without collisions.

## The rule that makes it MECE

**Ownership is by file, never by feature area.** Two packages may touch the same *screen* only
if they touch different files. The shell's shared files are already assigned and are off-limits
to every package:

| file | owner | why it is shared |
|---|---|---|
| `ui/urls.py` | shell | every package mounts through it |
| `ui/src/policy.py` | shell | the route/method audit, one closed set |
| `ui/tests/test_src/test_policy.py` | shell | pins that closed set |
| `ui/templates/ui/base.html` | shell | the nav every page inherits |
| `ui/views.py`, `ui/src/catalog.py` | shell | the screens that already exist |
| `ui/static/ui/enhance.js` | JS package | one script, one owner |

The scaffold already did the shared work: every route below **exists**, is in the nav, and
renders a placeholder (`ui/views_todo.py`) that answers exactly the verbs its row declares. A
package replaces its placeholder with a real view and never edits a shared file. Route names are
contract: `test_policy.py` fails if one disappears or grows a verb.

## Work packages

| id | screen | owns (create/edit only these) | declared verbs | acceptance |
|---|---|---|---|---|
| **AUTH** | sign in, sign out | `ui/urls_auth.py`, `ui/views_auth.py`, `ui/templates/ui/auth/*`, `ui/tests/test_src/test_auth.py`, `config/settings.py` (`LOGIN_URL`, `LOGOUT_REDIRECT_URL` only) | login GET+POST, logout POST | anonymous `/v2/queue/` → login → returns to `/v2/queue/`; wrong password re-renders with a sentence and no traceback; logout is POST-only and lands on login; all four auth modes from `TA_LOGIN_AUTH_MODE` still work |
| **CHANNELS** | browse every channel | `ui/urls_channels.py`, `ui/views_channels.py`, `ui/src/channels.py`, `ui/templates/ui/channels/*`, `test_channels.py` | GET | list paged by querystring, sorted by name/subs/video count, each row links to the existing `ui:channel`; empty archive renders a sentence, not a table |
| **PLAYLISTS** | playlists index + one playlist | `ui/urls_playlists.py`, `ui/views_playlists.py`, `ui/src/playlists.py`, `ui/templates/ui/playlists/*`, `test_playlists.py` | GET | index lists playlists with counts; one playlist lists its videos in order with `#t=` links; **read-only by decision** — no create/delete routes |
| **SETTINGS-APP** | application settings, per-user settings | `ui/urls_settings_app.py`, `ui/views_settings_app.py`, `ui/src/appsettings.py`, `ui/templates/ui/settings/app/*`, `test_settings_app.py` | GET+POST | reads and writes the same config keys the API uses; every field round-trips; a rejected value re-renders with the reason and changes nothing |
| **SETTINGS-OPS** | dashboard stats, scheduling/notifications | `ui/urls_settings_ops.py`, `ui/views_settings_ops.py`, `ui/src/apprise.py`, `ui/templates/ui/settings/ops/*`, `test_settings_ops.py` | dashboard GET, schedule GET+POST | dashboard shows counts that match the index (not a guess); schedule saves; the test-send reports success or the transport error, never a silent no-op |
| **SETTINGS-ACTIONS** | maintenance: imports, metadata re-sync, backup | `ui/urls_settings_actions.py`, `ui/views_settings_actions.py`, `ui/src/maintenance.py`, `ui/templates/ui/settings/actions/*`, `test_settings_actions.py` | page GET, three actions POST | each action is POST, shows what it will do *before* doing it, refuses with a sentence when the read-only seatbelt is on, and cannot delete anything (backup writes a new file) |
| **JS** | the shell's script layer | `ui/static/ui/enhance.js`, `ui/static/ui/*.js` (new files only), `ui/tests/test_src/test_enhance.py` | n/a | stays under the test's ceilings; `test_enhance.py` still passes; no build step; inert without its data attributes |
| **CUTOVER** | redirects, `/legacy/`, delete the SPA | `config/urls.py`, `deploy/ops/*`, `.github/*`, deletion of `frontend/` | n/a | runs **last**, after the six screens pass; every old path redirects; nothing reaches the SPA catch-all; the image builds without node |

## Order

1. **Scaffold** (done): routes, nav, placeholders, policy entries, theme CSS moved out of the
   SPA's `dist`, sign-out form in the nav.
2. **AUTH + CHANNELS + PLAYLISTS + SETTINGS-APP + SETTINGS-OPS + SETTINGS-ACTIONS + JS** in
   parallel — disjoint files, so no ordering between them.
3. **CUTOVER** alone, by whoever has the whole picture, once the six are merged and deployed.

`AUTH` is the one package with a hard dependency downstream: nothing else needs it to *build*,
but the cutover cannot happen until it exists, because `LOGIN_URL` points at a page only the SPA
serves today.

## How a package proves itself

Each package runs the gate on its own files and reports the numbers:

```sh
PHY6_SSH_HOST=<nas-host> bash deploy/ops/gate.sh <its test file(s)>
```

Green means: tests pass, black 0, flake8 0. A package that cannot get green says so in its
completion note rather than editing a shared file to make it pass.

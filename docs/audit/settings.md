# Settings / About / Login — forensic audit (SPA → v2)

Legacy SPA: `frontend/src/pages/{SettingsApplication,SettingsDashboard,SettingsScheduling,SettingsActions,SettingsUser,About,Login,ErrorPage,NotFound}.tsx` + `frontend/src/components/*`.
v2 shell: `backend/ui/` (`views_settings_app.py`, `views_settings_ops.py`, `views_settings_actions.py`, `ui/src/appsettings.py`, `ui/src/apprise.py`, `ui/src/maintenance.py`, `templates/ui/settings/**`, `views_auth.py`).

**Framing fact:** the JSON API (`backend/appsettings/`, `backend/task/`) still serves the *full* legacy config surface — the v2 server-rendered pages deliberately write only a subset of `ta_config/_doc/appsettings` / `ta_config/_doc/user_<id>` / `ta_config/_doc/notify`. "v2 equivalent: none" below therefore means *no v2 page*, not necessarily *no backend*.

v2 settings pages are: `/v2/settings/` (application, staff), `/v2/settings/user/` (own prefs), `/v2/settings/dashboard/` (staff), `/v2/settings/schedule/` (staff, apprise + quiet hours), `/v2/settings/maintenance/` + 3 POST routes (staff). There is no v2 About page and no SPA-style login polling.

---

## 1. Every setting and action

### SettingsApplication.tsx — Subscription Scan
| Setting | Config key / endpoint | v2 equivalent | Verdict | Value |
|---|---|---|---|---|
| Videos page size | `subscriptions.channel_size` → POST `/api/appsettings/config/` | `ui/src/appsettings.py:148` (`channel_size`, 1..1000) → `views_settings_app.py` | **COVERED** | keep |
| Live streams page size | `subscriptions.live_channel_size` | none (not in `APP_FIELDS`) | **MISSING** | port |
| Shorts page size | `subscriptions.shorts_channel_size` | none | **MISSING** | port |
| Playlist page size | `subscriptions.playlist_size` | `appsettings.py:155` | **COVERED** | keep |
| Autostart downloads | `subscriptions.auto_start` | `appsettings.py:161` | **COVERED** | keep |
| Fast add (extract flat) | `subscriptions.extract_flat` | none | **MISSING** | port |

### SettingsApplication — Downloads
| Setting | Config key | v2 equivalent | Verdict | Value |
|---|---|---|---|---|
| Download speed limit (KB/s) | `downloads.limit_speed` | `appsettings.py:111` (0..1,000,000) | **COVERED** | keep |
| Throttled rate limit | `downloads.throttledratelimit` | none | **MISSING** | port |
| Sleep interval (s) | `downloads.sleep_interval` | `appsettings.py:118` | **COVERED** | keep |
| Sleep between requests (s) | `downloads.sleep_requests` | none | **MISSING** | port |
| Sleep between subtitle requests | `downloads.sleep_subtitles` | none | **MISSING** | port |
| Long pause 1-in-N | `downloads.pause_one_in` | none | **MISSING** | port (fork-specific pacing) |
| Videos per hour ceiling | `downloads.videos_per_hour` | none | **MISSING** | **HIGH VALUE** — fork pacing headline feature |
| Auto delete watched (days) | `downloads.autodelete_days` | `appsettings.py:139` (1..3650) | **COVERED** | keep |

### SettingsApplication — Download Format
| Setting | Config key | v2 equivalent | Verdict | Value |
|---|---|---|---|---|
| yt-dlp format (`-f`) | `downloads.format` | `appsettings.py:124` (regex-checked) | **COVERED** | keep |
| Format sort | `downloads.format_sort` | `appsettings.py:132` | **COVERED** | keep |
| Extractor language | `downloads.extractor_lang` | none | **MISSING** | port |
| Embed metadata | `downloads.add_metadata` | none | **MISSING** | port |

### SettingsApplication — Subtitles
| Setting | Config key | v2 equivalent | Verdict | Value |
|---|---|---|---|---|
| Subtitle languages | `downloads.subtitle` | none | **MISSING** | port |
| Auto-generated subtitles (`subtitle_source` user/auto toggle) | `downloads.subtitle_source` | none | **MISSING** | port |
| Index subtitles fulltext | `downloads.subtitle_index` | none | **MISSING** | port (search-value critical) |

### SettingsApplication — Comments
| Setting | Config key | v2 equivalent | Verdict | Value |
|---|---|---|---|---|
| Index comments spec (`max,parents,replies,thread,depth`) | `downloads.comment_max` | none | **MISSING** | port (ARK2's speech-search depends on it) |
| Comment sort method (top/new) | `downloads.comment_sort` | none | **MISSING** | port |

### SettingsApplication — Download strategy (fork addition)
| Setting | Config key | v2 equivalent | Verdict | Value |
|---|---|---|---|---|
| Queue download strategy (17 options: RareStrategy, CommonStrategy, Timestamp±AS, Random, SemiLongest/Shortest, Streams/Shorts/Videos, Published±, MetaRandom, UpstreamFifo) | `downloads.dl_order` | none in v2 UI; strategies live in `backend/download/src/strategies/*` (read `dl_order` from config) | **MISSING UI** | port — backend already honours it |

### SettingsApplication — Cookie
| Setting | Config key / endpoint | v2 equivalent | Verdict | Value |
|---|---|---|---|---|
| Import cookie (Netscape textarea) | POST `/api/appsettings/cookie/` | none in v2 UI | **MISSING UI** | port or keep API-only |
| Revoke cookie | DELETE `/api/appsettings/cookie/` | none | **MISSING UI** | same |
| Validate cookie | POST `/api/appsettings/cookie/` (validate action) + state from GET (`cookie_enabled`, `validated_str`) | none | **MISSING UI** | port |
| PO Token Provider URL | `downloads.pot_provider_url` | none | **MISSING** | port |

### SettingsApplication — Integrations
| Setting | Config key / endpoint | v2 equivalent | Verdict | Value |
|---|---|---|---|---|
| API token show/revoke | GET/DELETE `/api/appsettings/token/` | none | **MISSING UI** | port (agent/MCP users need token management) |
| Return YouTube Dislike | `downloads.integrate_ryd` | none | **MISSING** | port (low cost) |
| Sponsorblock | `downloads.integrate_sponsorblock` | none | **MISSING** | port (low cost) |
| Enable Cast | `application.enable_cast` | `appsettings.py:174` | **COVERED** | keep |

### SettingsApplication — Membership (`components/MembershipAppsettings.tsx`)
| Setting | Endpoint | v2 equivalent | Verdict | Value |
|---|---|---|---|---|
| Membership API key (save/delete/show-hide) | GET/POST/DELETE `/api/appsettings/membership/token/` | none | **MISSING UI** | decide (see DROP list — upstream sponsor service) |
| Validate profile | GET `/api/appsettings/membership/profile/` | none | **MISSING UI** | same |
| Sync subscriptions | POST `/api/appsettings/membership/sync/` | none | **MISSING UI** | same |

### SettingsApplication — Snapshots
| Setting | Config key / endpoint | v2 equivalent | Verdict | Value |
|---|---|---|---|---|
| Enable index snapshots | `application.enable_snapshot` | `appsettings.py:170` | **COVERED** | keep |
| Create snapshot now | POST `/api/appsettings/snapshot/` (queue) | none in v2 UI (backend `appsettings/src/snapshot.py` exists) | **MISSING UI** | **HIGH VALUE** port |
| Restore from snapshot | POST `/api/appsettings/snapshot/` (restore by id) | none | **MISSING UI** | **HIGH VALUE** port (danger-zone action) |
| Snapshot list (next exec, expire_after, per-snapshot date/duration/state, load-more) | GET `/api/appsettings/snapshot/` | none | **MISSING UI** | port with create/restore |

### SettingsScheduling.tsx — task schedules (cron "min hour dow" or `auto`)
| Setting | Endpoint | v2 equivalent | Verdict | Value |
|---|---|---|---|---|
| Rescan subscriptions schedule | POST/DELETE `/api/task/schedule/` (`update_subscribed`) | none (v2 status console only *reads* task state from redis) | **MISSING** | **HIGH VALUE** port |
| Start download schedule | same (`download_pending`) | none | **MISSING** | port |
| Refresh metadata schedule | same (`check_reindex`) | none | **MISSING** | port |
| Refresh older than x days | same (`check_reindex`, `config.days`) | none | **MISSING** | port |
| Thumbnail check schedule | same (`thumbnail_check`) | none | **MISSING** | port |
| ZIP backup schedule | same (`run_backup`) | none | **MISSING** | port |
| Max backups to keep (rotate) | same (`run_backup`, `config.rotate`) | none | **MISSING** | port |

### SettingsScheduling — apprise notifications
| Setting | Endpoint | v2 equivalent | Verdict | Value |
|---|---|---|---|---|
| Notification URL per task (update_subscribed / extract_download / download_pending / check_reindex) | POST `/api/task/notification/` | `ui/src/apprise.py:save_urls` + `views_settings_ops.py:ScheduleView` (per-event textarea, one key per task in `ta_config/_doc/notify`) | **COVERED — and improved** (v2 lists every task from `task_config`, not a dropdown) | keep |
| Delete notification URL | DELETE `/api/task/notification/` | v2: empty textarea = remove key (`apprise.py:72`) | **COVERED** | keep |
| Test notification | POST `/api/task/notification/test/` | `apprise.py:test_send` + `views_settings_ops.py:392` (`action=test`), always answers a sentence | **COVERED — and improved** | keep |
| Quiet hours `HH:MM-HH:MM` (incl. overnight) | config key `apprise_schedule.quiet_hours` | `apprise.py:137-205`, `parse_quiet_hours`, `quiet_active`; saved via `AppConfig.update_config` | **v2 ONLY (SPA had none)** — but see note: the task-runner send path does not consult it yet | keep; wire the send path |

### SettingsActions.tsx — actions
| Action | Endpoint | v2 equivalent | Verdict | Value |
|---|---|---|---|---|
| Manual media import (toggle prefer-embedded-metadata, ignore-errors) | POST `/api/appsettings/manual-import/` | `ui:settings_imports` (`views_settings_actions.py:105`, `ui/src/maintenance.py:135`) — **no toggles exposed** | **PARTIAL** | port the two toggles or confirm defaults |
| Embed metadata re-sync | POST `/api/task/by-name/` (`resync_metadata`) | `ui:settings_resync` (`views_settings_actions.py:127`) | **COVERED — improved** (preview counts queued docs) | keep |
| ZIP backup now | POST `/api/appsettings/backup/` | `ui:settings_backup` (`views_settings_actions.py:153`) | **COVERED — improved** (names destination path, refuses overwrite, no rotation) | keep |
| Restore from ZIP backup (list of cache/backup files w/ timestamp+reason, restore button) | GET + POST `/api/appsettings/backup/` (restore) | none — v2 maintenance deliberately never deletes/overwrites; restore would need a *new* guard surface | **MISSING (deliberate?)** | decide: port behind an explicit danger-zone page, or keep API-only |
| Rescan filesystem (toggles: prefer_local, ignore_error) | POST `/api/appsettings/rescan-filesystem/` | none | **MISSING** | port with toggles — index/media divergence recovery depends on it |
| Delete ignored videos / delete pending queue | (via queue pages, listed for completeness) | covered by v2 Queue/destructive pages | out of scope here | — |

### SettingsDashboard.tsx (+ `ApplicationStats`, `BiggestChannelsStats`, `DownloadHistoryStats`, `OverviewStats`)
| Read | Endpoint | v2 equivalent | Verdict | Value |
|---|---|---|---|---|
| Video/channel/playlist/download/watch-progress/download-history/biggest-channels (doc_count + duration) aggs | `/api/stats/video`, `/stats/channel`, `/stats/playlist`, `/stats/download`, `/stats/watch`, `/stats/downloadhist`, `/stats/biggestchannels` | `/v2/settings/dashboard/` (`views_settings_ops.py:158-311`): video count, subtitle count, index size, disk used/free, ASR queue depth, download queue depth, last download age | **PARTIAL — different shape.** v2 drops the by-channel/by-watch-time breakdowns; gains disk + ASR queue + last-download | keep v2; port BiggestChannels/DownloadHistory charts only if wanted |
| Application/version info (`OverviewStats` "appsettings" panel) | `/api/appsettings/config/` | none as such (v2 posture page covers version/exposure facts) | **DROP** acceptable | — |

### SettingsUser.tsx
| Setting | Key | v2 equivalent | Verdict | Value |
|---|---|---|---|---|
| Stylesheet | `stylesheet` | `ui/src/appsettings.py:191` | **COVERED** | keep |
| Page size | `page_size` | `appsettings.py:196` | **COVERED** | keep |
| File size unit (binary/metric) | `file_size_unit` | `appsettings.py:244` | **COVERED** | keep |
| Show help text | `show_help_text` | `appsettings.py:251` | **COVERED** | keep |
| sort_by / sort_order / view_style_home/channel/downloads/playlist / grid_items / hide_watched | user config doc | `appsettings.py:196-249` (all 12 `USER_FIELDS`) | **v2 ONLY (SPA User page exposed only 4)** | keep |

### About.tsx
| Content | v2 equivalent | Verdict | Value |
|---|---|---|---|
| Static "what this build is" prose (speech search, ASR, pacing, honesty, GPL) | none — no v2 about page | **MISSING (low value)** | optional: a tiny static page; or drop |

### Login.tsx / ErrorPage / NotFound
| Feature | v2 equivalent | Verdict | Value |
|---|---|---|---|
| Username/password + remember-me | `ui:login` (`views_auth.py`) — same `authenticate`, same session lifetimes (2d / 1y remember), safe `?next=`, no username-enumeration in errors | **COVERED — improved** | keep |
| Backend-up poll loop (1s `loadAuth` ping, "waiting for backend", env-var help after 10 fails) | none — server-rendered pages simply answer; a 503 page names the failed read | **DELIBERATELY DROP** | — |
| TA_HOST/REDIS_CON click-to-copy debug box | none | **DROP** | — |
| ErrorPage / 404 pages | Django 404/500 + the shell's 503-with-sentence pattern | **COVERED** | — |

---

## 2. MUST PORT (high-value gaps)

1. **Pacing controls** — `downloads.videos_per_hour`, `pause_one_in`, `sleep_requests`, `sleep_subtitles`, `throttledratelimit` onto `/v2/settings/` (downloads section). These are the fork's headline "one voice towards YouTube" features; they are real config keys the downloader reads today but cannot be changed without the retired SPA.
2. **`downloads.dl_order` (queue strategy select)** — backend strategies (`backend/download/src/strategies/*`) are dead weight if the operator can't pick one; 17-option select, default empty = fifo.
3. **Snapshot create / list / restore UI** — POST/GET `/api/appsettings/snapshot/` behind `application.enable_snapshot` (already a v2 checkbox). Restore is a danger-zone action; show date/duration/state like the SPA did.
4. **Task schedule editor** — cron for `update_subscribed`, `download_pending`, `check_reindex` (+ `config.days`), `thumbnail_check`, `run_backup` (+ `config.rotate`) via `/api/task/schedule/`. Without it, the archive's beat schedule is unconfigurable in the UI; the v2 status console can only *display* task state.
5. **Subtitle & comment ingest keys** — `downloads.subtitle`, `subtitle_source`, `subtitle_index`, `comment_max`, `comment_sort`. ARK2's core promise (searchable speech) depends on these; they must be settable in v2.
6. **`subscriptions.live_channel_size` / `shorts_channel_size` / `extract_flat`** — completes the subscription-scan section the v2 form started.
7. **Rescan filesystem action** with `ignore_error` / `prefer_local` toggles (POST `/api/appsettings/rescan-filesystem/`), as a guarded maintenance POST like the existing three.
8. **`downloads.extractor_lang`, `add_metadata`, `integrate_ryd`, `integrate_sponsorblock`, `pot_provider_url`** — one row each; cheap to add to `APP_FIELDS`, each with a coercion + effect sentence matching the house style.
9. **API token show/revoke** (GET/DELETE `/api/appsettings/token/`) on a settings page — agent/MCP access depends on it.
10. **Cookie import/validate/revoke** (or an explicit note that cookie lifecycle stays API/extension-only) — plus `downloads.pot_provider_url` from item 8.

## 3. DELIBERATELY DROP

| Item | Reason |
|---|---|
| Login backend-poll loop + env-var debug box (`TA_HOST`, `REDIS_CON` click-to-copy) | SPA-only artifact of a JS app booting against a not-yet-up backend; v2 server pages can't be "up before their backend", and leaking env strings into a login page is a (mild) info leak anyway. |
| Membership section (token, profile validate, subscription sync) | Upstream sponsor platform (members.tubearchivist.com); ARK2 is a private fork, has no sponsor tiers, and wiring a third-party membership service into the v2 shell is scope without value. Keep the JSON API if anyone ever needs it. |
| SPA stats dashboard charts (biggest channels by doc_count/duration, download history, watch progress, playlist/channel stats) | v2 `/v2/settings/dashboard/` covers the operator need (counts, sizes, disk, queues, last download) with per-row source attribution; chart breakdowns belong to the Library/coverage pages, not settings. |
| About page as settings-sibling | Marketing prose; optionally recreate as one static template if wanted. |
| SPA's per-field save (one POST per field via `updateAppsettingsConfig`) | Replaced by v2's whole-form POST with `coerce_post` refusal list — better behaviour; do not recreate per-field XHR. |
| ZIP-backup **restore** on the maintenance page | Conflicts with v2's additive-only maintenance doctrine ("none of them deletes, moves or overwrites"); if ported at all it must be its own danger-zone surface, not a fourth maintenance card. Note: SPA also warned zip backups are slow/inconsistent and to prefer snapshots — snapshots (item 3) are the right surface. |

## 4. Live-update behaviours

| SPA behaviour | Detail | v2 equivalent |
|---|---|---|
| Notifications poll | `components/Notifications.tsx` polls `loadNotifications` every **1s** while a task signal (`update` prop) is active; stops when list empty and triggers page refresh. | **None.** v2 is POST-redirect-render; success/failure arrives as a django message sentence. Acceptable for settings; the long-running-task feedback (import/backup in progress) is replaced by one-shot result sentences. Does without. |
| Log pane | `components/LogPane.tsx` polls `/api/logs/?lines=N` every **3s** with pause toggle and copy button. | **None in the settings package.** No v2 log viewer exists — mark **MISSING** if operators used it; the container log / a future status panel would have to carry it. |
| Snapshot in-progress / restore-started flags | client-side flags flipped while the action POST is in flight. | No equivalent; v2 snapshot UI (if ported) should use a message + status page instead of client flags. |
| Test-send notification | SPA: POST `/api/task/notification/test/`, message box with success/fail styling. | **COVERED**: `ScheduleView._test` → `apprise.test_send`, always a sentence, staff-only, `transport()` seam. |
| Dashboard stats | SPA: one-shot load of 7 `/api/stats/*` endpoints per render. | v2 dashboard: live reads at page load with `read_at` stamp, per-row failures, 503 when reads fail. Reload for fresher numbers — by design, no polling. |
| Quiet hours | SPA: not present. | v2 only (`apprise_schedule.quiet_hours` + `quiet_active`); **gap note**: `task.tasks` send path does not consult it yet (schedule.html:76-82 says so plainly). |
| Test-send for membership profile | SPA one-shot validate. | none (membership dropped). |

### v2 exposes that the SPA did not
Per-user settings beyond the SPA's four (`sort_by`, `sort_order`, all `view_style_*`, `grid_items`, `hide_watched`); quiet hours; apprise URLs for **all** tasks from `task_config` (SPA offered a 4-task dropdown); stats dashboard with disk/ASR-queue/last-download rows and source attribution; read-only seatbelt on every write; audit trail on maintenance actions; posture page; 503-naming-the-read pattern throughout.

## 5. v2 coverage in numbers

- `APP_FIELDS` (v2 writable app keys): **13** — `downloads.{auto_download,limit_speed,sleep_interval,format,format_sort,autodelete_days}`, `subscriptions.{channel_size,playlist_size,auto_start}`, `application.{enable_snapshot,enable_cast}`.
- SPA SettingsApplication writes **~30 distinct config keys** + 4 action families (cookie, token, membership, snapshot). **~17 app config keys + 4 action families have no v2 page.**
- `USER_FIELDS` (v2): 12, superseding the SPA's 4.

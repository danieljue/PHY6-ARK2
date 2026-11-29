# Known-good states, and how to get back to one

The archive is the product, so "we can undo it" is a feature like any other: it needs a name, a
date, and a command that has been run at least once. This page defines what a known-good state
is here, what each layer protects against, and how to prove a restore worked rather than assume
it.

A deploy is not a known-good state. A **tag** is.

## The three layers, and what each one actually saves

| layer | what it holds | how a state is named | survives |
|---|---|---|---|
| **code** | the app itself | git tag `known-good/<date>-<wave>` on both mirrors, plus a named image tag | a bad merge, a bad deploy, a bad release |
| **index** | every video, channel, caption cue, queue row — the archive's metadata | Elasticsearch snapshot `known-good-<date>-<wave>` in the `ta_snapshot` repository | a bad batch write, a bad reindex, a bad migration |
| **app db** | users, tokens, settings (Django's sqlite) | `backups/db.sqlite3.<stamp>@<commit>`, one written before every deploy | a bad settings change or a lost account |
| **media** | the video files themselves | not snapshotted — the files *are* the archive | nothing, by design: nothing in this fork unlinks a media file, and `docs/DELETION.md` is the only sanctioned removal |

The first two are the ones that matter for the change-at-a-time work: code can be perfect and the
index still wrong, or the index perfect and the code unable to read it.

## Naming a known-good state

Do all four, in this order, at a stopping point where the suite is green and the live site is
healthy:

```bash
# 1. the code, as a durable tag (annotated: the message is the evidence)
git tag -a "known-good/$(date +%F)-<wave>" -m "Known good: <what shipped>. Suite: N passed."
./deploy/ops/publish.sh          # pushes the branch AND --tags, then compares every mirror

# 2. the image, outside the keep- namespace so retention can never prune it
docker tag <running-image-id> phy6-archive:known-good-<date>-<wave>

# 3. the index — name the indices, do not say "*"
curl -u elastic:$ELASTIC_PASSWORD -X PUT \
  "http://localhost:9200/_snapshot/ta_snapshot/known-good-<date>-<wave>?wait_for_completion=true" \
  -H 'Content-Type: application/json' \
  -d '{"indices":"ta_*,phy6_embed,phy6_queue_rule","ignore_unavailable":true,
       "include_global_state":false,"partial":false}'
```

**`"indices":"*"` is wrong in both directions, and the second direction is the dangerous one.**
`*` picks up the system indices too — Elasticsearch's own `.ds-*` logs, ILM and SLM history —
which cost space and lengthen every restore for nothing. Worse, the *rotation* is narrower than
it looks: this archive's newest `ta_daily_*` snapshot covers **8** indices and omits
`phy6_embed` (486,974 documents of embeddings, ~2 GB) and `phy6_queue_rule`, so restoring from
the daily rotation silently costs the semantic index and every queue rule. Name what the archive
actually is, and compare the snapshot's index list against the live one when you take it:

```bash
curl -s -u elastic:$ELASTIC_PASSWORD "localhost:9200/_snapshot/ta_snapshot/<snapshot>?filter_path=snapshots.indices"
curl -s -u elastic:$ELASTIC_PASSWORD "localhost:9200/_cat/indices?h=index&s=index" | grep -E '^(ta_|phy6_)'
```

```bash
# 4. the app db: the deploy script already wrote one; confirm it is named for the commit
ls -lt <stack-dir>/backups/ | head -3
```

**Why the image tag is not `keep-…`:** `redeploy.sh --gc` prunes the `keep-*` namespace down to
the last `KEEP_RETAIN` (5) and the db snapshots to the last `BK_RETAIN` (10). That is the right
policy for per-deploy anchors and exactly the wrong one for a release anchor, so a release anchor
is named `known-good-…` and cannot be reached by gc at all.

**Why the tag is annotated:** a bare tag is a pointer; the message is the only place that records
*why* that commit was considered good — the suite count, the live checks, the numbers the archive
answered with. Six weeks later the commit message is about the diff, and the tag message is about
the state.

## Rolling back, by what went wrong

| what happened | roll back | then |
|---|---|---|
| the new code is wrong, data is fine | `./deploy/ops/redeploy.sh --rollback phy6-archive:known-good-<date>-<wave>` | probe the pages that changed |
| a batch wrote the wrong thing to the index | close the affected indices, restore the snapshot (below), then redeploy the matching code | compare counts against the snapshot's own totals |
| settings or accounts are wrong | stop the app, copy the named `db.sqlite3.*` over `db.sqlite3`, start | log in and confirm the account still exists |
| a media file was moved by a bug | `docs/DELETION.md` — the quarantine rename is reversible; nothing else is | never `rm`; scar the path instead |

Order matters for the middle row: **restore the index to the state the code expects, then deploy
the code that matches it.** Deploying old code onto a half-restored index is how a recoverable
mistake becomes two.

## Proving a restore, not assuming one

`state: SUCCESS` means every shard was written. It does not mean the shard holds what you think.
A restore is proven the same way any write here is proven — by reading the result back:

```bash
# restore ONE index into a scratch name (rename_replacement is what keeps this safe:
# without it, a restore writes straight over the live index of the same name)
echo '{"indices":"ta_channel","rename_pattern":"(.+)","rename_replacement":"$1_restorecheck",
       "include_global_state":false,"ignore_unavailable":true}' > /tmp/restore.json
curl -u elastic:$ELASTIC_PASSWORD -X POST -H 'Content-Type: application/json' \
  --data-binary @/tmp/restore.json \
  "http://localhost:9200/_snapshot/ta_snapshot/<snapshot>/_restore?wait_for_completion=true"

curl -u elastic:$ELASTIC_PASSWORD localhost:9200/ta_channel_restorecheck/_count   # vs live
curl -u elastic:$ELASTIC_PASSWORD localhost:9200/ta_channel_restorecheck/_search?size=1
curl -u elastic:$ELASTIC_PASSWORD -X DELETE localhost:9200/ta_channel_restorecheck
```

Three assertions, and the third is the one people skip: the restored count matches the live
count, one document still carries real field values, and the scratch index is gone afterwards
(`_cat/indices | grep -c restorecheck` → `0`). A drill that leaves a `_restorecheck` index behind
is a second copy of the archive that nobody is maintaining.

Drill one small index per release, not all of them: `ta_channel` is 15 MB and proves the
pipeline end to end, while restoring `ta_subtitle` (5.9 GB) to check the plumbing costs minutes
and proves nothing more.

## What this does not protect against

- **The pool dying.** The snapshot repository lives on the same volume as the Elasticsearch data,
  so a disk or pool failure takes the archive and its snapshots together. That is why the repo
  and the index are one row in the table above, not two. An off-pool or off-site repository is
  its own piece of work, and until it exists this page should not be read as disaster recovery.
- **A wrong restore.** Restoring a snapshot that is itself from after the mistake just moves the
  mistake. Read `end_time_in_millis` on the snapshot and compare it to when the damage happened.
- **Space.** Snapshots are incremental but they grow, and a full pool fails them quietly at the
  next attempt. Check `df` before naming a state on a pool that is nearly full.

## The standing rule

Name a state at every stopping point — green suite, healthy site, a wave that shipped — not only
before something risky. The cost is four commands and a minute; the alternative is a session spent
reasoning about which commit was the good one.

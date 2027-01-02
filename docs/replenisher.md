<!-- SPDX-License-Identifier: Apache-2.0 -->
# The replenisher

The overview is in the [README](../README.md); the selection it runs is in [selection.md](selection.md).

## Replenisher

`p2m-replenish run` posts the next trial when the queue needs one, under a standing policy instead of a per-trial
approval line.
A scheduled job runs it; one run does, in order:

```sh
p2m-replenish run --policy POLICY.json (--catalog CATALOG | --catalog-from-store) --out DIR \
    --registry leaves.jsonl --selections RAW [--taken-seed taken.json | --state DIR] [--cache DIR] [--hold TEXT] [--dry-run] [--trigger-only] \
    [--release ID]
```

1. **Hold.** `--hold` (or `P2M_REPLENISH_HOLD`) holds with a reason and an optional `until=<ISO time>`.
2. **Policy.** `POLICY.json` (`p2m-replenish-policy/1`,
   `src/prove2me_agent/replenish/data/replenish-policy.schema.json`; `examples/replenish-policy.json`) is an approval
   (`approved`, null until given; `by`, not blank once it is; `expires`), limits (`lead_h` 12, `max_open_trials`,
   `max_posts_per_day`, `fallback_factor` 2, and the optional `catalog_max_age_h`, unset by default) and the
   selection rules (`p2m-auto-rules/1`).
   A null, unbounded or expired approval posts nothing (`unapproved`).
3. **Resume.** A campaign the replenisher made (`posted_by=replenisher`) that is still `preparing` comes first: with no
   task after 2 hours it is voided, never deleted: once a fresh GET shows it still preparing, empty and the same run's,
   it is set `finished` with the label `voided=<run id>` (its number is burned); with tasks, its plans are posted again
   from its bundle (the tasks there answer `exists`), checked against the copy of the policy they were posted under (in
   the bundle) while the approval is the current policy's, read back and set running.
4. **Trigger.** Open leaves (by the `trial`/`leaf` labels: a retried outline is the same leaf; `p2m-submit` tasks are
   not leaves), the leaves finished per hour over the last 6 hours, and the GPU slots online now times a per-slot rate
   learned over the last 72 hours (`/v1/stats/pressure`; a prior of 0.2 with too little data).
   The rate is the larger of the two, so more nodes count at once; it posts when the open leaves would last less than
   `lead_h` (with no rate at all: when fewer than `fallback_factor` x the slots online, at least 1, are open; with no
   open leaf, always), never above `max_open_trials` unfinished trials or `max_posts_per_day` posts in 24 hours.
   A queue bound by capacity is reported, not a reason to post sooner.
   Tasks the runners' pool does not serve count neither as open nor as finished leaves: a task whose labels name a
   `model`, and a model arm's bench (`bench-t<N>-<arm>` with an arm other than a scaffold's `v<N>`; a scaffold arm's
   bench runs on the runners' model and counts). The reason then adds how many open leaves were left out
   (`outside_pool` in `replenish.json`).
   An explicit `science_slots: 0` is no science capacity (the total slots count only when the field is absent).
5. **Select.** `p2m-select auto` in the same run, under the policy's rules, into `root-tN-<run id>`.
   A new half the candidates cannot fill is filled with retries, and the trial is posted all the same when it has a
   new leaf and at least half the rules' size (docs/rules/selection-auto.md): the decision stays `post`, the reason
   starts `tN posted, SHORT (the new half is K short (n of N), ...)`, `replenish.json` has `short`, and the heartbeat's
   decision is `post (new half K short)`, every time. `short` is only a selection that made no trial: no new leaf, or
   fewer leaves than half the size. Either way `replenish.json` keeps the selection's counts (`selection`:
   `new_half`, where the new half's candidates went by cause, `pool`, `recheck`, `shortfall`, `supply`), since the
   run's work folder is not kept. N is one above every number a campaign id or a task's `trial` label names, a paired run's bench
   (`bench-t<N>-<arm>`) included: a bench posted by hand has tasks but no campaign, and the records file it as trial N.
   With `--catalog-from-store` the run first fetches the store's current snapshot (docs/selection.md, "Automatic
   selection") into a folder of its own, removed once `auto` has read it; a missing pointer, a mismatch or an unsafe
   archive is `error`, and so is a snapshot published longer ago than `catalog_max_age_h` hours when the policy sets
   it (the reason names the age).
   The snapshot is recorded in `replenish.json` and `auto.json` (`catalog_store`: sha256, published_at, age_h).
   When the snapshot holds the selection's other inputs (`catalog-publish --registry --selections --taken-seed`),
   each one the run was not given comes from it: `--registry`, `--selections` (the replenisher's own earlier
   selections from their bundles are added to it), and the seed unless `--taken-seed` or `--state` is given.
   `replenish.json` lists them in `catalog_store.inputs.used`.
   A host without the catalog's repository therefore runs `p2m-replenish run --policy POLICY.json --catalog-from-store
   --out DIR [--cache DIR]`.
6. **Post.** Nothing is written before the whole root passed the personal-data screen (`common/pii.py`, every file) and
   the poster's dry run, and the campaigns read again still allow a post under `max_posts_per_day` and
   `max_open_trials`.
   Then the campaign, `preparing`, labelled with the run, the plans' sha256 and the bundle's key, created after a GET
   and with `If-None-Match: *` (a number another poster took ends the run with `wait`: the next run selects on fresh
   data); the default priority, as a hand-posted trial's (the poster's class `trial`, no number: posting order);
   then the bundle (the whole root, plans included, by content, under
   `env/replenish/`); then the tasks through `p2m-runtime post --policy`, which checks the plans against the policy
   (every block: its lane, group, selection, one leaf, its class's case cap, no key the rules never write such as
   `probe`; and the rules' sha256 in `auto.json` and the settings file must be the policy's) and writes the trial file's
   line as `standing approval <policy sha256[:12]>: <approved>` only once every check passed; then the read-back (each
   task's own GET with a key, else the public list read again for up to 60 s); then, still `preparing`, each item
   labelled with its leaf's register fields (`selection/campaignreg.py`: theorem id, name, alias, group, first
   selection, date, source, class, orphan; no creator), and only then the campaign running.
   A failed label write is `error` and the next run's resume finishes it.
   A leaf another open trial holds (the poster's check, `docs/runtime.md`) posts nothing: `wait` when that trial took
   it after the run read the task list, `error` when the run's own read showed it held (the selection should have
   passed it over). Any refusal of the first plan after the campaign was created (this check, an unread task list, a
   bundle not stored) voids it, and a campaign that cannot be voided is `error`; a voided campaign's bundle is never
   read as an earlier trial's. A resume is never refused for it.
7. **Report.** One line on stdout and in `$GITHUB_STEP_SUMMARY`:
   `decision=<post|wait|hold|unapproved|resume|short|error> trial=<tN|-> lead_h=.. unfinished=.. rate_measured=..
   rate_projected=.. slots=.. catalog=<sha12|-> catalog_age_h=<n|-> reason="..."` (the catalog fields are the store
   snapshot's, `-` when the run fetched none), `replenish.json` in `--out`, and a heartbeat to the gateway when a key is
   set (not from a dry or trigger-only run).
   A bundle under `env/replenish/` that does not unpack is `error`.
   Exit 0 for post (a short trial included), wait, hold and resume; 2 for unapproved; 3 for short (no trial could
   be made: the catalog's supply needs a person); 1 for error.

No git file is written, so the gateway keeps the register of what the replenisher posted: `p2m-select auto --campaigns
FILE` (a saved `p2m-select fetch-campaigns`) adds the items' register lines to `--registry` where it has no line for
that leaf or theorem, and the replenisher passes it its campaigns, with the selections of its earlier trials unpacked
from their bundles (a retry whose selection is in neither is passed over, with the reason).

`--trigger-only` stops after step 4 and reads only the gateway's public endpoints (no key, no catalog, no store
read even with `--catalog-from-store`, and the harness is not imported; an unapproved policy is reported, exit 0).
`--dry-run` does everything but the gateway's and the store's writes; with `--recheck-from` it writes the root and runs
the poster's dry run on it.
`--recheck-from` is refused without `--dry-run`: a run that posts rechecks live.

After each phase a run says one line of its memory, so a run on a memory-capped host shows which phase sets its peak:
`replenish: mem phase=<name> rss_mb= hwm_mb= cg_anon_mb= cg_file_mb= cg_peak_mb=` (megabytes: the process's resident
set and its high-water mark, and its cgroup's anonymous memory, page cache and peak; a number that cannot be read is
left out, and off Linux nothing is said). The run's phases are `trigger`, `catalog-fetch`, `selected`,
`packed-screened`, `uploaded` and `posted`; the selection, which runs in the same process, says its own on stderr as
`auto: mem phase=...`: `inputs`, `caches` (with the sizes of the lookup cache and the definitions file, in bytes),
`new-half`, `retries` and `root-written` (the cache save included).
Environment: `P2M_GATEWAY`, `P2M_QUEUE_PROJECT`, `P2M_QUEUE_KEY` (the key file), `P2M_S3_BUCKET`, `P2M_S3_REGION`,
`P2M_API_KEY` (the live recheck), `GITHUB_RUN_ID`, `GITHUB_STEP_SUMMARY`.

## Writing a posted trial's records back

`p2m-select writeback` writes a trial the replenisher posted into a trial records folder (the folder that holds
`leaves.jsonl`, `plans/`, `trials/` and `raw/`, as a hand selection leaves it), from the trial's bundle. It is a
command only: nothing schedules it, and it commits nothing.

```sh
p2m-select writeback --campaign tN --records DIR [--bundle root.tar.gz [--approval LABEL]] [--policy FILE] [--dry-run]
```

- **The bundle.** `--bundle` names a local copy. Without it the campaign is read from the gateway's public campaign
  list (no key) and must be the replenisher's (`posted_by=replenisher`), not voided and no longer `preparing`; its
  `bundle` label names the key in the store (`P2M_S3_BUCKET` and `P2M_S3_REGION`, or `P2M_S3_DIR`), the bytes must
  hash to that key, and the plans in it must be the campaign's (`plan_sha256`). It unpacks as a catalog snapshot does:
  regular files and folders only, safe paths, bounded sizes.
- **The register.** The bundle's `leaves.jsonl` lines whose leaf id `DIR/leaves.jsonl` does not have are appended in
  the bundle's order, under the register's lock. No line is rewritten: a bundle line whose leaf id the register has
  with another line, or whose theorem it has under another id, is refused. A line the selection rebuilt from an
  earlier replenisher trial's campaign labels (`auto --campaigns`: no `origin`, no `first_seen`) is never written: it
  must agree with the full line that trial's own writeback wrote, or, when that trial is not written back yet, is
  left to it (the summary names those leaves). Trials can therefore be written back in any order.
- **The files.** `plans/tN-mh.json` and `plans/tN.json` (a bundle without either is refused), and other
  `plans/tN-*.json`; `trials/tN.json`, with
  `approved` set to the standing approval line (`standing approval <sha256[:12]>: <approved>`, as the poster wrote it;
  a policy without approval text is refused) and the `decisions` entry the poster adds for it (`by: standing
  approval`); every `raw/<selection>/` in the bundle (the trial's new selection, and the earlier ones its retries and
  calibration leaf come from); and the selection's record, `auto.json` and `replenish-policy.json`, under
  `raw/<date>/tN-selection/` (the trial file's date).
- **The approving policy.** The run that creates a campaign labels it `approval=<policy sha256[:12]> <YYYY-MM-DD>`,
  before any task exists: the policy whose approval posts it (the bytes its bundle keeps) and the day. The label is
  kept; a campaign an older release created, without it, gets the label of the run that finishes it. The line is that
  policy's: the bundle's copy (`replenish-policy.json`) when the label names it; otherwise (an older campaign finished
  under another policy) the policy given with `--policy`, which must hash to the label and is kept as
  `raw/<date>/tN-selection/approval-policy.json`. Both pass the personal-data screen, as written and as JSON decodes
  them, since the approval text goes into the trial file. The decisions entry takes the
  label's day. With a local `--bundle`, `--approval` gives the campaign's label as the gateway shows it. A campaign
  without the label (posted before it was written) and a local bundle without `--approval` take the copy's line and
  the trial file's date, and refuse `--policy`.
- **The poster's policy.** A run reads its policy file once and works from that copy (`replenish-policy.json` in its
  output folder): the checks, the bundle's copy, the poster's approval and the label all name the same bytes, even when
  a deploy replaces the file during the run.
- **Conflicts.** A file already there with the same bytes is skipped; one with other bytes is refused, naming it, and
  then nothing is written. A second run writes nothing and says so. `--dry-run` lists what it would write.

It prints each file written and a summary (files written, register lines added). The next steps stay separate
commands: `p2m-select catalog-mark tried` marks the trial's leaves as tried in the catalog, and `p2m-select
catalog-publish --catalog CATALOG --registry DIR/leaves.jsonl --selections DIR/raw [--taken-seed ...]` publishes the
catalog with the updated register and selections for the next run (without `--registry` and `--selections` the new
snapshot holds neither: [selection.md](selection.md), "Automatic selection"); then the records folder is committed.

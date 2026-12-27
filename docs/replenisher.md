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
   An explicit `science_slots: 0` is no science capacity (the total slots count only when the field is absent).
5. **Select.** `p2m-select auto` in the same run, under the policy's rules, into `root-tN-<run id>`; a short selection
   is `short`.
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
   Exit 0 for post, wait, hold and resume; 2 for unapproved; 3 for short; 1 for error.

No git file is written, so the gateway keeps the register of what the replenisher posted: `p2m-select auto --campaigns
FILE` (a saved `p2m-select fetch-campaigns`) adds the items' register lines to `--registry` where it has no line for
that leaf or theorem, and the replenisher passes it its campaigns, with the selections of its earlier trials unpacked
from their bundles (a retry whose selection is in neither is passed over, with the reason).

`--trigger-only` stops after step 4 and reads only the gateway's public endpoints (no key, no catalog, no store
read even with `--catalog-from-store`, and the harness is not imported; an unapproved policy is reported, exit 0).
`--dry-run` does everything but the gateway's and the store's writes; with `--recheck-from` it writes the root and runs
the poster's dry run on it.
`--recheck-from` is refused without `--dry-run`: a run that posts rechecks live.
Environment: `P2M_GATEWAY`, `P2M_QUEUE_PROJECT`, `P2M_QUEUE_KEY` (the key file), `P2M_S3_BUCKET`, `P2M_S3_REGION`,
`P2M_API_KEY` (the live recheck), `GITHUB_RUN_ID`, `GITHUB_STEP_SUMMARY`.

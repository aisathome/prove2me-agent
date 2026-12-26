<!-- SPDX-License-Identifier: Apache-2.0 -->
# Runtime rules: the operator's commands

Part of the [rules](../../RULES.md), which list every area's file.

## The operator's commands (`ops/`)

- `tasks cancel` and `tasks resubmit` show what they would do and change the queue only with `--yes`; cancel leaves a
  finished task as it is

  Why: both act on many tasks at once from an operator's typing; a preview costs nothing

- a submit task goes again only when it failed, was cancelled, or ended `refused` (our check before the POST) or `error`
  with prove2me's own final verdict on record; never an `error` without a final verdict, never an accepted, rejected or
  pending one, never a record without its proof

  Why: a POST that may have reached prove2me unanswered must not be repeated by a new task: look at the account's
  submissions instead

- a resubmit is `<root>-r<n>` (the root: the proof's first submit task), the first free n from 2, with the same spec
  (the proof by its sha256), title, labels and parent, `retry_of` the task; it is refused while any attempt of the proof
  (the root, its resubmits, their automatic retries `-t1`) is queued or running, reached prove2me, or may have (a done
  `error` without a final verdict; a failed or cancelled one whose evidence holds a POST's intent or a submission id),
  when an answer cannot be read, and when its spec breaks the contract

  Why: the proof's next try is the one already queued, so running the command twice adds nothing; a failed task may have
  posted before it failed, and its intent, synced before every POST, says so; a task the runners would refuse is never
  queued

- `key check` makes one token refresh and prints one line (ok, expired or revoked, error) with an estimate of the key's
  end, 30 days from when the copy was written; never the key or the token

  Why: keys last a month and an expired key loses every finished proof at the submit step; the check must be safe to
  paste anywhere

- `evidence fetch` and the summaries read only; `evidence fetch` writes changed files only, under `<to>/<date>/<task>/`,
  and the ledger copy only under `holes/`

  Why: the store is the record; a local copy is for analysis

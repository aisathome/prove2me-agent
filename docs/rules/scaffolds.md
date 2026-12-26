<!-- SPDX-License-Identifier: Apache-2.0 -->
# Runtime rules: scaffolds v27, v28 and v29

Part of the [rules](../../RULES.md), which list every area's file.

## Scaffold v27 (v26 with a step's tries scoped to the trial, and the earlier trials' outline records)

v27 is v22 with the features first declared in the retired v23, v25 and v26, described in the other rules files where
they act (marked "From v27"), two keys of its own, and two changes to the step pre-check (the last part of this
section); every other key is v22's.
Both keys hold for every leaf, whatever its class: they are about a retried leaf, not about its difficulty, and the
default lane's decisions read the tries the same way.
Each key can be declared without the other.
Neither moves a row of the budget table (`tests/unit/test_runtime_earlier_trials.py`), and the recorded tasks decide as
without them, record for record: the corpus holds other trials' proofs and no other trial's failed try
(`tests/regression/test_runtime_after.py`).
The simulator starts every leaf from nothing, so it cannot see either key.

- a step's tries are this trial's (`try_scope: trial`, `ledger.TrialTries`, `state.tries`; v22 to v26 declare `env`):
  every decision, budget and task of a task step reads the ledger through the trial's view, in which another trial's try
  that neither proved the step nor showed or claimed it false is set aside.
  A step an earlier trial failed is open, its next try is the first (the task's id, its caps, no `retry_of`), no second
  try, A/B arm or disproof attempt is due for it, the reserve counts it as untried, and an unpinned arm B or in-place
  retry starts from this trial's last file

  Why: a step's tries are kept per statement, so a retried leaf whose outline kept an earlier trial's failed step met it
  as failed before any task of the new trial ran: an accepted outline asked for a new outline at once and reached the
  lemma budget without one step task, or started only the failed step's second try (a short one) while its riskiest step
  never ran.
  Recorded re-posed failed steps were proved about as often as new ones, so a full first try is the better use

- every trial still reads: a proof (a proved step is reused, and counts for the extension as before), a step shown false
  (an accepted disproof, plausible's counterexample: `failure` false), a session that ended on the claim that the step
  is false (an outline with such a step is refused at its gate, `extract.known_false`, which reads the plain ledger),
  and the free retry after an end that was not the model's (`record.check_error_infra` reads every trial's tries:
  granted once per statement)

  Why: a proof or a disproof is a fact about the statement, a failed try is a fact about one session; a statement our
  check cannot judge would otherwise cost one free task in every trial

- a resume and the carry read every trial's tries (`resume.env_ledger`, `seed.outline_fields`): which earlier outline is
  adopted, repaired or replaced, the failed steps a repair is told and what the earlier outlines found are unchanged

  Why: that choice is made from what the earlier trial's steps did; only the new trial's own decisions start from a
  clean count

- each step of an accepted or adopted outline that is not proved and has tries set aside writes one `try_scope` rule
  line (`after.scope_lines`): those tries (task, trial, outcome, failure, whether each kept a file and notes), the
  status the step would have had (`env_status`) and has, and the number of its next try

  Why: a trial is read for how often the scope acts, and for the files and notes a later version could seed such a first
  try from

- what follows from it: a step that failed in two earlier trials gets a full first try again; the first-step rule and
  step floors read the trial's tries already (`budget.step_tries`), so a re-posed step that runs first is the leaf's
  first step (for a moderate-hard leaf: its round 1 at least 60 minutes, and the leaf's end when it fails); the lemma
  budget, the case cap and the extension count as before (this trial's minutes and outlines; an earlier trial's proved
  step still counts for the extension); the riskiest step and the depth-first order do not read tries; a bench ledger
  (`ledger_isolate`) holds one trial, so nothing is set aside there; a resumed task writes its own try again under its
  own trial.
  Two leaves of one trial that share a statement still share its tries

  Why: the scope removes one input, the other trials' failed tries, from rules that are otherwise unchanged

- the earlier trials' outline records (`earlier_outlines`, `seed.earlier_outlines`, the prompt's section "What earlier
  trials' outline tasks of this theorem recorded"; v22 to v26 declare null): every outline task of a leaf's trial is
  told what the outline tasks of earlier trials recorded in their run records: the trial and outline, whether our check
  accepted it, a time cap, a file that was never written, the last 2 reasons our check gave (400 characters each, in the
  stored words) and the head of its notes (500 characters, laid out as carried step notes are), newest first, at most 4
  tasks and 2,500 characters; a task that does not fit is left out with every older one.
  A record without notes or a reason (every record made before they were kept), a pre-check's and a cancelled task's are
  skipped, and so are this trial's own outline tasks; notes or a reason the personal-data screen would stop are left out
  (read whole, before the cut), and a path under a home folder is shown as `~`

  Why: the carry holds step results of accepted outlines only: a leaf whose earlier outline tasks were all refused
  carried nothing into its retry, and no outline's own notes were ever carried.
  A later outline of the same trial is told its trial's refusals already (`rejected_history`), so those are not
  repeated.
  A task whose first prompt has a personal-data hit is skipped, so an earlier task's words must never cause one

- the section says what happened and whose words they are (our check's answer about that task's file; the task's own
  notes, not checked), and tells the model nothing to do or avoid

  Why: one refusal is no evidence about another outline; the model weighs it

- the texts are six new parts of the first prompt; every text v26 pins is pinned unchanged, and the first prompt's
  message id is `p2m/prompt/v27`

  Why: a task with no such record reads v26's prompt word for word (`tests/snapshots/test_runtime_prompts.py`)

In a trial, v27's first key is measured by the retried leaves' outlines whose first decision starts no step task, or
only a step that failed in an earlier trial: there should be none.
Proofs on re-posed steps are reported with it, not ranked against other steps.

v27 also changes the step pre-check, by two keys v22 to v26 declare as they ran (`verdicts_by_class` empty, and no
`precheck_defs`).
Neither moves a row of the budget table.
On the recorded tasks the pre-check's record differs only in its prompt's hash (the recorded answer is replayed); the
one recorded moderate outline the pre-check flagged had its patch round stopped by v26's gates (the leaf's budget was
spent), so v27 starts the same task and adds only the rule line (`tests/regression/test_runtime_after.py`).
The decisions are tested on invented ledgers (`tests/unit/test_runtime_precheck_by_class.py`), the prompt by its
snapshots.

- a moderate leaf's flagged steps are not sent back (`precheck_patch.verdicts_by_class`: `{"moderate": []}`, an empty
  list meaning no patch for that class; v23 to v26 declare `{}`): the outline is kept, its steps keep the pre-check's
  order (the first flagged step is the riskiest, ahead of the in-place gaps only when judged false, as in v22) and run
  as written.
  Such an outline writes a `precheck_patch` rule line with `patched` false, `by_class` true, the flagged steps and the
  class.
  Moderate-hard and easy leaves, and a leaf with no class, are patched as under v23 to v26

  Why: in the recorded trials before the patch, a moderate leaf's step rated `doubtful` that ran was proved 9 times in
  11 (`fine`: 101 in 106), and on moderate leaves 5 of the 9 patch rounds wrote no outline (a median 47 model minutes of
  a 120-minute cap).
  On moderate-hard leaves `doubtful` steps were proved 4 times in 14 (3 disproved), the patch's repair outlines were
  accepted 30 times in 35 and their steps proved 27 times in 50, so the patch stays there; patched easy leaves proved 3
  in 4

- the pre-check's prompt shows the leaf's definitions (`precheck_defs`, at most 8,000 characters with the cut line, cut
  at a line, in a four-backtick fence; v22 to v26 declare null): the statement's preamble when it declares anything
  itself (whatever it imports), then each definition module the task's workspace has (the outline's own, then the
  selection's modules of the leaf's closure: the modules the personal-data screen read); a leaf with none gets no
  section.
  The prompt is v27's own text (`precheck.v27.md`, with the part `precheck-defs.md`; the earlier scaffolds keep
  `precheck.md`), and a scaffold declares the key exactly when its text has the definitions' place and it pins the part

  Why: the pre-check has no tools, and some `doubtful` reasons said a step could not be checked against the definitions
  it was given. 8,000 characters (about 2,500 tokens) beside the outline's 12,000 and at most twelve steps of 1,200 keep
  the prompt near 12,000 tokens; the answer's limits (6,144 tokens, 3,072 of them thinking, 600 s) are unchanged

- the prompt's last paragraph says that a step rated DOUBTFUL or FALSE may be sent back to the outline, with the reason,
  to be restated or replaced before a prover tries it, where `precheck.md` says the answer only orders the steps and no
  step is dropped

  Why: true since v23's patch round; for a moderate leaf under v27 the answer orders the steps only, which "may" covers

In a trial, the class rule is measured by the moderate leaves' `doubtful` steps: proved / tried, cumulative across
trials (the `precheck_patch` lines with `by_class` name the steps, their tries say how each ended).
Revisit it if that falls under about 30 %, or when such steps are disproved more than once.

## Scaffold v28 (v27 with its caps counted in completion tokens)

v28 is v27 with one key of its own, `budget_unit` (v22 to v27 declare null), the texts that state a budget, and the
awake backstop halved; every other key is v27's, with the same numbers.
The conversion lives in one module (`meter.py`); the rules below say where it is read.
Its tests: `tests/unit/test_runtime_token_caps.py`, the prompts' snapshots, the budget table and the recorded tasks
(`tests/regression/test_runtime_after.py`).

- a task's caps count completion tokens (`budget_unit`: `count: completion_tokens`, `tokens_per_min: 3000`): every cap
  key keeps its number and is read as budget-minutes of 3,000 tokens.
  Round 1 of 110 minutes is 330,000 tokens, a fix round of 20 is 60,000, a case cap of 2.0 / 2.5 GPU-h is 360,000 /
  450,000 tokens, the calibration leaf's 1.5 is 270,000, the extension's 3.5 is 630,000

  Why: model time measures the node as much as the model: the same session takes twice the minutes on a card half as
  fast, so a time cap gives a slow node's leaf half the work.
  Tokens are the model's own output, the same on any card. 3,000 a minute is the recorded throughput of the trials that
  ran on the reference nodes (2,897 pooled, 3,043 the median task), so a v28 leaf gets about the work a v27 leaf got

- only completion tokens count (output plus reasoning, as the endpoint reports them on each step's `step_finish`,
  `watches.step_usage`); the prompt's tokens do not

  Why: the prompt is reread on every step and served from the cache; the work the cap buys is what the model writes

- a round ends at its token cap (`meter.TokenWatch`, in the session's gate): the round's tokens are counted from where
  the harness says the round began (`events_start`, a retried round's `retry_from`) and the round ends at the end of the
  step that reached the cap, or of the next one when it had started already; from 90 % of the cap the gate polls every
  few seconds, so a round normally runs at most one step past its cap, and an open step is cut only two steps past it.
  A resumed or retried round keeps the token cap of its record (the harness takes its caps from run.json,
  `meter.recorded_minutes`), and a resume before its first checkpoint counts from the finished record's `events_start`.
  The round records `cap: tokens`, its `metered_tokens`, its `token_cap` and its `backstop_min`; `token_watch.json`
  keeps the count

  Why: a step is the unit the model can finish; a cut in its middle would lose its tool call

- a step whose event reports no usage counts its seconds (its `step_start` to its `step_finish`) at the anchor, 50
  tokens a second (`meter.meter`); the round records the tokens so estimated

  Why: an endpoint that drops usage must not make a round free

- the time backstop: the harness's model-time cap is 2 x the round's budget-minutes (`time_backstop: 2`; round 1: 220
  minutes), and a leaf stops when its tasks' own model minutes reach 2 x its case cap, the extension included
  (`budget.case_cap_hit`, rule `time_backstop`: 4.0 / 5.0 GPU-h, 7.0 with the extension).
  A round the harness's time cap ended records `cap: time_backstop`.
  The free budget a task is funded from is no more than the time ceiling leaves (`budget.free_min`: the ceiling less the
  model minutes spent, over `time_backstop`), which binds only where the model's own time has run past 2 x the
  budget-minutes spent.
  The awake backstop is 4 x the time backstop (`active_ceiling.backstop`, 8 in v27), the same 8 x the budget-minutes;
  the stall limits are unchanged

  Why: a node far slower than the reference, or a model that thinks without writing, must still end.
  Twice the anchor gives a node at half the reference speed its whole budget; the cost is up to twice the GPU-h on such
  a node

- the leaf's spend is read in budget-minutes (`meter.spent_min`): a record's `metered_tokens` / 3,000, and a record
  without them (one made before the meter, a recorded corpus) its model minutes at the anchor.
  The ledger keeps both: an attempt or outline run sums its rounds' `metered_tokens` when every round has them
  (`record.tokens`), beside `model_min`.
  The case cap, the reserve, the lemma budget, the extension and the first outline's cap all read it

  Why: the budget's decisions are the same functions as in v27, fed another measure

- a retried round counts its own tokens from its retry (`retry_from`)

  Why: a retried round's `model_min` is counted from the round's first start, so the consumed attempt's minutes are in
  it twice; the token meter does not copy that.
  The minutes stay as they were: under v28 only the leaf's time backstop reads them, where a double count is stricter,
  and a retry happens only for a task without a case cap

- a live sibling counts the gateway's `live.completion_tokens` (`budget.live_min`); one the gateway has counted no
  tokens for yet counts its live model minutes at the anchor.
  A sibling whose end the ledger has while the gateway still lists it is counted once (`inflight.by_task`).
  A cancelled sibling's run records its live tokens (else its minutes at the anchor), also when the decision that
  cancels it starts no task (v22 to v27 record those only beside a new task), and the step pre-check's run the answer's
  `usage.completion_tokens` (else its seconds at the anchor)

  Why: each spends tokens the leaf's budget must see; where no count exists the anchor is the best estimate

- an in-place or assembly-repair task that proves or disproves the leaf records its rounds' spend (`record.record_rest`
  with its rounds)

  Why: v22 to v27 record no minutes for that task: its spend was missing from the leaf's totals

- the thresholds the rules read in minutes are budget-minutes: the claimed-false exit (`false_exit.minutes` 20: 60,000
  tokens after the claim), the first-step rule's ceiling cut (`ceiling_min`), its fair try and its falsity floor (round
  1's cap and the free budget), the depth gate (`depth_gate.minutes`), the extension's riskiest step (`proof_min`), the
  outline caps and the reserve.
  A rule line that reads a record's minutes keeps `model_min` and adds `budget_min`

  Why: a threshold measured in a unit the budget no longer uses would move with the node's speed

- what stays in time: the preemption wait (`preempt_pause.wait_cap_min`), the awake ceiling and the stall limits, the
  build timeout (`check.build_timeout_s`), the pre-check's timeout (`step_precheck.timeout_s`), and the step box with
  its continuation (v28 declares them off; a scaffold that turns the box on under a token unit is refused,
  `scaffold.py`)

  Why: each bounds waiting or a hang, not the model's work; the box counts model minutes and has no token form

- the texts state each budget in tokens of the model's own output ("330,000 tokens of your own output (thinking
  included)"): `prompt/frame.v28.md`, `fix/budget.v28.md`, `prompt/false-exit.v28.md`, and
  `prompt/earlier-outline-time-cap.v28.md` ("its cap (time or tokens)"); the prompt's id is `p2m/prompt/v28`, the fix
  message's `p2m/fix/v4`; every other text is v27's

  Why: the model is told the limit it is held to

- the budget table prints a unit line for v28 (the anchor, the case cap in tokens, the time backstop); its rows are
  v27's (`p2m-runtime budget-table --scaffold v28 --against v27`: no delta in either lane).
  The simulator reads the outcome model's minutes as budget-minutes (the anchor is the recorded tokens per minute) and
  writes each simulated round's tokens at the anchor: v28 and v27 simulate alike.
  On the recorded tasks v28 decides as v27, but for the fields it adds and the pre-check runs, whose recorded answers
  carry their tokens (the committed report `runtime-budget-v27-v28.txt` lists the tasks funded a minute more or less);
  no recorded proof is lost and no new stop ends a proved leaf.
  The recorded rounds carry no token count, so the token watch itself is tested on invented events

  Why: what can be replayed is; the token watch's effect is measured in a trial

v28's rounds and attempts record their tokens and caps.
A project status record of a v28 attempt carries them as `used_tokens` (the tokens used) and `budget_tokens` (the token
cap), with `used_min` the model minutes and `budget_min` the time backstop; v22 to v27 send no token field.
This package posts no status record itself: the round records (`metered_tokens`, `token_cap`, `backstop_min`) are what a
poster reads.

In a trial, v28 is measured by: completion tokens per leaf, GPU-h per leaf, the share of rounds the time backstop ended
(`cap: time_backstop`) and of leaves it ended (rule `time_backstop`), and the results restated at the v27-equivalent
GPU-h (the leaf's tokens / 180,000: the GPU-h it would have used at the anchor's speed) beside the GPU-h it used.

## Scaffold v29 (v28 with compactions counted, and a retried round's minutes counted once)

v29 is v28 with two keys of `budget_unit` turned on, `compactions` and `retry_own_min` (v28 declares both false); every
other key, text and number is v28's, so its budget table is v28's (`p2m-runtime budget-table --scaffold v29 --against
v28`: no delta).
Its tests: `tests/unit/test_runtime_compactions.py`, the budget table and the recorded tasks.

- a round's completion tokens include opencode's compaction requests (`compactions: true`, `compactions.py`): the
  summary request opencode 2.4 sends when the context nears the window

  Why: the endpoint bills that request like any other, but `run --format json` writes no event for it, so v28's meter,
  which counts the step events, left it out: on recorded v28 tasks the gateway's and the session's own count were the
  meter's exactly where there was no compaction and 6 to 15 % more with 2 to 5 compactions, so a v28 round ran past its
  cap by that much

- the round's record reads the session export (`session.json`, written by the harness at the end of every session call):
  `metered_tokens` adds the completion tokens of the compactions created after the event before the round's own start
  and at most at its last event (`compaction_tokens`, `compactions`); an export that cannot be read leaves both None and
  `metered_tokens` the steps' own

  Why: the export is opencode's own record of every request with its usage, the count the gateway bills.
  A compaction between two rounds is the later round's (the later round's message grew the context), one after a round's
  last event is the next round's, so no compaction counts twice

- the token watch reads the compactions live from opencode's session database in the sandbox HOME
  (`compactions.from_db`): at the round's first finished step in each session call, again after a step whose prompt is
  smaller than the step's before it (what a compaction does to the context), at every step from 90 % of the cap on, and
  at least every 10 steps (a tool result larger than what the compaction took out hides the fall).
  The database and its -wal and -shm files are read without following links into a host-only folder and opened there,
  and the database file is read again after them: a copy a checkpoint crossed is read again (3 tries).
  A read that fails (a copy torn or crossed, no database) keeps the last count and is tried again at the next finished
  step; `token_watch.json` keeps `step_tokens`, `compaction_tokens`, `compactions` and the reads

  Why: no event says that a compaction happened, and the export is written only after the session call; the database is
  where opencode keeps the compaction while the session runs.
  The HOME is the model's: SQLite never opens a path in it (as the harness's own step-notice reader).
  A count read one step late moves the cap by at most one step, the watch's own granularity

- a round the endpoint consumed and the harness ran again records the model minutes of its retry only (`retry_own_min:
  true`: `model_min` from `retry_from`, by the harness's rule; `model_min_from_start` keeps the harness's count)

  Why: the consumed attempt keeps its own record, so under v28 its minutes were counted twice, in the leaf's time
  backstop and its free budget. v22 to v28 keep their count: each is a measured scaffold, and its tasks run as they were
  measured

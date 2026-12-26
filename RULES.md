<!-- SPDX-License-Identifier: Apache-2.0 -->
# Selection rules

Every rule the selection applies, in the order it applies them, with the reason for it. The code names the rule; this
file is where the reason lives. A *leaf* is an open prove2me theorem with no accepted reduction: the unit a trial
tries to prove. The rules of the proving runtime, which runs the tasks a selection's plan creates, are the second part
of this file, [Runtime rules](#runtime-rules).

## Static screens (the scan, `screens.py`)

A scanned theorem is dropped, for good, by the first rule it breaks. These need nothing but the listing.

| rule | reason |
|---|---|
| not Open, deprecated, not public | there is nothing left to prove, or it is not offered to everyone |
| another Mathlib environment | the runners build one environment; a proof for another one does not check there |
| open for less than 2 days | its creator may still fix or withdraw it; it is scanned by the next trial's window instead |
| created by one of our accounts | we do not select our own statements |
| the preamble imports a platform theorem (`Theorems.*`) | the leaf would rest on another open statement |
| the preamble imports more than 2 definition modules | a wide closure is costly to mirror and is rarely easy |
| `sorry` inside the statement, or an `opaque`/`axiom` declaration | the statement is not a complete, honest target |
| the statement proper is over 600 characters | longer statements are seldom easy and are costly to read; from 400 to 600 a read sample was lane-shaped as often as shorter ones |
| chosen by an earlier trial | each theorem is tried once |
| a research-level word (conjecture, open problem, named problems) | such statements are outside the lanes |
| a computational certificate (verified table, computation, `decide`) | a different kind of proof than the lanes measure |
| personal data in the preamble, statement or informal text | the gateway would route the session to trusted nodes only, which the runners cannot use |
| a challenge or famous-problem namespace, a platform test theorem, a named conjecture or famous theorem | not leaves a model is expected to prove in a trial |
| a closed statement about fixed objects (no binders) | usually a computation or a famous constant, not a proof task |

What passes joins the pool with its pre-rank: definition modules, analysis markers, finite markers, a textbook flavour,
statement length and hypotheses (lower first). The pre-rank is a weak signal; it orders the pool for the caps below.

## The catalog (`catalog.py`)

| rule | reason |
|---|---|
| a refresh pages the whole open list, each page overlapping the one before by 20 rows, and ends at the page that reaches the total the list gives | prove2me answers an offset past the end with HTTP 500, not an empty page; a theorem that closes between two pages moves every later one up a place, and the overlap keeps them in sight |
| a refresh has not finished when a page has no theorem list or total, when the next page no longer holds the previous page's last theorem (more than 20 rows moved), or when it listed fewer than 95% of the total | each would read as the end of the list, and every theorem it did not list would be closed |
| a theorem the refresh did not list is closed; one a refresh that stopped early did not reach keeps its status | the list does not say why a theorem left it, only that it is no longer open; what was not read is not known |
| a theorem whose texts fail the personal-data screen is kept only as its id, creation time and the reason | the catalog may be kept in a repository; no text with personal data is kept anywhere |
| a scan or run reads a catalog only when its last refresh finished, is of the settings' environment and is at most 3 hours old; a selection from the catalog (`selection.source` "catalog") takes it at any age | a stale catalog would hold theorems proved since, and a pool run would rank them; a selection from the catalog fetches every leaf live before it counts it |
| a selection from the catalog takes its new leaves only from the backlog (below): no window scan, no ranking, no lookup or reading of any other theorem, no reader at all. New theorems come in only through a catalog refresh (`p2m-select catalog`) and its readings | the catalog is read and checked once, outside any trial; a selection that fetched or read new theorems itself would draw from a supply no one reviewed |
| a reading in the catalog's `readings/` comes before the state's reading of the same theorem; an entry with no reading, marked `not_read`, or read from cut definitions (`defs_shortened`) gives none; an entry marked `tried` is never a new leaf | the catalog's readings are the later ones (check-read with the whole closure); a reading from cut definitions or of a closure too wide to read is not a class; a tried theorem belongs to the previously-failed half |
| an entry's check of a `false_risk` reading (`false_risk_check`) is read only by the disproof lane (below), and only beside a reading the entry gives; a later line without one removes it. Only its known fields are kept, and a text in it that fails the personal-data screen is dropped (a counterexample so dropped makes no leaf) | it is the shortlist's record, not a reading; a theorem read again is judged by its latest entry; the check goes into the selection every runner gets |
| the catalog never makes a leaf: every chosen leaf is fetched live before a plan is written (below) | the catalog is a list, not a check |

## Automatic selection (`auto.py`, `retry.py`, `recheck.py`, `taken.py`)

| rule | reason |
|---|---|
| the rules file holds every number, and a pin, kind or cap that the scaffold's declaration does not allow is refused before anything is read; the kind must be the scaffold's claim kind, and `fix_steps` and `fix_minutes` at least 1 | the scheduled run has no person to notice a stale pin; a task no runner claims would sit in the queue; the written plans carry no kind (the poster queues them as the claim kind), and a plan with a zero fix budget is refused only after the recheck spent its requests |
| taken is derived each run: the gateway's task leaves, the catalog's `tried`, the leaf register, the old state's `taken`; a theorem only the old state names is refused all the same and listed in `auto.json` | the folds recorded leaves no other record holds (a leaf taken and never run); a derived set needs no fold, and nothing is written back |
| the new half: the catalog only; out: the recorded static screen, not read, read from shortened definitions, trivial, false-statement risk, taken, `platform_broken`, a statement that declares its own definitions, one of our accounts (a theorem with no reading entry of its own still goes through taken, `platform_broken`, own definitions and our accounts: the backlog may find it a reading by its name); easy and moderate also need a check reading | the same exclusions as the hand-run catalog selections; the screen is the one the catalog recorded, so a run does not depend on the screens' current limits |
| the retry half: the register's leaves; out: proved by a trial (a bench submits nothing), every leaf of a trial with an open task (a submission task not counted), not Open in either catalog, `platform_broken` or own definitions, research-level, run in `max_trials` trials from `first_trial` on, an earlier selection that is not under `--selections`, class trivial (the poster refuses that class; these two are passed over before the recheck windows and take no place under `retry_max`); ranked: best closed fraction at least `half_closed` first, then the class, the fraction, fewer trials, the id | a running trial's failures are not final; the ranking follows the trials' record ( retries proved 38% after half the steps closed, 8% otherwise, none after a fourth attempt) |
| a retry's class: the attempted catalog's re-reading, else the catalog's reading, else moderate-hard; `auto.json` records which | the re-reading saw the full definitions after a run; a leaf with neither is ranked as the common class rather than dropped |
| every candidate is rechecked live in order before it is chosen: easy and moderate all, moderate-hard and retries by windows until the half and its reserves are full (and, for moderate-hard, a non-orphan may still come), within the request budget; a failure (not Open, a flag, a changed statement, an incomplete parent check, a likely reuse) is replaced by the next; a changed preamble is recorded (`preamble_same`) but is not a failure | a leaf that closed or changed since the catalog's refresh would waste its GPU time; the hand-run recheck failed a row only on a changed statement, and this keeps its rule |
| a retry whose source (the name's first part) the trial already has is passed over | one source should not fill the trial |
| a half that cannot be filled ends the run with exit 3 and writes only `auto.json`; nothing is widened, lowered or filled from the other half | a smaller or different trial than the rules say needs a person's decision |
| the root is written all or nothing: built beside `--out`, its `auto.json` written into it, and renamed into place when every step succeeded; a symbolic link under an earlier selection it copies is refused | a failed write leaves no half root for a poster to take, a root is never seen without its record, and the run can be started again; a link would bring a file from outside the selection into the bundle the runners get |
| recorded rechecks (`--recheck-from`) write a root only with `--replay` | a recorded result matches a leaf, not its statement now: it is for replays of earlier selections, never for a trial to post |
| a trial has at least one new leaf (`new` >= 1) | the trial's own selection holds its new leaves; a retries-only trial has none to write |
| `auto` does not fold: `close` and the state's fold are not used in this mode | the gateway's tasks and the register are the record of what ran |
| `plan.submit_disproofs` true (only with `plan.submit` "auto", else the rules are refused) goes into every plan written and the settings file's `plan`; false or absent, neither names it; absent, the output is what it was (a written `false` still changes the rules digest the outputs carry, so leave the key out to keep a run's bytes) | the poster submits a disproof only when the plan and its approved settings both say so; a run without the key must not change a byte |

## Who may be looked up (`state.py`)

| rule | reason |
|---|---|
| never a theorem an earlier selection looked up, or a leaf in hand | a lookup is spent once; what it found is in the history. A read theorem comes back only as a leaf in hand (the backlog, below) |
| never a theorem the catalog knows is closed, or marks `tried` | its lookup would end at its status; a tried theorem belongs to the previously-failed half |
| the backlog (`selection.backlog`, default 0): read theorems the catalog's last refresh listed open, never taken, not a theorem prove2me cannot check, passing the static screens as they are now, whose closure is not already known to be wider than `selection.max_closure` (its direct definition imports, or the definitions the state knows), whose reading a trial could take (a check-read easy or moderate one, or moderate-hard with `long_chain` its only hard signal; not trivial, no false-statement risk), best first: check-read, not uncertain, easy before moderate before moderate-hard, few definition modules. They are leaves in hand: rechecked live with their parent check, not read again; a backlog theorem's definitions are resolved and its namespace's siblings fetched in the recheck, as a lookup would (it may never have been looked up: read for the catalog only). A recheck whose budget runs out leaves the leaves not yet rechecked out and the run goes on | readings are kept; only the live facts are fetched again. Before the catalog, a read theorem not taken by the next trial was never offered again, and hundreds of open moderate-hard ones were left behind |
| at most 3 candidates per namespace, counting earlier lookups; 8 in a namespace with a confirmed easy/moderate reading | one paper must not take the budget; a paper that gave a good leaf is worth more tries |

## Before any request (`ranking.py`)

| rule | reason |
|---|---|
| out by a fact the lookup cache already holds (status not Open, a submission that keeps it out, an accepted reduction) | the answer is known; asking again costs a request |
| 70 or more Proved siblings in a cached siblings query | a proof by reusing a sibling is likely; such a leaf does not measure the model |
| the known definitions already put the closure out | the lookup would end there anyway |

The rest is ordered by expected usable leaves per expected request: the creator's yield so far (shrunk towards the
mean of creators with few lookups, so one lucky lookup does not dominate), times 2 for a namespace with a confirmed
easy/moderate reading, 0.5 for one where three or more readings found nothing easy or moderate, times 3 for theorems of
this trial's own scan window (fresh theorems yielded about four times the pool's rate), divided by the square root of
the requests the lookup is expected to make (so cost only reorders within a factor of two).

## Lookups (`lookups.py`)

Closure first: the definitions a theorem imports are fetched (up to ten names a request), and the lookup stops as
soon as the closure is out. Then the siblings query, submissions and decompositions, stopping at the first fact that
puts the theorem out. A failed request is never cached and never read as "absent": the theorem is asked again later.

Cached facts expire: definitions after 30 days (a name found absent after 2), the siblings query after 2 days (it
decides "reuse likely" and the caps), submissions, decompositions and status after 14 days. Out facts do not expire
(Proved stays Proved), except a submissions list kept out only by pending submissions, which may still fail.

## After the lookups (`checks.py`)

A looked-up theorem is a candidate; any flag below keeps it out of the trial.

| flag | reason |
|---|---|
| closure over `selection.max_closure` definition modules (default 4; a lookup resolves at most that many plus 2), a cycle, a definition that does not resolve, `sorry`/`opaque`/`axiom` in a definition, personal data in a definition | the mirror would be incomplete or the target dishonest. The limit is a setting because wider closures, read with their full definitions, were mostly moderate-hard with `long_chain` only: leaves a trial can take |
| status not Open, deprecated, not checked (the detail lookup failed), no longer public | nothing to prove, or not known to be open; a private theorem would only be refused when the plan is written, after it took a place |
| an accepted proof or sketch, an accepted reduction (not a leaf), the same statement proved under another name, a proved parent | already done, or the result is known |
| a reviewer flagged the statement | the statement is suspect |
| submissions or decompositions not looked up | its state is unknown |
| an accepted or pending submission on prove2me | someone else has it, or may soon. Failed attempts do not drop a leaf (a compile error says nothing about the statement); they are noted on the leaf and in the plan |
| prove2me's own check rejects proofs of it (`platform_broken` in the settings) | a correct proof could not be accepted |
| its own statement is a Lean `module` file and its mirror is incomplete | the runner could not build it |
| personal data in the title | the title goes to the readers and into the plan |
| the shortlist refresh finds it no longer clean | it changed since the lookups |

A theorem whose closure names a definition that does not exist (or could not be fetched) is not a candidate and does
not count as a lookup in its creator's yield.

**Orphans** (a mission's main theorem was proved without this leaf) are allowed and marked in the proposal and the
plan, but come after every non-orphan of their class.

## Readings (`readers.py`, `data/rubric.md`)

Every unflagged candidate without a reading gets a first reading (definitions cut at 6,000 characters); every easy or
moderate first reading gets a check reading with the full definitions. The check wins. A first reading never replaces
an earlier one. The parent check (missions, the mission graph, a parent encoded in the name) is made for every
confirmed easy/moderate candidate; an incomplete parent check keeps a leaf out.

## Choosing (`choose.py`)

A trial has one size (`selection.leaves` in the settings, 20 in the example), and it is filled **easy first, then
moderate, then moderate-hard**: a harder leaf takes only a place the easier classes leave open. The calibration leaf
is not one of them.

- **Usable** (easy and moderate): no flag, a complete parent check, a check-read easy or moderate reading with no
  false-statement risk, not likely a proof by reuse, not trivial.
- **Moderate-hard leaves**: readings whose only hard signal is `long_chain`, unflagged, not trivial, no
  false-statement risk, not reuse-likely, parent-checked.
- **Fill order**: every usable easy leaf, then every usable moderate leaf, then the moderate-hard leaves. Within a
  class, non-orphans come before orphans. Within those, easy and moderate leaves keep the candidates' order (leaves
  in hand first, then lookup order), and moderate-hard leaves are ordered check-read first, then not uncertain, small
  closure, few definitions, leaves in hand, lookup order.
- **The trial** takes the leaves in fill order, up to its size, within a limit per source (one paper or file), which
  keeps it from measuring one paper: at most `selection.per_source` easy and moderate leaves, and a moderate-hard leaf
  only from a source that gives no other. At 1 a source gives its easiest usable leaf. At 2 a second easy or moderate
  leaf goes before a moderate-hard one: usable easy and moderate leaves are scarce and come from few papers, so a
  limit of one leaves some out while moderate-hard leaves take their places.
- **Reserves** (`selection.reserves`) are the next leaves in fill order, within the same limits (the trial's leaves and
  the reserves count together); they may be of any of the three classes.
- **Shortfall**: when the three classes together do not fill the trial, the proposal says how many leaves are missing
  and takes no leaf of another class.
- The run stops looking up when the usable easy and moderate leaves, counted within the limit per source, reach the
  trial's size plus the reserves (the trial then needs no moderate-hard leaf), when the rows run out, or when
  fewer than 3 requests of the budget are left. The budget is what the leaves still wanted cost lately, times 1.5, at most the settings' cap.
- The lookups check parents only for easy and moderate candidates. When the lookups end with the trial or its reserves
  short, the best moderate-hard candidates without a parent check get theirs, one per source not yet taken and as many
  as leaves are missing, until nothing is missing, no candidate is left or the budget is spent. The moderate-hard leaves in
  hand are parent-checked with the recheck.
- A leaf's lane follows its class, not its place in the list: easy and moderate leaves run under the default lane's
  scaffold, pins and case cap, moderate-hard leaves under the moderate-hard lane's (`lanes` in the settings).

## The disproof lane (`selection.disproof_lane`; `catalog.py`, `choose.py`)

Every rule above leaves out a reading with false-statement risk: the backlog, the candidate checks, the moderate-hard
fill and the creator-yield count. A disproof selection is the one exception, and it is a trial of its own: it never
mixes its leaves into the fill above.

| rule | reason |
|---|---|
| off unless `selection.disproof_lane` is true; off, every selection is as it was, a checked `false_risk` reading in the catalog included | a statement believed false has no proof to find; only a selection made to disprove it may take it |
| it needs `selection.source` "catalog" and no leaves in hand (`in_hand`, `mh_in_hand` empty) | the shortlist is the catalog's; a lookup or a leaf in hand would bring in theorems no check judged false |
| its backlog is the shortlist: open at the catalog's last refresh, never taken or `tried`, passing the static screens now, closure not known to be over the limit (as the backlog), whose catalog reading has false-statement risk and whose check (`false_risk_check`, beside the reading in the readings store) judged the statement false and wrote out a counterexample. Best first: the check's effort (`effort`: short, medium, long, then none), a check that is not uncertain, then the class, few definition modules, the id. Effort only ranks, it never keeps a theorem out | the check is a second, stronger reading made for this question; a short disproof is the cheapest result, and an uncertain check is still worth a try, after the others |
| a leaf needs a class a plan has a lane for: easy or moderate (the default lane) or moderate-hard or hard (the hard lane); a research-level reading is left out | the posting check allows a leaf only in a lane its class fits, and no lane takes a research-level one |
| the class, the check reading, triviality and a likely proof by reuse do not decide; every flag does (a closed or no longer public theorem at the live recheck, a submission, a closure problem, a proved parent) and the parent check must be complete | the first four are about proving the statement; the flags are about whether a result on it can be accepted at all |
| the choice: by effort, then not uncertain first, then the candidates' order, at most `selection.per_source` leaves of a source whatever their class; the reserves follow in the same order | one paper must not take the trial; a source's limit is about measuring one paper, not about the class |
| the calibration leaf runs first in the default lane's plan, as in every trial; the leaves' prompts are unchanged | the control across trials stays the same; whether the model finds a disproof unaided is what such a trial measures |
| the record says so (`rules.disproof_lane`, `rules.fill_order` `["shortlist"]`), each leaf keeps its check with its reading (`reading.false_risk_check`; the check is carried by theorem id, never by name, which two theorems may share), proposal.md lists the counterexamples, and the plans' texts say the leaves' statements were judged false | the approval reads what was chosen and why; the counterexample is what a disproof will need |
| submitting the disproofs is a setting of its own, `plan.submit_disproofs` (true only with `plan.submit` "auto", else the settings are refused): every plan written then says `"submit_disproofs": true`; off or absent, no plan names it | a trial's approval covers its disproofs only when its settings say so; the lane alone chooses leaves, it does not submit |
| a run folder's backlog taken for the lane is not resumed without it, nor one taken without it under it, and a run chosen under one is not written under the other | the saved backlog and the saved choice were made under the other rule |
| a resumed run (either lane) drops from its saved backlog what a trial took since, a theorem prove2me cannot check, and what the catalog, when given, marks `tried` now; `write` (either lane) refuses a choice with a leaf, other than the settings' leaves in hand, that the state now records as taken or the catalog marks `tried` | the live recheck does not know what our own trials took |

## Writing the plan (`proposal.py`)

A plan is written only when every chosen leaf's status, submissions and decompositions were fetched live by one
shortlist refresh in the last 120 minutes and still show it open, unsubmitted and unreduced: the plan never rests on a
cached fact. The trial's leaves go into two plans, by class: the easy and moderate leaves with the calibration leaf
(the default lane), and the moderate-hard leaves (the moderate-hard lane). The first runs the calibration leaf first,
then its leaves, harder class first: the run order is not the fill order. A trial with no default-lane leaf gets only
the calibration block in the first plan: no default-lane selection is written for it, and the poster reads the
selection of every block, an empty one too. Writing a proposal removes a plan file an
earlier write left that the proposal no longer has. A saved choice that takes more from a source than the settings
allow now is refused: the plan would state a limit its leaves do not keep. A trial short of its size, or a run whose
request budget ran out before every leaf in hand was rechecked (those leaves were dropped unchecked, not found
wanting), gets no proposal unless `--allow-short` is given: a short trial is a decision, not something a full one
turns into quietly. A shortlist refresh that finds a chosen leaf no longer clean exits non-zero, so a script does not
go on to `write`.

The proposal states the trial's compute for the approval (`runtime/compute.py`): each part (the calibration leaf, the
default lane, the moderate-hard leaves) with its scaffold and case cap, and the totals, about every leaf at its case
cap expected and every leaf at its extension at most, against the bench budget (2,700,000 completion tokens, the
same as 15 GPU-h at 3,000 a model-minute). A scaffold that counts completion tokens (`budget_unit`) gets its caps in
tokens: the case cap, still written in GPU-h, is read as GPU-h x 60 budget-minutes of its tokens a minute, with the
extension and the time backstop on the model's own time (2.0 GPU-h under v28: 360,000 tokens, 630,000 with the
extension, at most 4.0 GPU-h of model time, 7.0 with the extension), and a trial with such a lane is compared with
the bench budget in tokens. The approval would otherwise be read in GPU-h while the leaves spend tokens. A minute
scaffold keeps its GPU-h wording; `p2m-runtime post --dry-run` prints the same compute for a plan.

## Closing a trial (`state.py`, `cli.py`)

| rule | reason |
|---|---|
| `close` folds a trial's run into the state once: the fold is recorded (`folded` in `yields.json`: trial, time, the digest of the run's result file, lookups and leaves added), and a trial with a record is refused before anything is written, whether it is the same run or another | the state is one lasting folder; a second fold would count every lookup of the run twice in the creator counts, which order the next trial's lookups |
| the record is in the file of the creator counts, and that file is written last | the counts are the one part a repeated fold changes; a fold interrupted before that file left no record and unchanged counts, so it can be run again, and one with a record is complete |
| a leaf the trial took from the catalog's backlog keeps, in the state, its row (in the pool) and the reading it was taken with (`backlog.json`); the run's own readings win. A run also takes from the catalog the rows of the settings' leaves in hand that the pool lacks | a later trial may hold it in hand as a previously-failed leaf, and a leaf in hand is not read again |
| only the trial's own leaves are recorded as taken, not its reserves | a reserve was not run: "taken" means a trial ran it, and a later trial may have it in hand |
| a run with no proposal (`proposal/selection.json` from `write` without `--dry-run`, of the settings' trial, written from the run's current result) is refused before anything is written | a fold without one would record the trial as folded with no leaf taken, and a trial is folded once |
| one `close` at a time on a state (a file lock), reading the state again under the lock; a proposal whose trial is not the settings' is not folded | two closes started together would both pass the check and overwrite each other's counts; settings paired with another trial's run would fold the wrong trial and block the right one |
| a state with no record (written before the record existed) takes the next fold and starts the record with it; trials folded into it earlier are not guarded | an existing state must keep working, and its earlier folds cannot be reconstructed reliably |

# Runtime rules

Every rule the proving runtime applies to a prove2me task under scaffold v22, with the reason for it. The numbers are
in one place, v22's *declaration* (`p2m-runtime scaffold show v22`: `src/prove2me_agent/runtime/data/scaffold-root.json`,
which v22 changes nothing of); the rule column names the key. The declaration is complete: every key is required, an
unknown key is refused, and nothing in the code supplies a value it lacks. A leaf is proved in parts: an *outline* task writes the proof's plan as lemmas proved by `sorry`, each
lemma becomes a *hole* task, the gaps that cannot be cut out go to one *in-place* (rest) task, and an *assembly* puts
the proved parts together. Round 1 is a task's main model session; a *fix round* is a short session after it, started
from our check's verdict.

The texts, the contract, the session, its watches, the rounds and the check are in this package now (`templates.py`,
`prompts.py`, `scaffold.py`, `spec.py`, `session.py`, `watches.py`, `rounds.py`, `check/`, the outline's part of
`holes/`); the leaf's decisions are named here by the module that will hold them.

## The contract (`spec.py`, `scaffold.py`, `templates.py`)

| rule | reason |
|---|---|
| a task spec must validate against `data/task-spec.schema.json` (version 2, a running scaffold: the names filled in from the registry, `p2m-runtime spec schema`) or the task is refused before any work | a runner that guesses a missing field runs a different experiment than the one posted |
| the spec's `pins` (harness, claim kind, scaffold, spec version, statement index) must match the runner, or the task is given back | a task run with another harness or index is not comparable, and another runner may have the right one |
| the running scaffolds are the files of `data/scaffolds/` (`scaffold.SCAFFOLDS`, the one list): each states its base (the root, `data/scaffold-root.json`, or an earlier running scaffold) and only the keys it changes; `scaffold.declaration` resolves it to the complete declaration, which is validated against `data/scaffold.schema.json` at load, and each running scaffold's resolved declaration is a committed snapshot (`tests/snapshots/test_scaffold_declarations.py`) | a default or an inherited setting is how a run silently used another version's texts: the resolved declaration is complete and checked, and any change to a scaffold's lineage shows in its snapshot; a file that states only what differs is the scaffold's whole change, so a new scaffold edits no other file |
| a new feature key gets its off value once, in the root; no scaffold's file names it until one turns it on (`tests/unit/test_runtime_scaffold_files.py` fails on a switch the root turns on) | a key added to every shipped file was an edit of every shipped scaffold |
| a scaffold no lane runs is retired (`scaffold.RETIRED`: v23 to v26): its declaration, the texts only it pins, its tests and its expected files are deleted, and so is every feature no running scaffold turns on, with its schema key (a test fails on a switch every running scaffold declares off). A spec, plan or claimed task that names a retired scaffold is refused with a message that says it is retired; old records that name one are still read (the summary, the task list, reconcile, the ledger's rule lines) | each scaffold kept costs every later change its tests, snapshots and replay oracles, and a feature nothing runs is code that is read, typed and tested for no task; history is in git and in the records |
| every text a scaffold's messages are rendered from is pinned in its declaration by file and sha256 (`texts`); loading fails when a pinned file is missing, is not named `<name>.md` or `<name>.vN.md`, or has another sha256, and rendering fails for a name the scaffold does not pin | a text edited under a scaffold that shipped with it would run another experiment under the same name |
| a template is a file under `data/prompts/`; a missing field or an extra field raises | a message with a hole in it, or with another task's text, must stop the run, not reach the model |
| a later scaffold that changes a text adds a sibling file (`precheck.v27.md`) and its own file pointing at it, with a new id for that message in `messages`; the old file stays as long as a shipped scaffold pins it | a shipped scaffold keeps sending the words it was measured with, and a run's record still says which text was read |
| `data/prompts/` holds only files a shipped scaffold pins: when a scaffold retires, the files no remaining scaffold pins are deleted (a test fails on an unpinned file) | the folder is what the live scaffolds send, not an archive; history is in git and in the research runtime's records |
| the outline gate's least number of steps is the spec's `outline_min_holes` | the plan decides how far a leaf is split; the runtime keeps no second value that could disagree |

## The check (`check/lean.py`, `check/scan.py`, `check/verdict.py`)

| rule | reason |
|---|---|
| a round's file is scanned before Lean runs: `sorry`, `admit`, `native_decide`, an `axiom`, `implemented_by`/`extern`, `unsafe`, `debug.skipKernelTC`, meta-level commands and elaborator extensions, and an import of a platform theorem (other than one of the task's proved Formalpedia imports) or of another solution are refused; so are the allow-list's low-level declarations and options (`check/scan.py`) | a file that changes what Lean checks, or proves nothing, must not reach a verdict of proved; a forbidden word is cheaper to refuse than to compile |
| the solution compiles in a fresh workspace with the leaf's definitions, under `check.build_timeout_s` (1,200 s) and the task's CPU limit when it has one | a fresh workspace keeps one round's files out of the next; a run over its limits is a verdict, not a hang |
| a file that compiles is replayed in the kernel against the target statement, by the leaf's mark, with only `propext`, `Classical.choice` and `Quot.sound` (and the axioms of a given platform theorem) allowed | the compiled statement must be the leaf's, and an axiom the kernel would accept is not a proof |
| a refused file gets Lean's first five errors, and a file refused only for `sorry` the goal at each hole | the fix message needs what failed and where; a goal tells the model what each gap must show |
| a hole or in-place round's negation file (`_neg`) is checked the same way; one that passes disproves the step | a false step must be shown false by our check, not by the model's word |
| a declaration Lean completed with `sorry` although its text shows none (`declaration uses 'sorry'`, or an `apply?` left in) is refused with the declaration named | a gap behind a suggestion tactic is still a gap |
| a round whose own file did not end the task is proved by a scratch file of the tree that passes the full check as the solution | the model often finishes the proof in a scratch file; a proof checked the same way counts |

## The outline's check (`check/outline.py`, `holes/extract.py`, `holes/assemble.py`)

| rule | reason |
|---|---|
| the outline's steps are cut out as hole statements, each compiled alone with its context (definitions, `open`, `variable`, universes) | a step that does not compile alone cannot be a task |
| every step first gets the pre-pass, CPU-limited: a fixed tactic list (`rfl` to `aesop` and `exact?`, with `nlinarith`, `grind` and `try?`, and unfolding the leaf's definitions); a step it does not close gets `plausible` | a step closed by a tactic needs no model, and a step shown false must not become a task |
| a step the ledger proved for the same statement and environment is reused; a step it holds false refuses the outline | proved work carries over, and a false step comes back only by mistake |
| fewer open steps than the spec's `outline_min_holes`, or a step that restates the theorem, refuses the outline (the gate) | an outline of one step is the theorem again |
| an outline whose every step closed in the pre-pass is assembled and checked at once | the leaf may be proved without a hole task |
| the dry assembly (each step's `sorry` kept) must compile with the outline's `solution` unchanged | the steps must fit together before their tasks run |

## Every model session (`session.py`, `watches.py`)

| rule | reason |
|---|---|
| round 1 runs at the spec's `caps.steps` and `caps.minutes` (110 and 110 in the default lane) | one long round gives a model room to build a proof; the caps bound what a try costs |
| `model_options`: medium reasoning effort and the model card's sampling | the settings the model is meant to run with; the chat template's default effort is not |
| the thinking budget is the node's own unless the spec's `thinking_budget` sets one | a plan can compare budgets without a new scaffold |
| opencode 2.4.x only, compaction keeping `opencode.keep_tokens` (15,000) tokens | the session's context handling is part of the experiment; another version changes what the model sees after a compaction |
| no write to the solution file by step `session.first_edit_step` (8): the first-edit nudge | a model that only reads and plans uses its round without leaving anything our check can judge |
| a hole or in-place round with no `sorry` closed in `session.progress_steps` (20) steps: the progress nudge | proved parts close their first gap early; a round that has closed none by then has most of its steps left to change course |
| the same tool call repeated: the loop message (the harness's guard) | a model in a loop spends the round without new information |
| the same file read `reread_nudge.repeats` (3) times with no edit between: the re-read nudge | rereading a file the model already has is a loop the tool-call guard does not see |
| a hole or in-place round whose context falls by `drop_switch.fall` (25 %) after at least `drop_switch.min_tokens` (60,000): the drop-switch message (write the state down, split the step) | after a compaction the model has lost its working state; writing it down keeps the round useful |
| a preempted model request is a pause, up to `preempt_pause.wait_cap_min` (120) minutes per round; then the task is checkpointed and given back | a shared gateway preempts requests under load; that is not the model failing, and the task can resume elsewhere |
| a resumed session gets the resume text, which says whether a machine stop or a model-gateway error interrupted it | the model must know its work is still in the files and why it stopped |
| the sandbox resolves code hosts and prove2me's own site (`prove2.me`, `www.prove2.me`, and the older `prove2me.com` names) to nothing (`session.SINKHOLE`); research v22 listed only `prove2me.com`, the one intended difference in what a session is set up with | the model must not look up a submitted proof; the sandbox's only way out is the forwarder to the model gateway, so this is defence in depth |
| the model's own `p2m-check` may build its file without Lake's walk over Mathlib (`P2M_CHECK_DIRECT`, unset: as `P2M_LEAN_DIRECT`; the knowledge mount's `bin/p2m-build`, `lib/p2m_direct.py`), only where that is known to give `lake build`'s log and files: a plain header, the task's own files as its base commit has them, every import built, nothing with `error` in Lake's lines before Lean's own. Anything else is `lake build`. As Lake does, it replays the log of a build that passed while the file and its outputs are unchanged, and keeps nothing of a failed one. Lean runs under `lake env`, so it holds a build slot as any `lake` call does | most of a build's CPU time is Lake finding ~8,700 modules up to date; the lines the model reads must not depend on the switch (`tests/unit/test_knowledge_direct.py` runs the script both ways on the recorded builds), so the mount keeps its name and a task's `p2m_check_sha256` tells the scripts apart |

## The outline task (`watches.py`, `session.py`, `check/outline.py`)

| rule | reason |
|---|---|
| `PLAN.md` first, by step `outline.plan_step` (8): the plan nudge | an outline written without a plan tends to restate the theorem as one step |
| until the solution file is first written, the write nudge again every `write_nudge.every` (4) steps | most outline time went into reading before the first write; a file that compiles is what the task is for |
| `write_nudge.churn.turns` (2) turns in a row of at least `write_nudge.churn.tokens` (8,000) completion tokens that only read: a firm write-now message, at most `write_nudge.churn.max` (4) times | long thinking turns that change nothing are the most expensive way to not write; messages only, nothing is cut |
| round 1 ends at the first `p2m-check` that passes as an outline (builds, refused only for `sorry`, within the limits) | once the outline is valid, more outline time proves nothing; the steps are other tasks' work |
| when round 1 ends there and the model wrote no `NOTES.md`, the scaffold writes a short report (never over the model's own) | the next tasks and the summaries read the report; the model had no turn left to write it |
| `solution` at most `outline.main_max_lines` (60) lines, a helper at most `outline.helper_max_lines` (3), the file at most `outline.max_lines` (300), at most `outline.max_holes` (12) holes | an outline is a plan, not a proof: long bodies are proofs in disguise, and too many holes cost more tasks than the leaf is worth |
| an outline that does not compile has its failing proofs replaced by `sorry`, up to `outline.salvage_tries` (3) times | a nearly right outline is worth keeping; the replaced proofs become holes |
| refused: an outline whose salvage replaced `solution`'s whole proof, whose step restates the theorem, with `sorry` in a definition, or that re-proposes a step shown false | each is an outline that cannot lead to a proof, and refusing it in its round is cheaper than failing after its holes ran |
| an outline proved outright (no `sorry`) ends the leaf | there is nothing left to split |

## Hole and in-place tasks (`watches.py`, `rounds.py`)

| rule | reason |
|---|---|
| one gap at a time in the solution file; `Scratch.lean` only for questions | work in a scratch file counts for nothing at the check |
| a model that thinks its step false writes `FALSE:` and why in `NOTES.md` at once | the next outline needs the reason, and a false step cannot be proved however long the try runs |
| a structured false claim (with a negation file) gets `false_exit.steps` (25) steps and `false_exit.minutes` (20) more for the disproof to check, then the session ends; a hedged claim does not count | a claim with a counterexample usually comes early; the rest of the round would be spent on a step the model believes false. The claim never marks the step false: only our check does |
| the false-claim exit once per statement | a statement claimed false before needs a full try, not a second quick exit |
| a hole try refused with `sorry` left gets a short disproof attempt of `disproof_after_refusal.steps` (40) and `.minutes` (40) before a second try | refused holes are often false; finding that after a second full try costs a whole round |
| a hole statement with universe variables gets the `ULift` hint | a counterexample in `Type` must be lifted, and a new type in the negation file is refused by our check |

## Rounds (`rounds.py`)

| rule | reason |
|---|---|
| one fix round of `caps.fix_steps` (20) steps and `caps.fix_minutes` (20) after a fixable verdict | a short fix round often rescues a nearly right file; a second one rarely did |
| a hole or in-place task gets up to `fix_while_falling.extra` (2) fix rounds more while Lean's errors plus `sorry`s fall | a file that is getting better is worth a few more minutes |
| no fix round after one that left the holes unchanged | the model is stuck on the same gaps |
| a hole or in-place task whose last verdict is our check's error is not scored, even after an unchanged fix round (research v22 relabelled that case `no-progress`: an intended difference) | our check failed, not the model |
| a round that ended far below its caps (under `short_round_unscored.frac`, a third) with at least `short_round_unscored.errors` (2) gateway errors is unscored and run again | the gateway ended it, not the model |
| round 1 that ended on the endpoint's context-overflow error is unscored and starts again from its file | the endpoint ended it, not the model |
| a compile error in every round ends the hole try, after a last fix round that did not lower the errors | the leaf goes to a new or repaired outline sooner; retries after a stalled compile error did not prove |

## The leaf's decisions (`holes/after.py`, `holes/decide.py`, `holes/precheck.py`, `holes/budget.py`, `holes/assemble.py`)

| rule | reason |
|---|---|
| each accepted outline gets one short model call judging its steps (`step_precheck`: 6,144 tokens with 3,072 thinking, 600 s, at most 12 steps); only the order of its first tasks changes | the step most likely to fail runs first, so a failing outline is found early; no step is dropped on a guess |
| the riskiest step first while the slots are full; with free slots, every step at once | holding steps back only saves when they would wait anyway |
| a failed or false step: the next outline repairs the outline, up to `plan_repair.depth` (2) repairs in a row and `plan_repair.max` (2) per leaf | an outline with proved steps is worth repairing; leaves that needed more repairs than that did not prove |
| every outline after the first is offered the leaf's proved steps (up to `offer_proved.max`, 12), its false steps with their evidence and the reports of the others | a proved lemma is reusable work, and a false one must not come back |
| one more try of a failed step when at most `almost_done.gaps` (2) gaps are left | a leaf that close is the cheapest to finish |
| the lemma budget: a leaf stops after `lemma_budget.outlines` (2) accepted outlines in a row with no step proved by a model, or `lemma_budget.hours` (4) GPU-hours since its last proved step | one stopping rule over repairs and retries, so a leaf that is not moving does not keep the runners |
| each new task's minute cap is at most what the leaf's case cap leaves after its recorded minutes and its live siblings' caps; a task the reserve cannot give `reserve_caps.min_task_min` (15) waits | a leaf's total must not pass its case cap, whatever runs in parallel |
| the live siblings are read leased, queued, leased again, so one that is claimed or gives its lease back meanwhile is still counted (research v22 read queued, then leased: an intended difference) | a sibling missed by both reads would have its cap given out twice |
| a task whose caps the reserve cut keeps the plan's caps in `leaf_caps`, and its children start from those (research v22 passed the cut caps on: an intended difference) | the cut is what the budget held at that moment; a child gets what the budget holds when it is made |
| every step proved but the assembly fails on Lean errors: a short glue-only task on the assembled file, `asm_repair.steps` (30) and `.minutes` (30), at most `asm_repair.tries` (2) | the parts are proved; what fails is usually the glue between them |
| a glue task may answer `RESTATE: step <n>: why` in its NOTES.md: that step goes back alone as a repair outline | a statement that cannot be glued is a step to rewrite, not a glue error |
| a failed assembly runs again only when the assembled text changed (at most 2 assemblies per outline) | the same check is never run twice on the same text |
| a step our check could not judge (`check_error`), or a round the gateway consumed (`infra`), is a free retry once; the files our check judged are kept with it. The in-place task's free retry is not added when the decision asked for it already or ended the leaf (research v22 added it whatever the decision: an intended difference) | infrastructure is not the model's failure; a retry is funded once, and a leaf that ended stays ended |
| a leaf proved (or disproved) by an outline or in-place task ends there; the open tasks of all its outlines are cancelled, a newer outline's too, and an outline that ends after the leaf's result starts nothing (research v22 cancelled up to the proving task's outline only: an intended difference) | nothing that follows can add to a proof |
| the ledger's write-once objects (a step's statement and first proof, an outline's manifest, an assembly attempt, the leaf's result) are written in one atomic store call: S3's conditional put (`If-None-Match: *`), a folder's exclusive create. Of tasks writing one object at once, exactly one writes it; the others read it back and follow it (research v22 checks, then writes: an intended difference) | a check-then-write lets two tasks both report a result after another task has acted on the first |
| an outline's manifest is written once; a resumed outline task whose manifest is there already starts its first tasks from that one (research v22 used the one it had just made: an intended difference) | every decision of the leaf must read the same outline and pre-check order |
| a task a decision makes is created with a fixed id; a create the gateway cannot take now (unreachable, 429, 5xx) is tried again for about 6.5 minutes, and one that never lands is named in the task's record (`create_failed`) (research v22 tried once: an intended difference) | the task may be the leaf's only next step, and no later decision would make it |
| a statement's pinned platform imports (`platform_imports`) travel with its holes and are never dropped from an assembly | the statement needs them; the index's imports may be pruned, the statement's may not |

## Scaffold v23 (declared features; v22 declares each one off)

v23 is retired: no task runs under it. Its features run in v27, v28 and v29, which keep them as v23 declared them but
for what the sections after this one change. Each rule below is a key of the scaffold declaration, so a v22 task runs exactly as before. Every rule that fires
writes one JSON line under `holes/leaves/<trial>/<leaf>/rules/` (`rule_log`, `holes/rules.py`): rule, task, step,
inputs, outcome; each leaf's end writes a `leaf_stop` line with why it stopped.

| rule | reason |
|---|---|
| a step whose printed statement does not compile alone, or whose lemma application fails in the dry assembly, is cut out by its source text: the outline's own binders (with the `variable`s it uses) and type, `private` dropped from the copied context (`source_extract`) | the printer loses casts, set-builder notation and outline-local names; a step that falls back in place waits for the slowest task of the outline |
| lemma steps start beside the in-place task instead of behind it (`lemmas_beside_inplace`) | a lemma never needs the in-place task's result to start |
| each lemma must restate every leaf hypothesis on its variables, and every `set ... with` equation it depends on; one that drops one sends the outline back for one fix round naming them (`hyp_carry`, once per outline task). A text sent back and resubmitted unchanged in a later round, and any text in the task's last round, is accepted instead, with a rule line | most false steps were true lemmas with a hypothesis dropped; a fix round costs minutes, a false step costs a task. The rule flags some true lemmas too: a model that keeps its statements after the fix message, or has no round left, keeps its outline instead of losing the task |
| a step the pre-check rates `false` or `doubtful` goes back to the outline as a patch round with the pre-check's reason, once (`precheck_patch`) | the pre-check finds false steps; reordering them only lets them fail first |
| a hole task's `FALSE:` claim is read anywhere in NOTES.md (a `Verdict: FALSE` line, a bold `**FALSE**`), not only on its first line (`false_claim_notes`) | a compaction rewrites the notes and buries the first-line claim; the false-exit then never fires |
| the harness's raw wall-clock ceiling becomes a hang guard (`active_ceiling.backstop`, 8 x the round's cap); the time cap counts the session's step time (model and tools), so queue wait never ends a round (`active_ceiling`) | most of a task's wall time is the model queue at trial load; rounds were cut with most of their minutes unused |
| past the leaf's case cap, up to `extension.total_gpu_h` (3.5) in all for the newest outline's open steps only, when exactly one step is open, at least `proved_frac` of the steps are proved, or the riskiest step is proved; never for a new outline (`extension`). Only a step this trial's hole or in-place task proved counts as proved; a step the outline's pre-pass closed (or a reused proof) is neither proved nor open, so no extension holds at an outline's end. The lemmas arm A cuts a step into count as that one step | a leaf that close is the cheapest to finish; a blanket cap raise funds leaves that are not moving. A step the pre-pass closed costs no task and says nothing about how hard the rest is. The cut is the same step's second try: the extension that funded it funds its lemmas |
| a step's second try is chosen by a seeded coin per step (`second_try`): arm A, a short repair outline that cuts the step into smaller lemmas with the first try's notes; arm B, a fresh task that starts from the first try's last file and notes; both capped at `second_try.minutes` (15), arm A without a pre-check; arm B pins the try it continues (`seed_from`). The other arm runs, recorded as forced, when the coin's cannot (A: no room for a repair, another step's split repair pending, or a step an accepted repair kept; B: the first try kept no file); with neither, a plain retry | a blank second try repeats the first; the coin makes the two arms comparable across trials |
| a first outline that took under `depth_gate.minutes` (13) with at most `max_lemmas` (2) lemmas is logged (`depth_gate`, measurement only) | shallow outlines may predict failure; measured before any rule acts on it |

## Scaffold v25 (v23 with resume and the depth-first order)

v25 is retired: no task runs under it. It was v23 with two keys of the retired v24 turned on (v24's other rules cut
the riskiest step's round 1 and stopped leaves the recordings proved, and are deleted); every other key was v23's, and
its budget table v23's line for line. Both keys run in v27, v28 and v29.

| rule | reason |
|---|---|
| resume from the ledger (`resume`, `holes/resume.py`): a leaf's first outline starts from the earlier trial's outline with the most steps a model proved. With at least `min_proved` of them, no false step and the same statement and environment it is **adopted**: no failed step, no model (the stored text first passes the pre-compile scan a model's outline meets, then it is extracted again under this trial, the dry assembly included, and its open steps start; a refusal by either falls back to a fresh outline); failed steps, a **repair** of it (the failed steps replaced, the proved ones kept with their proofs). Else a **fresh** outline, told which steps failed and why (each one's notes and Lean's first errors, or why it is false). Every outline carries what earlier trials found (`carry`). The leaf (`v24_resume`, a field name kept from the scaffold that first had it), its manifest (`resume`, `statement_sha256`) and the rule line `resume` record what was adopted | a retried leaf that starts from nothing pays again for the steps it proved; one told nothing repeats the step that failed |
| a failed step's try keeps Lean's first errors (`resume.errors_max` characters) | the next trial's outline is told why the step failed, not only that it did |
| an earlier trial's proof of a step counts as progress for the extension (`budget.task_proved`) | an adopted outline's proved steps are this leaf's progress |
| depth-first (`depth_first`, `tasks.child_order`): a leaf's follow-up tasks are created at its trial's band | a started leaf otherwise queues behind the whole trial |

## Scaffold v26 (v25 with three rules for moderate-hard leaves)

v26 is retired: no task runs under it. It was v25 with the three keys below turned on; every other key was v25's.
Each rule acts on a moderate-hard leaf only (the spec's `rubric_class`; never a probe); an easy or moderate leaf runs
as under v25. All three run in v27, v28 and v29. On the recorded tasks they keep every recorded proof and end only
leaves that failed (`tests/regression/test_runtime_after.py`).

| rule | reason |
|---|---|
| rule E, the first-step stop (`first_step_stop`, `decide.first_step_rule`): when the leaf's first step of the trial (a hole or the in-place task) failed its first try, with no step proved by a task of this trial, any decision that starts new work (a second try, an A/B arm, a plan or in-place repair, a disproof, a new outline) becomes the leaf's end (`first_step_failed`); a decision that starts nothing (wait, done) stays | the recorded moderate-hard leaves whose first step failed its full first try were, but for the cases below, never proved by the work after it |
| except: a step shown false, claimed false or said false in its notes (`said_false`, claims counted; for the in-place task its NOTES.md's head, kept in its try), with at least `falsity_min` (30) free minutes, gets v23's one plan repair with the step in `false` (the in-place task: v23's new outline); after it the leaf runs v25's rules | the two recorded leaves proved after a failed first step were proved by that repair |
| except: a try whose round 1 had under `fair_min` (45) minutes, or that the awake ceiling cut under `ceiling_min` (5) model minutes, gets v23's second try; with another task of the leaf running (or the reserve unknown), the decision waits for it; a sibling whose end the ledger holds is not waited for (the reserve was listed before this task recorded its own) | a short or cut first try is no evidence the step cannot be proved; a running sibling may still prove a step |
| first step only: the rule reads the first scored step try of the trial (an end our check or the infrastructure failed is none), and an in-place task that closed its gaps counts as a proved step; a later step, a second try and a repair outline's own steps decide as under v25. Each firing writes a `first_step` rule line (what it would do, why, the try's round 1, model minutes, errors and holes left, the cap it hit, the falsity signal, a counterexample, the pre-check's verdict, the free minutes); v23 and v25 declare the key with `apply` false and write the same line, their decisions unchanged | a repair outline's step that failed was followed by the leaf's proof in the recording; the log in the other arms measures the rule on their leaves |
| step floors (`step_floors`, `budget.clamp`): when the plan's fix rounds would leave a step's round 1 at least the task minimum but under the floor (60 minutes for the leaf's first step, 30 for a later one), round 1 gets the floor and keeps only the fix rounds that still fit, taking what is left; in a decision that funds several steps, only the first is the first step; every other cut is v25's | at 76 free minutes v25 gave round 1 16 minutes and three fix rounds, at 74 all 74: round 1 only ever goes up, and no funded minute is idle |
| first-outline stop (`first_outline_stop`): no new outline starts once the leaf's outlines of this trial used 60 model minutes and none was accepted; read at an outline's end, never cutting one that runs | an outline that has not come in an hour rarely comes; the recorded second outline accepted after a first that ended at 51 minutes is kept |

## Scaffold v27 (v26 with a step's tries scoped to the trial, and the earlier trials' outline records)

v27 is v26 with two keys of its own, and two changes to the step pre-check (the last part of this section); every
other key is v26's. Both keys hold for every leaf, whatever its class: they are
about a retried leaf, not about its difficulty, and the default lane's decisions read the tries the same way. Each key
can be declared without the other. Neither moves a row of the budget table (`tests/unit/test_runtime_earlier_trials.py`), and
the recorded tasks decide as under v26, record for record: the corpus holds other trials' proofs and no other trial's
failed try (`tests/regression/test_runtime_after.py`). The simulator starts every leaf from nothing, so it cannot
see either key.

| rule | reason |
|---|---|
| a step's tries are this trial's (`try_scope: trial`, `ledger.TrialTries`, `state.tries`; v22 to v26 declare `env`): every decision, budget and task of a task step reads the ledger through the trial's view, in which another trial's try that neither proved the step nor showed or claimed it false is set aside. A step an earlier trial failed is open, its next try is the first (the task's id, its caps, no `retry_of`), no second try, A/B arm or disproof attempt is due for it, the reserve counts it as untried, and an unpinned arm B or in-place retry starts from this trial's last file | a step's tries are kept per statement, so a retried leaf whose outline kept an earlier trial's failed step met it as failed before any task of the new trial ran: an accepted outline asked for a new outline at once and reached the lemma budget without one step task, or started only the failed step's second try (a short one) while its riskiest step never ran. Recorded re-posed failed steps were proved about as often as new ones, so a full first try is the better use |
| every trial still reads: a proof (a proved step is reused, and counts for the extension as before), a step shown false (an accepted disproof, plausible's counterexample: `failure` false), a session that ended on the claim that the step is false (an outline with such a step is refused at its gate, `extract.known_false`, which reads the plain ledger), and the free retry after an end that was not the model's (`record.check_error_infra` reads every trial's tries: granted once per statement) | a proof or a disproof is a fact about the statement, a failed try is a fact about one session; a statement our check cannot judge would otherwise cost one free task in every trial |
| a resume and the carry read every trial's tries (`resume.env_ledger`, `seed.outline_fields`): which earlier outline is adopted, repaired or replaced, the failed steps a repair is told and what the earlier outlines found are unchanged | that choice is made from what the earlier trial's steps did; only the new trial's own decisions start from a clean count |
| each step of an accepted or adopted outline that is not proved and has tries set aside writes one `try_scope` rule line (`after.scope_lines`): those tries (task, trial, outcome, failure, whether each kept a file and notes), the status the step would have had (`env_status`) and has, and the number of its next try | a trial is read for how often the scope acts, and for the files and notes a later version could seed such a first try from |
| what follows from it: a step that failed in two earlier trials gets a full first try again; v26's first-step rule and step floors read the trial's tries already (`budget.step_tries`), so a re-posed step that runs first is the leaf's first step (for a moderate-hard leaf: its round 1 at least 60 minutes, and the leaf's end when it fails); the lemma budget, the case cap and the extension count as before (this trial's minutes and outlines; an earlier trial's proved step still counts for the extension); the riskiest step and the depth-first order do not read tries; a bench ledger (`ledger_isolate`) holds one trial, so nothing is set aside there; a resumed task writes its own try again under its own trial. Two leaves of one trial that share a statement still share its tries | the scope removes one input, the other trials' failed tries, from rules that are otherwise v26's |
| the earlier trials' outline records (`earlier_outlines`, `seed.earlier_outlines`, the prompt's section "What earlier trials' outline tasks of this theorem recorded"; v22 to v26 declare null): every outline task of a leaf's trial is told what the outline tasks of earlier trials recorded in their run records: the trial and outline, whether our check accepted it, a time cap, a file that was never written, the last 2 reasons our check gave (400 characters each, in the stored words) and the head of its notes (500 characters, laid out as carried step notes are), newest first, at most 4 tasks and 2,500 characters; a task that does not fit is left out with every older one. A record without notes or a reason (every record made before they were kept), a pre-check's and a cancelled task's are skipped, and so are this trial's own outline tasks; notes or a reason the personal-data screen would stop are left out (read whole, before the cut), and a path under a home folder is shown as `~` | the carry holds step results of accepted outlines only: a leaf whose earlier outline tasks were all refused carried nothing into its retry, and no outline's own notes were ever carried. A later outline of the same trial is told its trial's refusals already (`rejected_history`), so those are not repeated. A task whose first prompt has a personal-data hit is skipped, so an earlier task's words must never cause one |
| the section says what happened and whose words they are (our check's answer about that task's file; the task's own notes, not checked), and tells the model nothing to do or avoid | one refusal is no evidence about another outline; the model weighs it |
| the texts are six new parts of the first prompt; every text v26 pins is pinned unchanged, and the first prompt's message id is `p2m/prompt/v27` | a task with no such record reads v26's prompt word for word (`tests/snapshots/test_runtime_prompts.py`) |

In a trial, v27's first key is measured by the retried leaves' outlines whose first decision starts no step task, or
only a step that failed in an earlier trial: there should be none. Proofs on re-posed steps are reported with it,
not ranked against other steps.

v27 also changes the step pre-check, by two keys v22 to v26 declare as they ran (`verdicts_by_class` empty, and no
`precheck_defs`). Neither moves a row of the budget table. On the recorded tasks the pre-check's record differs only
in its prompt's hash (the recorded answer is replayed); the one recorded moderate outline the pre-check flagged had
its patch round stopped by v26's gates (the leaf's budget was spent), so v27 starts the same task and adds only the
rule line (`tests/regression/test_runtime_after.py`). The decisions are tested on invented ledgers
(`tests/unit/test_runtime_precheck_by_class.py`), the prompt by its snapshots.

| rule | reason |
|---|---|
| a moderate leaf's flagged steps are not sent back (`precheck_patch.verdicts_by_class`: `{"moderate": []}`, an empty list meaning no patch for that class; v23 to v26 declare `{}`): the outline is kept, its steps keep the pre-check's order (the first flagged step is the riskiest, ahead of the in-place gaps only when judged false, as in v22) and run as written. Such an outline writes a `precheck_patch` rule line with `patched` false, `by_class` true, the flagged steps and the class. Moderate-hard and easy leaves, and a leaf with no class, are patched as under v23 to v26 | in the recorded trials before the patch, a moderate leaf's step rated `doubtful` that ran was proved 9 times in 11 (`fine`: 101 in 106), and on moderate leaves 5 of the 9 patch rounds wrote no outline (a median 47 model minutes of a 120-minute cap). On moderate-hard leaves `doubtful` steps were proved 4 times in 14 (3 disproved), the patch's repair outlines were accepted 30 times in 35 and their steps proved 27 times in 50, so the patch stays there; patched easy leaves proved 3 in 4 |
| the pre-check's prompt shows the leaf's definitions (`precheck_defs`, at most 8,000 characters with the cut line, cut at a line, in a four-backtick fence; v22 to v26 declare null): the statement's preamble when it declares anything itself (whatever it imports), then each definition module the task's workspace has (the outline's own, then the selection's modules of the leaf's closure: the modules the personal-data screen read); a leaf with none gets no section. The prompt is v27's own text (`precheck.v27.md`, with the part `precheck-defs.md`; the earlier scaffolds keep `precheck.md`), and a scaffold declares the key exactly when its text has the definitions' place and it pins the part | the pre-check has no tools, and some `doubtful` reasons said a step could not be checked against the definitions it was given. 8,000 characters (about 2,500 tokens) beside the outline's 12,000 and at most twelve steps of 1,200 keep the prompt near 12,000 tokens; the answer's limits (6,144 tokens, 3,072 of them thinking, 600 s) are unchanged |
| the prompt's last paragraph says that a step rated DOUBTFUL or FALSE may be sent back to the outline, with the reason, to be restated or replaced before a prover tries it, where `precheck.md` says the answer only orders the steps and no step is dropped | true since v23's patch round; for a moderate leaf under v27 the answer orders the steps only, which "may" covers |

In a trial, the class rule is measured by the moderate leaves' `doubtful` steps: proved / tried, cumulative across
trials (the `precheck_patch` lines with `by_class` name the steps, their tries say how each ended). Revisit it if
that falls under about 30 %, or when such steps are disproved more than once.

## Scaffold v28 (v27 with its caps counted in completion tokens)

v28 is v27 with one key of its own, `budget_unit` (v22 to v27 declare null), the texts that state a budget, and the
awake backstop halved; every other key is v27's, with the same numbers. The conversion lives in one module
(`meter.py`); the rules below say where it is read. Its tests: `tests/unit/test_runtime_token_caps.py`, the prompts'
snapshots, the budget table and the recorded tasks (`tests/regression/test_runtime_after.py`).

| rule | reason |
|---|---|
| a task's caps count completion tokens (`budget_unit`: `count: completion_tokens`, `tokens_per_min: 3000`): every cap key keeps its number and is read as budget-minutes of 3,000 tokens. Round 1 of 110 minutes is 330,000 tokens, a fix round of 20 is 60,000, a case cap of 2.0 / 2.5 GPU-h is 360,000 / 450,000 tokens, the calibration leaf's 1.5 is 270,000, the extension's 3.5 is 630,000 | model time measures the node as much as the model: the same session takes twice the minutes on a card half as fast, so a time cap gives a slow node's leaf half the work. Tokens are the model's own output, the same on any card. 3,000 a minute is the recorded throughput of the trials that ran on the reference nodes (2,897 pooled, 3,043 the median task), so a v28 leaf gets about the work a v27 leaf got |
| only completion tokens count (output plus reasoning, as the endpoint reports them on each step's `step_finish`, `watches.step_usage`); the prompt's tokens do not | the prompt is reread on every step and served from the cache; the work the cap buys is what the model writes |
| a round ends at its token cap (`meter.TokenWatch`, in the session's gate): the round's tokens are counted from where the harness says the round began (`events_start`, a retried round's `retry_from`) and the round ends at the end of the step that reached the cap, or of the next one when it had started already; from 90 % of the cap the gate polls every few seconds, so a round normally runs at most one step past its cap, and an open step is cut only two steps past it. A resumed or retried round keeps the token cap of its record (the harness takes its caps from run.json, `meter.recorded_minutes`), and a resume before its first checkpoint counts from the finished record's `events_start`. The round records `cap: tokens`, its `metered_tokens`, its `token_cap` and its `backstop_min`; `token_watch.json` keeps the count | a step is the unit the model can finish; a cut in its middle would lose its tool call |
| a step whose event reports no usage counts its seconds (its `step_start` to its `step_finish`) at the anchor, 50 tokens a second (`meter.meter`); the round records the tokens so estimated | an endpoint that drops usage must not make a round free |
| the time backstop: the harness's model-time cap is 2 x the round's budget-minutes (`time_backstop: 2`; round 1: 220 minutes), and a leaf stops when its tasks' own model minutes reach 2 x its case cap, the extension included (`budget.case_cap_hit`, rule `time_backstop`: 4.0 / 5.0 GPU-h, 7.0 with the extension). A round the harness's time cap ended records `cap: time_backstop`. The free budget a task is funded from is no more than the time ceiling leaves (`budget.free_min`: the ceiling less the model minutes spent, over `time_backstop`), which binds only where the model's own time has run past 2 x the budget-minutes spent. The awake backstop is 4 x the time backstop (`active_ceiling.backstop`, 8 in v27), the same 8 x the budget-minutes; the stall limits are unchanged | a node far slower than the reference, or a model that thinks without writing, must still end. Twice the anchor gives a node at half the reference speed its whole budget; the cost is up to twice the GPU-h on such a node |
| the leaf's spend is read in budget-minutes (`meter.spent_min`): a record's `metered_tokens` / 3,000, and a record without them (one made before the meter, a recorded corpus) its model minutes at the anchor. The ledger keeps both: an attempt or outline run sums its rounds' `metered_tokens` when every round has them (`record.tokens`), beside `model_min`. The case cap, the reserve, the lemma budget, the extension and the first outline's cap all read it | the budget's decisions are the same functions as in v27, fed another measure |
| a retried round counts its own tokens from its retry (`retry_from`) | a retried round's `model_min` is counted from the round's first start, so the consumed attempt's minutes are in it twice; the token meter does not copy that. The minutes stay as they were: under v28 only the leaf's time backstop reads them, where a double count is stricter, and a retry happens only for a task without a case cap |
| a live sibling counts the gateway's `live.completion_tokens` (`budget.live_min`); one the gateway has counted no tokens for yet counts its live model minutes at the anchor. A sibling whose end the ledger has while the gateway still lists it is counted once (`inflight.by_task`). A cancelled sibling's run records its live tokens (else its minutes at the anchor), also when the decision that cancels it starts no task (v22 to v27 record those only beside a new task), and the step pre-check's run the answer's `usage.completion_tokens` (else its seconds at the anchor) | each spends tokens the leaf's budget must see; where no count exists the anchor is the best estimate |
| an in-place or assembly-repair task that proves or disproves the leaf records its rounds' spend (`record.record_rest` with its rounds) | v22 to v27 record no minutes for that task: its spend was missing from the leaf's totals |
| the thresholds the rules read in minutes are budget-minutes: the claimed-false exit (`false_exit.minutes` 20: 60,000 tokens after the claim), the first-step rule's ceiling cut (`ceiling_min`), its fair try and its falsity floor (round 1's cap and the free budget), the depth gate (`depth_gate.minutes`), the extension's riskiest step (`proof_min`), the outline caps and the reserve. A rule line that reads a record's minutes keeps `model_min` and adds `budget_min` | a threshold measured in a unit the budget no longer uses would move with the node's speed |
| what stays in time: the preemption wait (`preempt_pause.wait_cap_min`), the awake ceiling and the stall limits, the build timeout (`check.build_timeout_s`), the pre-check's timeout (`step_precheck.timeout_s`), and the step box with its continuation (v28 declares them off; a scaffold that turns the box on under a token unit is refused, `scaffold.py`) | each bounds waiting or a hang, not the model's work; the box counts model minutes and has no token form |
| the texts state each budget in tokens of the model's own output ("330,000 tokens of your own output (thinking included)"): `prompt/frame.v28.md`, `fix/budget.v28.md`, `prompt/false-exit.v28.md`, and `prompt/earlier-outline-time-cap.v28.md` ("its cap (time or tokens)"); the prompt's id is `p2m/prompt/v28`, the fix message's `p2m/fix/v4`; every other text is v27's | the model is told the limit it is held to |
| the budget table prints a unit line for v28 (the anchor, the case cap in tokens, the time backstop); its rows are v27's (`p2m-runtime budget-table --scaffold v28 --against v27`: no delta in either lane). The simulator reads the outcome model's minutes as budget-minutes (the anchor is the recorded tokens per minute) and writes each simulated round's tokens at the anchor: v28 and v27 simulate alike. On the recorded tasks v28 decides as v27, but for the fields it adds and the pre-check runs, whose recorded answers carry their tokens (the committed report `runtime-budget-v27-v28.txt` lists the tasks funded a minute more or less); no recorded proof is lost and no new stop ends a proved leaf. The recorded rounds carry no token count, so the token watch itself is tested on invented events | what can be replayed is; the token watch's effect is measured in a trial |

v28's rounds and attempts record their tokens and caps. A project status record of a v28 attempt carries them as
`used_tokens` (the tokens used) and `budget_tokens` (the token cap), with `used_min` the model minutes and
`budget_min` the time backstop; v22 to v27 send no token field. This package posts no status record itself: the
round records (`metered_tokens`, `token_cap`, `backstop_min`) are what a poster reads.

In a trial, v28 is measured by: completion tokens per leaf, GPU-h per leaf, the share of rounds the time backstop
ended (`cap: time_backstop`) and of leaves it ended (rule `time_backstop`), and the results restated at the
v27-equivalent GPU-h (the leaf's tokens / 180,000: the GPU-h it would have used at the anchor's speed) beside the GPU-h
it used.

## Scaffold v29 (v28 with compactions counted, and a retried round's minutes counted once)

v29 is v28 with two keys of `budget_unit` turned on, `compactions` and `retry_own_min` (v28 declares both false);
every other key, text and number is v28's, so its budget table is v28's (`p2m-runtime budget-table --scaffold v29
--against v28`: no delta). Its tests: `tests/unit/test_runtime_compactions.py`, the budget table and the recorded tasks.

| rule | reason |
|---|---|
| a round's completion tokens include opencode's compaction requests (`compactions: true`, `compactions.py`): the summary request opencode 2.4 sends when the context nears the window | the endpoint bills that request like any other, but `run --format json` writes no event for it, so v28's meter, which counts the step events, left it out: on recorded v28 tasks the gateway's and the session's own count were the meter's exactly where there was no compaction and 6 to 15 % more with 2 to 5 compactions, so a v28 round ran past its cap by that much |
| the round's record reads the session export (`session.json`, written by the harness at the end of every session call): `metered_tokens` adds the completion tokens of the compactions created after the event before the round's own start and at most at its last event (`compaction_tokens`, `compactions`); an export that cannot be read leaves both None and `metered_tokens` the steps' own | the export is opencode's own record of every request with its usage, the count the gateway bills. A compaction between two rounds is the later round's (the later round's message grew the context), one after a round's last event is the next round's, so no compaction counts twice |
| the token watch reads the compactions live from opencode's session database in the sandbox HOME (`compactions.from_db`): at the round's first finished step in each session call, again after a step whose prompt is smaller than the step's before it (what a compaction does to the context), at every step from 90 % of the cap on, and at least every 10 steps (a tool result larger than what the compaction took out hides the fall). The database and its -wal and -shm files are read without following links into a host-only folder and opened there, and the database file is read again after them: a copy a checkpoint crossed is read again (3 tries). A read that fails (a copy torn or crossed, no database) keeps the last count and is tried again at the next finished step; `token_watch.json` keeps `step_tokens`, `compaction_tokens`, `compactions` and the reads | no event says that a compaction happened, and the export is written only after the session call; the database is where opencode keeps the compaction while the session runs. The HOME is the model's: SQLite never opens a path in it (as the harness's own step-notice reader). A count read one step late moves the cap by at most one step, the watch's own granularity |
| a round the endpoint consumed and the harness ran again records the model minutes of its retry only (`retry_own_min: true`: `model_min` from `retry_from`, by the harness's rule; `model_min_from_start` keeps the harness's count) | the consumed attempt keeps its own record, so under v28 its minutes were counted twice, in the leaf's time backstop and its free budget. v22 to v28 keep their count: each is a measured scaffold, and its tasks run as they were measured |

## Release safety (`budget_table.py`, `tests/snapshots/test_budget_table.py`, `tests/runtime_scaffold_oracle.py`)

A scaffold decides what a task reads and what time and rounds it gets. The texts have their snapshots; these rules
give the time and rounds the same review.

| rule | reason |
|---|---|
| the budget table (`p2m-runtime budget-table`, `budget_table.py`) is made by the runtime's own code at a trial's settings (the plan's round 1 and fix rounds, the lane's case cap): for each kind of task (the first outline, the riskiest step, the other steps, the in-place task alone and beside lemma steps, the second try, the repair outline, the assembly repair, the assembly) at several levels of the leaf's free budget, the minutes funded, round 1's minutes (its wall cap), the rounds after it and when they run, the most minutes those rounds can use, and the funded minutes they never can (`idle`). Each task comes from the leaf's own decision and its gates: a task the runtime would not create (a stop) is a row that says the leaf ends | a budget rule is read in its effect on a task, at the numbers a trial runs, not at a unit test's |
| every registered scaffold's table at the production settings (`examples/settings.json`, moderate-hard lane) is a committed snapshot; `post --dry-run` prints the table of each scaffold and caps a plan runs | a change to a budget, round or stop rule shows in review as the minutes a task now gets |
| an invariant holds for every running scaffold (`tests/unit/test_runtime_budget_table.py`): no minutes funded for rounds the task's round plan never runs | a scaffold shipped with minutes kept for fix rounds it no longer ran |
| every running scaffold decides the recorded tasks as the committed digests say (`tests/expected/runtime-after-decisions.json`, `tests/expected/runtime-rounds.json`); a later scaffold's tasks funded otherwise than the scaffold before it, in their caps, their reserve or the rounds they give, are in a committed report (`tests/expected/runtime-budget-<from>-<to>.txt`), not explained away | a change that moves a running scaffold's decisions shows in review; the replay once counted every budget difference as explained, and showed none of them |
| no recorded proving task may go uncreated where the scaffold before created it, or get fewer usable minutes, a shorter round 1 or fewer rounds than its proof used (`proof_losses`), and no new stop may end the path of a recorded leaf proved by its assembly or by a task of its own (`new_stops`) | a recorded proof is the evidence a step can be proved in that budget; a rule that would have lost it loses proofs |
| every scaffold with a predecessor (its base; one written against the root is a baseline, with its reason in `data/simulate.json`) is simulated on moderate-hard leaves at the production caps (`simulate.py`, `p2m-runtime simulate`, `tests/unit/test_runtime_simulate.py`): each leaf runs through the holes' own stage (`holes.after`: the decisions, stops, gates and reserve) with each task's own round plan and fix-round rule, and only what a model would do is drawn, from an outcome model fitted on the recorded trials (`data/outcome-model.json`, counts only, refitted by `tools/fit_outcome_model.py`): whether a round proves at the minutes it has, by step position and leaf class, how a failed round ended, whether a fix round rescues it, the outline's acceptance and steps. It fails when the posterior probability that the scaffold is worse than its predecessor by 10 % or more, in proofs per GPU-h or in proofs per leaf, is above 0.9 (the same posterior draws and random numbers for both); a failing verdict stands only with a reasoned override in `simulate.json` | the budget table shows the minutes a task gets, not what they buy: a scaffold that cut round 1 from 110 to 50 minutes and replaced fix rounds by one continuation lost most of its first tries in a trial, a loss the recorded rates (first steps at 40 minutes or less proved 1 in 6, fix rounds after a compile error 1 in 2) predicted. The simulator cannot see a text or a model change: those still need a trial |
| a v28 attempt's status record carries `used_tokens` and `budget_tokens`, which the gateway accepts from the release that added them (aisathome/aisathome#295); an older gateway refuses an attempt with a field it does not know (HTTP 400). v28 is released only where the gateway accepts them; v22 to v27 never send them | a refused status record loses the attempt's record on the project's page |

## Messages (`prompts.py`, `data/prompts/`)

| rule | reason |
|---|---|
| every message is rendered from its templates with exactly their fields, and carries the id its scaffold gives that kind (`messages`, the research runtime's id for the same text) | the record of a session says which text the model read, comparably across the two runtimes |
| every message kind of every role has a committed snapshot (`tests/snapshots/__snapshots__/test_runtime_prompts/`) | a change to a text shows in review as the words the model will read |
| the prompts are byte-identical to the research runtime's v22 texts for the recorded tasks in the test corpus (`tests/regression/test_runtime_v22.py`) | the move must not change the experiment; an intended change is a new text in a new scaffold |
| the prompts say that a recursive helper must be `noncomputable def`, and that `omega` and `decide` need no import | our kernel replay refuses a compiled `_unsafe_rec` and imports outside its roots; a refusal at the check costs a round |

## Posting a trial (`post/`)

| rule | reason |
|---|---|
| a plan is posted only when the trial's settings file (the research layout's `trials/tN.json`, or the selection's own settings file) carries an approval line (`approved`) and the plan is made from it: the plan's settings as the file's `plan`, its scaffold, case cap and pins the default lane's (or a split's arm's, its blocks marked with the arm) or the moderate-hard leaves'; no block or lane entry may set an approved setting to another value, and a block's own case cap may only be tighter; a trial before 21 and any bench but a paired run's (next row) are refused | what runs is what was approved; a plan made before the settings changed would run something else under the same approval |
| a paired run's bench `bench-t<N>-<scaffold>` (`paired_with` t<N>) is posted under trial N's settings file when it is approved and its default lane names a pairing of benches (`lanes.default.paired`: `control` the lane's scaffold; the candidate arms as `candidate`, one scaffold, or `candidates`, a list of one or more, exactly one of the two, each another scaffold this runtime runs and none twice; `benches` exactly the arms' ids, bench-t<N>-<control> and bench-t<N>-<each candidate>); each arm's plan is the trial's `plan` settings with `submit` "off", its own ledger (`ledger_isolate`), its arm's scaffold and pins (the lane's, or the candidate scaffold's own), the lane's case cap as written (a scaffold with a token budget reads it in its budget-minutes), no setting of its own (in a block neither: a block names its leaves, their place and a tighter cap) and no calibration block, and its blocks are those of every other arm's plan, each of which must be beside it (`plans/<other bench>.json`) and pass the same check; N is at most 999 (the band). Its tasks take trial N's band, so all arms' tasks of a leaf share an order | the approval of the trial is the approval of every arm it names; the same leaves in the same orders, interleaved in the claim order, are what makes the arms comparable, and no arm reads another's or any trial's proofs |
| a bench's plan (trial `bench...`) or one with `ledger_isolate` never has `submit` "auto" | a bench's proofs are a measurement in a ledger of its own; one worth submitting is submitted by hand |
| a plan must validate against `data/plan.schema.json` (unknown keys refused, `_` keys are notes), name a scaffold this runtime runs, and each block a selection and leaves the leaf registry knows | a setting the poster does not read would be silently dropped; a leaf without its registered id would get another task id |
| a leaf's first task is `<trial>-<leaf id>-s1`, claimed as its scaffold's `claim_kind`; a trial t<N>'s tasks take the orders N × 1000 + 1 + the block's order | the same plan always gives the same ids, so a repeat post finds its tasks ("exists") instead of making new ones; a new trial's tasks are claimed after every earlier trial's |
| round 1 and the fix rounds come from the plan (block, then the plan's `lanes` entry, then the plan), else from the scaffold's `post` block; the index is on unless both the plan and `post.index` leave it off, and then the plan must pin the statement index export the scaffold runs on (`post.statement_index`) | the caps and the index a task runs with are frozen at posting, and a pin no runner of the scaffold can meet would only be given back |
| a case-capped leaf's first outline is cut to the budget: its caps plus the step pre-check's timeout within the cap, the fix round dropped when round 1 would get under `reserve_caps.min_task_min`; `reserve_min` records the cap | the reserve would refuse to fund more than the cap; posting a task it cannot fund wastes a claim |
| a leaf whose first prompt or definitions the gateway would take for personal data is left out (unless `--allow-pii`), and a selection that holds such a leaf is not published while another of its leaves is posted | the gateway sends such a session to trusted nodes only, and the runners have none; a bundle carries its whole selection to every runner |
| a plan's A/B (`ab`: another scaffold, a seed, `strata`) splits its leaves but the calibration lane's between its scaffold (arm `main`) and the other (arm `ab`): within each stratum (e.g. new or retried, earlier progress, closure) in the order of a seeded hash, the arms in turn, so they differ by at most one leaf in each stratum and in all; an `ab` leaf gets the other scaffold's pins and caps, and every task of a leaf records its arm (`ab` in the spec). The A/B must be the lane's approved one (`lanes.<lane>.ab.scaffold`; a split's candidate-arm plan is the default lane's), and a lane with one gets no plan without it | a comparison of two scaffolds within one trial, on leaves drawn alike; the split is part of what was approved, and the same plan always gives the same split |
| every task's spec passes `spec.check` before anything is sent; one failure posts nothing | a poster can never queue a task the runners would refuse |
| each selection the tasks use goes to the store as a trial bundle (the research format, byte for byte; id = sha256 of the tar; the manifest written last, never rewritten) before the tasks | a runner fetches the leaf's files by hash, so it runs the selection the task was posted with |
| the statement index is not read at posting: the worker that claims a leaf's first task gates it | the poster needs no index, and the gate runs with the export the task pins |
| after the tasks, the trial's campaign is put running with their leaves (merged onto the items it has; a plan's `campaign_part` adds a part), and its priority class set to `trial` unless an operator set one; a failure there is logged and never fails the post | the public page follows the queue, but the tasks are the record |

## Writing a trial's posting files (`post/trialwrite.py`, `post/registry.py`)

| rule | reason |
|---|---|
| everything is built and checked before the first file is written; one failure writes nothing | a half-written trial (a selection without its registry lines, a plan naming leaves no selection holds) cannot be posted and is easy to post wrongly |
| a leaf's definition closure must resolve, with no `sorry`, `opaque` or `axiom` and at most the selection's `rules.max_closure` modules (4 when the rules do not say), and no text a task will carry may trip the personal-data filter | the same rules as the selection's; such a leaf could not be proved or would be routed to trusted nodes only |
| a leaf's id is `p2m-` and the first 6 hex of its theorem's id, 8 when those 6 are already another theorem's; an id in the registry never changes, and the registry is only appended to, under `leaves.jsonl.lock` | plans, task ids and the hole ledger name leaves by id for good; two writers must not interleave |
| a new leaf's alias is `N` and the number after the registry's largest; a write again for the same leaves keeps their aliases and adds no registry line | the dry run before the approval and the approved write give the same files; an alias names one theorem in its selection |
| the preregistration must hold: every new leaf in a lane its reading allows (default: easy or moderate; hard: moderate-hard or hard), no lane over the write file's cap, one calibration leaf at most, every leaf on the runners' Mathlib revision (the package's own Lean project) | the selection record is what was registered before any result; a leaf off the runners' environment cannot be checked there |
| the plans must validate as plans and the settings file as a settings file with the write file's approval line; each plan block's leaves must be the new selection's or already registered in the block's selection | `p2m-runtime post` would refuse them later, after the registry was written |
| a selection folder that holds other leaves is never replaced | a posted trial's record is not overwritten by another trial's write |
| a row that is not public is refused; a selection folder is built beside the old one and renamed into its place, and each document is written to a new file and renamed over the old one | a selection goes whole to every runner in its bundle; a failed or interrupted write leaves the old files, never a part of the new ones |

## The worker, the store and the submit task (`worker.py`, `task.py`, `store.py`, `submit.py`, `results.py`)

| rule | reason |
|---|---|
| a model worker claims only the kinds its lane table claims (`p2m-v17` and the canary kind `p2m-v18` are opt-in, each a kind of both scaffolds), and runs each task's child under that lane's image and statement index; a task's follow-up tasks are queued under its pinned kind | a task runs with the environment it was posted for, and one lane never reads another's index; a leaf queued for the canary lanes stays on them |
| a lane of the table may run another release (`code`: that release's tree): the worker claims for that lane what its RELEASE.json claims, checks the lane's tasks' pins against it, and starts their children with that tree's code on the path; a lane whose release does not load or needs a newer harness is left out, the others stay | a running trial keeps the release it started on while the next one is tried on its own kind beside it; a task never runs on a release it was not checked against |
| the submit worker needs no lane part of the configuration (`P2M_STATEMENT_INDEX`, `P2M_LANE_TABLE`); its check before a post reads the host's Lean only | the submit worker has no lanes, and its recheck reads no index |
| a claimed task whose pins, selection or trial bundle this release cannot meet is given back with the reason, and skipped here for a while (an hour; 12 h for a missing selection; 10 min for a bundle) | another runner may meet it; asking again at once only spins |
| a stage this build lacks gives the task back; it never runs half of the route | a half-run task leaves evidence that looks like a result |
| at its start a model task (an assembly too) asks prove2me's public search whether its theorem is still Open, and the gateway whether a submit task of ours on the leaf is queued or running; a leaf no longer open ends the task `closed_elsewhere` without the model and cancels the leaf's other queued tasks. One answer per leaf is kept 30 min on the host; a lookup that fails lets the task run; calibration leaves, probes, benches and resumed tasks are not checked | other provers close leaves while ours wait in the queue, and a queued task's GPU time on a proved leaf buys nothing; the check is a saving, never a reason to stop work, and the submit task's own check before its POST stays the last guard |
| a bench's task (trial `bench...`, or `ledger_isolate`) never adds a submit task, whatever its spec's `submit`; the statement index's gate treats an isolated bench's leaf that never submits as a calibration leaf: its first outline always runs (a leaf Proved on prove2me included) and it is offered none of its own statement's copies | a paired run measures the scaffolds on leaves that may be Proved already, by us or by others; the gate would end those tasks without the model, and an import of the leaf's own proof would end the measurement |
| a task's checkpoint and evidence go to the store after each round and at its end, under `ckpt/<trial>/<task>/` and `evidence/<task>/`; a failed upload is logged and never stops the run | a stop or a lost host resumes from the last round; the evidence outlives the runner |
| a submit task posts only a proof whose solution and explanation match the sha256 its task names, whose check verified it (`kernel-replay-v1`), and whose check, run again before the post, proves it | what reaches prove2me is exactly what our full check proved |
| a leaf our full check disproves (the model's `solution_neg`, proved against the negated statement) gets a submit task only under a plan with `"submit": "auto"` and `"submit_disproofs": true`, whose trial settings file says `submit_disproofs` true too, and never for a calibration leaf (by its block or by the selection's group), a bench or the Codex control, nor without an explanation (below); its id is `<trial>-<leaf id>-submit-neg-<12 hex>`, never a proof's | submitting a disproof is a decision of its own, approved with the trial; off unless both say so |
| a disproof's submit task posts only the model's disproof file whose sha256 the task names and whose check disproved the leaf by the verified replay with the negated statement's own expression; the file posted is that one with only its declaration renamed `solution_neg` -> `solution` (refused unless that name is declared exactly once and named nowhere else, and `solution` nowhere), our check is run again on the renamed file against the negated statement before the post, any `import Theorems.*` is refused (`Definitions.*` is allowed), an explanation is required, and the POST says `proof_type=disprove`; intent, never-twice and the verdict are a proof's. The explanation is a fixed line (the Lean statement as written is false) and the model's own reason: NOTES.md's `FALSE:`/`COUNTEREXAMPLE:` lines, else its section about the counterexample, else the note, else the disproof file's comments at its declaration; never the proof plan. No reason, no explanation and no submit task | prove2me wants `theorem solution : ¬ (∀ ...)` and takes no platform theorem in a disproof; what reaches prove2me is exactly what our check disproved, under prove2me's own rules, so it is not refused for a reason we could have seen |
| a disproved leaf stays a failure for the scaffold's own decisions (the outcome model's `disproved`, the leaf's stop rules); its submit task's verdict is what counts as the contribution, and the summary counts disproof submissions apart from proofs (not in "leaves accepted"; from the public task list, by the `-submit-neg-` id) | the scaffold was asked to prove the statement and did not; a disproof of the statement as written (often a formalisation slip) is a real result on prove2me, but not evidence that the scaffold proves better |
| a proof whose check passed with `same_expr` false (the solution's type is the target's by the kernel's definitional equality, not the same expression) is posted only when the solution's top-level `theorem solution` states the leaf's statement in the same words: binders and type as text, comments blanked, whitespace normalised. The stored check and the one run again before the post follow the same rule; otherwise the task is refused and says so | a tactic block inside a statement (`Fin.castLE (by omega) j`, `⟨k, by simp⟩`) is elaborated once in the target's module and once in the solution's, so a faithful proof of such a statement never has the same expression, and refusing every `same_expr` false lost valid proofs. A solution that restates the theorem in other words gets the same answer from the check and stays refused: what we post states the leaf's theorem as written, not our reading of it |
| a submit task writes its intent before the POST and never posts again after an intent without a submission id | a POST that may have reached prove2me is never repeated: a second submission of one proof is the platform's to sort out, not ours to cause |
| a verdict prove2me gives for its own trouble (a timeout, no disk) is retried once, as a new submit task after 30 min | the proof was not judged; a fixed number keeps a broken platform from being flooded |
| every submission's result goes to the gateway, retried on a network error, 429 or 5xx; a failed post leaves `result-post.json` in the evidence, and the idle submit worker's hourly reconcile posts what is missing | the public record of results must not depend on one request from a runner that may be gone |

## The statement index's builder (`statement_index_build.py`, `statement_keys.py`)

| rule | reason |
|---|---|
| the builder and the reader compute a statement's keys, constants and full-text body with one implementation (`statement_keys`); neither has key code of its own | a key the builder stores must be the key a task looks up: two copies that drift make the index miss silently, and tasks prove again what is already proved |
| the keys of known statements are pinned in a test; a deliberate change is a new `STRUCT_V` or key environment and a rebuilt index | a key change that leaves published indexes behind must fail before it ships, not show up as fewer matches |
| a test builds an index from a small export and finds its entries with the reader (exact, sig, struct, iff-half, names, proofs) | the contract between the two sides is checked where both live |
| definitions are read before theorems, whatever the order of the export's rows | a platform constant written short in a statement resolves to its full name only when its definition is known |
| a file that is missing or cannot be parsed is counted in `build.json` with example names; it never stops the build | one odd file among several hundred thousand must not cost the index |
| a build reads statements and definitions only; proofs stay in the export and are fetched on demand at the index's commit | the proofs are most of the export's size and a task reads a handful |
| the export is read in both its layouts, also mixed: flat (`Theorems/Thm_<slug>.lean`, module `Theorems.Thm_<slug>`) and sharded (`Theorems/hex_XX/hex_YY/Thm_<slug>.lean`, module `Theorems.hex_XX.hex_YY.Thm_<slug>`); the flat module name is the canonical one: an exact key names a statement's platform imports flat, a definitions module is known by its slug, a row's `module` is flat, and a file fetched from a sharded export gets flat import lines before it is written to a workspace or shown | the platform, a leaf's text and a runner's workspace name modules flat, while the sharded export rewrites the imports in its files: without one canonical name a leaf would never meet its own export file by exact key, and a workspace would hold one definition under two module names. Flat text and modules pass through unchanged, so an index of a flat export and its keys are what they were |
| a file of the export is fetched only from a path of one of the two layouts (at most the two `hex_XX` folders above the file), at the index's commit | a path from an index row or a file's import line must not reach anything else |
| two indexes are compared by `digest` (a sha256 per table over its rows, the build's time left out), not by the file's bytes | the file holds its build time and SQLite's own layout; the rows are what a lookup reads |
| the export's repository, branch, environment folder and sparse paths are package data (`statement-index-inputs.json`), printed by `statement-index inputs` | the wrapper that clones the export and the builder that reads it must agree on the folder, and the environment in the paths is the one the keys are for |

## The operator's commands (`ops/`)

| rule | reason |
|---|---|
| `tasks cancel` and `tasks resubmit` show what they would do and change the queue only with `--yes`; cancel leaves a finished task as it is | both act on many tasks at once from an operator's typing; a preview costs nothing |
| a submit task goes again only when it failed, was cancelled, or ended `refused` (our check before the POST) or `error` with prove2me's own final verdict on record; never an `error` without a final verdict, never an accepted, rejected or pending one, never a record without its proof | a POST that may have reached prove2me unanswered must not be repeated by a new task: look at the account's submissions instead |
| a resubmit is `<root>-r<n>` (the root: the proof's first submit task), the first free n from 2, with the same spec (the proof by its sha256), title, labels and parent, `retry_of` the task; it is refused while any attempt of the proof (the root, its resubmits, their automatic retries `-t1`) is queued or running, reached prove2me, or may have (a done `error` without a final verdict; a failed or cancelled one whose evidence holds a POST's intent or a submission id), when an answer cannot be read, and when its spec breaks the contract | the proof's next try is the one already queued, so running the command twice adds nothing; a failed task may have posted before it failed, and its intent, synced before every POST, says so; a task the runners would refuse is never queued |
| `key check` makes one token refresh and prints one line (ok, expired or revoked, error) with an estimate of the key's end, 30 days from when the copy was written; never the key or the token | keys last a month and an expired key loses every finished proof at the submit step; the check must be safe to paste anywhere |
| `evidence fetch` and the summaries read only; `evidence fetch` writes changed files only, under `<to>/<date>/<task>/`, and the ledger copy only under `holes/` | the store is the record; a local copy is for analysis |


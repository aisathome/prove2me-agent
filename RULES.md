<!-- SPDX-License-Identifier: Apache-2.0 -->
# Rules

Every rule the selection applies, in the order it applies them, with the reason for it.
The code names the rule; the files listed here are where the reason lives, one file per area.
A *leaf* is an open prove2me theorem with no accepted reduction: the unit a trial tries to prove.
The rules of the proving runtime, which runs the tasks a selection's plan creates, are the second part of this list,
[Runtime](#runtime).
The runtime's running scaffolds are v22, v27, v28 and v29; a runtime rule with no scaffold named holds for all four,
and "v27+" marks one that v27, v28 and v29 turn on and v22 declares off.

## Selection

- [Static screens (the scan, `screens.py`)](docs/rules/selection-screens-catalog.md#static-screens-the-scan-screenspy)
- [The catalog (`catalog.py`)](docs/rules/selection-screens-catalog.md#the-catalog-catalogpy)
- [Automatic selection (`auto.py`, `retry.py`, `recheck.py`, `taken.py`)](docs/rules/selection-auto.md#automatic-selection-autopy-retrypy-recheckpy-takenpy)
- [Who may be looked up (`state.py`)](docs/rules/selection-lookups.md#who-may-be-looked-up-statepy)
- [Before any request (`ranking.py`)](docs/rules/selection-lookups.md#before-any-request-rankingpy)
- [Lookups (`lookups.py`)](docs/rules/selection-lookups.md#lookups-lookupspy)
- [After the lookups (`checks.py`)](docs/rules/selection-lookups.md#after-the-lookups-checkspy)
- [Readings (`readers.py`, `data/rubric.md`)](docs/rules/selection-lookups.md#readings-readerspy-datarubricmd)
- [Choosing (`choose.py`)](docs/rules/selection-choosing.md#choosing-choosepy)
- [The disproof lane (`selection.disproof_lane`; `catalog.py`, `choose.py`)](docs/rules/selection-choosing.md#the-disproof-lane-selectiondisproof_lane-catalogpy-choosepy)
- [Writing the plan (`proposal.py`)](docs/rules/selection-writing.md#writing-the-plan-proposalpy)
- [Closing a trial (`state.py`, `cli.py`)](docs/rules/selection-writing.md#closing-a-trial-statepy-clipy)

## Runtime

- [Runtime rules](docs/rules/runtime-contract.md#runtime-rules)
- [The contract (`spec.py`, `scaffold.py`, `templates.py`)](docs/rules/runtime-contract.md#the-contract-specpy-scaffoldpy-templatespy)
- [The check (`check/lean.py`, `check/scan.py`, `check/verdict.py`)](docs/rules/runtime-check.md#the-check-checkleanpy-checkscanpy-checkverdictpy)
- [The outline's check (`check/outline.py`, `holes/extract.py`, `holes/assemble.py`)](docs/rules/runtime-check.md#the-outlines-check-checkoutlinepy-holesextractpy-holesassemblepy)
- [Every model session (`session.py`, `watches.py`)](docs/rules/runtime-sessions.md#every-model-session-sessionpy-watchespy)
- [The outline task (`watches.py`, `session.py`, `check/outline.py`)](docs/rules/runtime-sessions.md#the-outline-task-watchespy-sessionpy-checkoutlinepy)
- [Hole and in-place tasks (`watches.py`, `rounds.py`)](docs/rules/runtime-sessions.md#hole-and-in-place-tasks-watchespy-roundspy)
- [Rounds (`rounds.py`)](docs/rules/runtime-sessions.md#rounds-roundspy)
- [The leaf's decisions (`holes/after.py`, `holes/decide.py`, `holes/precheck.py`, `holes/budget.py`, `holes/assemble.py`)](docs/rules/runtime-decisions.md#the-leafs-decisions-holesafterpy-holesdecidepy-holesprecheckpy-holesbudgetpy-holesassemblepy)
- [The rule log (`rule_log`, `holes/rules.py`)](docs/rules/runtime-decisions.md#the-rule-log-rule_log-holesrulespy)
- [Resuming a retried leaf (`resume`, `holes/resume.py`)](docs/rules/runtime-resume-and-stops.md#resuming-a-retried-leaf-resume-holesresumepy)
- [Stop rules for moderate-hard leaves (`first_step_stop`, `step_floors`, `first_outline_stop`)](docs/rules/runtime-resume-and-stops.md#stop-rules-for-moderate-hard-leaves-first_step_stop-step_floors-first_outline_stop)
- [The running scaffolds: what v22, v27, v28 and v29 each declare](docs/rules/scaffolds.md)
- [Scaffold v27 (a step's tries scoped to the trial, the earlier trials' outline records, the pre-check's class rule)](docs/rules/scaffolds.md#scaffold-v27-a-steps-tries-scoped-to-the-trial-the-earlier-trials-outline-records-the-pre-checks-class-rule)
- [Scaffold v28 (v27 with its caps counted in completion tokens)](docs/rules/scaffolds.md#scaffold-v28-v27-with-its-caps-counted-in-completion-tokens)
- [Scaffold v29 (v28 with compactions counted, and a retried round's minutes counted once)](docs/rules/scaffolds.md#scaffold-v29-v28-with-compactions-counted-and-a-retried-rounds-minutes-counted-once)
- [Release safety (`budget_table.py`, `tests/snapshots/test_budget_table.py`, `tests/runtime_scaffold_oracle.py`)](docs/rules/release-safety.md#release-safety-budget_tablepy-testssnapshotstest_budget_tablepy-testsruntime_scaffold_oraclepy)
- [Messages (`prompts.py`, `data/prompts/`)](docs/rules/release-safety.md#messages-promptspy-dataprompts)
- [Posting a trial (`post/`)](docs/rules/posting.md#posting-a-trial-post)
- [Writing a trial's posting files (`post/trialwrite.py`, `post/registry.py`)](docs/rules/posting.md#writing-a-trials-posting-files-posttrialwritepy-postregistrypy)
- [The worker, the store and the submit task (`worker.py`, `task.py`, `store.py`, `submit.py`, `results.py`)](docs/rules/worker-and-submit.md#the-worker-the-store-and-the-submit-task-workerpy-taskpy-storepy-submitpy-resultspy)
- [The statement index's builder (`statement_index_build.py`, `statement_keys.py`)](docs/rules/statement-index.md#the-statement-indexs-builder-statement_index_buildpy-statement_keyspy)
- [The operator's commands (`ops/`)](docs/rules/operator-commands.md#the-operators-commands-ops)

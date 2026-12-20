# SPDX-License-Identifier: Apache-2.0
"""Scaffold v27: v26 with two features, each its own key, for every leaf (RULES.md, "Scaffold v27"), and two
changes to the step pre-check (`precheck_patch.verdicts_by_class`, `precheck_defs`), tested in
`test_runtime_v27_precheck.py`.

- `try_scope: trial`: a leaf's decisions count this trial's tries of a step. Another trial's try that neither proved
  the step nor showed or claimed it false is set aside (`ledger.TrialTries`), so a step an earlier trial failed is
  open again, on its first try. The proofs, the steps shown or claimed false and the free retry stay the
  environment's. Each step with tries set aside writes a `try_scope` rule line.
- `earlier_outlines`: an outline's first prompt says what the earlier trials' outline tasks of the leaf recorded
  (accepted or not, our check's reasons, the task's notes), newest first, within caps.

The three shapes a retried leaf took under v26 are decided here under both scaffolds, on invented ledgers: an outline
whose kept step failed in an earlier trial starts only that step's second try (its riskiest step never runs), an
outline whose kept steps had their tries elsewhere starts no step task at all, and the lemma budget then ends the
leaf at its second outline.
"""

from __future__ import annotations

import copy
import json
from collections.abc import Callable
from pathlib import Path
from typing import Any, cast

import pytest
from test_runtime_holes_flow import record as full_record
from test_runtime_resume import LEAF, NEW, OLD, STATEMENT, Queue, hole_task, record, spec_, world
from test_runtime_v26 import _edit, _opts, _root, _services  # pyright: ignore[reportPrivateUsage]

from prove2me_agent.runtime import budget_table as BT
from prove2me_agent.runtime import leaf as LF
from prove2me_agent.runtime import prompts as P
from prove2me_agent.runtime import release, scaffold, spec
from prove2me_agent.runtime.holes import after as PA
from prove2me_agent.runtime.holes import assemble as AS
from prove2me_agent.runtime.holes import budget as B
from prove2me_agent.runtime.holes import decide as D
from prove2me_agent.runtime.holes import extract as E
from prove2me_agent.runtime.holes import record as RC
from prove2me_agent.runtime.holes import resume as RS
from prove2me_agent.runtime.holes import rules as RL
from prove2me_agent.runtime.holes import seed as SD
from prove2me_agent.runtime.holes import state as ST
from prove2me_agent.runtime.holes import tasks as TK
from prove2me_agent.runtime.holes.ledger import DirStore, Ledger, Snapshot, TrialTries, env_wide, of_trial
from prove2me_agent.runtime.post import approval as AP
from prove2me_agent.runtime.post import command as PC
from prove2me_agent.runtime.post import plan as PP
from prove2me_agent.runtime.spec_types import ModelRun

Json = dict[str, Any]
ROOT = Path(__file__).resolve().parents[2]
SETTINGS: Json = json.loads((ROOT / "examples" / "settings.json").read_text())
V27_KEYS = {"try_scope", "earlier_outlines", "precheck_patch", "precheck_defs"}
CHANGED_TEXTS = {"precheck"}  # v27's pre-check text (`precheck.v27.md`, tests/unit/test_runtime_v27_precheck.py)
NEW_TEXTS = {
    "precheck-defs",
    "prompt/earlier-outlines",
    "prompt/earlier-outline-accepted",
    "prompt/earlier-outline-refused",
    "prompt/earlier-outline-not-written",
    "prompt/earlier-outline-time-cap",
    "prompt/earlier-outline-notes",
}
SIGS = ("(n : ℕ) : n + 0 = n", "(n : ℕ) : 0 + n = n", "(n : ℕ) : n * 1 = n", "(n : ℕ) : 1 * n = n")
# four lemma steps, the fourth the riskiest
OUTLINE = (
    "import Mathlib\n\ntheorem s1 (n : ℕ) : n + 0 = n := by\n  sorry\n\n"
    "theorem s2 (n : ℕ) : 0 + n = n := by\n  sorry\n\n"
    "theorem s3 (n : ℕ) : n * 1 = n := by\n  sorry\n\n"
    "-- riskiest\ntheorem s4 (n : ℕ) : 1 * n = n := by\n  sorry\n\n"
    "theorem solution (n : ℕ) : n + 0 = 0 + n := by\n  rw [s1, s2]\n"
)
LINES = (3, 6, 9, 13)
RISKIEST = 3


@pytest.fixture
def led(tmp_path: Path) -> Ledger:
    return Ledger(DirStore(tmp_path / "bucket"), "env")


@pytest.fixture(autouse=True)
def frozen(monkeypatch: pytest.MonkeyPatch) -> None:
    clock = iter(f"2000-01-02T{h:02d}:{m:02d}:00Z" for h in range(24) for m in range(60))
    monkeypatch.setattr(E, "now", lambda: next(clock))


def sp(sc: str = "v27", trial: str = NEW, gen: int = 1, **kw: Any) -> ModelRun:
    return spec_(trial, sc, gen, **kw)


def row(i: int) -> Json:
    key = f"{i:x}" + "c" * 15
    hl: Json = {"hole": {"drop": [], "sig": SIGS[i], "sig_key": f"sig{i}", "key": key}, "extra_defs": {}}
    out: Json = {"index": i, "kind": "lemma", "status": "open", "key": key, "sig": SIGS[i], "goal": f"⊢ {SIGS[i]}"}
    return {**out, "block": f"B0{i + 1}", "line": LINES[i], "leaf": hl}


def manifest(led: Ledger, trial: str = NEW, sc: str = "v27", gen: int = 1, commit: bool = True, **kw: Any) -> Json:
    """The outline of four lemma steps (the fourth the riskiest), as trial `trial` accepted it."""
    s = sp(sc, trial, gen)
    m: Json = {
        "v": 1,
        "trial": trial,
        "leaf": LEAF,
        "task": s["task"],
        "gen": gen,
        "env": led.env,
        "slug": "ex",
        "outline": OUTLINE,
        "base": "import Mathlib\n",
        "holes": [row(i) for i in range(4)],
        "n": 4,
        "lemmas": 4,
        "inplace": 0,
        "at": "2000-01-01T00:00:00Z",
        "spec": RC.manifest_spec(s),
        **RS.manifest_fields(s, STATEMENT),
        **kw,
    }
    if commit:
        led.put_manifest(trial, LEAF, gen, m)
    return m


def tried(led: Ledger, i: int, trial: str = OLD, n: int = 1, outcome: str = "compile_error", **kw: Any) -> list[str]:
    """Step i had `n` tries in `trial`, each ending `outcome`; their tasks."""
    key, out = str(row(i)["key"]), list[str]()
    for a in range(1, n + 1):
        task = hole_task(trial, i) + ("" if a == 1 else f"-a{a}")
        rec: Json = {"task": task, "trial": trial, "leaf": "N01", "gen": 1, "attempt": a, "outcome": outcome}
        rec.update(failure=outcome, model_min=40.0, at=f"2000-01-01T0{a}:00:00Z", **kw)
        if outcome == "proved":
            del rec["failure"]
            led.put_proof(key, {"text": "p", "task": task})
        led.add_attempt(key, task, rec)
        out.append(task)
    return out


def view(led: Ledger, sc: str = "v27") -> Ledger:
    return ST.tries(led, sp(sc))


def scoped(led: Ledger, trial: str = NEW) -> TrialTries:
    """v27's view of the ledger for `trial`."""
    v = ST.tries(led, sp(trial=trial))
    assert isinstance(v, TrialTries)
    return v


def first(led: Ledger, sc: str, m: Json | None = None, gen: int = 1) -> list[str]:
    """The tasks an accepted outline starts (`decide.first_tasks`), as the after-stage reads the ledger."""
    s = sp(sc, gen=gen)
    return [str(t["id"]) for t in D.first_tasks(s, m or manifest(led, sc=sc, gen=gen), view(led, sc), 4, record)]


def scope_lines(led: Ledger) -> list[Json]:
    return [r for r in RL.lines(led, NEW, LEAF) if r["rule"] == "try_scope"]


# ----------------------------------------------------------------------------- the declaration


def test_v27_is_v26_with_its_keys_and_their_texts() -> None:
    d26, d27 = scaffold.declaration("v26"), scaffold.declaration("v27")
    assert {k for k in d27 if d27[k] != d26[k]} == {"scaffold", "messages", "texts", *V27_KEYS}
    v26, v27 = scaffold.load("v26"), scaffold.load("v27")
    assert v27.try_scope == "trial"
    caps = scaffold.EarlierOutlines(tasks=4, reasons=2, reason_chars=400, notes_chars=500, chars=2500)
    assert v27.earlier_outlines == caps and caps.chars < P.OFFERED_MAX / 2  # small next to the carry
    for name in scaffold.SCAFFOLDS[: scaffold.SCAFFOLDS.index("v27")]:
        sc = scaffold.load(name)
        assert (sc.try_scope, sc.earlier_outlines) == ("env", None)
    # the texts: v26's, each as pinned there but the pre-check's, the six parts of the new section and the pre-check's
    # definitions part; one new message id, the prompt's (the pre-check is no session message: its record keeps the
    # prompt's sha256)
    assert set(d27["texts"]) - set(d26["texts"]) == NEW_TEXTS
    assert {k for k in d26["texts"] if d27["texts"][k] != d26["texts"][k]} == CHANGED_TEXTS
    assert {k: v for k, v in d27["texts"].items() if k not in NEW_TEXTS | CHANGED_TEXTS} == {
        k: v for k, v in d26["texts"].items() if k not in CHANGED_TEXTS
    }
    assert {k for k in v27.messages if v27.messages[k] != v26.messages[k]} == {"prompt"}
    assert v27.messages["prompt"] == "p2m/prompt/v27"


@pytest.mark.parametrize("key", sorted(V27_KEYS))
def test_each_key_is_declared_alone(key: str) -> None:
    """Each feature without the others is a declaration that loads, and none moves a row of the budget table: the
    table's leaf starts from nothing, and no key funds or cuts a task (the pre-check patch starts a repair outline,
    which the table's rows of a repair already show)."""
    d, d27 = copy.deepcopy(scaffold.declaration("v26")), scaffold.declaration("v27")
    d[key] = d27[key]
    pre = {k: d27["texts"][k] for k in ("precheck", "precheck-defs")}  # the pre-check's texts: `precheck_defs`'
    if key == "earlier_outlines":
        d["texts"] = {**{k: v for k, v in d27["texts"].items() if k not in pre}, "precheck": d["texts"]["precheck"]}
        d["messages"] = d27["messages"]
    if key == "precheck_defs":
        d["texts"] = {**d["texts"], **pre}
    one = scaffold.from_dict(d)
    v26, v27 = scaffold.load("v26"), scaffold.load("v27")
    for lane in ("moderate_hard", "default"):
        rg = BT.regime_from_settings(SETTINGS, lane)
        assert BT.delta(v26, one, rg) == [] and BT.delta(v26, v27, rg) == []
        assert BT.violations(BT.rows(v27, rg)) == []
    bad = copy.deepcopy(scaffold.declaration("v27"))
    bad["try_scope"] = "leaf"
    with pytest.raises(scaffold.ScaffoldError):
        scaffold.from_dict(bad)


def test_v27_is_claimed_and_specified_as_v26() -> None:
    from test_runtime_units import SPECS

    assert release.scaffold_kinds("v27") == release.scaffold_kinds("v26")
    assert "v27" in release.eligibility()["scaffolds"]
    doc = copy.deepcopy(SPECS["outline"])
    doc["scaffold"] = "v27"
    doc["pins"]["scaffold"] = "v27"
    assert spec.check(doc).scaffold == "v27"


# ----------------------------------------------------------------------------- the trial's view of the tries


def test_which_tries_a_trial_reads() -> None:
    assert of_trial({"trial": NEW, "task": f"{OLD}-x"}, NEW) and not of_trial({"trial": OLD}, NEW)
    assert of_trial({"task": f"{NEW}-{LEAF}-s1-h01"}, NEW) and not of_trial({"task": f"{OLD}-{LEAF}-s1-h01"}, NEW)
    assert not of_trial({"task": f"{NEW}0-{LEAF}-s1-h01"}, NEW)  # another trial whose name starts the same
    assert of_trial({}, NEW)  # a record that names no trial and no task counts, as the budgets count it
    for a in ({"outcome": "proved"}, {"outcome": "rest_done"}, {"outcome": "disproved"}, {"failure": "false"}):
        assert env_wide(a)
    assert env_wide({"outcome": "refused", "claimed_false": True})
    for a in ({"outcome": "compile_error"}, {"outcome": "refused", "said": "FALSE: n = 0"}, {"outcome": "timeout"}):
        assert not env_wide(a)
    assert not env_wide({"outcome": "check_error", "failure": "infra", "free_retry": True})


def test_the_view_sets_other_trials_unproved_tries_aside(led: Ledger) -> None:
    key = str(row(0)["key"])
    (old,) = tried(led, 0, OLD, said="Stuck.", last_text="x")
    (mine,) = tried(led, 0, NEW)
    v = scoped(led)
    assert v.trial == NEW and v.unscoped() is led
    assert [a["task"] for a in v.attempts(key)] == [mine]
    assert [a["task"] for a in v.set_aside(key)] == [old]
    assert sorted(a["task"] for a in v.all_attempts(key)) == sorted([old, mine])
    assert sorted(a["task"] for a in led.attempts(key)) == sorted([old, mine])  # the ledger itself: every try
    # the same store, objects and writes: a try added through the view is the ledger's
    v.add_attempt(key, f"{NEW}-x", {"task": f"{NEW}-x", "trial": NEW, "outcome": "timeout"})
    assert len(led.attempts(key)) == 3 and v.manifests(NEW, LEAF) == led.manifests(NEW, LEAF)
    assert view(led, "v26") is led  # `try_scope: env`: the ledger as it is
    assert ST.tries(v, sp()) is v and scoped(v, OLD).trial == OLD  # the same trial's view, once


def test_a_steps_snapshot_keeps_the_view(led: Ledger) -> None:
    """One task step reads a snapshot through the trial's view; `forget` drops what the snapshot holds."""
    key = str(row(0)["key"])
    tried(led, 0, OLD)
    step = PA.step_world(world(led), sp()).led
    assert isinstance(step, TrialTries) and isinstance(step.unscoped(), Snapshot)
    assert step.attempts(key) == [] and len(step.unscoped().attempts(key)) == 1
    tried(led, 0, NEW)  # another host's write
    assert step.attempts(key) == []
    step.forget()
    assert len(step.attempts(key)) == 1
    again = step.snapshot()
    assert isinstance(again, TrialTries) and again.trial == NEW
    assert not isinstance(PA.step_world(world(led), sp("v26")).led, TrialTries)


# ----------------------------------------------------------------------------- what the decisions read


def test_a_step_another_trial_failed_is_open_on_its_first_try(led: Ledger) -> None:
    m = manifest(led)
    tried(led, 0, OLD, n=2)
    r = row(0)
    assert ST.hole_status(led, r, 2, True)["status"] == "failed"  # v26, and what a resume reads
    st = ST.hole_status(view(led), r, 2, True)
    assert (st["status"], st["attempts"], st["failures"]) == ("open", 0, [])
    assert [s["status"] for s in ST.statuses(view(led), sp(), m)] == ["open"] * 4
    # its next try is the first: no second try, no A/B arm, no disproof attempt, no notes of a try to continue
    tried(led, 1, OLD, outcome="refused", said="Stuck on the induction.", notes="n1", last_text="x")
    for i in (0, 1):
        assert not D.ab_due(sp(), view(led), row(i)) and TK.disproof_due(sp(), view(led), row(i)) is None
        assert ST.last_notes(view(led), row(i)) is None and ST.refused_said(view(led), row(i)) is None
    assert D.ab_due(sp("v26"), led, row(0)) is False  # two tries there: no second try left
    assert TK.disproof_due(sp("v26"), led, row(1)) is not None and ST.last_notes(led, row(1)) == "n1"
    assert D.ab_start(sp(), m, view(led), [0, 1, 2, 3]) == {}


def test_this_trials_own_tries_count_as_before(led: Ledger) -> None:
    """Within the trial nothing changes: a failed first try makes the next one the second, with its A/B."""
    m = manifest(led)
    tried(led, 0, OLD, n=2)
    tried(led, 0, NEW, last_text="theorem s1 := by\n  sorry\n", notes="mine")
    tried(led, 1, OLD)
    v = view(led)
    assert ST.hole_status(v, row(0), 2, True)["attempts"] == 1 and D.ab_due(sp(), v, row(0))
    assert ST.last_notes(v, row(0)) == "mine"
    d: Json = {"next": "retry", "holes": [0]}
    (t,) = TK.next_tasks(sp(), m, d, v, 4, full_record)
    assert t["id"] == hole_task(NEW, 0) + "-a2" and t["retry_of"] == hole_task(NEW, 0)
    # a step tried elsewhere only: its first task here retries nothing (the other trial's task is not named)
    (t2,) = TK.next_tasks(sp(), m, {"next": "retry", "holes": [1]}, view(led), 4, full_record)
    assert t2["id"] == hole_task(NEW, 1) and "retry_of" not in t2


def test_a_proof_or_a_disproof_of_another_trial_is_reused(led: Ledger) -> None:
    m = manifest(led)
    tried(led, 0, OLD, outcome="proved")
    tried(led, 1, OLD, outcome="disproved", disproof_text="theorem neg : False := by simp")
    tried(led, 2, OLD, outcome="refused", by="plausible", counterexample="n := 0")
    for i in (1, 2):  # a step shown false: its try's failure is `false`
        (a,) = led.attempts(str(row(i)["key"]))
        led.add_attempt(str(row(i)["key"]), str(a["task"]), {**a, "failure": "false"})
    v = scoped(led)
    assert [s["status"] for s in ST.statuses(v, sp(), m)] == [s["status"] for s in ST.statuses(led, sp("v26"), m)]
    assert [s["status"] for s in ST.statuses(v, sp(), m)] == ["proved", "false", "false", "open"]
    assert ST.false_evidence(v, row(1)) == ST.false_evidence(led, row(1)) != {}
    assert B.task_proved(sp(), v, str(row(0)["key"]))  # the extension's proved count under a resume: as v26
    assert [v.set_aside(str(row(i)["key"])) for i in range(3)] == [[], [], []]


def test_a_claim_that_a_step_is_false_stays_every_trials(led: Ledger) -> None:
    """A session that ended on the claim: an outline with that step is refused at its gate (`extract.known_false`),
    and a decision that meets one reads it as v26 does."""
    tried(led, 0, OLD, outcome="refused", claimed_false={"claim": "n = 0 breaks it", "counterexample": "n := 0"})
    v = view(led)
    assert ST.claimed_attempt(v, row(0)) is not None and ST.said_false(v, row(0), claims=True)
    assert ST.hole_status(v, row(0), 2, True) == ST.hole_status(led, row(0), 2, True)
    assert E.known_false(led, [row(0)], f"{NEW}-{LEAF}-s1") is not None
    # a refused try whose notes only say the step is false (no claim exit) is set aside with the try
    tried(led, 1, OLD, outcome="refused", said="FALSE: n = 0")
    assert ST.said_false(led, row(1)) and not ST.said_false(v, row(1))


def test_the_free_retry_is_granted_once_per_statement_in_the_environment(led: Ledger) -> None:
    key = str(row(0)["key"])
    old = sp(trial=OLD, v5={"role": "hole", "index": 0, "key": key, "task": hole_task(OLD, 0)})
    first_ = RC.check_error_infra(led, key, old, "check_error", None, None)
    assert first_["free_retry"]
    led.add_attempt(
        key, hole_task(OLD, 0), {"task": hole_task(OLD, 0), "trial": OLD, "outcome": "check_error", **first_}
    )
    mine = sp(v5={"role": "hole", "index": 0, "key": key, "task": hole_task(NEW, 0)})
    v = scoped(led)
    assert v.attempts(key) == [] and len(v.set_aside(key)) == 1  # not a try of this trial's
    assert not RC.check_error_infra(v, key, mine, "check_error", None, None)["free_retry"]  # granted already
    assert ST.hole_status(v, row(0), 2, True)["status"] == "open"


def test_the_reserve_counts_a_step_tried_elsewhere_as_untried(led: Ledger) -> None:
    manifest(led)
    tried(led, 0, OLD, n=2)
    tried(led, 1, NEW)
    assert B.untried(sp(), view(led), LEAF, []) == {"0", "2", "3"}
    manifest(led, sc="v26")
    assert B.untried(sp("v26"), led, LEAF, []) == {"2", "3"}


def test_the_seeds_are_this_trials(led: Ledger) -> None:
    """An unpinned arm B and the in-place task's last file come from this trial's tries; a pinned try is read
    wherever it is."""
    key = str(row(0)["key"])
    (old,) = tried(led, 0, OLD, last_text="OLD FILE", notes="old notes")
    v5: Json = {"role": "hole", "key": key, "seed_last": True, "task": hole_task(NEW, 0) + "-a2"}
    assert SD.hole_fields(sp("v26", v5=v5), led)["seed_text"] == "OLD FILE"
    with pytest.raises(SD.SeedMissing):
        SD.hole_fields(sp(v5=v5), led)
    assert SD.hole_fields(sp(v5={**v5, "seed_from": old}), led)["v23_continue"] == {"notes": "old notes", "from": old}
    tried(led, 0, NEW, last_text="NEW FILE")
    assert SD.hole_fields(sp(v5=v5), led)["seed_text"] == "NEW FILE"
    # the in-place task
    base = "import Mathlib\ntheorem solution : True := by\n  sorry\n"
    m = manifest(led, holes=[], n=1, lemmas=0, inplace=1, base=base)
    rk = AS.rest_key(m)
    led.add_attempt(
        rk,
        "o",
        {"task": f"{OLD}-{LEAF}-s1-rest", "trial": OLD, "outcome": "compile_error", "last_text": base + "-- old\n"},
    )
    rv5: Json = {"role": "rest", "gen": 1, "key": rk, "seed_last": True}
    assert "v13_seed_last" not in SD.rest_fields(sp(v5=rv5), led)
    manifest(led, sc="v26", holes=[], n=1, lemmas=0, inplace=1, base=base)
    assert SD.rest_fields(sp("v26", v5=rv5), led)["v13_seed_last"] is True
    assert ST.rest_status(view(led), m) == "open" and ST.rest_status(led, m) == "failed"
    assert ST.rest_attempts(view(led), m) == []


def test_a_resume_still_reads_the_earlier_trials_tries(led: Ledger) -> None:
    """The choice between adopting, repairing and a fresh outline is made from what the earlier trial's steps did,
    under either scope, from the plain ledger and from a trial's view of it; the carry too."""
    manifest(led, OLD)
    tried(led, 0, OLD, outcome="proved")
    tried(led, 1, OLD, notes="Stuck on the induction step.")
    f26, f27 = SD.outline_fields(sp("v26"), led, STATEMENT), SD.outline_fields(sp(), led, STATEMENT)
    assert f27 == SD.outline_fields(sp(), view(led), STATEMENT)
    assert f27["v24_resume"]["mode"] == "repair" and f27["v24_resume"]["failed"] == [1]
    assert f27 == f26
    e = RS.earlier(OLD, manifest(led, OLD, commit=False), view(led))
    assert (e.proved, e.failed) == ([0], [1])


# ----------------------------------------------------------------------------- the three recorded shapes


def test_a_kept_step_that_failed_elsewhere_no_longer_runs_alone_as_a_second_try(led: Ledger) -> None:
    """A repaired outline kept the key of a step the earlier trial failed once: v26 starts that step's second try
    and nothing else (`almost_done`), so the outline's riskiest step is never tried; v27 starts the riskiest step,
    on its first try, and the kept step waits behind it as any other."""
    for i in (0, 1):
        tried(led, i, OLD, outcome="proved")
    tried(led, 2, OLD, last_text="x", notes="n")
    assert first(led, "v26") == [hole_task(NEW, 2) + "-a2"]
    assert first(led, "v27") == [hole_task(NEW, RISKIEST)]
    spare = {"free": 8, "queued": 0}  # every first task would start at once: the held steps are released
    ids = [str(t["id"]) for t in D.first_tasks(sp(), manifest(led), view(led), 4, record, capacity=spare)]
    assert ids == [hole_task(NEW, 2), hole_task(NEW, RISKIEST)]  # both on their first try


def test_an_outline_whose_steps_failed_elsewhere_starts_its_steps(led: Ledger) -> None:
    """Every open step of the accepted outline had its two tries in an earlier trial: v26 starts no step task and
    asks for a new outline at once; v27 starts the riskiest step."""
    tried(led, 0, OLD, outcome="proved")
    for i in (1, 2, 3):
        tried(led, i, OLD, n=2)
    assert first(led, "v26") == [f"{NEW}-{LEAF}-s2"]
    assert first(led, "v27") == [hole_task(NEW, RISKIEST)]


def test_the_lemma_budget_is_not_reached_through_other_trials_tries(led: Ledger) -> None:
    """The second outline of the trial keeps the same steps: under v26 the leaf ends `budget_spent` at its second
    accepted outline without one step task of its own; under v27 the first outline's steps run, and a second outline
    that came anyway starts its steps too."""
    for i in (1, 2, 3):
        tried(led, i, OLD, n=2)
    got: dict[str, list[str]] = {}
    for sc in ("v26", "v27"):
        for g in (1, 2):
            manifest(led, sc=sc, gen=g)
            RC.record_outline_run(led, sp(sc, gen=g), {"outcome": "outline"}, [{"model_min": 20.0}])
        got[sc] = first(led, sc, gen=2)
        b = B.lemma_budget(sp(sc, gen=2), view(led, sc), LEAF, True)
        assert b is not None and b["rule"] == "outlines"  # two accepted outlines, no proof: no third, either way
    assert got == {"v26": [], "v27": [ST.hole_task_id(f"{NEW}-{LEAF}-s2", RISKIEST)]}


def extraction(led: Ledger, sc: str) -> Callable[..., Json]:
    """The outline's extraction under the new trial: the earlier outline's steps again (same statements, same keys)."""

    def call(s: ModelRun, lf: Json, text: str, out: Path) -> Json:
        m = {k: v for k, v in manifest(led, NEW, sc, commit=False).items() if k not in ("spec", "statement_sha256")}
        return {**m, "task": s["task"]}

    return call


def end_outline(led: Ledger, sc: str, tmp: Path) -> tuple[Json, Queue]:
    """A retried leaf's first outline task ends with the earlier trial's outline repaired (its steps kept)."""
    raw = tmp / f"raw-{sc}"
    (raw / "outline").mkdir(parents=True)
    (raw / "solution.lean").write_text(OUTLINE)
    lf: Json = {"slug": "ex", **STATEMENT, **RS.plan(sp(sc), led, STATEMENT)}
    assert lf["v24_resume"]["mode"] == "repair"
    q = Queue()
    st: Json = {"final": {"outcome": "outline"}, "rounds": [{"model_min": 20.0}]}
    return PA.after_run(sp(sc), lf, raw, st, world(led, q, extraction(led, sc))), q


def test_a_repair_resume_that_keeps_a_failed_steps_key(tmp_path: Path) -> None:
    """The whole end of the outline task, under both scaffolds on the same ledger: v26 creates the kept step's
    second try only; v27 creates the riskiest step's first try and writes one `try_scope` line for the kept step,
    naming the earlier trial's try."""
    made: dict[str, list[str]] = {}
    lines: dict[str, list[Json]] = {}
    for sc in ("v26", "v27"):
        led = Ledger(DirStore(tmp_path / sc), "env")
        manifest(led, OLD, sc)
        for i in (0, 1):
            tried(led, i, OLD, outcome="proved")
        (old,) = tried(led, 2, OLD, last_text="x", notes="Stuck on the induction step.")
        v5, q = end_outline(led, sc, tmp_path)
        made[sc] = [str(t["id"]) for t in q.created]
        assert v5["created"] == made[sc]
        lines[sc] = scope_lines(led)
    assert made == {"v26": [hole_task(NEW, 2) + "-a2"], "v27": [hole_task(NEW, RISKIEST)]}
    assert lines["v26"] == []
    (ln,) = lines["v27"]
    assert ln["hole"] == row(2)["key"] and ln["task"] == f"{NEW}-{LEAF}-s1"
    assert ln["inputs"] == {
        "gen": 1,
        "kind": "hole",
        "index": 2,
        "tries": [
            {
                "task": old,
                "trial": OLD,
                "outcome": "compile_error",
                "failure": "compile_error",
                "file": True,
                "notes": True,
            }
        ],
    }
    assert ln["outcome"] == {"set_aside": 1, "env_status": "failed", "status": "open", "try": 1}


def test_the_line_says_what_the_step_would_have_been(tmp_path: Path) -> None:
    """Two tries elsewhere: the step would have arrived failed. A step proved since, a step never tried elsewhere and
    a step with this trial's tries only write no line; the line is written once per outline task."""
    led = Ledger(DirStore(tmp_path / "b"), "env")
    manifest(led, OLD)
    tried(led, 0, OLD, outcome="proved")
    tried(led, 1, OLD, n=2)
    v5, q = end_outline(led, "v27", tmp_path)
    assert [str(t["id"]) for t in q.created] == [hole_task(NEW, RISKIEST)] and v5["created"]
    (ln,) = scope_lines(led)
    assert ln["outcome"] == {"set_aside": 2, "env_status": "failed", "status": "open", "try": 1}
    assert [t["file"] or t["notes"] for t in ln["inputs"]["tries"]] == [False, False]
    w = PA.step_world(world(led), sp())
    assert PA.scope_lines(w, sp(), manifest(led, commit=False)) == 1 and len(scope_lines(led)) == 1  # the same line
    assert PA.scope_lines(world(led), sp(), manifest(led, commit=False)) == 0  # no view: nothing set aside
    twice = manifest(led, commit=False)
    twice["holes"] = [*twice["holes"], {**row(1), "index": 4}]  # two rows of one statement share a key
    assert PA.scope_lines(w, sp(), twice) == 1
    w26 = PA.step_world(world(led), sp("v26"))
    assert PA.scope_lines(w26, sp("v26"), manifest(led, sc="v26", commit=False)) == 0


def test_an_adopted_outline_reads_the_trials_tries_too(tmp_path: Path) -> None:
    """An adopted outline (a proved step, none failed, one a refused try's disproof attempt left open) starts its
    open steps on their first try; the earlier trial's unscored try is set aside and logged."""
    from test_runtime_resume import again
    from test_runtime_resume import manifest as old_manifest
    from test_runtime_resume import row as old_row

    led = Ledger(DirStore(tmp_path / "b"), "env")
    old_manifest(led, OLD, sc="v27")
    key0, key1 = str(old_row(0)["key"]), str(old_row(1)["key"])
    led.put_proof(key0, {"text": "p", "task": hole_task(OLD, 0)})
    led.add_attempt(key0, hole_task(OLD, 0), {"task": hole_task(OLD, 0), "trial": OLD, "outcome": "proved"})
    rec: Json = {"task": hole_task(OLD, 1), "trial": OLD, "outcome": "check_error", "failure": "infra"}
    led.add_attempt(key1, hole_task(OLD, 1), {**rec, "free_retry": True, "unscored": "check_error"})
    lf: Json = {"slug": "ex", **STATEMENT, **RS.plan(sp(), led, STATEMENT)}
    assert lf["v24_resume"]["mode"] == "adopt"
    q = Queue()
    res = PA.adopt_outline(sp(), lf, tmp_path / "raw", "ref", world(led, q, again(led)))
    assert res is not None and res["outcome"] == "adopted"
    assert [t["id"] for t in q.created] == [hole_task(NEW, 1)]
    (ln,) = scope_lines(led)
    assert ln["hole"] == key1 and ln["outcome"]["set_aside"] == 1 and ln["inputs"]["tries"][0]["failure"] == "infra"


def test_v26s_rules_read_the_trial_as_before(led: Ledger) -> None:
    """Rule E and the step floors read this trial's tries already (`budget.step_tries`): a step that failed
    elsewhere and fails its first try here is the trial's first step, as under v26."""
    manifest(led)
    tried(led, 2, OLD, n=2)
    assert B.step_tries(sp(), view(led), LEAF) == B.step_tries(sp(), led, LEAF) == []
    tried(led, 2, NEW)
    (t,) = B.step_tries(sp(), view(led), LEAF)
    assert t["index"] == 2 and B.step_tries(sp(), led, LEAF) == [t]
    assert not D.trial_progress(sp(), view(led))


def test_a_bench_ledger_holds_one_trial(tmp_path: Path) -> None:
    """Under `ledger_isolate` a trial's ledger is its own folder: the view sets nothing aside there."""
    s = cast(ModelRun, {**sp(), "ledger_isolate": True})
    from prove2me_agent.runtime.holes.ledger import prefix_of

    led = Ledger(DirStore(tmp_path / "b"), "env", prefix=prefix_of(s))
    tried(led, 0, NEW, n=2)
    v = ST.tries(led, s)
    assert v.attempts(str(row(0)["key"])) == led.attempts(str(row(0)["key"]))
    assert isinstance(v, TrialTries) and v.set_aside(str(row(0)["key"])) == []


# ----------------------------------------------------------------------------- the earlier trials' outline records


def run(led: Ledger, trial: str, gen: int, outcome: str = "refused", at: str = "", **keep: Any) -> None:
    """An outline task's run record in `trial` as `record.record_outline_run` writes it."""
    task = f"{trial}-{LEAF}-s{gen}"
    rec: Json = {"task": task, "gen": gen, "trial": trial, "leaf": "N01", "outcome": outcome}
    rec.update(accepted=outcome == "outline", model_min=30.0, at=at or f"2000-01-01T0{gen}:00:00Z", **keep)
    led.put_outline_run(trial, LEAF, task, rec)


def refusal(*texts: str, **kw: Any) -> Json:
    rounds = [{"round": k + 1, "outcome": "compile_error", "text": t} for k, t in enumerate(texts)]
    return {"detail": texts[-1] if texts else "", **({"rounds": rounds} if rounds else {}), **kw}


def test_nothing_recorded_nothing_told(led: Ledger) -> None:
    assert SD.earlier_outlines(sp(), led) == []
    run(led, OLD, 1, "refused")  # a record from before the fields: minutes only
    run(led, OLD, 2, "outline")
    run(led, NEW, 1, "refused", notes="mine", refusal=refusal("r"))  # this trial's own: told as `rejected_history`
    led.put_outline_run(OLD, LEAF, "pre", {"task": "pre", "gen": 0, "trial": OLD, "outcome": "precheck", "notes": "x"})
    assert SD.earlier_outlines(sp(), led) == []
    assert "v27_outlines" not in SD.outline_fields(sp(), led, STATEMENT)
    run(led, OLD, 3, "refused", notes="Tried induction.")
    assert SD.earlier_outlines(sp("v26"), led) == []  # the key is v27's
    assert "v27_outlines" not in SD.outline_fields(sp("v26"), led, STATEMENT)
    assert [x["gen"] for x in SD.outline_fields(sp(), led, STATEMENT)["v27_outlines"]] == [3]


def test_the_earlier_outline_tasks_newest_first_within_the_caps(led: Ledger) -> None:
    cfg = scaffold.load("v27").earlier_outlines
    assert cfg is not None
    run(led, "t5", 1, "outline", at="2000-01-01T00:00:00Z", notes="Cut into even and odd.")
    run(led, "t6", 1, "refused", at="2000-01-02T00:00:00Z", refusal=refusal("a", "b", "c" * 900, time_cap=True))
    run(led, "t6", 2, "no-progress", at="2000-01-02T01:00:00Z", refusal={"not_written": True}, notes="N" * 2000)
    run(led, "t7", 1, "refused", at="2000-01-03T00:00:00Z", refusal={"detail": "`Toy.half` has already been declared"})
    run(led, "t8", 1, "outline", at="2000-01-04T00:00:00Z", notes="  Three lemmas.  ")
    got = SD.earlier_outlines(sp(), led)
    assert [(x["trial"], x["gen"]) for x in got] == [("t8", 1), ("t7", 1), ("t6", 2), ("t6", 1)]  # `tasks`: 4
    assert len(got) == cfg.tasks
    t8, t7, t6b, t6a = got
    assert t8 == {**t8, "accepted": True, "reasons": [], "notes": "Three lemmas.", "not_written": False}
    assert t7["reasons"] == [{"round": None, "outcome": "refused", "text": "`Toy.half` has already been declared"}]
    assert (t6b["not_written"], t6b["reasons"], len(t6b["notes"])) == (True, [], cfg.notes_chars)
    assert [r["round"] for r in t6a["reasons"]] == [2, 3] and t6a["time_cap"]  # the last `reasons` rounds
    assert len(t6a["reasons"][1]["text"]) == cfg.reason_chars
    # every outline of the trial is told the same, the leaf's first and a later one
    again_ = SD.outline_fields(sp(gen=2), led, STATEMENT)["v27_outlines"]
    assert again_ == SD.outline_fields(sp(), led, STATEMENT)["v27_outlines"] == got


def test_words_the_personal_data_screen_would_stop_are_left_out(led: Ledger) -> None:
    """A task whose first prompt has a hit is skipped (`leaf.pii_hits`): an earlier task's notes or reason with one
    never reach the prompt, and the rest of its record does."""
    from prove2me_agent.common import pii

    mail = "ask someone@example.org about the bound"
    assert pii.hits(mail)
    run(led, OLD, 1, "refused", refusal=refusal(mail, "error: unknown identifier"), notes=mail)
    (e,) = SD.earlier_outlines(sp(), led)
    assert e["notes"] is None and [r["text"] for r in e["reasons"]] == ["error: unknown identifier"]
    text = P.first_prompt(scaffold.load("v27"), outline_task([shown(e)]), 110, 90).text
    assert section(text) and not pii.hits(section(text))
    # the whole text is screened before the cut: an address the cap would split is not shown in part
    cfg = scaffold.load("v27").earlier_outlines
    assert cfg is not None
    split = "n" * (cfg.notes_chars - 8) + " someone@example.org"
    assert not pii.hits(split[: cfg.notes_chars])
    run(led, OLD, 2, "refused", notes=split, refusal=refusal("r" * (cfg.reason_chars - 8) + " someone@example.org"))
    e2 = SD.earlier_outlines(sp(), led)[0]
    assert (e2["gen"], e2["notes"], e2["reasons"]) == (2, None, [])
    # a checker's diagnostic with a path under a home folder: the account's name is not shown
    paths = "error: /home/volunteer/work/x.lean:3:1 and /Users/someone/y.lean and C:\\Users\\them\\z.lean"
    run(led, OLD, 3, "refused", refusal=refusal(paths), notes="see /home/volunteer/notes")
    e3 = SD.earlier_outlines(sp(), led)[0]
    assert e3["reasons"][0]["text"] == "error: ~/work/x.lean:3:1 and ~/y.lean and ~\\z.lean"
    assert e3["notes"] == "see ~/notes"


def outline_task(earlier: list[Json]) -> P.Leaf:
    from test_runtime_units import leaf

    return P.leaf_from_json(leaf(**({"earlier_outlines": earlier} if earlier else {})))


def section(text: str) -> str:
    head = "## What earlier trials' outline tasks of this theorem recorded"
    return head + text.split(head, 1)[1].split("\n## ", 1)[0] if head in text else ""


def shown(x: Json) -> Json:
    """A seed's entry as the prompt's JSON input takes it (`task` is the ledger's, not the prompt's)."""
    return {k: v for k, v in x.items() if k != "task"}


def test_the_section_in_the_prompt(led: Ledger) -> None:
    run(led, "t6", 1, "refused", at="2000-01-02T00:00:00Z", refusal=refusal("error: l4\nunknown id", time_cap=True))
    run(led, "t7", 1, "outline", at="2000-01-03T00:00:00Z", notes="Cut into even and odd.\nThe odd case is hard.")
    got = [shown(x) for x in SD.earlier_outlines(sp(), led)]
    v26, v27 = scaffold.load("v26"), scaffold.load("v27")
    text = P.first_prompt(v27, outline_task(got), 110, 90).text
    sec = section(text)
    assert sec.index("### Trial t7, outline 1: our check accepted its outline") < sec.index("### Trial t6, outline 1")
    assert "ended `refused`, no outline accepted" in sec and "- It reached its time cap." in sec
    assert "- Our check, round 1: **compile_error**: error: l4\n  unknown id" in sec  # a later line under its item
    assert "  Cut into even and odd.\n  The odd case is hard." in sec
    assert "our check" in sec and "nothing checked them" in sec
    for word in ("do not", "Do not", "avoid", "must"):  # what happened, never an instruction
        assert word not in sec
    none = P.first_prompt(v27, outline_task([]), 110, 90).text
    assert section(none) == "" and len(text) - len(none) == len(sec) + 1  # the section and one empty line
    assert P.first_prompt(v26, outline_task(got), 110, 90).text == P.first_prompt(v26, outline_task([]), 110, 90).text


def test_the_section_drops_the_oldest_task_first() -> None:
    v27 = scaffold.load("v27")
    cfg = v27.earlier_outlines
    assert cfg is not None

    def one(k: int) -> Json:
        r = [{"round": n, "outcome": "refused", "text": "r" * cfg.reason_chars} for n in (1, 2)]
        out: Json = {"trial": f"t{9 - k}", "gen": 1, "accepted": False, "outcome": "refused", "reasons": r}
        return {**out, "not_written": False, "time_cap": True, "notes": "n" * cfg.notes_chars}

    full = [one(k) for k in range(6)]
    sec = section(P.first_prompt(v27, outline_task(full), 110, 90).text)
    assert len(sec) <= cfg.chars
    assert [f"### Trial t{9 - k}," in sec for k in range(6)] == [True, False, False, False, False, False]
    small: list[Json] = [{**one(k), "reasons": [], "notes": "short"} for k in range(6)]
    sec = section(P.first_prompt(v27, outline_task(small), 110, 90).text)
    assert [f"### Trial t{9 - k}," in sec for k in range(6)] == [True, True, True, True, False, False]  # `tasks`
    assert sec.count("### Trial") == cfg.tasks
    big = dict(one(0), notes="n" * (cfg.chars + 1))  # an entry over the whole cap (the seed never makes one)
    assert section(P.first_prompt(v27, outline_task([big]), 110, 90).text) == ""


def test_the_leaf_carries_the_records_into_the_prompt(led: Ledger) -> None:
    run(led, OLD, 1, "refused", refusal=refusal("first reason"), notes="Tried induction.")
    lf: Json = {"v27_outlines": SD.earlier_outlines(sp(), led)}
    (e,) = LF._outline_task(lf).earlier  # pyright: ignore[reportPrivateUsage]
    assert e == P.EarlierOutline(
        trial=OLD,
        gen=1,
        accepted=False,
        outcome="refused",
        reasons=(P.EarlierReason(round=1, outcome="compile_error", text="first reason"),),
        not_written=False,
        time_cap=False,
        notes="Tried induction.",
    )
    assert LF._outline_task({}).earlier == ()  # pyright: ignore[reportPrivateUsage]
    (back,) = cast(P.OutlineTask, outline_task([shown(x) for x in lf["v27_outlines"]]).task).earlier
    assert back == e


# ----------------------------------------------------------------------------- posting


@pytest.mark.parametrize("lane", ["moderate_hard", "default"])
def test_v27_is_posted_alone(tmp_path: Path, lane: str) -> None:
    root = _root(tmp_path)
    name = {"moderate_hard": "t35-mh.json", "default": "t35.json"}[lane]
    plan, settings = root / "plans" / name, root / "trials" / "t35.json"
    _edit(plan, lambda d: d.update(scaffold="v27", pins={**d["pins"], "scaffold": "v27"}))
    _edit(settings, lambda d: d["lanes"][lane].update(scaffold="v27", pins={"scaffold": "v27"}))
    lines_: list[str] = []
    assert PC.run(_opts(plan, kind=release.CANARY_KIND), _services(), lines_.append) == 0
    assert any(x.startswith("budget table: scaffold v27") for x in lines_)
    assert {t["spec"]["scaffold"] for t in PP.tasks(PP.load(plan), root).tasks} == {"v27"}


def test_v27_is_an_ab_arm_of_v26(tmp_path: Path) -> None:
    root = _root(tmp_path)
    plan, settings = root / "plans" / "t35-mh.json", root / "trials" / "t35.json"
    ids = [str(b["leaves"][0]) for b in PP.load(plan)["blocks"]]
    strata = {lid: ("failed-before" if k < 10 else "new") for k, lid in enumerate(ids)}
    _edit(plan, lambda d: d.update(scaffold="v26", pins={**d["pins"], "scaffold": "v26"}))
    _edit(plan, lambda d: d.update(ab={"scaffold": "v27", "seed": "ab-1", "strata": strata}))
    _edit(settings, lambda d: d["lanes"]["moderate_hard"].update(scaffold="v26", pins={"scaffold": "v26"}))
    _edit(settings, lambda d: d["lanes"]["moderate_hard"].update(ab={"scaffold": "v27"}))
    assert AP.unapproved(PP.load(plan), settings) is None
    out = PP.tasks(PP.load(plan), root).tasks
    assert sorted({t["spec"]["scaffold"] for t in out}) == ["v26", "v27"]
    assert all(t["spec"]["scaffold"] == ("v27" if t["spec"]["ab"]["arm"] == "ab" else "v26") for t in out)

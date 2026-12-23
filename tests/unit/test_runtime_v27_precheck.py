# SPDX-License-Identifier: Apache-2.0
"""Scaffold v27's two changes to the step pre-check (RULES.md, "Scaffold v27"), on small invented ledgers.

- `precheck_patch.verdicts_by_class`: a moderate leaf's flagged steps are not sent back to the outline as a patch
  round (an empty list for the class); they keep their places, flagged first, and run as written. A moderate-hard or
  easy leaf is patched as before, and with no class rule (`EVERY_CLASS`, v27 as v23 to v26 declared it) every class
  is.
- `precheck_defs`: the pre-check's prompt shows the leaf's definitions (the preamble's own, then its definition
  modules), cut at a line at the declared characters; v22 sends its prompt as before, and so does v27 without the key
  (`NO_DEFS`).

The variants with a feature off run where v27's name is read (`simulate.as_declared`).
"""

from __future__ import annotations

import copy
from pathlib import Path
from typing import Any

import pytest
from test_runtime_v23 import (
    LEAF,
    TRIAL,
    Queue,
    ask,
    manifest,
    outline_raw,
    row,
    rules,
    spec_,
    world,
)

from prove2me_agent.runtime import leaf as LF
from prove2me_agent.runtime import scaffold
from prove2me_agent.runtime import simulate as SIM
from prove2me_agent.runtime.holes import after as PA
from prove2me_agent.runtime.holes import decide as D
from prove2me_agent.runtime.holes import extract as E
from prove2me_agent.runtime.holes import precheck as P
from prove2me_agent.runtime.holes import state as ST
from prove2me_agent.runtime.holes.ledger import DirStore, Ledger

Json = dict[str, Any]
PC_DOUBT: Json = {"steps": {"0": {"verdict": "doubtful", "why": "needs n > 0"}, "1": {"verdict": "fine", "why": ""}}}
PC_FALSE: Json = {"steps": {"0": {"verdict": "fine", "why": ""}, "1": {"verdict": "false", "why": "n = 0"}}}


def _variant(change: Any) -> scaffold.Scaffold:
    d = copy.deepcopy(scaffold.declaration("v27"))
    change(d)
    return scaffold.from_dict(d)


EVERY_CLASS = _variant(lambda d: d["precheck_patch"].update(verdicts_by_class={}))  # pyright: ignore[reportUnknownLambdaType, reportUnknownMemberType]


def _no_defs(d: Json) -> None:  # with the pre-check text before it, which has no {defs} field
    d["precheck_defs"] = None
    del d["texts"]["precheck-defs"]
    d["texts"]["precheck"] = scaffold.declaration("v22")["texts"]["precheck"]


NO_DEFS = _variant(_no_defs)


@pytest.fixture
def led(tmp_path: Path) -> Ledger:
    return Ledger(DirStore(tmp_path / "bucket"), "env")


@pytest.fixture(autouse=True)
def frozen(monkeypatch: pytest.MonkeyPatch) -> None:
    clock = iter(f"2000-01-01T00:{m:02d}:00Z" for m in range(1, 60))
    monkeypatch.setattr(E, "now", lambda: next(clock))


# ----------------------------------------------------------------------------- the declaration


def test_the_class_rule_is_v27s_alone() -> None:
    v27 = scaffold.load("v27")
    assert v27.precheck_patch is not None and v27.precheck_patch.by_class == {"moderate": ()}
    assert v27.precheck_patch.verdicts_of("moderate") == ()
    for c in ("easy", "moderate-hard", "hard", None, "unknown"):
        assert v27.precheck_patch.verdicts_of(c) == ("false", "doubtful")
    assert scaffold.load("v22").precheck_patch is None
    pp = EVERY_CLASS.precheck_patch
    assert pp is not None and pp.by_class == {} and pp.verdicts_of("moderate") == ("false", "doubtful")
    bad = copy.deepcopy(scaffold.declaration("v27"))
    bad["precheck_patch"]["verdicts_by_class"] = {"medium": []}
    with pytest.raises(scaffold.ScaffoldError):
        scaffold.from_dict(bad)


def test_the_definitions_key_and_its_text_go_together() -> None:
    assert scaffold.load("v27").precheck_defs == scaffold.PrecheckDefs(chars=8000)
    for name in scaffold.SCAFFOLDS[: scaffold.SCAFFOLDS.index("v27")]:
        assert scaffold.load(name).precheck_defs is None
    no_key = copy.deepcopy(scaffold.declaration("v27"))
    no_key["precheck_defs"] = None
    with pytest.raises(scaffold.ScaffoldError, match="go together"):
        scaffold.from_dict(no_key)
    no_part = copy.deepcopy(scaffold.declaration("v27"))
    del no_part["texts"]["precheck-defs"]
    with pytest.raises(scaffold.ScaffoldError, match="go together"):
        scaffold.from_dict(no_part)


# ----------------------------------------------------------------------------- the patch by class


@pytest.mark.parametrize("pc", [PC_DOUBT, PC_FALSE], ids=["doubtful", "false"])
def test_a_moderate_leaf_is_not_patched(led: Ledger, pc: Json) -> None:
    m = manifest(led, precheck=pc)
    sp = spec_(sc="v27", rubric_class="moderate")
    assert D.precheck_patch(sp, m, led) is None
    flagged = {i: v for i, v in pc["steps"].items() if v["verdict"] != "fine"}
    assert D.precheck_unpatched(sp, m, led) == flagged
    with SIM.as_declared(EVERY_CLASS):  # with no class rule the same leaf is patched
        every = D.precheck_patch(sp, m, led)
        assert every is not None and every["precheck"] == flagged
        assert D.precheck_unpatched(sp, m, led) == {}


@pytest.mark.parametrize("cls", ["moderate-hard", "easy", None])
@pytest.mark.parametrize("pc", [PC_DOUBT, PC_FALSE], ids=["doubtful", "false"])
def test_other_classes_are_patched_as_before(led: Ledger, pc: Json, cls: str | None) -> None:
    m = manifest(led, precheck=pc)
    kw: Json = {"rubric_class": cls} if cls else {}
    d27 = D.precheck_patch(spec_(sc="v27", **kw), m, led)
    with SIM.as_declared(EVERY_CLASS):
        every = D.precheck_patch(spec_(sc="v27", **kw), m, led)
    assert d27 is not None and d27 == every
    assert D.precheck_unpatched(spec_(sc="v27", **kw), m, led) == {}


def test_the_unpatched_steps_keep_the_patch_rounds_limits(led: Ledger) -> None:
    """The kept steps are those a patch round would have sent: open, with a reason, of an outline that is no patch
    or arm A itself."""
    sp = spec_(sc="v27", rubric_class="moderate")
    no_why = manifest(led, gen=2, precheck={"steps": {"0": {"verdict": "false", "why": ""}}})
    assert D.precheck_unpatched(sp, no_why, led) == {}
    m = manifest(led, precheck=PC_DOUBT)
    patched = spec_(sc="v27", rubric_class="moderate", v5={"repair": {"precheck": True}})
    assert D.precheck_unpatched(patched, m, led) == {}
    led.put_proof(row(1, 0)["key"], {"text": "p", "task": "x"})
    assert D.precheck_unpatched(sp, m, led) == {}  # proved meanwhile


@pytest.mark.parametrize("answer", ["STEP 1: FINE\nSTEP 2: DOUBTFUL - odd n", "STEP 1: FINE\nSTEP 2: FALSE - odd n"])
def test_a_moderate_outline_starts_its_steps_flagged_first(led: Ledger, tmp_path: Path, answer: str) -> None:
    """The outline's end: where a scaffold with no class rule starts a repair outline, v27 starts the steps as the
    pre-check orders them (the flagged step first), and the rule line says what was kept."""
    st: Json = {"final": {"outcome": "outline"}, "rounds": [{"model_min": 20.0}]}
    led_every = Ledger(DirStore(tmp_path / "bucket-every"), "env")
    raw_every = outline_raw(tmp_path / "every", manifest(led_every, commit=False))
    with SIM.as_declared(EVERY_CLASS):
        sp_every = spec_(sc="v27", rubric_class="moderate")
        out_every = PA.after_run(sp_every, {"slug": "ex"}, raw_every, st, world(led_every, Queue()), ask(answer))
    assert out_every["next"] == "reskeleton" and out_every["created"] == [f"{TRIAL}-{LEAF}-s2"]
    raw = outline_raw(tmp_path, manifest(led, commit=False))
    sp = spec_(sc="v27", rubric_class="moderate")
    out = PA.after_run(sp, {"slug": "ex"}, raw, st, world(led, Queue()), ask(answer))
    assert "next" not in out and "precheck_patch" not in out  # the first tasks, no repair outline
    assert out["precheck"]["order"] == [1]
    assert out["created"] == [f"{TRIAL}-{LEAF}-s1-h02"]  # the flagged step alone (the slots are unknown)
    (line,) = rules(led, "precheck_patch")
    assert line["outcome"] == {"patched": False, "holes": [1], "by_class": True}
    assert line["inputs"]["flagged"] == {"1": {"verdict": answer.split(": ")[-1].split(" ")[0].lower(), "why": "odd n"}}
    assert line["inputs"]["rubric_class"] == "moderate"
    m = ST.manifest_of(led, sp, 1)
    assert m is not None and ST.riskiest(m) == ("hole", 1)


@pytest.mark.parametrize("cls", ["moderate-hard", "easy"])
def test_a_moderate_hard_or_easy_outline_is_still_patched(led: Ledger, tmp_path: Path, cls: str) -> None:
    raw = outline_raw(tmp_path, manifest(led, commit=False))
    st: Json = {"final": {"outcome": "outline"}, "rounds": [{"model_min": 20.0}]}
    sp = spec_(sc="v27", rubric_class=cls)
    out = PA.after_run(sp, {"slug": "ex"}, raw, st, world(led, Queue()), ask("STEP 1: FINE\nSTEP 2: DOUBTFUL - odd n"))
    assert out["next"] == "reskeleton" and out["precheck_patch"] == [1]
    assert out["created"] == [f"{TRIAL}-{LEAF}-s2"]
    (line,) = rules(led, "precheck_patch")
    assert line["outcome"]["patched"]


# ----------------------------------------------------------------------------- the prompt's definitions

OUTLINE_M: Json = {
    "outline": "theorem a : True := by\n  sorry\n\ntheorem b : True := by\n  sorry\n",
    "holes": [
        {"index": 0, "kind": "lemma", "status": "open", "sig": ": True"},
        {"index": 1, "kind": "lemma", "status": "open", "sig": ": 1 = 1"},
    ],
}
INLINE = "import Mathlib\n\ndef Toy.w (n : Nat) : Nat := n\n"
IMPORTS = "import Mathlib\nimport Definitions.Def_Toy_W\n"


def prompt(name: str, lf: Json, defs: dict[str, str] | None = None) -> str:
    return P.prompt(scaffold.load(name), {"theorem_name": "Toy.t", **lf}, OUTLINE_M, P.steps(OUTLINE_M, 12), defs)


def test_the_definitions_part() -> None:
    sc = scaffold.load("v27")
    assert P.defs_part(sc, {"preamble": IMPORTS}, {}) == ""  # nothing to show: no section
    assert P.defs_part(sc, {"preamble": IMPORTS}, {"Toy_W": "  \n"}) == ""
    part = P.defs_part(sc, {"preamble": INLINE}, {"Toy_W": "def Toy.v := 1\n"})
    assert part.index("-- the statement's preamble\n" + INLINE.strip()) < part.index("-- Definitions/Def_Toy_W.lean")
    # a preamble that only imports its definitions is not shown: the modules are
    only = P.defs_part(sc, {"preamble": IMPORTS}, {"Toy_W": "def Toy.v := 1\n"})
    assert "preamble" not in only and "def Toy.v := 1" in only
    # one that imports a module and declares its own as well is
    both = P.defs_part(sc, {"preamble": IMPORTS + "\ndef Toy.local := 2\n"}, {"Toy_W": "def Toy.v := 1\n"})
    assert "def Toy.local := 2" in both and "def Toy.v := 1" in both
    # a fence in a doc comment does not close the part's own
    fenced = P.defs_part(sc, {"preamble": IMPORTS}, {"Toy_W": "/-- ```\nexample\n``` -/\ndef Toy.v := 1\n"})
    assert fenced.count("````") == 2 and fenced.rstrip().endswith("````")
    assert P.defs_part(NO_DEFS, {"preamble": INLINE}, {"Toy_W": "x"}) == ""
    assert P.defs_part(scaffold.load("v22"), {"preamble": INLINE}, {"Toy_W": "x"}) == ""


def test_the_definitions_are_cut_at_their_cap() -> None:
    sc = scaffold.load("v27")
    assert sc.precheck_defs is not None
    cap = sc.precheck_defs.chars
    big = {f"Toy_{k}": "\n".join(f"def Toy.c{k}_{i} : Nat := {i}" for i in range(300)) for k in range(3)}
    part = P.defs_part(sc, {"preamble": IMPORTS}, big)
    body = part.split("````lean\n", 1)[1].rsplit("\n````", 1)[0]
    assert body.endswith("\n" + P.CUT) and cap - 60 < len(body) <= cap  # the cut line within the cap
    kept = body[: -len(P.CUT) - 1]
    assert kept.splitlines()[-1].startswith("def Toy.c")  # cut at a line, never inside one
    assert "-- Definitions/Def_Toy_0.lean" in body and "-- Definitions/Def_Toy_2.lean" not in body
    # the whole prompt stays small next to the outline's own cap
    assert len(prompt("v27", {"preamble": IMPORTS}, big)) < P.OUTLINE_MAX + cap + 4000


def test_v22_sends_the_pre_check_prompt_as_before() -> None:
    """The definitions never reach a prompt without the key, and its words are its pinned text's."""
    lf: Json = {"preamble": INLINE, "natural_language_statement": "x"}
    base = prompt("v22", lf)
    assert prompt("v22", lf, {"Toy_W": "def Toy.v := 1\n"}) == base
    assert "no step is dropped" in base and "definitions" not in base
    new = prompt("v27", lf, {"Toy_W": "def Toy.v := 1\n"})
    assert "no step is dropped" not in new and "may be sent back to the outline" in new
    assert "def Toy.v := 1" in new and "def Toy.w" in new


def test_the_outline_end_reads_the_definitions_only_with_the_key(led: Ledger, tmp_path: Path) -> None:
    asked: list[str] = []
    read: list[Json] = []

    def defs(lf: Any) -> dict[str, str]:
        read.append(dict(lf))
        return {"Toy_W": "def Toy.only_in_the_module := 1\n"}

    def call(p: str) -> Json:
        asked.append(p)
        return {"text": "STEP 1: FINE\nSTEP 2: FINE", "usage": {}, "seconds": 1.0}

    m = manifest(led, commit=False)
    with SIM.as_declared(NO_DEFS):
        PA.outline_precheck(spec_(sc="v27"), {"slug": "ex"}, m, tmp_path, call, lambda s: None, defs)
    PA.outline_precheck(spec_(sc="v27"), {"slug": "ex"}, m, tmp_path, call, lambda s: None, defs)
    assert len(read) == 1 and len(asked) == 2
    assert "only_in_the_module" not in asked[0] and "only_in_the_module" in asked[1]


def test_the_definitions_are_the_workspaces(tmp_path: Path) -> None:
    """The modules a task's workspace has, in the personal-data screen's order: the outline's own, then the mirror's
    modules of the closure that are on this host."""
    mirror = tmp_path / "mirror"
    (mirror / "Definitions").mkdir(parents=True)
    (mirror / "Definitions" / "Def_Toy_A.lean").write_text("def Toy.a := 1\n")
    (mirror / "Definitions" / "Def_Toy_B.lean").write_text("def Toy.b := 2\n")
    lf: Json = {"extra_defs": {"Toy_B": "def Toy.b' := 3\n"}, "closure": ["Toy_A", "Toy_B", "Toy_missing"]}
    assert LF.def_texts(lf, mirror) == {"Toy_B": "def Toy.b' := 3\n", "Toy_A": "def Toy.a := 1\n"}
    assert LF.def_texts({}, mirror) == {}


def test_definitions_this_host_cannot_read_are_left_out(led: Ledger, tmp_path: Path) -> None:
    asked: list[str] = []
    said: list[str] = []

    def broken(lf: Any) -> dict[str, str]:
        raise UnicodeDecodeError("utf-8", b"\xff", 0, 1, "invalid start byte")

    def call(p: str) -> Json:
        asked.append(p)
        return {"text": "STEP 1: FINE\nSTEP 2: FINE", "usage": {}, "seconds": 1.0}

    m = manifest(led, commit=False)
    got, rec = PA.outline_precheck(spec_(sc="v27"), {"slug": "ex"}, m, tmp_path, call, said.append, broken)
    assert rec is not None and rec["judged"] == 2 and got["precheck"] == rec
    assert len(asked) == 1 and "The definitions the theorem uses" not in asked[0]
    assert said and "definitions not read (UnicodeDecodeError)" in said[0]

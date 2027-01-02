# SPDX-License-Identifier: Apache-2.0
"""The task spec's shape as types: `data/task-spec.schema.json`, key for key.

The schema is the contract and checks a spec where it is posted (`spec.check`); these `TypedDict`s are the same shape
for the type checker, so a mistyped or renamed key in `spec["k"]` fails the type check. They change nothing at run
time: a spec is still the JSON object the gateway holds. `tests/unit/test_runtime_units.py` holds every type here to
the schema (the keys, the required keys, the closed sets, the value types), so the two cannot drift. The type checker
does not check the key of `spec.get("k")`; the same tests do, for every literal key the runtime reads from a spec.

- `ModelSpec`, `SubmitSpec`: the schema's two branches, as posted. `PostedSpec` is either.
- `ModelRun`, `SubmitRun`: the same spec as a claimed task runs it: the worker has stamped `task` and `date` (the
  schema leaves both optional), and a give-back's checkpoint adds `why`. `RunSpec` is either.
- `Spec`: a model task's spec at either time, for the code that reads only what both have.
- `V5`: a model task's `v5`, one type per role (`v5["role"]` tells them apart).

No `from __future__ import annotations` here: `__required_keys__` is wrong for a class whose annotations are strings.
"""

from typing import Any, Literal, NotRequired, TypedDict

from prove2me_agent.runtime.scaffold import ScaffoldName

SpecVersion = Literal[2, 3]  # 3: a model task's spec that names its release (`release`)
SpecRole = Literal["skeleton", "hole", "rest", "asm"]  # a holes task's role (`v5.role`)
ClaimKind = Literal["p2m-v17", "p2m-v18"]
Lane = Literal["default", "hard", "continuation", "calibration"]
RubricClass = Literal["easy", "moderate", "moderate-hard", "hard", "research-level"]
Arm = Literal["A", "B"]  # v23: the second try's arm
RepairFrom = Literal["assembly", "rest"]
AnyJson = dict[str, Any]  # an object the schema leaves open


class SpecCaps(TypedDict):
    """Round 1's steps and minutes, the fix rounds and each fix round's steps and minutes."""

    steps: int
    minutes: int
    fix_rounds: int
    fix_steps: int
    fix_minutes: int


class Pins(TypedDict):
    """What a runner must have to run the task."""

    harness_min: str
    kind: ClaimKind
    scaffold: ScaffoldName
    spec: SpecVersion
    statement_index: str


class AbArm(TypedDict):
    """A plan's A/B: the leaf's arm (`main`: the plan's scaffold, `ab`: the other one), its stratum and the seed."""

    arm: Literal["main", "ab"]
    scaffold: str
    stratum: str
    seed: str


class CaseCap(TypedDict):
    from_gen: int
    gpu_h: NotRequired[float]
    outlines: NotRequired[int]


class Released(TypedDict):
    """The outline's held steps released at its start (`riskiest_released`)."""

    free: int
    queued: int
    tasks: int


class FailedStep(TypedDict):
    """A step of the outline before; the schema requires its index and leaves the rest of the ledger's record open."""

    index: int


# the functional form: `try` and `from` are keywords
AsmRepair = TypedDict("AsmRepair", {"try": int, "from": RepairFrom})


class OutlineV5(TypedDict):
    role: Literal["skeleton"]
    task: str
    gen: int
    parent: NotRequired[str]
    failed: NotRequired[list[FailedStep]]
    repair: NotRequired[AnyJson]
    rejected: NotRequired[str]
    rejected_history: NotRequired[list[AnyJson]]
    precheck: NotRequired[AnyJson]
    result: NotRequired[str]


class HoleV5(TypedDict):
    role: Literal["hole"]
    task: str
    gen: int
    index: int
    attempt: int
    key: str
    parent: str
    mode: NotRequired[Literal["disproof"]]
    claim_exit: NotRequired[Literal[False]]
    arm: NotRequired[Arm]
    seed_last: NotRequired[Literal[True]]
    seed_from: NotRequired[str]


class RestV5(TypedDict):
    role: Literal["rest"]
    task: str
    gen: int
    parent: str
    key: str
    attempt: NotRequired[int]
    seed_last: NotRequired[bool]
    asm_repair: NotRequired[AsmRepair]


class AssemblyV5(TypedDict):
    role: Literal["asm"]
    task: str
    gen: int
    parent: str
    attempt: int


V5 = OutlineV5 | HoleV5 | RestV5 | AssemblyV5


class _ModelFields(TypedDict):
    """A model task's spec without the two keys the worker stamps."""

    v: SpecVersion
    trial: str
    leaf: str
    leaf_id: str
    selection: str
    group: str
    theorem: str
    scaffold: ScaffoldName
    thinking_budget: int | None
    allow_pii: bool
    caps: SpecCaps
    order: int
    v5: V5
    pins: Pins
    max_tries: int
    selection_label: bool
    index: bool
    outline_min_holes: int
    leaf_group: NotRequired[str | None]
    lane: NotRequired[Lane]
    rubric_class: NotRequired[RubricClass]
    rubric: NotRequired[str]
    case_cap: NotRequired[CaseCap]
    ledger_isolate: NotRequired[bool]
    probe: NotRequired[bool]
    carry: NotRequired[bool]
    ab: NotRequired[AbArm]  # a plan's A/B: the leaf's arm
    preserve_thinking: NotRequired[bool]
    formalpedia_gate: NotRequired[AnyJson]
    band: NotRequired[int]
    submit: NotRequired[Literal["auto"]]
    submit_disproofs: NotRequired[Literal[True]]
    bundle: NotRequired[str]
    repair_gens: NotRequired[int]
    repair_depth: NotRequired[int]
    free_gens: NotRequired[int]
    riskiest_released: NotRequired[Released]
    hole_leaf: NotRequired[AnyJson]
    leaf_caps: NotRequired[SpecCaps]
    hole_fix_rounds: NotRequired[int]
    hole_attempts: NotRequired[int]
    skeletons: NotRequired[int]
    reserve_min: NotRequired[int]
    worker: NotRequired[str]
    task_fields: NotRequired[AnyJson]
    release: NotRequired[str]  # the release that runs the leaf's tasks: an opaque id (spec version 3)
    model: NotRequired[str]  # the model the leaf's tasks name in place of P2M_MODEL (with `release` or `model_chosen`)
    model_chosen: NotRequired[Literal[True]]  # `model` was chosen at the leaf's first start (model_pick), not posted


class ModelSpec(_ModelFields):
    """A proving task's spec as posted (the schema's first branch): an outline, a hole, the in-place steps or an
    assembly."""

    task: NotRequired[str]
    date: NotRequired[str]


class ModelRun(_ModelFields):
    """A proving task's spec as its claimed task runs it."""

    task: str
    date: str
    # not in the schema, never posted: a give-back's reason for the checkpoint, and what the task read from the
    # gateway for its own decision (the leaf's reserve, the leaf's tasks in flight)
    why: NotRequired[str]
    reserve: NotRequired[AnyJson]
    inflight: NotRequired[AnyJson]


class ProofRef(TypedDict):
    """The proof a submit task posts: the assembly's task and where its checked files are."""

    task: str
    date: str
    dir: str
    solution_sha256: str
    explanation_sha256: str
    proof_type: NotRequired[Literal["disprove"]]  # a disproof (absent: a proof)


class _SubmitFields(TypedDict):
    v: Literal[2]  # a submit task's spec is version 2 whatever its proof's task's was
    role: Literal["submit"]
    trial: str
    leaf: str
    leaf_id: str
    selection: str
    theorem: str
    scaffold: str  # the proof's provenance, running or retired (`scaffold.known`): a retired one's proof is submitted
    group: str
    bundle: str
    proof: ProofRef
    worker: NotRequired[str]
    release: NotRequired[str]  # the release the proof's task named (a record)


class SubmitSpec(_SubmitFields):
    """A submit task's spec as posted (the schema's second branch)."""

    task: NotRequired[str]
    date: NotRequired[str]


class SubmitRun(_SubmitFields):
    """A submit task's spec as its claimed task runs it."""

    task: str
    date: str
    why: NotRequired[str]


PostedSpec = ModelSpec | SubmitSpec
RunSpec = ModelRun | SubmitRun
Spec = ModelSpec | ModelRun

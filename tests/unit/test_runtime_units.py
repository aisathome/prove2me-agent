# SPDX-License-Identifier: Apache-2.0
"""Unit tests of the runtime skeleton: templates, the scaffold declaration, configuration, the task spec, the prompt
inputs, the Lean text helpers and the command line."""

from __future__ import annotations

import copy
import json
from collections.abc import Callable
from importlib import resources
from pathlib import Path
from typing import Any

import pytest

from prove2me_agent.runtime import cli, config, lean_text, prompts, scaffold, spec, templates

# ----------------------------------------------------------------------------- templates

PROMPTS = Path(templates.__file__).parent / "data" / "prompts"


def prompt_files() -> set[str]:
    """Every text file under data/prompts/ (the folder's README is about them, not one of them)."""
    return {str(f.relative_to(PROMPTS)) for f in PROMPTS.rglob("*.md")} - {"README.md"}


def test_a_name_the_scaffold_does_not_pin_raises() -> None:
    tx = scaffold.load("v22").texts
    with pytest.raises(templates.TemplateError, match="pins no text prompt/no-such-part"):
        tx.text("prompt/no-such-part")
    d = copy.deepcopy(scaffold.declaration("v22"))
    del d["texts"]["go-on"]
    with pytest.raises(templates.TemplateError, match="scaffold v22 pins no text go-on"):
        prompts.go_on(scaffold.from_dict(d), "Example_lemma")


def pin(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, raw: bytes) -> dict[str, dict[str, str]]:
    """A one-text scaffold whose file is `raw`, read from tmp_path instead of the package."""
    (tmp_path / "data" / "prompts").mkdir(parents=True)
    (tmp_path / "data" / "prompts" / "bare.md").write_bytes(raw)

    def files(_pkg: str) -> Path:
        return tmp_path

    monkeypatch.setattr(resources, "files", files)
    return {"bare": {"file": "bare.md", "sha256": templates.sha256(raw)}}


def test_a_template_without_its_final_newline_raises(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    with pytest.raises(templates.TemplateError, match="must end with one newline"):
        templates.load("test", pin(tmp_path, monkeypatch, b"no newline"))


def test_a_template_with_a_field_that_is_not_a_plain_name_raises(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    with pytest.raises(templates.TemplateError, match="plain name"):
        templates.load("test", pin(tmp_path, monkeypatch, b"a {x!r}\n"))


def test_fill_names_exactly_the_fields() -> None:
    assert templates.fill("a {x} b {y}", x=1, y="z") == "a 1 b z"
    with pytest.raises(templates.TemplateError, match="missing"):
        templates.fill("a {x} b {y}", x=1)
    with pytest.raises(templates.TemplateError, match="unexpected"):
        templates.fill("a {x}", x=1, y=2)
    with pytest.raises(templates.TemplateError, match="plain name"):
        templates.fields("a {x!r}")
    with pytest.raises(templates.TemplateError, match="plain name"):
        templates.fields("a {x.y}")


def test_no_template_file_starts_with_a_licence_comment() -> None:
    files = prompt_files()
    assert len(files) > 100
    for f in files:
        assert not (PROMPTS / f).read_text(encoding="utf-8").startswith("<!--"), f"{f}: a template is exact input"


# ----------------------------------------------------------------------------- the scaffold


def test_v22_loads_with_every_text_it_pins() -> None:
    sc = scaffold.load("v22")
    assert sc.scaffold == "v22"
    assert set(sc.messages) == set(templates.MESSAGE_KINDS)
    assert set(sc.texts.by_name) == set(scaffold.declaration("v22")["texts"])
    assert sc.texts.text("first-edit").startswith("Work in `{sol}` now")
    assert sc.session.first_edit_step == 8
    assert sc.outline.max_holes == 12
    assert scaffold.SCAFFOLDS == ("v22", "v23")


def test_every_prompt_file_is_pinned_by_a_shipped_scaffold() -> None:
    """No orphans: a text no live scaffold sends is deleted (git and the research repo keep the history)."""
    pinned = {t["file"] for name in scaffold.SCAFFOLDS for t in scaffold.declaration(name)["texts"].values()}
    assert prompt_files() - pinned == set()
    assert pinned - prompt_files() == set()


def declaration() -> dict[str, Any]:
    return copy.deepcopy(scaffold.declaration("v22"))


def test_a_declaration_without_a_key_is_refused() -> None:
    d = declaration()
    del d["outline"]["max_holes"]
    with pytest.raises(scaffold.ScaffoldError, match="max_holes"):
        scaffold.from_dict(d)


def test_a_declaration_with_an_unknown_key_is_refused() -> None:
    d = declaration()
    d["session"]["fallback"] = True
    with pytest.raises(scaffold.ScaffoldError, match="fallback"):
        scaffold.from_dict(d)


def test_a_text_whose_sha256_differs_from_its_pin_is_refused() -> None:
    """An edited live text: the file no longer matches the scaffold that ships it."""
    d = declaration()
    d["texts"]["resume"]["sha256"] = templates.sha256(b"another text\n")
    with pytest.raises(scaffold.ScaffoldError, match=r"resume\.md has sha256 [0-9a-f]{64}, the scaffold pins"):
        scaffold.from_dict(d)


def test_an_edited_text_file_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    real = templates.read

    def edited(file: str) -> bytes:
        return real(file) + b" " if file == "fix/budget.md" else real(file)

    monkeypatch.setattr(templates, "read", edited)
    with pytest.raises(scaffold.ScaffoldError, match=r"fix/budget\.md has sha256"):
        scaffold.load("v22")


def test_a_pin_to_a_missing_file_is_refused() -> None:
    d = declaration()
    d["texts"]["go-on"]["file"] = "go-on.v99.md"
    with pytest.raises(scaffold.ScaffoldError, match=r"no template file data/prompts/go-on\.v99\.md"):
        scaffold.from_dict(d)


@pytest.mark.parametrize("file", ["first-edit.md", "go-on.final.md", "prompt/go-on.md"])
def test_a_text_pinned_to_another_names_file_is_refused(file: str) -> None:
    d = declaration()
    d["texts"]["go-on"]["file"] = file
    with pytest.raises(scaffold.ScaffoldError, match="go-on"):
        scaffold.from_dict(d)


@pytest.mark.parametrize("file", ["../scaffolds/v22.json", "p2m/go-on/v21.md", "Go-On.md"])
def test_a_file_outside_the_naming_rule_is_refused_by_the_schema(file: str) -> None:
    d = declaration()
    d["texts"]["go-on"]["file"] = file
    with pytest.raises(scaffold.ScaffoldError, match="texts/go-on/file"):
        scaffold.from_dict(d)


def test_a_declaration_without_a_texts_pin_is_refused() -> None:
    d = declaration()
    del d["texts"]["loop"]["sha256"]
    with pytest.raises(scaffold.ScaffoldError, match="sha256"):
        scaffold.from_dict(d)


def test_another_scaffold_is_refused() -> None:
    d = declaration()
    d["scaffold"] = "v21"
    with pytest.raises(scaffold.ScaffoldError, match="scaffold"):
        scaffold.from_dict(d)


# ----------------------------------------------------------------------------- configuration

FULL_ENV = {
    "P2M_GATEWAY": "https://gateway.example/",
    "P2M_QUEUE_PROJECT": "proj",
    "P2M_QUEUE_KEY": "/keys/queue",
    "P2M_MODEL_KEY": "/keys/model",
    "P2M_BASE_URL": "https://gateway.example/v1",
    "P2M_MODEL": "agent",
    "P2M_S3_BUCKET": "bucket",
    "P2M_S3_REGION": "region-1",
    "P2M_SUBMIT_KEY_SSM": "/param/key",
    "P2M_SUBMIT_STATUS_SSM": "/param/status",
    "P2M_SUBMIT_AGREEMENT_SSM": "/param/agreement",
    "P2M_WORK": "/work",
    "P2M_IMAGE": "image:1",
    "P2M_ELAN_HOME": "/elan",
    "P2M_STATEMENT_INDEX": "/index",
    "P2M_LANE_TABLE": "/lanes.json",
}


def test_every_part_reads_from_the_environment() -> None:
    g = config.gateway(FULL_ENV)
    assert g.gateway == "https://gateway.example"
    assert g.queue_key_file == Path("/keys/queue")
    assert config.store(FULL_ENV).bucket == "bucket"
    sc = config.submit(FULL_ENV)
    assert sc.api_base == config.DEFAULT_API_BASE
    assert (sc.status_ssm, sc.agreement_ssm) == ("/param/status", "/param/agreement")
    assert config.host(FULL_ENV).elan_home == Path("/elan")
    assert config.lanes(FULL_ENV).lane_table == Path("/lanes.json")


def test_a_missing_variable_is_named_and_nothing_falls_back() -> None:
    with pytest.raises(config.ConfigError, match=r"P2M_GATEWAY.*P2M_QUEUE_PROJECT"):
        config.gateway({k: v for k, v in FULL_ENV.items() if k not in ("P2M_GATEWAY", "P2M_QUEUE_PROJECT")})
    with pytest.raises(config.ConfigError, match="P2M_S3_BUCKET"):
        config.store({"P2M_S3_REGION": "r", "P2M_S3_BUCKET": "  "})
    with pytest.raises(config.ConfigError, match="P2M_WORK"):
        config.host({})
    # the submit switch has no default: without it the submit worker does not start (and nothing is posted)
    with pytest.raises(config.ConfigError, match="P2M_SUBMIT_STATUS_SSM, P2M_SUBMIT_AGREEMENT_SSM"):
        config.submit({k: v for k, v in FULL_ENV.items() if "STATUS" not in k and "AGREEMENT" not in k})
    # the host part never needs the lanes (the submit worker has none)
    no_lanes = {k: v for k, v in FULL_ENV.items() if k not in ("P2M_STATEMENT_INDEX", "P2M_LANE_TABLE")}
    assert config.host(no_lanes).work == config.host(FULL_ENV).work
    with pytest.raises(config.ConfigError, match="P2M_STATEMENT_INDEX, P2M_LANE_TABLE"):
        config.lanes(no_lanes)


def test_an_address_must_be_a_url() -> None:
    with pytest.raises(config.ConfigError, match="P2M_BASE_URL is not a URL"):
        config.gateway({**FULL_ENV, "P2M_BASE_URL": "gateway.example/v1"})


def test_the_variable_table_matches_the_dataclasses() -> None:
    assert set(config.VARIABLES) == set(config.PARTS)
    for part in config.PARTS:
        assert tuple(config.VARIABLES[part]) == config.field_names(part)
    assert set(config.DEFAULTS) <= {v for vs in config.VARIABLES.values() for v in vs.values()}


def test_status_never_shows_values() -> None:
    st = config.status({"P2M_GATEWAY": "https://secret.example"})
    assert st["gateway"]["P2M_GATEWAY"] is True
    assert st["gateway"]["P2M_MODEL"] is False
    assert st["submit"]["P2M_API_BASE"] is True
    assert "secret" not in json.dumps(st)


# ----------------------------------------------------------------------------- the task spec

PIN = {"harness_min": "0.4.1", "kind": "p2m-v17", "scaffold": "v22", "spec": 2, "statement_index": "0123456789ab"}
CAPS = {"steps": 110, "minutes": 110, "fix_rounds": 1, "fix_steps": 20, "fix_minutes": 20}
KEY = "a" * 64


def proving(v5: dict[str, Any], **extra: Any) -> dict[str, Any]:
    base = {
        "v": 2,
        "trial": "example",
        "leaf": "N1",
        "leaf_id": "p2m-0a1b2c",
        "selection": "2000-01-01-example",
        "group": "open",
        "theorem": "Example.lemma_one",
        "scaffold": "v22",
        "thinking_budget": None,
        "allow_pii": False,
        "caps": dict(CAPS),
        "order": 1,
        "v5": v5,
        "pins": dict(PIN),
        "max_tries": 2,
        "selection_label": True,
        "index": True,
        "lane": "default",
        "rubric_class": "moderate",
        "outline_min_holes": 1,
        "case_cap": {"from_gen": 1, "gpu_h": 2.0},
        "bundle": "sha256-" + KEY,
    }
    return {**base, **extra}


TASK = "example-p2m-0a1b2c-s1"
SPECS: dict[spec.TaskRole, dict[str, Any]] = {
    "outline": proving({"role": "skeleton", "task": TASK, "gen": 1}),
    "hole": proving(
        {"role": "hole", "task": TASK + "-h01", "gen": 1, "index": 0, "attempt": 1, "key": KEY, "parent": TASK},
        hole_leaf={},
    ),
    "rest": proving({"role": "rest", "task": TASK + "-rest", "gen": 1, "parent": TASK, "key": KEY}),
    "assembly": proving({"role": "asm", "task": TASK + "-asm", "gen": 1, "parent": TASK, "attempt": 1}),
    "submit": {
        "v": 2,
        "role": "submit",
        "trial": "example",
        "leaf": "N1",
        "leaf_id": "p2m-0a1b2c",
        "selection": "2000-01-01-example",
        "theorem": "Example.lemma_one",
        "scaffold": "v22",
        "group": "open",
        "bundle": "sha256-" + KEY,
        "proof": {
            "task": TASK + "-asm",
            "date": "2000-01-02",
            "dir": "assembly",
            "solution_sha256": KEY,
            "explanation_sha256": KEY,
        },
    },
}


@pytest.mark.parametrize("role", spec.TASK_ROLES)
def test_a_spec_of_each_role_validates(role: spec.TaskRole) -> None:
    s = spec.check(SPECS[role])
    assert s.role == role
    assert s.leaf_id == "p2m-0a1b2c"
    assert (s.caps is None) == (role == "submit")


def test_the_spec_names_every_task_role() -> None:
    assert set(SPECS) == set(spec.TASK_ROLES)


BREAKS: list[tuple[Callable[[dict[str, Any]], object], str]] = [
    (lambda d: d.update(scaffold="v21"), "scaffold"),
    (lambda d: d["pins"].update(spec=1), "spec"),
    (lambda d: d["caps"].pop("fix_rounds"), "fix_rounds"),
    (lambda d: d.update(fallback=True), "fallback"),
    (lambda d: d["v5"].update(role="skeletons"), "role"),
    (lambda d: d.update(leaf_id="N1"), "leaf_id"),
]


@pytest.mark.parametrize(("change", "says"), BREAKS)
def test_a_spec_that_breaks_the_contract_is_refused_with_the_reason(
    change: Callable[[dict[str, Any]], object], says: str
) -> None:
    d = copy.deepcopy(SPECS["outline"])
    change(d)
    with pytest.raises(spec.SpecError, match=says):
        spec.check(d)


def test_not_an_object_is_refused() -> None:
    assert spec.errors([]) != []
    with pytest.raises(spec.SpecError):
        spec.check("spec")


# ----------------------------------------------------------------------------- the prompt inputs

STATEMENT: dict[str, Any] = {
    "slug": "Example_lemma",
    "title": "t",
    "preamble": "import Mathlib\n",
    "formal_statement": "theorem Example.lemma_one : True := by\n  sorry",
    "natural_language": "True.",
    "closure": [],
}
OUTLINE_TASK: dict[str, Any] = {
    "role": "outline",
    "min_holes": 2,
    "failed": [],
    "rejected": None,
    "rejected_history": [],
    "repair": None,
    "seeded_from_outline": False,
    "offered": None,
    "carry": False,
}


def leaf(**task: Any) -> dict[str, Any]:
    return {"statement": dict(STATEMENT), "seeded": True, "formalpedia": None, "task": {**OUTLINE_TASK, **task}}


def test_leaf_from_json_reads_a_complete_leaf() -> None:
    lf = prompts.leaf_from_json(leaf())
    assert lf.role == "outline"
    assert prompts.first_prompt(scaffold.load("v22"), lf, 110, 110).text


NOT_IN_FORM: list[tuple[object, str]] = [
    ([], "an object is expected"),
    ({**leaf(), "extra": 1}, "unknown"),
    (leaf(role="assembly"), "task.role"),
    (leaf(min_holes="2"), "whole number"),
    (leaf(min_holes=True), "whole number"),
    (leaf(carry=None), "true or false"),
    (leaf(failed={}), "a list"),
    (leaf(rejected=3), "a string or null"),
    ({**leaf(), "statement": {**STATEMENT, "slug": None}}, "a string is expected"),
]


@pytest.mark.parametrize(("doc", "says"), NOT_IN_FORM)
def test_leaf_from_json_refuses_what_is_not_in_the_form(doc: object, says: str) -> None:
    with pytest.raises(prompts.InputError, match=says):
        prompts.leaf_from_json(doc)


def test_fix_from_json_refuses_an_outcome_without_a_fix_round() -> None:
    check: dict[str, Any] = {
        "outcome": "proved",
        "detail": None,
        "neg": False,
        "refused_lines": None,
        "refused": None,
        "holes": None,
        "progress": None,
        "solution_outcome": None,
        "disproof": None,
        "salvage_refused": None,
        "shape": None,
        "plan_missing": False,
    }
    fx: dict[str, Any] = {
        "role": "hole",
        "slug": "s",
        "preamble": "",
        "offered_imports": False,
        "repair": False,
        "check": check,
        "errors": [],
        "round": 1,
        "rounds": 2,
        "steps": 20,
        "minutes": 20,
    }
    with pytest.raises(prompts.InputError, match="does not get a fix round"):
        prompts.fix_from_json(fx)
    with pytest.raises(prompts.InputError, match="role"):
        prompts.fix_from_json({**fx, "role": "assembly", "check": {**check, "outcome": "timeout"}})
    with pytest.raises(prompts.InputError, match="refused_lines"):
        prompts.fix_from_json({**fx, "check": {**check, "outcome": "refused", "refused_lines": []}})


def test_resume_needs_its_phrase_once() -> None:
    sc = scaffold.load("v22")
    machine = prompts.resume(sc, "machine_stop").text
    gateway = prompts.resume(sc, "gateway_error").text
    assert machine != gateway
    assert "model-gateway error" in gateway


# ----------------------------------------------------------------------------- Lean text


def test_target_name_follows_the_open_namespaces() -> None:
    pre = "import Mathlib\nnamespace A\nsection S\nnamespace B\n-- namespace C\nend B\nnamespace D\n"
    assert lean_text.target_name(pre, "/-- doc -/\n@[simp] protected theorem t : True := trivial") == "A.D.t"
    assert lean_text.target_name("namespace A\n", "theorem _root_.X.y : True := trivial") == "X.y"
    with pytest.raises(ValueError, match="no theorem"):
        lean_text.target_name("", "-- theorem t : True")


def test_code_mask_blanks_comments_and_literals() -> None:
    src = 'def a := "x -- y" -- c\n/- b /- nested -/ -/ def b := s!"{a} z" \'"\'\n'
    masked = lean_text.code_mask(src, literals=True)
    assert len(masked) == len(src)
    assert "--" not in masked
    assert "nested" not in masked
    assert "def a" in masked
    assert "def b" in masked
    kept = lean_text.blank_comments(src)
    assert '"x -- y"' in kept


def test_inline_definitions_lists_the_preamble_declarations() -> None:
    pre = "import Mathlib\n/-- import Foo -/\nnamespace T\ndef p := 1\nnoncomputable def q := 2\nstructure R where\n"
    assert lean_text.inline_definitions(pre) == ["p", "q", "R"]
    assert lean_text.inline_definitions("import Mathlib\n") == []


# ----------------------------------------------------------------------------- the command line


def test_cli_shows_the_scaffold(capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main(["scaffold", "show"]) == 0
    assert json.loads(capsys.readouterr().out)["scaffold"] == "v22"


def test_cli_checks_specs(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    good, bad, broken = tmp_path / "good.json", tmp_path / "bad.json", tmp_path / "broken.json"
    good.write_text(json.dumps(SPECS["hole"]), encoding="utf-8")
    bad.write_text(json.dumps({**SPECS["hole"], "scaffold": "v17"}), encoding="utf-8")
    broken.write_text("{", encoding="utf-8")
    assert cli.main(["spec", "check", str(good)]) == 0
    assert cli.main(["spec", "check", str(good), str(bad), str(broken)]) == 1
    out = capsys.readouterr()
    assert "ok (hole" in out.out
    assert "scaffold" in out.err


def test_cli_renders(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    f = tmp_path / "leaf.json"
    f.write_text(json.dumps(leaf()), encoding="utf-8")
    assert cli.main(["render", "prompt", str(f)]) == 0
    assert "Example_lemma" in capsys.readouterr().out
    for kind in cli.NUDGES:
        assert cli.main(["render", "nudge", kind, "--slug", "S"]) == 0
    with pytest.raises(SystemExit, match="render nudge"):
        cli.main(["render", "nudge", "fallback"])


def test_cli_env(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    monkeypatch.setenv("P2M_GATEWAY", "https://secret.example")
    monkeypatch.delenv("P2M_API_BASE", raising=False)
    assert cli.main(["env"]) == 0
    out = capsys.readouterr().out
    assert "secret" not in out
    assert "P2M_API_BASE           set (default)" in out

# SPDX-License-Identifier: Apache-2.0
"""The harness pin: one file (tests/harness.lock) names the harness release the tests run against, and these tests
tie the rest of the repository to it. CI installs that commit; the installed harness has the lock's version; it is
at or above every scaffold's `harness_min`; and the stubs under typings/ describe the installed harness (every
name in a stub exists there, with parameters a call written against the stub can use)."""

from __future__ import annotations

import ast
import dataclasses
import importlib
import importlib.metadata
import inspect
import json
import os
import re
from pathlib import Path
from types import ModuleType
from typing import Any, cast

import pytest

from prove2me_agent.runtime import release
from prove2me_agent.runtime import scaffold as SC

ROOT = Path(__file__).resolve().parents[2]
LOCK_FILE = ROOT / "tests" / "harness.lock"
LOCK: dict[str, str] = json.loads(LOCK_FILE.read_text())
STUBS = ROOT / "typings" / "aisathome_harness"
STUB_FILES = sorted(p.relative_to(STUBS).as_posix() for p in STUBS.rglob("*.pyi"))
POSITIONAL = (inspect.Parameter.POSITIONAL_ONLY, inspect.Parameter.POSITIONAL_OR_KEYWORD)
VARIADIC = (inspect.Parameter.VAR_POSITIONAL, inspect.Parameter.VAR_KEYWORD)


def harness() -> ModuleType:
    """The installed harness. Without one the test skips and says so, except in CI (P2M_HARNESS_REQUIRED=1), where
    the import error fails it."""
    if os.environ.get("P2M_HARNESS_REQUIRED") != "1":
        pytest.importorskip("aisathome_harness")
    return importlib.import_module("aisathome_harness")


# ----------------------------------------------------------------------------- the lock and what reads it


def test_the_lock_names_one_commit_and_its_version() -> None:
    assert set(LOCK) == {"repo", "subdirectory", "commit", "version"}
    assert re.fullmatch(r"[0-9a-f]{40}", LOCK["commit"])
    assert re.fullmatch(r"\d+\.\d+\.\d+", LOCK["version"])


def test_ci_installs_the_harness_the_lock_names() -> None:
    ci = (ROOT / ".github" / "workflows" / "ci.yml").read_text()
    assert "jq -er .commit tests/harness.lock" in ci
    assert f"git+https://github.com/{LOCK['repo']}@${{commit}}#subdirectory={LOCK['subdirectory']}" in ci
    # no second pin beside the lock: the harness's repository is never followed by a literal commit
    assert not re.search(rf"{re.escape(LOCK['repo'])}@[0-9a-f]{{7,40}}", ci)


def test_the_stubs_and_the_readme_name_the_versions_in_use() -> None:
    assert f"AIs@home harness ({LOCK['version']}, untyped)" in (STUBS / "__init__.pyi").read_text()
    assert f"(`aisathome_harness`, {release.harness_min()} or later)" in (ROOT / "README.md").read_text()


# ----------------------------------------------------------------------------- the installed harness


def test_the_installed_harness_is_the_locked_release() -> None:
    H = harness()
    assert H.__version__ == LOCK["version"], "install the harness tests/harness.lock names, or move the lock"
    try:
        url = importlib.metadata.distribution("aisathome-harness").read_text("direct_url.json")
    except importlib.metadata.PackageNotFoundError:
        url = None  # on the Python path, not installed: only the version can be compared
    vcs = cast("dict[str, Any]", json.loads(url)).get("vcs_info") if url else None
    if vcs:
        assert vcs["commit_id"] == LOCK["commit"]


@pytest.mark.parametrize("name", SC.SCAFFOLDS)
def test_the_installed_harness_is_at_or_above_every_scaffolds_floor(name: SC.ScaffoldName) -> None:
    have = release.version(harness().__version__)
    assert have >= release.version(SC.load(name).harness_min)
    assert have >= release.version(release.harness_min())
    # a floor above the tested release would be a claim no test backs
    assert release.version(LOCK["version"]) >= release.version(SC.load(name).harness_min)


# ----------------------------------------------------------------------------- the stubs against the harness


def stub_params(fn: ast.FunctionDef, bound: bool) -> tuple[list[tuple[str, bool, bool]], list[tuple[str, bool]]]:
    """A stub function's parameters: the positional ones, each (name, has a default, may be given by keyword), and
    the keyword-only ones, each (name, has a default). `bound` drops the first one (self, cls)."""
    a = fn.args
    pos = [*a.posonlyargs, *a.args]
    first_default = len(pos) - len(a.defaults)
    positional = [(p.arg, i >= first_default, i >= len(a.posonlyargs)) for i, p in enumerate(pos)]
    keyword = [(p.arg, d is not None) for p, d in zip(a.kwonlyargs, a.kw_defaults, strict=True)]
    return positional[1 if bound else 0 :], keyword


def signature_problems(fn: ast.FunctionDef, real: object, bound: bool) -> list[str]:
    """Why a call that the stub allows could fail against `real`; empty when none could."""
    positional, keyword = stub_params(fn, bound)
    params = list(inspect.signature(cast("Any", real)).parameters.values())[1 if bound else 0 :]
    var_pos = any(p.kind is inspect.Parameter.VAR_POSITIONAL for p in params)
    var_kw = any(p.kind is inspect.Parameter.VAR_KEYWORD for p in params)
    real_pos = [p for p in params if p.kind in POSITIONAL]
    by_name = {p.name: p for p in params if p.kind not in VARIADIC}
    out: list[str] = []
    for i, (name, has_default, by_keyword) in enumerate(positional):
        if i < len(real_pos):
            if real_pos[i].name != name:
                out.append(f"parameter {i} is `{real_pos[i].name}`, the stub says `{name}`")
            elif has_default and real_pos[i].default is inspect.Parameter.empty:
                out.append(f"`{name}` has no default")
            elif by_keyword and real_pos[i].kind is inspect.Parameter.POSITIONAL_ONLY:
                out.append(f"`{name}` is positional-only")
        elif not var_pos:
            out.append(f"no positional parameter {i} (`{name}`)")
    for name, has_default in keyword:
        if name not in by_name:
            if not var_kw:
                out.append(f"no parameter `{name}`")
        elif by_name[name].kind is inspect.Parameter.POSITIONAL_ONLY:
            out.append(f"`{name}` is positional-only")
        elif has_default and by_name[name].default is inspect.Parameter.empty:
            out.append(f"`{name}` has no default")
    # what the stub's own `*args` and `**kw` let a caller pass, the harness must take: by its own, or (for `**kw`
    # only) by parameters the stub does not name, which is how a stub shortens a long list of options
    named = {n for n, _, _ in positional} | {n for n, _ in keyword}
    unnamed = [p for p in by_name.values() if p.name not in named]
    if fn.args.vararg is not None and not var_pos:
        out.append("the stub takes `*args`, the harness does not")
    if fn.args.kwarg is not None and not var_kw and not any(p.kind is not POSITIONAL[0] for p in unnamed):
        out.append("the stub takes `**kw`, the harness takes no keyword it could carry")
    for p in unnamed:
        by_kw = fn.args.kwarg is not None and p.kind is not inspect.Parameter.POSITIONAL_ONLY
        by_pos = fn.args.vararg is not None and p.kind in POSITIONAL
        if p.default is inspect.Parameter.empty and not by_kw and not by_pos:
            out.append(f"`{p.name}` is required, the stub leaves it out")
    return out


def unwrap(member: object) -> tuple[object, bool]:
    """A class member as found in the class (`inspect.getattr_static`): the function to compare, and whether a
    call binds its first parameter."""
    if isinstance(member, staticmethod):
        return cast("staticmethod[..., object]", member).__func__, False
    if isinstance(member, classmethod):
        return cast("classmethod[Any, ..., object]", member).__func__, True
    return member, True


def decorators(fn: ast.FunctionDef) -> set[str]:
    return {ast.unparse(d) for d in fn.decorator_list}


def dataclass_fields(real: object) -> dict[str, dataclasses.Field[Any]]:
    """A dataclass's fields by name, in its order; none for any other class."""
    return {f.name: f for f in dataclasses.fields(cast("Any", real))} if dataclasses.is_dataclass(real) else {}


def required(f: dataclasses.Field[Any]) -> bool:
    return f.init and f.default is dataclasses.MISSING and f.default_factory is dataclasses.MISSING


def class_problems(node: ast.ClassDef, real: type) -> list[str]:
    out: list[str] = []
    fields = dataclass_fields(real)
    # a stub may spell a dataclass out as a plain class with its own __init__; the reverse is a mistake
    is_dataclass = "dataclass" in {ast.unparse(d).split("(")[0] for d in node.decorator_list}
    if is_dataclass and not fields:
        return ["the stub says a dataclass, the harness has none"]
    source = inspect.getsource(real)
    declared: list[str] = []
    for item in node.body:
        if isinstance(item, ast.AnnAssign) and isinstance(item.target, ast.Name):
            name = item.target.id
            if is_dataclass:
                declared.append(name)
                if name not in fields:
                    out.append(f"no field `{name}`")
                elif fields[name].kw_only or not fields[name].init:
                    out.append(f"field `{name}` is not a positional parameter of the constructor")
                elif item.value is not None and required(fields[name]):
                    out.append(f"field `{name}` has no default")
            elif not (
                name in fields
                or hasattr(real, name)
                or name in inspect.get_annotations(real)
                or re.search(rf"\bself\.{re.escape(name)}\b", source)
            ):
                out.append(f"no attribute `{name}`")
        elif isinstance(item, ast.FunctionDef):
            try:
                member = inspect.getattr_static(real, item.name)
            except AttributeError:
                out.append(f"no method `{item.name}`")
                continue
            if "property" in decorators(item):
                if not isinstance(member, property):
                    out.append(f"`{item.name}` is not a property")
                continue
            if isinstance(member, property):
                out.append(f"`{item.name}` is a property")
                continue
            if ("staticmethod" in decorators(item)) != isinstance(member, staticmethod):
                out.append(f"`{item.name}` is a static method on one side only")
                continue
            if ("classmethod" in decorators(item)) != isinstance(member, classmethod):
                out.append(f"`{item.name}` is a class method on one side only")
                continue
            fn, bound = unwrap(member)
            if not callable(fn):
                out.append(f"`{item.name}` is not callable")
                continue
            out += [f"{item.name}: {p}" for p in signature_problems(item, fn, bound)]
        elif isinstance(item, ast.Assign):
            # a value the stub gives a name (an enum's members)
            out += [f"no `{t.id}`" for t in item.targets if isinstance(t, ast.Name) and not hasattr(real, t.id)]
        elif not (isinstance(item, ast.Expr) and isinstance(item.value, ast.Constant) and item.value.value is ...):
            raise AssertionError(
                f"{node.name}, line {item.lineno}: a {type(item).__name__} is not compared; add its case"
            )
    if is_dataclass:
        # the fields are the constructor's positional parameters: the stub's are the harness's, in its order
        if declared != [n for n in fields if n in declared]:
            out.append(f"fields in another order: {[n for n in fields if n in declared]}")
        out += [
            f"field `{f.name}` is required, the stub leaves it out"
            for f in fields.values()
            if f.name not in declared and required(f)
        ]
        first_left_out = next((i for i, n in enumerate(fields) if n not in declared), len(fields))
        if any(n in declared for n in list(fields)[first_left_out:]):
            out.append(f"a field before the stub's last one is left out: `{list(fields)[first_left_out]}`")
    return out


def stub_problems(stub: Path, module: ModuleType) -> list[str]:
    """Every name the stub declares that the module lacks or shapes differently. A Protocol that only the stub has
    is its own name for a shape the harness takes (any object with those calls), so it is not compared."""
    out: list[str] = []
    for node in ast.parse(stub.read_text()).body:
        match node:
            case ast.AnnAssign(target=ast.Name(id=name)):
                if not hasattr(module, name):
                    out.append(f"no `{name}`")
            case ast.FunctionDef(name=name):
                real = getattr(module, name, None)
                if not inspect.isfunction(real):
                    out.append(f"no function `{name}`")
                else:
                    out += [f"{name}: {p}" for p in signature_problems(node, real, bound=False)]
            case ast.ClassDef(name=name):
                real = getattr(module, name, None)
                if real is None and "Protocol" in {ast.unparse(b) for b in node.bases}:
                    continue
                if not inspect.isclass(real):
                    out.append(f"no class `{name}`")
                else:
                    out += [f"{name}: {p}" for p in class_problems(node, real)]
            case ast.Import() | ast.ImportFrom():
                pass
            case _:
                raise AssertionError(
                    f"{stub.name}:{node.lineno}: a {type(node).__name__} is not compared; add its case"
                )
    return out


def test_every_stub_file_is_compared() -> None:
    assert "__init__.pyi" in STUB_FILES
    assert len(STUB_FILES) > 10


@pytest.mark.parametrize("stub", STUB_FILES)
def test_a_stub_describes_the_installed_harness(stub: str) -> None:
    harness()
    dotted = ".".join(["aisathome_harness", *Path(stub).with_suffix("").parts]).removesuffix(".__init__")
    assert stub_problems(STUBS / stub, importlib.import_module(dotted)) == []


def test_the_comparison_finds_a_changed_signature() -> None:
    """The comparison itself: a renamed, a missing, a newly required parameter and a missing name are each found."""

    def real(a: int, b: int, *, c: int) -> None: ...

    def problems(src: str) -> list[str]:
        fn = ast.parse(src).body[0]
        assert isinstance(fn, ast.FunctionDef)
        return signature_problems(fn, real, bound=False)

    assert problems("def real(a: int, b: int, *, c: int) -> None: ...") == []
    assert problems("def real(a: int, x: int, *, c: int) -> None: ...") == [
        "parameter 1 is `b`, the stub says `x`",
        "`b` is required, the stub leaves it out",
    ]
    assert problems("def real(a: int, b: int = 1, *, c: int) -> None: ...") == ["`b` has no default"]
    assert problems("def real(a: int, b: int, d: int, *, c: int) -> None: ...") == ["no positional parameter 2 (`d`)"]
    assert problems("def real(a: int, b: int) -> None: ...") == ["`c` is required, the stub leaves it out"]
    assert problems("def real(a: int, b: int, **kw: object) -> None: ...") == []
    assert problems("def real(a: int, b: int, *args: int, c: int) -> None: ...") == [
        "the stub takes `*args`, the harness does not"
    ]
    assert problems("def real(a: int, b: int, *, c: int, **kw: object) -> None: ...") == [
        "the stub takes `**kw`, the harness takes no keyword it could carry"
    ]

    def positional_only(a: int, /) -> None: ...

    fn = ast.parse("def positional_only(a: int) -> None: ...").body[0]
    assert isinstance(fn, ast.FunctionDef)
    assert signature_problems(fn, positional_only, bound=False) == ["`a` is positional-only"]


def test_the_comparison_finds_a_changed_class() -> None:
    """A class method that became an instance method, a keyword-only field and a missing enum member are found."""

    @dataclasses.dataclass
    class Real:
        a: int
        b: int = dataclasses.field(default=0, kw_only=True)
        ACTIVE = "active"

        def sized(self) -> None: ...

    def problems(body: str, dataclass: bool = False) -> list[str]:
        src = ("@dataclass\n" if dataclass else "") + "class Real:\n" + body
        node = ast.parse(src).body[0]
        assert isinstance(node, ast.ClassDef)
        return class_problems(node, Real)

    assert problems("    a: int\n", dataclass=True) == []
    assert problems("    a: int\n    b: int = 0\n", dataclass=True) == [
        "field `b` is not a positional parameter of the constructor"
    ]
    assert problems("    @classmethod\n    def sized(cls) -> None: ...\n") == [
        "`sized` is a class method on one side only"
    ]
    assert problems("    ACTIVE = 'active'\n    ENDED = 'ended'\n") == ["no `ENDED`"]

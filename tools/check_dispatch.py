# SPDX-License-Identifier: Apache-2.0
"""Finds dispatch on a value that falls back to a default instead of failing.

The bug this guards against: a function chose a scaffold's prompt texts with `if scaffold == "v2": ... elif ...` and a
default at the end, so every scaffold added later silently got the default. A choice by a closed set of values must
fail loudly on a value it does not know. Flagged:

  D1  an if/elif chain (or nested conditional expressions) of two or more string comparisons on the same value that
      ends in a fallback that does not raise: an `else`, or the statement after the chain
  D2  any string comparison with a fallback branch on a parameter annotated with a closed type of this code base: a
      `Literal[...]` alias or an `Enum` subclass defined in the files checked (`kind: Kind`, `rule: SubmissionsRule`)
  D3  `case _:` in a `match` whose body does not raise or call assert_never
  D4  `TABLE.get(key, default)` on an UPPER_CASE module constant (a dispatch table): index it with `TABLE[key]`

A single comparison on an ordinary string (`status == "Proved"`) is a test, not a dispatch, and is not flagged.

What to write instead: `match value:` with one `case` per member and `case _: assert_never(value)` (the type checker
then proves the match exhaustive), or a table indexed with `[]` whose keys a test compares with the type's members.

A line the check should accept says why, with `# dispatch: ok (<reason>)` on the flagged line.

Usage: python tools/check_dispatch.py [paths...]   (default: src tools; exit status 1 when something is flagged)
"""

from __future__ import annotations

import ast
import sys
from collections.abc import Iterator
from pathlib import Path

ALLOW = "# dispatch: ok"


def _is_str(node: ast.expr) -> bool:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return True
    return isinstance(node, ast.Tuple | ast.List | ast.Set) and bool(node.elts) and all(map(_is_str, node.elts))


def _string_compare(test: ast.expr) -> list[ast.expr]:
    """The subjects of `x == "a"`, `"a" == x`, `x != "a"` and `x in ("a", "b")` in a test (also inside and/or)."""
    if isinstance(test, ast.BoolOp):
        return [s for v in test.values for s in _string_compare(v)]
    if isinstance(test, ast.UnaryOp) and isinstance(test.op, ast.Not):
        return _string_compare(test.operand)
    if not (isinstance(test, ast.Compare) and len(test.ops) == 1):
        return []
    op, left, right = test.ops[0], test.left, test.comparators[0]
    if isinstance(op, ast.Eq | ast.NotEq):
        if _is_str(right) and not _is_str(left):
            return [left]
        if _is_str(left) and not _is_str(right):
            return [right]
    if isinstance(op, ast.In | ast.NotIn) and _is_str(right) and not _is_str(left):
        return [left]
    return []


def _fails(stmts: list[ast.stmt]) -> bool:
    """The branch raises or calls assert_never (possibly after other statements)."""
    for s in stmts:
        if isinstance(s, ast.Raise):
            return True
        if isinstance(s, ast.Expr | ast.Return) and isinstance(s.value, ast.Call):
            f = s.value.func
            name = f.id if isinstance(f, ast.Name) else f.attr if isinstance(f, ast.Attribute) else ""
            if name in ("assert_never", "exit") or name.endswith("Error"):
                return True
    return False


def _chain(node: ast.If) -> tuple[list[ast.expr], list[ast.stmt]]:
    tests, cur = [node.test], node
    while len(cur.orelse) == 1 and isinstance(cur.orelse[0], ast.If):
        cur = cur.orelse[0]
        tests.append(cur.test)
    return tests, cur.orelse


def _closed_types(trees: list[ast.Module]) -> set[str]:
    """Names of the `X = Literal[...]` aliases and `Enum` subclasses defined at the top of the files."""
    out: set[str] = set()
    for tree in trees:
        for s in tree.body:
            if isinstance(s, ast.Assign | ast.AnnAssign) and isinstance(s.value, ast.Subscript):
                v = s.value.value
                if (isinstance(v, ast.Name) and v.id == "Literal") or (
                    isinstance(v, ast.Attribute) and v.attr == "Literal"
                ):
                    targets = s.targets if isinstance(s, ast.Assign) else [s.target]
                    out |= {t.id for t in targets if isinstance(t, ast.Name)}
            elif type(s).__name__ == "TypeAlias":  # `type X = ...` (Python 3.12)
                name = getattr(s, "name", None)
                if isinstance(name, ast.Name):
                    out.add(name.id)
            elif isinstance(s, ast.ClassDef):
                bases = {
                    b.id if isinstance(b, ast.Name) else b.attr if isinstance(b, ast.Attribute) else "" for b in s.bases
                }
                if any(b.endswith("Enum") for b in bases):
                    out.add(s.name)
    return out


def _closed_params(tree: ast.Module, closed: set[str]) -> dict[int, set[str]]:
    """For every node inside a function: the names of that function's parameters annotated with a closed type."""
    scope: dict[int, set[str]] = {}
    for fn in ast.walk(tree):
        if not isinstance(fn, ast.FunctionDef | ast.AsyncFunctionDef):
            continue
        a = fn.args
        names = {
            p.arg
            for p in [*a.posonlyargs, *a.args, *a.kwonlyargs]
            if p.annotation is not None and _annotation_name(p.annotation) in closed
        }
        if names:
            for node in ast.walk(fn):
                scope.setdefault(id(node), set()).update(names)
    return scope


def _annotation_name(node: ast.expr) -> str:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):  # a string annotation
        try:
            node = ast.parse(node.value, mode="eval").body
        except SyntaxError:
            return ""
    return node.id if isinstance(node, ast.Name) else node.attr if isinstance(node, ast.Attribute) else ""


def _bodies(tree: ast.AST) -> Iterator[list[ast.stmt]]:
    for node in ast.walk(tree):
        for field in ("body", "orelse", "finalbody"):
            stmts = getattr(node, field, None)
            if isinstance(stmts, list) and stmts and isinstance(stmts[0], ast.stmt):
                yield stmts
        if isinstance(node, ast.Try):
            for h in node.handlers:
                yield h.body
        if isinstance(node, ast.Match):
            for c in node.cases:
                yield c.body


def _same(per_test: list[list[ast.expr]]) -> bool:
    """Two or more tests, every one of them a string comparison on one same value."""
    if len(per_test) < 2 or not all(per_test):
        return False
    common = {ast.dump(x) for x in per_test[0]}
    for subjects in per_test[1:]:
        common &= {ast.dump(x) for x in subjects}
    return bool(common)


def _closed(per_test: list[list[ast.expr]], params: set[str]) -> bool:
    return any(isinstance(x, ast.Name) and x.id in params for subjects in per_test for x in subjects)


def _exits(stmts: list[ast.stmt]) -> bool:
    return bool(stmts) and isinstance(stmts[-1], ast.Return | ast.Raise | ast.Continue | ast.Break)


def findings(tree: ast.Module, closed: set[str]) -> Iterator[tuple[int, str]]:
    scope = _closed_params(tree, closed)
    ifs = {id(n) for n in ast.walk(tree) if isinstance(n, ast.If)}
    elifs = {id(n.orelse[0]) for n in ast.walk(tree) if isinstance(n, ast.If) and len(n.orelse) == 1} & ifs
    for stmts in _bodies(tree):
        for i, s in enumerate(stmts):
            if not isinstance(s, ast.If) or id(s) in elifs:
                continue
            tests, fallback = _chain(s)
            per_test = [_string_compare(t) for t in tests]
            if not any(per_test):
                continue
            closed_param = _closed(per_test, scope.get(id(s), set()))
            if fallback:
                if _fails(fallback):
                    continue
                if _same(per_test):
                    yield s.lineno, "D1 a chain of string comparisons with a default `else`"
                elif closed_param:
                    yield s.lineno, "D2 a comparison on a closed-type parameter with a default `else`"
                continue
            after = stmts[i + 1 : i + 2]
            if not after or _fails(after):
                continue
            if _same(per_test):
                yield s.lineno, "D1 a chain of string comparisons that falls through to a default"
            elif closed_param and _exits(s.body):
                yield s.lineno, "D2 a comparison on a closed-type parameter that falls through to a default"
    inner = {id(n.orelse) for n in ast.walk(tree) if isinstance(n, ast.IfExp) and isinstance(n.orelse, ast.IfExp)}
    for node in ast.walk(tree):
        if isinstance(node, ast.IfExp) and id(node) not in inner:
            exps, cur = [node], node
            while isinstance(cur.orelse, ast.IfExp):
                cur = cur.orelse
                exps.append(cur)
            per_test = [_string_compare(e.test) for e in exps]
            if _same(per_test):
                yield (
                    node.lineno,
                    "D1 nested conditional expressions on string comparisons (the last `else` is a default)",
                )
            elif _closed(per_test, scope.get(id(node), set())):
                yield (
                    node.lineno,
                    "D2 a conditional expression on a closed-type parameter (the `else` value is a default)",
                )
        elif isinstance(node, ast.Match):
            for c in node.cases:
                if isinstance(c.pattern, ast.MatchAs) and c.pattern.pattern is None and not _fails(c.body):
                    yield c.pattern.lineno, "D3 `case _:` that does not raise or call assert_never"
        elif (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == "get"
            and isinstance(node.func.value, ast.Name)
            and node.func.value.id.isupper()
            and len(node.args) == 2
        ):
            yield node.lineno, f"D4 {node.func.value.id}.get(key, default) on a dispatch table: index it with []"


def main(argv: list[str]) -> int:
    roots = [Path(a) for a in argv] or [Path("src"), Path("tools")]
    files = sorted(p for r in roots for p in ([r] if r.is_file() else r.rglob("*.py")))
    sources = {f: f.read_text(encoding="utf-8") for f in files}
    trees = {f: ast.parse(src, str(f)) for f, src in sources.items()}
    closed = _closed_types(list(trees.values()))
    bad = 0
    for f in files:
        lines = sources[f].splitlines()
        for lineno, msg in sorted(set(findings(trees[f], closed))):
            if ALLOW in lines[lineno - 1]:
                continue
            print(f"{f}:{lineno}: {msg}")
            bad += 1
    if bad:
        print(f"{bad} finding(s); see the docstring of tools/check_dispatch.py and CONTRIBUTING.md", file=sys.stderr)
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

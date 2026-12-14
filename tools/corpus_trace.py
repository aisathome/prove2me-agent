# SPDX-License-Identifier: Apache-2.0
"""A pytest plugin for `tools/corpus.py build`: records which parts of the selection's recordings the tests read.

Every JSON file the package loads from under P2M_CORPUS is handed out as dicts and lists that note each key and
index read, and each dict or list whose size or full set of keys was taken. At the end the notes go to
P2M_TRACE_OUT (a pickle of {"read": set of paths, "whole": set of paths}; a path is (file, key, key, ...)).
"""

# The dict and list below stand in for any JSON value the package loads, so their methods take and return whatever
# dict's and list's do: the checks on unknown and missing types are off for this file. Every other strict rule holds.
# pyright: reportUnknownVariableType=false, reportUnknownArgumentType=false, reportUnknownMemberType=false
# pyright: reportUnknownParameterType=false, reportMissingParameterType=false, reportMissingTypeArgument=false
# pyright: reportPrivateUsage=false

from __future__ import annotations

import importlib
import os
import pickle
import pkgutil
from pathlib import Path

READ: set[tuple] = set()
WHOLE: set[tuple] = set()


class _Dict(dict):
    __slots__ = ("_p",)

    def _note(self, k):
        p = getattr(self, "_p", None)
        if p is not None:
            READ.add((*p, k))

    def _whole(self):
        p = getattr(self, "_p", None)
        if p is not None:
            WHOLE.add(p)

    def __getitem__(self, k):
        v = dict.__getitem__(self, k)
        self._note(k)
        return v

    def get(self, k, default=None):
        return self[k] if dict.__contains__(self, k) else default

    def setdefault(self, k, default=None):
        return self[k] if dict.__contains__(self, k) else dict.setdefault(self, k, default)

    def pop(self, k, *default):
        if dict.__contains__(self, k):
            self._note(k)
        return dict.pop(self, k, *default)

    def __contains__(self, k):
        found = dict.__contains__(self, k)
        if found:
            self._note(k)
        return found

    def __iter__(self):
        self._whole()
        return dict.__iter__(self)

    def __len__(self):
        self._whole()
        return dict.__len__(self)

    def keys(self):
        self._whole()
        return dict.keys(self)

    def items(self):
        self._whole()
        for k in dict.keys(self):
            self._note(k)
        return dict.items(self)

    def values(self):  # pyright: ignore[reportIncompatibleMethodOverride] - a list, so that every value is noted as read
        return [v for _, v in self.items()]

    def __eq__(self, other):
        self.items()
        return dict.__eq__(self, other)

    def __ne__(self, other):
        return not self == other

    __hash__ = None  # unhashable, as dict and list are


class _List(list):
    __slots__ = ("_p",)

    def _all(self):
        p = getattr(self, "_p", None)
        if p is not None:
            WHOLE.add(p)
            READ.update((*p, i) for i in range(list.__len__(self)))

    def __getitem__(self, i):
        v = list.__getitem__(self, i)
        p = getattr(self, "_p", None)
        if p is not None:
            n = list.__len__(self)
            idx = range(*i.indices(n)) if isinstance(i, slice) else [i % n if n else i]
            READ.update((*p, j) for j in idx)
        return v

    def __iter__(self):
        self._all()
        return list.__iter__(self)

    def __len__(self):
        p = getattr(self, "_p", None)
        if p is not None:
            WHOLE.add(p)
        return list.__len__(self)

    def __contains__(self, x):
        self._all()
        return list.__contains__(self, x)

    def __eq__(self, other):
        self._all()
        return list.__eq__(self, other)

    def __ne__(self, other):
        return not self == other

    __hash__ = None  # unhashable, as dict and list are


def wrap(o, p: tuple):
    if isinstance(o, dict):
        d = _Dict((k, wrap(v, (*p, k))) for k, v in o.items())
        d._p = p
        return d
    if isinstance(o, list):
        lst = _List(wrap(v, (*p, i)) for i, v in enumerate(o))
        lst._p = p
        return lst
    return o


def pytest_configure(config):
    root = Path(os.environ["P2M_CORPUS"]).resolve()
    import prove2me_agent.selection as sel
    from prove2me_agent.selection import store

    plain = store.read_json

    def traced(path, default=None):
        path = Path(path)
        o = plain(path, default)
        try:
            rel = path.resolve().relative_to(root)
        except ValueError:
            return o
        return wrap(o, (rel.as_posix(),)) if path.exists() else o

    store.read_json = traced
    for m in pkgutil.iter_modules(sel.__path__):
        mod = importlib.import_module(f"prove2me_agent.selection.{m.name}")
        if getattr(mod, "read_json", None) is plain:
            mod.read_json = traced  # pyright: ignore[reportAttributeAccessIssue] - the module's own name for it


def pytest_unconfigure(config):
    with open(os.environ["P2M_TRACE_OUT"], "wb") as f:
        pickle.dump({"read": READ, "whole": WHOLE}, f)

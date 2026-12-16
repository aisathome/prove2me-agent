# SPDX-License-Identifier: Apache-2.0
"""The message templates: every text a model reads is a file under `data/prompts/`, pinned by a scaffold.

A scaffold's `texts` names each text it sends and pins it to a file and that file's sha256 (`data/prompts/README.md`
says how to change one). A message whose text is one file is named by its kind (`first-edit` is `first-edit.md`);
the first prompt and the fix message are composed from parts, named `prompt/<part>` and `fix/<part>`. A later
scaffold that changes a text points its name at a sibling file, `<name>.vN.md`.

`load` reads a scaffold's texts and raises when a file is missing or its sha256 differs from the pin, so a text no
scaffold pinned never reaches a model. `Texts.text(name)` raises for a name the scaffold does not pin; there is no
fallback text. `fill(template, **values)` is `str.format` that raises unless the values name exactly the template's
fields, so a missing value never renders as an empty string and a stray one is never silently dropped.
"""

from __future__ import annotations

import hashlib
import re
import string
from collections.abc import Mapping
from dataclasses import dataclass
from importlib import resources
from typing import Literal, get_args

MessageKind = Literal[
    "prompt",
    "first-edit",
    "resume",
    "loop",
    "fix",
    "progress-nudge",
    "outline-first-edit",
    "plan-nudge",
    "drop-switch",
    "reread-nudge",
    "write-again",
    "churn-nudge",
    "go-on",
    "stray-nudge",
]
MESSAGE_KINDS: tuple[MessageKind, ...] = get_args(MessageKind)
# the kinds a scaffold declares only when it sends them (v24's stray-action message): v22 and v23 never do
OPTIONAL_KINDS: frozenset[MessageKind] = frozenset(("stray-nudge",))


class TemplateError(ValueError):
    """A template file is missing, changed or malformed, a name is not pinned, or a fill does not match its fields."""


@dataclass(frozen=True, kw_only=True)
class Texts:
    """A scaffold's texts by name, each as its file held without the final newline."""

    scaffold: str
    by_name: Mapping[str, str]

    def text(self, name: str) -> str:
        """The text `name`; raises TemplateError when the scaffold does not pin it."""
        try:
            return self.by_name[name]
        except KeyError:
            raise TemplateError(f"scaffold {self.scaffold} pins no text {name}") from None

    def render(self, name: str, **values: str | int) -> str:
        """The text `name`, filled."""
        return fill(self.text(name), **values)


def read(file: str) -> bytes:
    """The bytes of `data/prompts/<file>`; raises TemplateError when there is no such file."""
    f = resources.files("prove2me_agent.runtime").joinpath("data", "prompts", *file.split("/"))
    try:
        return f.read_bytes()
    except FileNotFoundError:
        raise TemplateError(f"no template file data/prompts/{file}") from None


def sha256(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def load(scaffold: str, pins: Mapping[str, Mapping[str, str]]) -> Texts:
    """The texts `pins` names (name -> {"file", "sha256"}), read and checked. Raises TemplateError when a file is not
    `<name>.md` or `<name>.vN.md`, is missing, has another sha256 than its pin, does not end with a newline (an editor
    that dropped it would change the text) or has a field that is not a plain name."""
    out: dict[str, str] = {}
    for name, pin in pins.items():
        file = pin["file"]
        if not re.fullmatch(re.escape(name) + r"(\.v[0-9]+)?\.md", file):
            raise TemplateError(f"scaffold {scaffold}: text {name} must be {name}.md or {name}.vN.md, not {file}")
        raw = read(file)
        if (got := sha256(raw)) != pin["sha256"]:
            raise TemplateError(
                f"scaffold {scaffold}: data/prompts/{file} has sha256 {got}, the scaffold pins {pin['sha256']}. A "
                f"shipped scaffold's texts do not change: a new text is a sibling file in a new scaffold "
                f"(data/prompts/README.md)"
            )
        body = raw.decode("utf-8")
        if not body.endswith("\n"):
            raise TemplateError(f"data/prompts/{file} must end with one newline after the text")
        fields(body[:-1])
        out[name] = body[:-1]
    return Texts(scaffold=scaffold, by_name=out)


def fields(template: str) -> frozenset[str]:
    """The names of a template's `{fields}`."""
    out: set[str] = set()
    for _, name, spec, conv in string.Formatter().parse(template):
        if name is None:
            continue
        if not name.isidentifier() or spec or conv:
            raise TemplateError(f"template field {{{name}}} must be a plain name")
        out.add(name)
    return frozenset(out)


def fill(template: str, **values: str | int) -> str:
    """`template.format(**values)`; raises TemplateError unless `values` names exactly the template's fields."""
    want = fields(template)
    missing, extra = want - values.keys(), values.keys() - want
    if missing or extra:
        raise TemplateError(f"template fields {sorted(want)}: missing {sorted(missing)}, unexpected {sorted(extra)}")
    return template.format(**values)

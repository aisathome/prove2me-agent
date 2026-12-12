# SPDX-License-Identifier: Apache-2.0
"""The message templates: every text a model reads is a file under `data/prompts/`, named by its template id.

A template id is `p2m/<kind>/<version>`: the kind of message (the first prompt, the first-edit nudge, the fix message,
...) and the version of its text. The ids are the ones the research runtime records for the same texts, so a session
log can be compared across the two. A message whose text is one file lives at `data/prompts/<id>.md`; the first
prompt and the fix message are composed from the parts in `data/prompts/<id>/`.

`text(path)` reads a file and raises when it is missing; there is no fallback text. `fill(template, **values)` is
`str.format` that raises unless the values name exactly the template's fields, so a missing value never renders as
an empty string and a stray one is never silently dropped.
"""

from __future__ import annotations

import functools
import string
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
]
MESSAGE_KINDS: tuple[MessageKind, ...] = get_args(MessageKind)

# The template id this package renders for each kind. A scaffold must name exactly these (scaffold.load checks it):
# another version of a text is a new id, its own files and code, never a silent stand-in.
TEMPLATES: dict[MessageKind, str] = {
    "prompt": "p2m/prompt/v21",
    "first-edit": "p2m/first-edit/v3",
    "resume": "p2m/resume/v3",
    "loop": "p2m/loop/v1",
    "fix": "p2m/fix/v3",
    "progress-nudge": "p2m/progress-nudge/v4",
    "outline-first-edit": "p2m/outline-first-edit/v7",
    "plan-nudge": "p2m/plan-nudge/v7",
    "drop-switch": "p2m/drop-switch/v13",
    "reread-nudge": "p2m/reread-nudge/v15",
    "write-again": "p2m/write-again/v21",
    "churn-nudge": "p2m/churn-nudge/v21",
    "go-on": "p2m/go-on/v21",
}


class TemplateError(ValueError):
    """A template file is missing or malformed, or a fill does not match its fields."""


@functools.cache
def text(path: str) -> str:
    """The template at `data/prompts/<path>.md`, without the file's final newline. Raises TemplateError when the file
    is missing or does not end with a newline (an editor that dropped it would change the text)."""
    *folders, name = path.split("/")
    f = resources.files("prove2me_agent.runtime").joinpath("data", "prompts", *folders, name + ".md")
    try:
        raw = f.read_text(encoding="utf-8")
    except FileNotFoundError:
        raise TemplateError(f"no template file data/prompts/{path}.md") from None
    if not raw.endswith("\n"):
        raise TemplateError(f"data/prompts/{path}.md must end with one newline after the text")
    return raw[:-1]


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


def render(path: str, **values: str | int) -> str:
    """The template at `path`, filled."""
    return fill(text(path), **values)

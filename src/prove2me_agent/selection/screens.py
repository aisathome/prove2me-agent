# SPDX-License-Identifier: Apache-2.0
"""The static screens: what rules a scanned theorem out from its list data alone, before any lookup, and the
pre-rank that orders the pool. Every rule and its reason is in RULES.md ("Static screens"); the reason strings here
are the ones the selection records count.
"""

from __future__ import annotations

import datetime as dt
import re
from collections.abc import Collection
from functools import lru_cache

from prove2me_agent.common import pii

from . import lean
from .shapes import Row, or_list

MAX_STMT = 600  # characters of the statement proper
MAX_DIRECT_DEFS = 2  # definition modules the preamble imports directly
MIN_AGE_DAYS = 2  # a theorem younger than this is left for the next trial's window

RESEARCH_WORDS = re.compile(
    r"(?i)\b(conjecture|open problem|erd[oő]s|riemann|goldbach|collatz|twin prime|"
    r"sidorenko|falconer|hadwiger|challenge|millennium|navier|hodge|langlands|"
    r"fermat'?s last)\b"
)
COMPUTATIONAL_WORDS = re.compile(r"(?i)\b(verified|certificates?|table|lookup|computation(al)?|decide|openai math)\b")
FAMOUS = re.compile(
    r"(?i)\b(conjectur\w*|open (problem|question|target|case)|is (still )?open|remains open|not (even )?known|"
    r"unknown whether|no (elementary )?proof is known|millennium|riemann|goldbach|collatz|twin primes?|"
    r"p\s*(vs\.?|versus|≠|!=)\s*np|np[- ]complete\w*|pspace[- ]hard|exptime|classification of (the )?finite simple|"
    r"cfsg|fermat|hilbert'?s|kakeya|transcenden\w*|irrationality|navier|speed ?run|baker'?s method|"
    r"linear forms in logarithms|exhaustive|enumeration|amenab\w*|faithful\w*|homology sphere|rokhlin|"
    r"inverse galois|question \d|problem \d+ of|erd[oő]s|ramsey number|sums? of three cubes|lonely runner|"
    r"hadamard conjecture|union[- ]closed|sunflower|cap set|sensitivity|mordell|weil|skolem|mahler|ramsey|"
    r"catalan'?s|mih[aă]ilescu|birch|swinnerton|bsd|bertrand'?s postulate|prime gaps?|primes? in (short )?intervals?)\b"
)
CHALLENGE_NS = re.compile(
    r"^(Prove2me|PvsNP|CookPvsNP|FCP\b|IntMul|ThreeSumFuture|SubsetSum|EndStatement|"
    r"BigOSpeedrun|Conway99|Erdos|EmlComplexity|DeBruijnNewman|BurauFaithful|InverseGalois|"
    r"HomologySpheres|IntervalExchange|Garban|Leopoldt|WangZahl|ArithmeticKakeya|OAI\.PiExponent|"
    r"BSD\b|Ramsey\d|RamareSaouter|EvasivePatterns)"
)
TEST_THEOREM = re.compile(r"(?i)\b(test compilation|test theorem|sanity check|smoke test)\b")


def words(text: str) -> str:
    """Lower-case words, camelCase, dots, underscores, hyphens and punctuation split (` big conjecture `)."""
    t = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", text or "")
    t = re.sub(r"([A-Z]+)([A-Z][a-z])", r"\1 \2", t)
    return " " + re.sub(r"[^0-9a-zà-ÿ*]+", " ", t.lower()).strip() + " "


def statement_text(r: Row) -> str:
    """Name, title, tags and informal statement, as written and split into words."""
    t = " ".join(
        str(x)
        for x in (
            r.get("theorem_name"),
            r.get("theorem_title"),
            " ".join(or_list(r.get("tags"))),
            r.get("natural_language_statement"),
        )
    )
    return t + " " + words(t)


def closed_statement(r: Row) -> bool:
    """`theorem name : P` with no binder and no quantifier: a claim about fixed objects only."""
    st = re.sub(r"/--.*?-/", "", r.get("formal_statement") or "", flags=re.S)
    m = re.search(r"\b(theorem|lemma)\s+\S+\s*(.*?):=", st, flags=re.S)
    if not m:
        return False
    head = m.group(2).strip()
    return head.startswith(":") and not re.search(r"[∀∃λ]|fun\b|\bforall\b|\bexists\b", head)


def _age_days(created_at: str, asof: dt.datetime) -> float:
    return (asof - dt.datetime.fromisoformat(created_at[:19])).total_seconds() / 86400


def list_screen(r: Row, rev: str, asof: dt.datetime, own_accounts: frozenset[str]) -> str | None:
    """The first rule a scanned row breaks by its list data and statement text, or None."""
    if r.get("status") != "Open":
        return "not open"
    if r.get("deprecated_at"):
        return "deprecated"
    if r.get("visibility", "public") != "public":
        return "not public"
    if r.get("mathlib_rev") != rev:
        return "other environment"
    if _age_days(r["created_at"], asof) < MIN_AGE_DAYS:
        return f"open < {MIN_AGE_DAYS} days"
    if (r.get("created_by_username") or "") in own_accounts:
        return "created by our account"
    imps = lean.imports(r.get("preamble") or "")
    if any(m.startswith("Theorems.") for m in imps):
        return "preamble imports a platform theorem"
    if sum(m.startswith("Definitions.") for m in imps) > MAX_DIRECT_DEFS:
        return f"more than {MAX_DIRECT_DEFS} definition modules"
    core = lean.statement_core(r.get("formal_statement") or "")
    if "sorry" in core:
        return "sorry inside the statement"
    text = lean.strip_comments((r.get("preamble") or "") + "\n" + (r.get("formal_statement") or ""))
    if lean.OPAQUE_RE.search(text):
        return "statement text declares opaque/axiom"
    if len(core) > MAX_STMT:
        return f"statement over {MAX_STMT} characters"
    return None


def content_screen(r: Row, excluded: Collection[str]) -> str | None:
    """The first content rule a row breaks (after `list_screen`), or None. `excluded`: theorem ids out for good."""
    if r["theorem_id"] in excluded:
        return "chosen in an earlier trial"
    t = statement_text(r)
    if RESEARCH_WORDS.search(t):
        return "research-level word"
    if COMPUTATIONAL_WORDS.search(t):
        return "computational certificate"
    texts = (r.get("preamble") or "", r.get("formal_statement") or "", r.get("natural_language_statement") or "")
    if any(pii.hits(x) for x in texts):
        return "personal-data filter (statement)"
    name, title = r["theorem_name"], r.get("theorem_title") or ""
    nl = r.get("natural_language_statement") or ""
    if CHALLENGE_NS.match(name):
        return "challenge or famous-problem namespace"
    if TEST_THEOREM.search(nl + " " + title) or name == "solution":
        return "platform test theorem"
    if FAMOUS.search(" ".join((name.replace("_", " "), title, nl[:1500]))):
        return "named conjecture, open problem or famous theorem"
    if closed_statement(r):
        return "closed statement about fixed objects (no binders)"
    return None


def screen(r: Row, rev: str, asof: dt.datetime, excluded: Collection[str], own_accounts: frozenset[str]) -> str | None:
    return list_screen(r, rev, asof, own_accounts) or content_screen(r, excluded)


# ----------------------------------------------------------------------------- the pre-rank (lower first)

_HEADER_LINE = re.compile(
    r"^\s*(namespace|section|end|open|universe|universes|set_option|variable|attribute|"
    r"noncomputable\s+section|local\s+notation|notation|scoped)\b.*$",
    re.M,
)
_DECL_HEAD = re.compile(r"\b(?:theorem|lemma)\s+(\S+)")
_OPEN_B, _CLOSE_B = "([{⦃⟨", ")]}⦄⟩"
_PROP_HINT = re.compile(
    r"[≤<≥>=≠∈∉⊆⊂∀∃↔¬]|\b(Is[A-Z]\w*|Has[A-Z]\w*|Continuous\w*|Measurable\w*|Integrable\w*|"
    r"Differentiable\w*|Tendsto|Nonempty|Finite|Countable)\b"
)
PORT = re.compile(r"(?i)(github\.com/\S+\.lean|exact upstream theorem|existing proof from|upstream (lean|proof))")
_ANALYSIS = re.compile(
    r"∫|∑'|\bderiv|HasDerivAt|Differentiable|Tendsto|\bFilter\b|𝓝|atTop|MeasureTheory|volume|"
    r"Measure\b|Integrable|ℝ≥0∞|ENNReal|EReal|\btsum\b|ProbabilityTheory|ContinuousOn|limsup|liminf|"
    r"⨆|⨅|sSup|sInf|Real\.log|Real\.exp|\bexp\b|\blog\b|Complex|ℂ|InnerProductSpace|Topolog"
)
_FINITE = re.compile(
    r"\bFin\b|Finset|\bList\b|ℕ|ℤ|\bNat\b|\bInt\b|ZMod|Matrix|Polynomial|\.card|Fintype|Multiset|"
    r"SimpleGraph|Equiv\.Perm|\bBool\b"
)
TEXTBOOK = re.compile(
    r"(?i)\b(textbook|exercise|chapter|standard|well[- ]known|classical|elementary|port(ed)? from|"
    r"upstream|mathlib)\b"
)


@lru_cache(maxsize=65536)
def body(formal: str) -> str:
    """The statement after the theorem's name: no comments, header lines or `:= by sorry`, whitespace collapsed."""
    t = _HEADER_LINE.sub("", lean.strip_comments(formal or ""))
    m = _DECL_HEAD.search(t)
    if m:
        t = t[m.end() :]
    t = re.sub(r":=\s*(by\s+)?sorry\s*$", "", t.strip())
    return re.sub(r"\s+", " ", t).strip()


def _binder_groups(b: str) -> list[str]:
    groups: list[str] = []
    depth, start, i = 0, None, 0
    while i < len(b):
        ch = b[i]
        if ch in _OPEN_B:
            if depth == 0:
                start = i
            depth += 1
        elif ch in _CLOSE_B:
            depth = max(0, depth - 1)
            if depth == 0 and start is not None:
                groups.append(b[start : i + 1])
                start = None
        elif ch == ":" and depth == 0 and not b.startswith(":=", i):
            return groups
        i += 1
    return groups


def _hypothesis(group: str) -> bool:
    if group[0] not in "(⦃{":
        return False
    names, _, typ = group[1:-1].partition(":")
    return bool(re.match(r"\s*[hH]", names)) or bool(_PROP_HINT.search(typ))


def prerank(r: Row) -> float:
    """Lower is looked at first: definition modules imported, analysis markers, finite markers, a textbook or port
    flavour, statement length and hypotheses. A weak signal; the creator's yield orders the lookups first."""
    b = body(r.get("formal_statement") or "")
    text = (r.get("preamble") or "") + "\n" + b
    mods = sum(1 for m in lean.imports(r.get("preamble") or "") if m.startswith("Definitions."))
    nl = (r.get("natural_language_statement") or "") + " " + (r.get("theorem_title") or "")
    port = bool(PORT.search((r.get("natural_language_statement") or "") + " " + (r.get("source") or "")))
    hyps = sum(_hypothesis(g) for g in _binder_groups(b))
    return round(
        2.0 * mods
        + 1.5 * min(3, len(_ANALYSIS.findall(text)))
        - 1.0 * bool(_FINITE.search(text))
        - 1.0 * (port or bool(TEXTBOOK.search(nl)))
        + 0.004 * len(b)
        + 0.3 * hyps,
        3,
    )

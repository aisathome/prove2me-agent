# SPDX-License-Identifier: Apache-2.0
"""What the AIs@home gateway would take for personal data in a text, so a selection never sends such a text to a
reader or puts it in a plan, and a task whose prompt or definitions hold such a text is not run (the gateway routes a
request that looks like it holds personal data only to trusted nodes, and the runners have none: every later request
of that session would be refused too, as the text stays in it).

It flags:
- an e-mail address;
- in a run of 11-19 digits (single spaces or hyphens allowed between digits) that is not an operand in arithmetic
  (one side of a fraction whose other side has 10 or more digits, either side of a decimal point, a negative number),
  any run of consecutive digit groups that is laid out as a card is printed and is a card number (13-19 digits,
  Luhn, not starting with 1 unless 15 digits long), or is 11 digits (one group, or 6+5) and a valid Norwegian
  national identity number; all-zero runs are skipped;
- an IBAN that passes the mod-97 check.

The gateway's `\\b` and `\\d` are ASCII, hence re.ASCII. Hits are reported as a kind and a masked prefix, never the
full number.
"""

from __future__ import annotations

import re
from functools import lru_cache

EMAIL = re.compile(r"\b[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}\b", re.ASCII)
DIGITS = re.compile(r"\b\d(?:[ \-]?\d){10,18}\b", re.ASCII)
IBAN = re.compile(r"\b[A-Z]{2}\d{2}(?: ?[A-Z0-9]{4}){2,7}(?: ?[A-Z0-9]{1,4})?\b", re.ASCII)
FRACTION_OPERAND = 10  # gateway fractionOperand
# the gateway's refusal of a request it routes to trusted nodes only (a session's error events carry it)
REFUSAL = "requests that look like they contain personal data go only to trusted nodes"


def _dig(c: str) -> bool:
    return "0" <= c <= "9"


def luhn(d: str) -> bool:
    s, alt = 0, False
    for c in reversed(d):
        n = int(c)
        if alt:
            n *= 2
            if n > 9:
                n -= 9
        s, alt = s + n, not alt
    return s % 10 == 0


def fodselsnummer(d: str) -> bool:
    """A Norwegian national identity number: a birth date (day +40 for a D-number; month +40 for an
    H-number, +80 for a synthetic test number) and the two mod-11 control digits."""
    n = [int(c) for c in d]
    day, month = n[0] * 10 + n[1], n[2] * 10 + n[3]
    if day > 40:
        day -= 40
    if month > 80:
        month -= 80
    elif month > 40:
        month -= 40
    if not (1 <= day <= 31 and 1 <= month <= 12):
        return False

    def ctrl(w: list[int]) -> int:
        c = 11 - sum(a * b for a, b in zip(w, n, strict=False)) % 11
        return 0 if c == 11 else c

    k1 = ctrl([3, 7, 6, 1, 8, 9, 4, 5, 2])
    k2 = ctrl([5, 4, 3, 2, 7, 6, 5, 4, 3, 2])
    return k1 != 10 and k2 != 10 and k1 == n[9] and k2 == n[10]


def iban(s: str) -> bool:
    if not 15 <= len(s) <= 34:
        return False
    mod = 0
    for c in s[4:] + s[:4]:
        if _dig(c):
            mod = (mod * 10 + int(c)) % 97
        elif "A" <= c <= "Z":
            mod = (mod * 100 + ord(c) - ord("A") + 10) % 97
        else:
            return False
    return mod == 1


def in_arithmetic(s: str, i: int, j: int) -> bool:
    """s[i:j], a run of digits, is an operand: one side of a fraction whose other side is a long number
    too (spaces allowed around the bar), inside a decimal, or a negative number (gateway inArithmetic)."""

    def digits(t: str) -> int:
        n = 0
        while n < len(t) and _dig(t[n]):
            n += 1
        return n

    before, after = s[:i].rstrip(" "), s[j:].lstrip(" ")
    if before.endswith("/"):
        b = before[:-1].rstrip(" ")
        k = len(b)
        while k > 0 and _dig(b[k - 1]):
            k -= 1
        if len(b) - k >= FRACTION_OPERAND:
            return True
    if after.startswith("/") and digits(after[1:].lstrip(" ")) >= FRACTION_OPERAND:
        return True
    if i > 1 and s[i - 1] == "." and _dig(s[i - 2]):
        return True
    if j + 1 < len(s) and s[j] == "." and _dig(s[j + 1]):
        return True
    return bool(i > 0 and s[i - 1] == "-" and (i == 1 or not _dig(s[i - 2])))


def card_layout(g: list[str]) -> bool:
    if len(g) == 1:
        return True
    if len(g[0]) != 4:
        return False
    if len(g) == 3 and len(g[1]) == 6 and len(g[2]) in (4, 5):
        return True
    return all(len(x) == 4 for x in g[1:-1]) and len(g[-1]) <= 4


def card_number(d: str) -> bool:
    return 13 <= len(d) <= 19 and luhn(d) and (d[0] != "1" or len(d) == 15)


def id_in(groups: list[str]) -> tuple[str, str] | None:
    """(kind, digits) of the first card or identity number in a run of digit groups (gateway idIn)."""
    for i in range(len(groups)):
        for j in range(i + 1, len(groups) + 1):
            g = groups[i:j]
            d = "".join(g)
            if d.strip("0") == "":
                continue
            if card_layout(g) and card_number(d):
                return "luhn", d
            if len(d) == 11 and (len(g) == 1 or (len(g) == 2 and len(g[0]) == 6)) and fodselsnummer(d):
                return "fodselsnummer", d
    return None


def hits(text: str) -> list[dict[str, str]]:
    """What in `text` the gateway would take for personal data (masked). The gateway stops at the first
    hit; this lists every one (each digit run at most once)."""
    out: list[dict[str, str]] = []
    for m in EMAIL.finditer(text):
        out.append({"kind": "email", "masked": "…@" + m.group(0).split("@", 1)[1]})
    for m in DIGITS.finditer(text):
        if in_arithmetic(text, m.start(), m.end()):
            continue
        k = id_in([g for g in re.split(r"[ \-]", m.group(0)) if g])
        if k:
            kind, d = k
            out.append({"kind": kind, "masked": f"{d[:4]}…({len(d)} digits)" if kind == "luhn" else d[:3] + "…"})
    for m in IBAN.finditer(text):
        if iban(m.group(0).replace(" ", "")):
            out.append({"kind": "iban", "masked": m.group(0)[:6] + "…"})
    return out


@lru_cache(maxsize=65536)
def has_pii(text: str) -> bool:
    return bool(hits(text))

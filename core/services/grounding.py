"""Keep AI memory from being shown as researched fact.

The Copilot and the interview kit have no web lookup. The only source they
are given is the text in the prompt (mainly the job post saved on the job).
These helpers check AI output against that text:

- quoted_claims: keeps a claim only when its quote appears word for word in
  the source (the same rule the contact finder uses for names).
- unsourced_specifics: pay figures, percentages, large numbers and tech
  names in an answer that the source doesn't contain, so the page can say
  they come from general AI knowledge.
"""
from __future__ import annotations

import re
from typing import Any, Iterable

from core.services.contacts.drafts import TECH_RE

MIN_QUOTE_CHARS = 8

# Money (₹12 LPA, $120k, 15 lakh), percentages, and numbers with 3+ digits
# (headcount, founding year). One-digit list markers like "1." are left alone.
_SPECIFIC_RE = re.compile(
    r"(?:[₹$€£]\s?\d[\d,.]*\s?(?:k|m|lpa|lakhs?|crores?|cr)?\b)"
    r"|(?:\b\d[\d,.]*\s?(?:k|lpa|lakhs?|crores?|cr|%))(?=\W|$)"
    r"|(?:\b\d{1,3}(?:,\d{3})+\b|\b\d{3,}\b)",
    re.IGNORECASE,
)


def norm(s: str) -> str:
    """Lowercase, straighten quotes, collapse whitespace."""
    s = (s or "").replace("\u2019", "'").replace("\u2018", "'").replace("\u201c", '"').replace("\u201d", '"')
    return re.sub(r"\s+", " ", s).strip().lower()


def quoted_in(quote: str, source: str) -> bool:
    q = norm(quote).strip(" .\"'")
    return len(q) >= MIN_QUOTE_CHARS and q in norm(source)


def quoted_claims(items: Any, source: str) -> tuple[list[dict], int]:
    """(claims whose quote is in the source, how many were dropped).

    Each item should be {"claim": ..., "quote": ...}. A bare string, or an
    item without a quote found in the source, has nothing backing it, so it
    is dropped.
    """
    if items is None or items == "":
        return [], 0
    if not isinstance(items, list):
        items = [items]
    kept, dropped = [], 0
    for it in items:
        claim = str(it.get("claim") or "").strip() if isinstance(it, dict) else ""
        quote = str(it.get("quote") or "").strip() if isinstance(it, dict) else ""
        if claim and quoted_in(quote, source):
            kept.append({"claim": claim, "quote": quote})
        else:
            dropped += 1
    return kept, dropped


def unsourced_specifics(text: str, sources: Iterable[str]) -> list[str]:
    """Figures and tech names in text that no source contains, in order of first use."""
    src = norm(" ".join(s for s in sources if s))
    # Numbers in the source with separators dropped, so "12,00,000" covers "1200000".
    src_nums = set(re.findall(r"\d+", re.sub(r"(?<=\d)[,.](?=\d)", "", src)))
    found: list[str] = []
    for m in _SPECIFIC_RE.finditer(text or ""):
        tok = m.group(0).strip()
        digits = re.sub(r"\D", "", tok)
        if digits and digits not in src_nums and norm(tok) not in src:
            found.append(tok)
    for t in TECH_RE.findall((text or "").lower()):
        if not re.search(rf"(?<![a-z]){re.escape(t)}(?![a-z])", src):
            found.append(t)
    out, seen = [], set()
    for f in found:
        k = f.lower()
        if k not in seen:
            seen.add(k)
            out.append(f)
    return out

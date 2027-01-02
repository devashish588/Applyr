"""Does a text written by an AI say something about the person that their resume doesn't?

Two kinds of source: the person's own (resume, and what they told the AI themselves) and
the job (its post, title, company). A sentence in which the writer claims something for
themselves must be backed by the person's own: a job asking for Kubernetes is no proof of
having used it. Rules only, so it can't be talked out of it. It would rather doubt a true
sentence than pass a false one: a doubted draft is replaced or marked, never lost.
"""
from __future__ import annotations

import re
from typing import Iterable

_CLAIM = re.compile(r"\b(?:i|i'm|i've|i'd|my|me)\b.*\b(?:experienced?|work(?:ed|ing)?|built|build|develop(?:ed|ing)?|us(?:ed?|ing)|skilled|skills|proficient|"
                    r"expert(?:ise)?|know(?:ledge)?|hands-on|led|managed|headed|delivered|shipped|background|years?|fluent|strong|deep|created?|"
                    r"designed|deployed|implemented|cut|reduced|increased|improved|grew|saved|won|hold|earned|completed|certified|have)\b", re.I)
_HEDGE = re.compile(r"\b(?:learn(?:ing)?|pick(?:ing)? up|new to|haven't|have not|not yet|want to|hope to|eager to|keen to|curious|would like to|"
                    r"your (?:post|stack|team uses)|you (?:ask|use|need|are looking))\b", re.I)
# What is claimed, and the words in a resume that can back it.
_CREDENTIALS = [
    (r"ph\.?\s?d\b|doctorate", r"ph\.?\s?d|doctor"),
    (r"mba\b|m\.?\s?tech\b|master'?s\b|m\.?sc\b", r"mba|m\.?\s?tech|master|m\.?\s?sc|m\.?\s?s\b|mca|m\.?\s?e\b"),
    (r"certified|certifications?|certificates?", r"certif"),
    (r"won|award(?:s|ed)?|winner|gold medal(?:list)?", r"\bwon\b|award|winner|prize|medal|rank|hackathon|\b1st\b|first place"),
    (r"patent(?:s|ed)?", r"patent"),
    (r"(?:led|managed|headed|supervised)(?! to\b)", r"\bled\b|lead|manag|head|supervis|captain|coordinat|organi[sz]|mentor"),
]
_WORDS = {w: str(n) for n, w in enumerate("zero one two three four five six seven eight nine ten eleven twelve".split())}
# Capitalised words that name no employer, school, tool or place.
_ORDINARY = set("""i i'm i've i'd i'll dear hello hi sir madam hiring team manager recruiter recruitment talent hr human resources sincerely regards
best warm kind thank thanks yours faithfully resume cv linkedin github gmail english hindi india indian january february march april may june july
august september october november december jan feb mar apr jun jul aug sep sept oct nov dec monday tuesday wednesday thursday friday saturday sunday
role position application job internship intern fresher graduate engineer developer software ceo cto coo founder co-founder mr mrs ms dr
skills languages tools frameworks libraries databases experience projects education summary technical professional certifications present
ai ml api apis ui ux it""".split())


def _plain(s: str) -> str:
    return (s or "").replace("\u2019", "'").replace("\u2018", "'")


def _letters(s: str) -> str:
    return re.sub(r"[^a-z0-9+#]", "", s.lower())


def _numbers(s: str) -> set:
    return {n.replace(",", "") for n in re.findall(r"\d+(?:[.,]\d+)*", s)} | set(re.findall(r"\d+", s))


def doubts(text: str, own: str, job: str = "", names: Iterable[str] = (), tech: re.Pattern | None = None) -> list[str]:
    """What in `text` nothing backs. `own` = the person's sources, `job` = the job post,
    `names` = the job title, company and people the text may name without claiming anything."""
    text, own, job = _plain(text), _plain(own).lower(), _plain(job).lower()
    names = [_plain(n).strip() for n in names if (n or "").strip()]
    named = " ".join(names).lower()
    own_digits, all_digits = _numbers(own), _numbers(f"{own} {job} {named}")
    own_word = lambda w: re.search(rf"(?<![a-z0-9]){re.escape(w)}(?![a-z0-9])", own) is not None
    flat = {True: _letters(f"{own} {named}"), False: _letters(f"{own} {job} {named}")}
    words = {k: set(re.findall(r"[a-z0-9+#]+", v)) for k, v in ((True, f"{own} {named}"), (False, f"{own} {job} {named}"))}
    found: list[str] = []

    for line in text.splitlines():
        if line.isupper():
            continue  # a heading
        for sentence in re.split(r"(?<=[.!?])\s+", line):
            bare = sentence
            for n in names:  # "I'm applying for the Python Developer role" claims nothing about Python
                bare = re.sub(re.escape(n), " ", bare, flags=re.I)
            claims = bool(_CLAIM.search(bare)) and not _HEDGE.search(bare)
            for m in re.finditer(r"(?<![\w.])\d+(?:[.,]\d+)*(?:\+?%|\+)?", bare):
                if m.group(0).rstrip("+%").replace(",", "") not in (own_digits if claims else all_digits):
                    found.append(m.group(0))
            for m in re.finditer(r"\b(" + "|".join(list(_WORDS)[2:]) + r")\+?\s+years?\b", bare, re.I):
                if claims and _WORDS[m.group(1).lower()] not in own_digits and not own_word(m.group(1).lower()):
                    found.append(m.group(0))
            for t in (tech.findall(bare.lower()) if tech else []):
                if not own_word(t) and (claims or t not in f"{job} {named}"):
                    found.append(t)
            if claims:
                for said, backed in _CREDENTIALS:
                    m = re.search(rf"\b(?:{said})", bare, re.I)
                    if m and not re.search(backed, own):
                        found.append(m.group(0))
            # Names of employers, schools and tools. The first word of a sentence has a capital anyway.
            first = re.match(r"\W*\S+", sentence)
            for m in re.finditer(r"\b[A-Z][\w&+#'.-]*", sentence[first.end():] if first else ""):
                w = re.sub(r"'s$|[.'-]+$", "", m.group(0))
                if not w or w.lower() in _ORDINARY:
                    continue
                parts = [p for p in re.split(r"[-./&]", w) if p]
                known = lambda p: p.lower() in _ORDINARY or p.lower() in words[claims] or p.lower().rstrip("s") in words[claims] or \
                    (len(_letters(p)) >= 4 and _letters(p) in flat[claims])
                if not known(w) and not (parts and all(map(known, parts))):
                    found.append(w)
    out: dict[str, str] = {}
    for f in found:
        out.setdefault(f.lower(), f)
    return sorted(out.values(), key=str.lower)


def is_a_letter(text: str, least: int = 8) -> bool:
    """Words to a person, not half of a data structure or a page of something else."""
    t = (text or "").strip()
    return bool(t) and t[0] not in "{[<" and least <= len(t.split()) <= 500 and "```" not in t and not re.search(r'"\w+"\s*:', t) \
        and not re.search(r"\[[A-Z][^\]]*\]", t)

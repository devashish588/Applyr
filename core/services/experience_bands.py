"""
Experience bands for Discover filtering (Phase 42).

Single source of truth for experience-band thresholds, band mapping, and the
SQL predicate used by job listing queries. Reuses existing parsing/matching
semantics — never a competing parser:
- job_intelligence_service._parse_experience_years produces "X-Y years" /
  "X+ years" / None from JD text.
- match_engine_adapters.JobAdapter._parse_experience translates that string
  to (min_years, max_years); bare "2 years" is MINIMUM per product policy.

Band rule (on the authoritative parsed minimum):
- min NULL        -> "unspecified" (unknown is NOT fresher, never 0)
- min <= 1        -> "fresher"      (0-1 years)
- 2 <= min <= 4   -> "intermediate" (2-4 years)
- min >= 5        -> "senior"       (5+ years)
"""
from __future__ import annotations
from typing import Optional, Tuple, List, Any

BANDS = {
    "fresher": {"label": "Fresher / Entry (0-1 years)", "min_lo": 0, "min_hi": 1},
    "intermediate": {"label": "Intermediate (2-4 years)", "min_lo": 2, "min_hi": 4},
    "senior": {"label": "Senior (5+ years)", "min_lo": 5, "min_hi": None},
    "unspecified": {"label": "Not specified"},
}
VALID_BANDS = ("all", "fresher", "intermediate", "senior", "unspecified")


def normalize_band(value: Any) -> str:
    """Normalize a user-supplied band value; unknown/empty -> 'all'."""
    v = str(value or "").strip().lower()
    return v if v in VALID_BANDS and v != "all" else "all"


def band_for_min(min_years: Optional[float]) -> str:
    """Map a parsed minimum to its band (documented rule above)."""
    if min_years is None:
        return "unspecified"
    try:
        m = float(min_years)
    except (TypeError, ValueError):
        return "unspecified"
    if m <= 1:
        return "fresher"
    if m <= 4:
        return "intermediate"
    return "senior"


def experience_where(band: str) -> Tuple[str, List[Any]]:
    """SQL predicate fragment (AND-able) + params for a normalized band."""
    b = normalize_band(band)
    if b == "all":
        return "", []
    if b == "unspecified":
        return "exp_min_years IS NULL", []
    spec = BANDS[b]
    if spec["min_hi"] is None:
        return "exp_min_years IS NOT NULL AND exp_min_years >= %s", [spec["min_lo"]]
    return ("exp_min_years IS NOT NULL AND exp_min_years >= %s AND exp_min_years <= %s",
            [spec["min_lo"], spec["min_hi"]])


def parse_min_max(jd_text: Any) -> Tuple[Optional[float], Optional[float]]:
    """Deterministic (min, max) years via the EXISTING parser chain.

    job_intelligence_service extracts the years string; the match-engine
    adapter translates it to min/max. Returns (None, None) when unknown —
    never 0, never fabricated.
    """
    try:
        from core.services.job_intelligence_service import get_job_intelligence_service
        from core.services.match_engine_adapters import JobAdapter
        text = jd_text if isinstance(jd_text, str) else ""
        if not text.strip():
            return None, None
        exp_str = get_job_intelligence_service()._parse_experience_years(text)
        if not exp_str:
            return None, None
        req = JobAdapter._parse_experience(exp_str)
        if req is None:
            return None, None
        return req.min_years, req.max_years
    except Exception:
        return None, None

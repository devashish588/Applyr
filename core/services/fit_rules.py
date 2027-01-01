"""Does a job suit this user at all? Rule-based, no AI (PRD phase 2, R7).

Runs before any AI fit score, so obvious misses never cost a model call and
never reach Discover. Each rule returns a plain reason; an empty list means the
job passes. Rules:

- role: the title matches one of the user's target roles (resume + preferences)
- level: for an entry-level user, no senior / lead / manager titles and no
  level II+ titles ("SDE 2", "Engineer II")
- experience: for an entry-level user, the posting asks for under 2 years
- India: for a user based in India, the job is in India, remote worldwide, or
  location not stated; not limited to another country or to US work authorisation
"""
from __future__ import annotations

import re

from core.services.relevance import experience_level
from core.services.role_match import RoleMatcher

SENIOR = re.compile(r"(?i)\b(senior|sr\.?|staff|principal|lead|manager|director|head of|vp|vice president|architect|chief|distinguished|"
                    r"c[etofpi]o)\b")
LEVEL_UP = re.compile(r"(?i)\b(sde|swe|engineer|developer|scientist|analyst|programmer)[\s-]*(2|3|4)\b|\b(ii|iii|iv)\b|\blevel[\s-]*(2|3)\b|"
                      r"\b(l[2-7]|e[4-7]|ic[3-6])\b|\bmid[\s-]*(level|senior)\b")
ENTRY_OK = re.compile(r"(?i)\b(intern|internship|new grad|graduate|entry[- ]level|junior|jr\.?|fresher|trainee|apprentice|campus)\b")
YEARS = re.compile(r"(?i)\b(\d{1,2})\s*(?:\+|plus)?\s*(?:-|to|–)?\s*(\d{1,2})?\s*\+?\s*(?:years?|yrs?)\b(?:\s+of)?(?:\s+\w+){0,3}\s+experience")

INDIA = re.compile(r"(?i)\b(india|bharat|bengaluru|bangalore|pune|hyderabad|secunderabad|mumbai|navi mumbai|thane|delhi|new delhi|ncr|gurugram|gurgaon|noida|"
                   r"chennai|kolkata|ahmedabad|jaipur|indore|bhopal|jabalpur|kochi|cochin|trivandrum|thiruvananthapuram|chandigarh|mohali|"
                   r"coimbatore|mysuru|mysore|nagpur|lucknow|vadodara|surat|visakhapatnam|bhubaneswar|goa|"
                   r"andhra pradesh|arunachal pradesh|assam|bihar|chhattisgarh|gujarat|haryana|himachal pradesh|jharkhand|karnataka|"
                   r"kerala|madhya pradesh|maharashtra|manipur|meghalaya|mizoram|nagaland|odisha|punjab|rajasthan|sikkim|"
                   r"tamil ?nadu|telangana|tripura|uttar pradesh|uttarakhand|west bengal|jammu|puducherry)\b|,\s*IN\b")
WORLDWIDE = re.compile(r"(?i)\b(anywhere|worldwide|global|globally|international|any location|work from anywhere|apac|asia)\b")
ABROAD = re.compile(
    r"(?i)\b(united states|usa|u\.s\.a?\.?|america|canada|united kingdom|uk|england|london|ireland|germany|berlin|munich|france|paris|"
    r"netherlands|amsterdam|spain|portugal|italy|poland|sweden|norway|denmark|finland|estonia|latvia|lithuania|switzerland|austria|"
    r"belgium|czech|romania|ukraine|europe|emea|eu|latam|brazil|mexico|argentina|colombia|chile|australia|sydney|melbourne|"
    r"new zealand|singapore|japan|tokyo|china|hong kong|korea|israel|uae|dubai|saudi|qatar|egypt|nigeria|kenya|south africa|"
    r"philippines|vietnam|indonesia|malaysia|thailand|pakistan|bangladesh|sri lanka|north macedonia|serbia|turkey|"
    r"afghanistan|albania|algeria|andorra|angola|armenia|azerbaijan|bahrain|barbados|belarus|bhutan|bolivia|bosnia|"
    r"botswana|brunei|bulgaria|burkina faso|cambodia|cameroon|costa rica|croatia|cuba|cyprus|dominican republic|ecuador|"
    r"el salvador|ethiopia|fiji|ghana|greece|guatemala|guyana|haiti|honduras|hungary|iceland|iran|iraq|ivory coast|"
    r"jamaica|jordan|kazakhstan|kosovo|kuwait|kyrgyzstan|laos|lebanon|libya|liechtenstein|luxembourg|macau|madagascar|"
    r"malawi|maldives|malta|mauritius|moldova|monaco|mongolia|montenegro|morocco|mozambique|myanmar|namibia|nepal|"
    r"nicaragua|oman|palestine|panama|paraguay|peru|puerto rico|russia|rwanda|scotland|senegal|sierra leone|slovakia|"
    r"slovenia|somalia|sudan|suriname|syria|taiwan|tanzania|trinidad|tunisia|türkiye|turkmenistan|uganda|uruguay|"
    r"uzbekistan|venezuela|wales|yemen|zambia|zimbabwe|"
    r"taipei|athens|casablanca|tangier|rabat|cairo|lagos|nairobi|madrid|barcelona|valencia|lisbon|porto|milan|rome|zurich|"
    r"geneva|vienna|brussels|prague|warsaw|krakow|budapest|bucharest|sofia|belgrade|copenhagen|stockholm|oslo|helsinki|"
    r"dublin|manchester|edinburgh|hamburg|frankfurt|lyon|istanbul|ankara|tel aviv|riyadh|abu dhabi|doha|karachi|lahore|"
    r"islamabad|dhaka|colombo|kathmandu|bangkok|hanoi|ho chi minh|jakarta|kuala lumpur|manila|cebu|seoul|osaka|beijing|"
    r"shanghai|shenzhen|brisbane|perth|auckland|montreal|ottawa|calgary|s[aã]o paulo|buenos aires|c[oó]rdoba|bogot[aá]|"
    r"medell[ií]n|santiago|lima|mexico city|guadalajara|monterrey|san jose|palo alto|mountain view|san diego|dallas|"
    r"houston|philadelphia|phoenix|miami|"
    r"new york|nyc|san francisco|sf|bay area|silicon valley|seattle|austin|boston|chicago|los angeles|denver|atlanta|toronto|vancouver)\b"
    r"|,\s*(AL|AK|AZ|AR|CA|CO|CT|DE|FL|GA|HI|ID|IL|IN(?=\s*$)|IA|KS|KY|LA|ME|MD|MA|MI|MN|MS|MO|MT|NE|NV|NH|NJ|NM|NY|NC|ND|OH|OK|OR|PA|RI|SC|SD|TN|TX|UT|VT|VA|WA|WV|WI|WY|DC|US)\b")
US_ONLY = re.compile(
    r"(?i)(authori[sz]ed to work in the (u\.?s\.?|united states)|u\.?s\.? citizens? only|must be a u\.?s\.? citizen|"
    r"(active|current|secret|top secret) (security )?clearance|green card|without (visa )?sponsorship in the (u\.?s|united states)|"
    r"must (reside|be located|live) in the (u\.?s\.?|united states|uk|eu|european union|us or canada)|"
    r"(us|u\.s\.)-based (candidates|applicants) only)")


def india_based(profile: dict | None, resume_data: dict | None = None) -> bool:
    """From Settings (city, target locations), else the resume's own location or a +91 phone."""
    p = profile or {}
    places = [str((p.get("personal") or {}).get("city") or ""), str((p.get("personal") or {}).get("location") or "")]
    places += [str(x) for x in ((p.get("job_preferences") or {}).get("target_locations") or [])]
    parsed = (resume_data or {}).get("parsed_json") or {}
    if isinstance(parsed, dict):
        places.append(str(parsed.get("location") or ""))
        if str(parsed.get("phone") or "").replace(" ", "").startswith("+91"):
            return True
    return any(INDIA.search(x) for x in places if x)


def min_years(text: str) -> int | None:
    """Smallest 'N years of experience' the text asks for, else None."""
    found = [int(m.group(1)) for m in YEARS.finditer(text or "") if int(m.group(1)) <= 15]  # "25 years of experience" is about the company
    return min(found) if found else None


def location_reason(location: str, jd: str) -> str | None:
    loc = (location or "").strip()
    if INDIA.search(loc):
        return None
    if US_ONLY.search(jd or ""):
        return "Needs US work authorisation"
    if not loc or loc.lower() in ("remote", "not stated", "unknown", "multiple locations", "hybrid"):
        return None
    if WORLDWIDE.search(loc):
        return None
    if ABROAD.search(loc):
        return f"Outside India ({loc[:40]})"
    return None


def check(job: dict, profile: dict | None, resume_data: dict | None = None,
          matcher: RoleMatcher | None = None) -> list[str]:
    title = str(job.get("title") or "")
    jd = str(job.get("jd_text") or job.get("description_snippet") or "")
    reasons = []
    matcher = matcher if matcher is not None else RoleMatcher.for_user(profile, resume_data)
    if matcher and not matcher.matches(title):
        reasons.append("Not one of your target roles")
    if experience_level(profile) == "entry":
        if SENIOR.search(title) and not ENTRY_OK.search(title):
            reasons.append("Senior role")
        elif LEVEL_UP.search(title):
            reasons.append("Level II or above")
        stored = job.get("exp_min_years")
        years = int(stored) if isinstance(stored, (int, float)) else min_years(f"{title}\n{jd}")
        if years is not None and years >= 2:
            reasons.append(f"Asks for {years}+ years")
    if india_based(profile, resume_data):
        r = location_reason(str(job.get("location") or ""), jd)
        if r:
            reasons.append(r)
    return reasons


_CTX: dict = {}  # user id -> (when, value)


def clear_context() -> None:
    _CTX.clear()


def fit_context(max_age: float = 300.0) -> tuple[dict, dict, RoleMatcher]:
    """(profile, resume record, role matcher), cached for a few minutes.

    They belong to whoever the current work is for, so a run checks jobs against the
    person who started it; work for nobody (the daily check) uses the owner's."""
    import json
    import time
    from core.ai import keys as ai_keys
    uid = ai_keys.current_user()
    hit = _CTX.get(uid)
    if hit and time.time() - hit[0] < max_age:
        return hit[1]
    profile, resume = {}, {}
    uid_for = uid if uid is not None else ai_keys.owner_user_id()
    try:
        from core.services import profile_store
        profile = profile_store.load(uid_for)
    except Exception:
        pass
    try:
        from db.db_client import get_db
        db = get_db()
        conn = db._read_conn()  # one read: no BEGIN/ROLLBACK round trips
        try:
            with conn.cursor() as cur:
                # A resume from before accounts has no user and is the only account's.
                cur.execute("SELECT roles_json, parsed_json FROM resumes WHERE active = TRUE "
                            "AND (user_id IS NOT DISTINCT FROM %s OR (user_id IS NULL AND %s)) "
                            "ORDER BY user_id NULLS LAST, uploaded_at DESC LIMIT 1",
                            (uid_for, uid_for is not None and ai_keys.single_user_id() == uid_for))
                row = cur.fetchone()
        finally:
            db._put_conn(conn)
        if row:
            load = lambda v: json.loads(v) if isinstance(v, str) else (v or {})
            resume = {"roles_json": load(row[0]) or [], "parsed_json": load(row[1])}
    except Exception:
        pass
    value = (profile, resume, RoleMatcher.for_user(profile, resume))
    _CTX[uid] = (time.time(), value)
    return value

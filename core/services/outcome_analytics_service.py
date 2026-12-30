from __future__ import annotations
import json
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional
import psycopg2
from psycopg2.extras import RealDictCursor
from core.services.application_service import _resolve_database_url

MIN_SAMPLE = 5

def _conn():
    return psycopg2.connect(_resolve_database_url())

def _parse_dt(s: Optional[str]):
    if not s: return None
    try:
        return datetime.fromisoformat(s.replace("Z","+00:00"))
    except: return None

def _rate(n: int, d: int):
    if d == 0:
        return None
    return round(n/d, 4)

# One row per application with every stage it ever reached. Stages come from the
# recorded history, not only the current state, so an application keeps them after
# it closes. Cancelled interviews don't count.
_APPLICATIONS_SQL = """
    SELECT a.id, COALESCE(j.source, 'unknown') AS source, a.current_state AS state, a.submitted_at,
           COALESCE(o.outcome, 'NONE') AS outcome, o.decided_at, e.types AS events, e.first_reply_at,
           EXISTS (SELECT 1 FROM interviews i WHERE i.application_id = a.id AND i.status <> 'CANCELLED') AS has_interview
    FROM applications a
    LEFT JOIN jobs j ON j.id = a.job_id
    LEFT JOIN application_outcomes o ON o.application_id = a.id
    LEFT JOIN LATERAL (
        SELECT array_agg(DISTINCT event_type) AS types,
               min(timestamp) FILTER (WHERE event_type = ANY(%(replies)s)) AS first_reply_at
        FROM application_events WHERE application_id = a.id
    ) e ON TRUE
    WHERE a.user_id IS NOT DISTINCT FROM %(user_id)s
"""
_OFFER_EVENTS = {"offer", "offer_received"}
_FINAL_EVENTS = {"final", "final_stage_reached"}
_INTERVIEW_EVENTS = {"interview", "interview_completed"}
_SCREENING_EVENTS = {"screening", "screening_started"}
# Things that only happen once the company has answered.
_REPLY_EVENTS = _OFFER_EVENTS | _FINAL_EVENTS | _INTERVIEW_EVENTS | _SCREENING_EVENTS | {"interview_scheduled", "recruiter_response"}


class OutcomeAnalyticsService:
    def applications(self, user_id: Optional[int] = None) -> List[Dict[str, Any]]:
        """This user's applications with the furthest stage each one reached.

        A later stage includes the earlier ones, so no rate can pass 100%."""
        conn = _conn()
        try:
            with conn.cursor(cursor_factory=RealDictCursor) as cur:
                cur.execute(_APPLICATIONS_SQL, {"user_id": user_id, "replies": sorted(_REPLY_EVENTS)})
                rows = [dict(r) for r in cur.fetchall()]
        finally:
            conn.close()
        for r in rows:
            state, events, outcome = r["state"], set(r["events"] or ()), r["outcome"]
            r["accepted"] = outcome == "ACCEPTED"
            r["offer"] = r["accepted"] or state == "OFFER" or bool(events & _OFFER_EVENTS)
            r["final"] = r["offer"] or state == "FINAL" or bool(events & _FINAL_EVENTS)
            r["interview"] = r["final"] or state == "INTERVIEW" or r["has_interview"] or bool(events & _INTERVIEW_EVENTS)
            r["screening"] = r["interview"] or state == "SCREENING" or bool(events & _SCREENING_EVENTS)
            r["replied"] = r["screening"] or outcome == "REJECTED" or bool(events & _REPLY_EVENTS)
            r["replied_at"] = (r["first_reply_at"] or r["decided_at"]) if r["replied"] else None
            r["submitted"] = r["submitted_at"] is not None or r["replied"]
        return rows

    def funnel(self, user_id: Optional[int] = None, rows: Optional[List[Dict[str, Any]]] = None) -> Dict[str, Any]:
        rows = self.applications(user_id) if rows is None else rows
        n = lambda stage: sum(1 for r in rows if r[stage])
        submitted, replied, screening, interview = n("submitted"), n("replied"), n("screening"), n("interview")
        final, offer, accepted = n("final"), n("offer"), n("accepted")
        return {
            "applications_started": len(rows),
            "applications_submitted": submitted,
            "response_count": replied,
            "screening_count": screening,
            "interview_count": interview,
            "final_count": final,
            "offer_count": offer,
            "accepted_count": accepted,
            "rejected_count": sum(1 for r in rows if r["outcome"] == "REJECTED"),
            # Fractions: 0.25 means 25%.
            "application_to_response_rate": _rate(replied, submitted),
            "application_to_screening_rate": _rate(screening, submitted),
            "application_to_interview_rate": _rate(interview, submitted),
            "interview_to_final_rate": _rate(final, interview),
            "interview_to_offer_rate": _rate(offer, interview),
            "final_to_offer_rate": _rate(offer, final),
            "offer_to_acceptance_rate": _rate(accepted, offer),
            "application_to_offer_rate": _rate(offer, submitted),
        }

    def weekly_activity(self, user_id: Optional[int] = None, weeks: int = 8,
                        rows: Optional[List[Dict[str, Any]]] = None) -> List[Dict[str, Any]]:
        """Applications sent and first replies in each of the last `weeks` weeks, oldest
        first. The last one is the seven days ending today (UTC)."""
        rows = self.applications(user_id) if rows is None else rows
        today = datetime.now(timezone.utc).date()
        out = [{"from": (today - timedelta(days=7 * i + 6)).isoformat(), "to": (today - timedelta(days=7 * i)).isoformat(),
                "applications": 0, "responses": 0} for i in range(weeks)]
        for r in rows:
            for key, when in (("applications", r["submitted_at"]), ("responses", r["replied_at"])):
                ago = (today - when.date()).days // 7 if when else -1
                if 0 <= ago < weeks:
                    out[ago][key] += 1
        return out[::-1]

    def time_metrics(self, user_id: Optional[int] = None) -> Dict[str, Any]:
        conn=_conn()
        try:
            with conn.cursor(cursor_factory=RealDictCursor) as cur:
                # Fetch events ordered, scoped to this user's own applications
                cur.execute(
                    "SELECT ae.application_id, ae.event_type, ae.timestamp FROM application_events ae "
                    "JOIN applications a ON a.id = ae.application_id "
                    "WHERE a.user_id IS NOT DISTINCT FROM %s "
                    "ORDER BY ae.application_id, ae.timestamp",
                    (user_id,),
                )
                rows = cur.fetchall()
        finally:
            conn.close()
        # Group by app
        from collections import defaultdict
        grouped=defaultdict(list)
        for r in rows:
            grouped[r["application_id"]].append(r)
        def avg_delta(ev1, ev2):
            deltas=[]
            for app_id, evs in grouped.items():
                t1=None
                t2=None
                for e in evs:
                    if e["event_type"]==ev1 and t1 is None:
                        t1=_parse_dt(e["timestamp"])
                    if e["event_type"]==ev2 and t1:
                        t2=_parse_dt(e["timestamp"])
                        break
                if t1 and t2:
                    deltas.append((t2-t1).total_seconds()/86400)
            if not deltas: return None
            return round(sum(deltas)/len(deltas),2)
        return {
            "time_to_apply": None,  # would need created->submitted, not yet
            "time_from_apply_to_screening": avg_delta("application_submitted","screening_started") or avg_delta("application_submitted","screening"),
            "time_from_screening_to_interview": avg_delta("screening_started","interview_scheduled") or avg_delta("screening","interview_scheduled"),
            "time_from_interview_to_offer": avg_delta("interview_scheduled","offer_received") or avg_delta("interview_completed","offer_received"),
            "time_from_offer_to_outcome": None,
        }

    def source_performance(self, user_id: Optional[int] = None) -> List[Dict[str,Any]]:
        by_source: Dict[str, List[Dict[str, Any]]] = {}
        for r in self.applications(user_id):
            by_source.setdefault(r["source"], []).append(r)
        out=[]
        for source, rows in by_source.items():
            f = self.funnel(rows=rows)
            out.append({
                "source": source,
                "applications": len(rows),
                "interviews": f["interview_count"],
                "offers": f["offer_count"],
                "accepted": f["accepted_count"],
                "rejected": f["rejected_count"],
                "interview_rate": _rate(f["interview_count"], len(rows)),
                "offer_rate": _rate(f["offer_count"], len(rows)),
                "status": "INSUFFICIENT_DATA" if len(rows) < MIN_SAMPLE else "OBSERVED",
            })
        return out

    def priority_insights(self, user_id: Optional[int] = None) -> Dict[str,Any]:
        # Need priority for each application -> job -> priority tier
        # We compute via ApplicationPriorityService for each app's job
        from core.services.application_priority_service import get_priority_service
        from core.services.match_engine_adapters import CandidateAdapter, JobAdapter
        from core.services.match_engine2 import MatchEngine2
        from core.services.job_intelligence_service import get_job_intelligence_service
        from core.models import MatchAnalysis as _MA
        import json
        conn=_conn()
        try:
            with conn.cursor(cursor_factory=RealDictCursor) as cur:
                cur.execute(
                    "SELECT a.id as app_id, a.job_id, j.title, j.location, j.jd_text, j.source, j.url, j.scraped_at, j.match_details_json "
                    "FROM applications a JOIN jobs j ON j.id=a.job_id WHERE a.user_id IS NOT DISTINCT FROM %s",
                    (user_id,),
                )
                rows=[dict(r) for r in cur.fetchall()]
        finally:
            conn.close()
        pri_svc=get_priority_service()
        cand_input=CandidateAdapter().adapt_safe(user_id=user_id)
        j_svc=get_job_intelligence_service()
        engine=MatchEngine2()
        from db.db_client import get_db
        try:
            recs=get_db().get_all_recruiters()
            rec_ids={r.get("job_id") for r in recs if r.get("email")}
        except:
            rec_ids=set()
        buckets={"HOT":[],"WARM":[],"COLD":[],"REVIEW":[]}
        for r in rows:
            try:
                job=dict(r)
                job_profile=j_svc.build_job_intelligence(job)
                job_input=JobAdapter().adapt(job_profile)
            except:
                job_input=JobAdapter().adapt_from_legacy(job_id=r["job_id"], job_title=r.get("title",""), job_location=r.get("location",""))
            # baseline
            baseline=None
            if r.get("match_details_json"):
                try:
                    d=json.loads(r["match_details_json"])
                    if "final_score" in d:
                        baseline=_MA.model_validate(d)
                except: pass
            if baseline is None:
                from core.services.match_service import get_match_service
                svc=get_match_service()
                try:
                    analysis=svc.analyze(job_id=r["job_id"], job_title=r.get("title",""), job_location=r.get("location",""), jd_text=r.get("jd_text",""), required_skills=[])
                    baseline=analysis
                except: baseline=None
            try:
                mr=engine.analyze(cand_input, job_input, baseline_analysis=baseline)
            except:
                from core.models.match_engine import MatchResult
                mr=MatchResult(requirement_evaluations=[], experience_evaluations=[], role_evaluations=[], location_evaluations=[], seniority_evaluations=[])
            pri=pri_svc.evaluate(r["app_id"], mr, r.get("scraped_at"), bool(r.get("jd_text")), r.get("source"), r.get("url"), r["job_id"] in rec_ids)
            buckets[pri.tier].append(r["app_id"])
        # Now compute per tier funnel
        insights=[]
        reached={r["id"]: r for r in self.applications(user_id)}
        for tier, app_ids in buckets.items():
            if not app_ids:
                insights.append({"tier": tier, "applications":0, "interviews":0, "offers":0, "interview_rate": None, "status":"INSUFFICIENT_DATA"})
                continue
            f=self.funnel(rows=[reached[i] for i in app_ids if i in reached])
            apps=len(app_ids)
            status="INSUFFICIENT_DATA" if apps < MIN_SAMPLE else "OBSERVED"
            insights.append({"tier": tier, "applications": apps, "interviews": f["interview_count"], "offers": f["offer_count"],
                             "interview_rate": _rate(f["interview_count"], apps), "offer_rate": _rate(f["offer_count"], apps), "status": status})
        return {"insights": insights, "status": "OBSERVED" if sum(len(v) for v in buckets.values())>=MIN_SAMPLE else "INSUFFICIENT_DATA"}

    def insights(self, user_id: Optional[int] = None) -> Dict[str,Any]:
        funnel=self.funnel(user_id=user_id)
        total=funnel["applications_submitted"] or funnel["applications_started"] or 0
        if total < MIN_SAMPLE:
            return {"status":"INSUFFICIENT_DATA","sample_size":total,"insights":[]}
        # Build simple insights from source and priority
        src=self.source_performance(user_id=user_id)
        pri=self.priority_insights(user_id=user_id)
        insights=[]
        for s in src:
            if s["status"]=="OBSERVED":
                insights.append({"dimension":"source","segment":s["source"],"applications":s["applications"],"interviews":s["interviews"],"offers":s["offers"],"interview_rate":s["interview_rate"],"confidence":"OBSERVED"})
        for p in pri.get("insights",[]):
            if p["status"]=="OBSERVED" and p["applications"]>=MIN_SAMPLE:
                insights.append({"dimension":"application_priority","segment":p["tier"],"applications":p["applications"],"interviews":p["interviews"],"offers":p["offers"],"interview_rate":p["interview_rate"],"confidence":"OBSERVED"})
        return {"status":"OBSERVED","sample_size":total,"insights":insights[:10]}

_service=None
def get_outcome_analytics_service():
    global _service
    if _service is None:
        _service=OutcomeAnalyticsService()
    return _service

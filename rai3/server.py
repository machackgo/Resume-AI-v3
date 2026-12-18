"""Central control center (127.0.0.1 only):  python -m rai3.server   ->  http://127.0.0.1:8766

Section 1 APPLICATIONS READY: unique postings that passed document generation AND the quality gate, by country, with
sub-counts that never conflate states (form verified vs manual entry vs awaiting you vs awaiting sign-in vs stale).
Section 2 SUBMITTED APPLICATIONS: only records the candidate created (or imported v2 records), with status history.
Agents: per-country worker heartbeat, task, queue, rate limit, errors, resources; pause/resume; global emergency stop.
"""
from __future__ import annotations

import json
import mimetypes
import os
import secrets
import subprocess
import sys
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from . import applications, config, db, queue, states



def _stable_token() -> str:
    """Action token kept across dashboard restarts (owner 2026-12-16: an open tab got 'forbidden' after every restart).
    Stored 0600 in the private run directory; the Origin check still applies to every action."""
    f = config.run_dir() / "dashboard_token"
    try:
        t = f.read_text().strip()
        if len(t) == 32:
            return t
    except OSError:
        pass
    t = secrets.token_hex(16)
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text(t)
    os.chmod(f, 0o600)
    return t


TOKEN = _stable_token()
STALE_S = 24 * 3600
STATIC = Path(__file__).parent / "static"


def con():
    return db.connect()


def readiness(p: dict) -> dict:
    r = json.loads(p.get("readiness") or "{}")
    age = time.time() - db.ts(r.get("verified_at")) if r.get("verified_at") else None
    sub = "documents_ready"
    if p["state"] == "AUTHENTICATION_REQUIRED":
        sub = "awaiting_authentication"
    elif p["state"] == "NEEDS_CANDIDATE_INPUT" or r.get("awaiting_candidate_required"):
        sub = "awaiting_candidate_answer"
    elif r.get("form") == "FORM_VERIFIED":
        sub = "form_verified"
    elif p["state"] == "READY_FOR_REVIEW":
        sub = "manual_entry_ready"
    stale = bool(age and age > STALE_S)
    return {**r, "sub": sub, "stale": stale, "age_s": int(age) if age else None}


KW_ISSUE = "job-description skills with verified evidence are not printed"
BULLET_VARIANTS = ("short", "medium", "ai", "swe", "mlops", "research", "detailed", "text")
REBUILD_STATES = ("EVIDENCE_RETRIEVED", "DOCUMENTS_GENERATED", "OUTREACH_PREPARED", "QUALITY_VERIFIED", "BROWSER_PREPARING",
                  "FORM_VERIFIED")
ELIGIBILITY_HOLD = ("REVIEW", "INELIGIBLE")
_KB_BULLETS: dict = {}


def _norm(s) -> str:
    return " ".join(str(s or "").split())


def current_bullets() -> dict:
    """bullet_id -> every printable variant text in the PINNED knowledge base (cached per file mtime)."""
    path = config.kb_data_dir() / "CANONICAL" / "bullets.jsonl"
    try:
        key = (str(path), path.stat().st_mtime)
    except OSError:
        return {}
    if _KB_BULLETS.get("key") != key:
        out = {}
        for line in path.read_text().splitlines():
            if line.strip():
                b = json.loads(line)
                out[b["bullet_id"]] = {_norm(b.get(v)) for v in BULLET_VARIANTS if b.get(v)}
        _KB_BULLETS.clear()
        _KB_BULLETS.update(key=key, bullets=out)
    return _KB_BULLETS["bullets"]


def ats_status(c, p: dict, rv: int | None) -> dict:
    """ATS + factual-currency status of the independently reviewed version of one package (owner request 2026-12-16).

    status: PASS | PREFERRED_GAP (verified preferred-only skill not printed; non-blocking) | MANDATORY_GAP | FAIL | PENDING
    outdated_bullets: printed bullets whose text is no longer any variant of the pinned KB bullet (a KB condition fix
    landed after this version was built) -> mandatory correction, never counted as ready."""
    out = {"status": "PENDING", "missing_mandatory": [], "missing_preferred": [], "issues": [], "printed": 0, "verified": 0,
           "outdated_bullets": [], "correction_queued": False, "reviewed_version": rv}
    out["correction_queued"] = bool(c.execute(
        "SELECT 1 FROM tasks WHERE posting_id=? AND kind IN ('documents','quality') AND status IN"
        " ('QUEUED','LEASED','RETRY_PENDING','RATE_LIMITED') LIMIT 1", (p["posting_id"],)).fetchone())
    if rv is None:
        out["issues"] = ["no independently reviewed version"]
        return out
    rdir = config.artifacts() / p["country_code"] / p["posting_id"] / f"v{rv}" / "resume"
    try:
        rep = json.loads((rdir / "ATS_VALIDATION.json").read_text())
    except (OSError, ValueError):
        out["issues"] = ["ATS report missing for the reviewed version"]
        return out
    kw = rep.get("keywords") or {}
    man = set(kw.get("mandatory_verified") or [])
    miss = kw.get("missing_verified") or []
    out.update(printed=len(kw.get("printed") or []) if isinstance(kw.get("printed"), list) else kw.get("printed", 0),
               verified=kw.get("verified_in_job_description", 0),
               missing_mandatory=[m for m in miss if m in man], missing_preferred=[m for m in miss if m not in man])
    other = [i.get("problem", "") for i in rep.get("issues", []) if KW_ISSUE not in str(i.get("problem", ""))]
    out["issues"] = other
    if rep.get("ok"):
        out["status"] = "PASS"
    elif other:
        out["status"] = "FAIL"
    elif out["missing_mandatory"]:
        out["status"] = "MANDATORY_GAP"
    else:
        out["status"] = "PREFERRED_GAP"
    kb = current_bullets()
    if kb:
        for f in rdir.glob("*_AUDIT.json"):
            try:
                for b in json.loads(f.read_text()).get("bullets", []):
                    if b.get("bullet_id") in kb and _norm(b.get("text")) not in kb[b["bullet_id"]]:
                        out["outdated_bullets"].append(b["bullet_id"])
            except (OSError, ValueError):
                pass
    return out


CV_STATES = {"ORIGINAL_AWAITING_CORRECTION": "Original resume awaiting professional-quality correction",
             "CORRECTION_IN_PROGRESS": "Resume correction in progress",
             "CORRECTED_AWAITING_VERIFICATION": "Corrected resume awaiting verification",
             "CORRECTED_PASSED": "Corrected resume passed all quality gates"}
# Employers whose published candidate guidance asks applicants to write their own first draft: packages for them are held
# as reference material. Extend or override with config "employer_ai_policies" ({company substring: note}).
EMPLOYER_AI_POLICY_DEFAULT = {"anthropic": "Anthropic candidate AI guidance: write your own first draft (resume and application answers);"
                                           " the prepared documents are reference material for refining YOUR draft, not a final application"}


def _employer_ai_policies() -> dict:
    return {**EMPLOYER_AI_POLICY_DEFAULT, **(config.load().get("employer_ai_policies") or {})}


def cv_state(c, p: dict, rv: int | None) -> str:
    """Professional CV policy V2 status of one package (owner 2026-12-16)."""
    def gen(v):
        r = c.execute("SELECT generator FROM documents WHERE posting_id=? AND kind='resume' AND version=?",
                      (p["posting_id"], v)).fetchone() if v is not None else None
        return str(r["generator"] or "") if r else ""
    if rv is not None and gen(rv).startswith("cv-v2"):
        return "CORRECTED_PASSED"
    latest = c.execute("SELECT MAX(version) FROM documents WHERE posting_id=? AND kind='resume'", (p["posting_id"],)).fetchone()[0]
    busy = c.execute("SELECT 1 FROM tasks WHERE posting_id=? AND kind IN ('documents','outreach','quality') AND status IN"
                     " ('QUEUED','LEASED','RETRY_PENDING','RATE_LIMITED') LIMIT 1", (p["posting_id"],)).fetchone()
    if latest is not None and latest != rv and gen(latest).startswith("cv-v2"):
        return "CORRECTED_AWAITING_VERIFICATION"
    if busy or p.get("state") in REBUILD_STATES:
        return "CORRECTION_IN_PROGRESS"
    return "ORIGINAL_AWAITING_CORRECTION"


def employer_cap(c, p: dict) -> str | None:
    """Employer application caps (config employer_application_caps: an employer group that accepts at most N applications
    per candidate). You list the chosen posting ids; any other posting of a capped group is held with the remaining count."""
    cn = (p.get("company_norm") or p.get("company") or "").lower()
    for g in config.load().get("employer_application_caps") or []:
        if any(m in cn for m in g["match"]):
            q = " OR ".join("lower(a.company) LIKE ?" for _ in g["match"])
            used = c.execute(f"SELECT COUNT(*) FROM applications a WHERE {q}", [f"%{m}%" for m in g["match"]]).fetchone()[0]
            left = g["max"] - used
            if p["posting_id"] in (g.get("chosen") or []) and left > 0:
                return None
            return (f"{g['name']}: at most {g['max']} applications ({used} submitted, {max(left, 0)} left), considered in the order you apply; "
                    f"choose which postings to use (config employer_application_caps.chosen)")
    return None


AVAIL_RX = __import__("re").compile(r"state your availability|availability and graduation date|include your availability", __import__("re").I)


def availability_hold(c, p: dict) -> str | None:
    """Postings that require the availability in the resume are not cleared until the owner confirms it (config availability)."""
    av = config.load().get("availability") or {}
    jd = c.execute("SELECT text FROM jd_versions WHERE posting_id=? ORDER BY id DESC LIMIT 1", (p["posting_id"],)).fetchone()
    if not (jd and AVAIL_RX.search(jd[0] or "")):
        return None
    if not av.get("confirmed"):
        return f"the posting requires your availability in the resume; proposed '{av.get('proposed', '?')}' is not yet confirmed by you"
    from . import handoff
    rv = handoff.reviewed_version(p)
    txt = sorted((config.artifacts() / p["country_code"] / p["posting_id"] / f"v{rv}" / "resume").glob(f"{p['posting_id']}_*.txt")) if rv else []
    if not txt or "available for full-time employment" not in txt[0].read_text().lower():
        return "the posting requires availability in the resume; the reviewed resume does not state it yet (correction queued or needed)"
    return None


def owner_hold(p: dict) -> str | None:
    return (config.load().get("owner_holds") or {}).get(p["posting_id"])


def employer_policy(p: dict) -> str | None:
    cn = (p.get("company_norm") or p.get("company") or "").lower()
    return next((v for k, v in _employer_ai_policies().items() if k in cn), None)


def clearance(item: dict) -> tuple[bool, list]:
    """Cleared for owner review today = reviewed by the independent gate, ATS PASS or preferred-only gap, every printed
    bullet current, no correction queued, and no eligibility hold. Everything else is 'undergoing corrections / held'."""
    a, e = item["ats"], item.get("eligibility") or {}
    why = []
    if a["reviewed_version"] is None:
        why.append("no independently reviewed version")
    if a["status"] in ("PENDING", "FAIL"):
        why.append("ATS " + ("validation pending" if a["status"] == "PENDING" else "failed: " + "; ".join(a["issues"])[:160]))
    if a["status"] == "MANDATORY_GAP":
        why.append(f"mandatory keyword correction: {', '.join(a['missing_mandatory'])}")
    if a["outdated_bullets"]:
        why.append(f"prints outdated KB bullets {', '.join(sorted(set(a['outdated_bullets'])))}")
    if a["correction_queued"]:
        why.append("correction queued")
    if item.get("cv_state") and item["cv_state"] != "CORRECTED_PASSED":
        why.append(CV_STATES[item["cv_state"]] + " (CV policy V2)")
    if item.get("employer_policy"):
        why.append(item["employer_policy"])
    if item.get("employer_cap"):
        why.append(item["employer_cap"])
    if item.get("owner_hold"):
        why.append("owner hold: " + item["owner_hold"])
    if item.get("availability_hold"):
        why.append("availability: " + item["availability_hold"])
    if e.get("verdict") in ELIGIBILITY_HOLD:
        why.append(f"eligibility hold ({e.get('verdict')}) — your decision")
    return not why, why


def ready(c, country=None) -> dict:
    from . import handoff
    fx = "0,1" if os.environ.get("RAI3_SHOW_FIXTURES") else "0"
    q = ("SELECT * FROM postings WHERE state IN ({}) AND quality_passed_at IS NOT NULL AND fixture IN ({}) AND duplicate_of IS NULL"
         .format(",".join("?" * len(states.READY_SECTION)), fx))
    args = list(states.READY_SECTION)
    rows = [dict(r) for r in c.execute(q + " ORDER BY quality_passed_at DESC", args)]
    items = []
    for r in rows:
        ta = c.execute("SELECT decision, summary FROM technical_assessments WHERE posting_id=? ORDER BY id DESC LIMIT 1",
                       (r["posting_id"],)).fetchone()
        el = c.execute("SELECT verdict, checks_json FROM eligibility_assessments WHERE posting_id=? ORDER BY id DESC LIMIT 1",
                       (r["posting_id"],)).fetchone()
        it = {k: r[k] for k in ("posting_id", "company", "title", "country_code", "city", "workplace", "employment_type",
                                "apply_url", "date_posted", "deadline", "state", "decision", "quality_passed_at")} \
            | {"readiness": readiness(r), "match": dict(ta) if ta else None,
               "eligibility": {"verdict": el["verdict"], "summary": json.loads(el["checks_json"]).get("summary")} if el else None,
               "ats": ats_status(c, r, handoff.reviewed_version(r))}
        it["cv_state"] = cv_state(c, r, it["ats"]["reviewed_version"])
        it["employer_policy"] = employer_policy(r)
        it["employer_cap"] = employer_cap(c, r)
        it["owner_hold"] = owner_hold(r)
        it["availability_hold"] = availability_hold(c, r)
        it["cleared"], it["not_cleared_because"] = clearance(it)
        items.append(it)
    # packages that had passed review and are being re-prepared now (KB / keyword corrections): shown, never counted ready
    rb = [dict(r) for r in c.execute(
        f"SELECT posting_id, company, company_norm, title, country_code, city, state, apply_url FROM postings WHERE quality_passed_at IS NOT NULL"
        f" AND fixture IN ({fx}) AND duplicate_of IS NULL AND state IN ({','.join('?' * len(REBUILD_STATES))}) ORDER BY state_at DESC", REBUILD_STATES)]
    for r in rb:
        ev = c.execute("SELECT reason FROM status_events WHERE posting_id=? AND to_state='EVIDENCE_RETRIEVED' ORDER BY id DESC LIMIT 1",
                       (r["posting_id"],)).fetchone()
        r["why"] = ev["reason"] if ev else ""
        r["cv_state"] = cv_state(c, r, handoff.reviewed_version(r))
    by_c = {cc: 0 for cc in config.COUNTRIES}
    for it in items:
        if it["cleared"]:
            by_c[it["country_code"]] = by_c.get(it["country_code"], 0) + 1
    if country and country != "ALL":
        items = [i for i in items if i["country_code"] == country]
        rb = [r for r in rb if r["country_code"] == country]
    cleared = [i for i in items if i["cleared"]]
    counts = {"documents_ready": len(cleared), "form_verified": 0, "manual_entry_ready": 0, "awaiting_candidate_answer": 0,
              "awaiting_authentication": 0, "stale": 0,
              "expired": c.execute("SELECT COUNT(*) FROM postings WHERE state='EXPIRED' AND quality_passed_at IS NOT NULL"
                                   + (" AND country_code=?" if country and country != "ALL" else ""),
                                   ([country] if country and country != "ALL" else [])).fetchone()[0]}
    for i in cleared:
        counts[i["readiness"]["sub"]] = counts.get(i["readiness"]["sub"], 0) + 1
        counts["stale"] += i["readiness"]["stale"]
    st = [i["ats"]["status"] for i in items]
    ev = [(i.get("eligibility") or {}).get("verdict") for i in items]
    ats_counts = {"in_ready_state": len(items), "cleared": len(cleared), "held_or_correcting": len(items) - len(cleared),
                  "being_reprepared": len(rb),
                  "ats_pass": st.count("PASS"), "ats_preferred_gap_nonblocking": st.count("PREFERRED_GAP"),
                  "ats_failed": st.count("FAIL") + st.count("MANDATORY_GAP"), "ats_pending": st.count("PENDING"),
                  "mandatory_corrections_pending": sum(1 for i in items if i["ats"]["status"] == "MANDATORY_GAP"
                                                       or i["ats"]["outdated_bullets"]) + len(rb),
                  "quality_review_passed": sum(1 for i in items if i["ats"]["reviewed_version"] is not None),
                  "eligibility_confirmed": ev.count("ELIGIBLE_ON_TEXT"), "eligibility_owner_override": ev.count("OWNER_OVERRIDE"),
                  "eligibility_unconfirmed": ev.count("UNCONFIRMED"), "eligibility_hold": sum(ev.count(v) for v in ELIGIBILITY_HOLD),
                  "employer_ai_policy_hold": sum(1 for i in items if i.get("employer_policy"))}
    cvs = [i["cv_state"] for i in items] + [r["cv_state"] for r in rb]
    ats_counts.update({"cv_" + k.lower(): cvs.count(k) for k in CV_STATES})
    ats_counts["cleared_for_owner_review"] = len(cleared)
    return {"by_country": by_c, "counts": counts, "ats_counts": ats_counts, "items": items, "reprepared": rb,
            "tier_a": tier_a(c, {i["posting_id"] for i in cleared})}


ACTIVE_STATES = ("ELIGIBILITY_CHECKED", "TECHNICALLY_MATCHED", "EVIDENCE_RETRIEVED", "DOCUMENTS_GENERATED", "OUTREACH_PREPARED",
                 "QUALITY_VERIFIED", "BROWSER_PREPARING", "FORM_VERIFIED", "MANUAL_ENTRY_READY", "DISCOVERED", "SOURCE_VERIFIED")


def tier_a(c, cleared: set) -> dict:
    """Tier A completion (owner 2026-12-18): the original 162 (tier_a_original.json) plus every posting matched as Tier A since
    (match task done without deferral or Tier B release). Remaining actionable = in preparation or awaiting match/repair;
    blocked = owner decision, quality-stalled, held, or ineligible/expired/duplicate/rejected."""
    try:
        orig = set(json.loads((config.home() / "tier_a_original.json").read_text())["original"])
    except (OSError, ValueError, KeyError):
        orig = set()
    later = {r[0] for r in c.execute("SELECT DISTINCT posting_id FROM tasks WHERE kind='match' AND status='DONE' AND created_at>="
                                     "'2026-12-16T08:43:40Z' AND (result_json IS NULL OR result_json NOT LIKE '%deferred%')"
                                     " AND (payload_json IS NULL OR payload_json NOT LIKE '%released_tier%')")}
    inv = orig | later
    held = {r[0] for r in c.execute("SELECT posting_id FROM tasks WHERE status='QUEUED' AND last_error LIKE 'held:%'")}
    held |= set(config.load().get("owner_holds") or {})   # persistent owner holds: never actionable until released
    out = {"inventory": len(inv), "original": len(orig), "added_since": len(inv - orig), "cleared": 0, "submitted": 0,
           "actionable": 0, "blocked_owner_decision": 0, "blocked_quality": 0, "blocked_held": 0, "closed": 0}
    for pid in inv:
        r = c.execute("SELECT state FROM postings WHERE posting_id=?", (pid,)).fetchone()
        st = r[0] if r else "?"
        live = c.execute("SELECT 1 FROM tasks WHERE posting_id=? AND status IN ('QUEUED','LEASED','RETRY_PENDING','RATE_LIMITED')"
                         " AND (last_error IS NULL OR last_error NOT LIKE 'held:%')", (pid,)).fetchone()
        k = ("submitted" if st in ("SUBMITTED", "CONFIRMATION_RECEIVED") else "cleared" if pid in cleared else
             "blocked_held" if pid in held or st == "READY_FOR_REVIEW" else
             "actionable" if st in ACTIVE_STATES or (st == "QUALITY_FAILED" and live) else
             "blocked_quality" if st == "QUALITY_FAILED" else "blocked_owner_decision" if st == "NEEDS_CANDIDATE_INPUT" else "closed")
        out[k] += 1
    return out


def decisions(c, country=None) -> list:
    """Postings waiting for the candidate's judgement BEFORE preparation (stretch fit, eligibility review). Not counted as ready."""
    q = "SELECT * FROM postings WHERE state='NEEDS_CANDIDATE_INPUT' AND quality_passed_at IS NULL AND fixture=0 AND duplicate_of IS NULL"
    args = []
    if country and country != "ALL":
        q += " AND country_code=?"
        args.append(country)
    out = []
    for r in c.execute(q + " ORDER BY state_at DESC", args):
        ev = c.execute("SELECT reason FROM status_events WHERE posting_id=? ORDER BY id DESC LIMIT 1", (r["posting_id"],)).fetchone()
        ta = c.execute("SELECT summary FROM technical_assessments WHERE posting_id=? ORDER BY id DESC LIMIT 1", (r["posting_id"],)).fetchone()
        out.append({k: r[k] for k in ("posting_id", "company", "title", "country_code", "city", "apply_url", "date_posted")}
                   | {"why": ev["reason"] if ev else "", "match": ta["summary"] if ta else None, "kind": "decision"})
    q2 = "SELECT * FROM postings WHERE state='QUALITY_FAILED' AND fixture=0 AND duplicate_of IS NULL" + (" AND country_code=?" if args else "")
    for r in c.execute(q2 + " ORDER BY state_at DESC", args):
        qa = c.execute("SELECT issues_json FROM quality_audits WHERE posting_id=? AND kind='gate' ORDER BY id DESC LIMIT 1",
                       (r["posting_id"],)).fetchone()
        iss = json.loads(qa["issues_json"])["issues"] if qa else []
        block = [i for i in iss if not str(i.get("document", "")).lower().startswith("outreach")
                 and i.get("category") in ("unsupported_claim", "wrong_number", "attribution", "privacy", "company_claim_unsupported", "generic")]
        out.append({k: r[k] for k in ("posting_id", "company", "title", "country_code", "city", "apply_url", "date_posted")}
                   | {"why": f"NOT READY — held by the quality gate: {len(block)} blocking finding(s). "
                             + " | ".join(f"{i.get('document')}: {str(i.get('problem'))[:140]}" for i in block[:4]),
                      "match": None, "kind": "quality_held"})
    return out


def usage(c, hours: int = 24) -> dict:
    """Measured model usage from provider_usage (owner 2026-12-16). '$-equiv' is the CLI's API-equivalent figure, NOT a
    subscription charge, and nothing here is the account's weekly quota percentage."""
    since = db.iso(time.time() - hours * 3600)
    cols = ("COUNT(*) calls, SUM(tokens_fresh) fresh, SUM(cache_read) cache_read, SUM(cache_create) cache_create,"
            " SUM(tokens_in) tokens_in, SUM(tokens_out) tokens_out, ROUND(SUM(cost_equiv_usd), 2) usd_equiv")
    g = lambda k: [dict(r) for r in c.execute(f"SELECT {k} key, {cols} FROM provider_usage WHERE started_at >= ? AND model <> 'MOCK'"
                                              f" GROUP BY {k} ORDER BY usd_equiv DESC", (since,))]
    tot = dict(c.execute(f"SELECT {cols} FROM provider_usage WHERE started_at >= ? AND model <> 'MOCK'", (since,)).fetchone())
    passed = c.execute("SELECT COUNT(DISTINCT posting_id) FROM quality_audits WHERE kind='gate' AND verdict='PASS' AND created_at >= ?",
                       (since,)).fetchone()[0]
    return {"hours": hours, "since": since, "total": tot, "packages_passed": passed,
            "per_passed_package": {k: round((tot[k] or 0) / passed, 1) for k in ("calls", "tokens_in", "tokens_out", "usd_equiv")} if passed else None,
            "by_model": g("model"), "by_stage": g("task_kind"), "by_country": g("country"),
            "note": "API-equivalent figures from the Claude CLI; not subscription charges and not the weekly quota percentage"}


def submitted(c) -> list:
    out = []
    for a in c.execute("SELECT * FROM applications ORDER BY submitted_at DESC"):
        a = dict(a)
        a["events"] = [dict(e) for e in c.execute("SELECT status, source, detail, actor, at FROM application_events WHERE app_id=?"
                                                  " ORDER BY id", (a["app_id"],))]
        a["emails"] = [dict(e) for e in c.execute("SELECT category, subject, received_at, confidence FROM email_refs WHERE app_id=?",
                                                  (a["app_id"],))]
        out.append(a)
    return out


def agents(c) -> list:
    out = []
    now = time.time()
    for cc in config.COUNTRIES:
        w = c.execute("SELECT * FROM workers WHERE country=?", (cc,)).fetchone()
        w = dict(w) if w else {"worker_id": config.country_config(cc)["worker_id"], "status": "NEVER_STARTED"}
        w["country"] = cc
        w["heartbeat_age_s"] = int(now - db.ts(w["heartbeat_at"])) if w.get("heartbeat_at") else None
        w["queue"] = queue.depth(c, cc)
        st = {r["state"]: r["n"] for r in c.execute("SELECT state, COUNT(*) n FROM postings WHERE country_code=? GROUP BY state", (cc,))}
        ev = lambda s: c.execute("SELECT COUNT(DISTINCT posting_id) FROM status_events e JOIN postings p USING(posting_id) WHERE"
                                 " p.country_code=? AND e.to_state=?", (cc, s)).fetchone()[0]
        w["counters"] = {"discovered": sum(st.values()), "verified": ev("SOURCE_VERIFIED"), "rejected": st.get("REJECTED", 0),
                         "matched": ev("TECHNICALLY_MATCHED"), "documents_generated": ev("DOCUMENTS_GENERATED"),
                         "quality_failures": c.execute("SELECT COUNT(*) FROM quality_audits q JOIN postings p USING(posting_id) WHERE"
                                                       " p.country_code=? AND q.verdict='FAIL'", (cc,)).fetchone()[0],
                         "ready": c.execute("SELECT COUNT(*) FROM postings WHERE country_code=? AND quality_passed_at IS NOT NULL"
                                            f" AND state IN ({','.join('?' * len(states.READY_SECTION))})",
                                            (cc, *states.READY_SECTION)).fetchone()[0],
                         "needs_decision": c.execute("SELECT COUNT(*) FROM postings WHERE country_code=? AND state='NEEDS_CANDIDATE_INPUT'"
                                                     " AND quality_passed_at IS NULL", (cc,)).fetchone()[0],
                         "submitted": c.execute("SELECT COUNT(*) FROM applications WHERE country_code=?", (cc,)).fetchone()[0]}
        w["errors"] = [dict(e) for e in c.execute("SELECT kind, message, at FROM errors WHERE worker_id=? ORDER BY id DESC LIMIT 5",
                                                  (w["worker_id"],))]
        u = c.execute("SELECT COUNT(*) n, SUM(duration_s) s, SUM(tokens_in) ti, SUM(tokens_out) tout FROM provider_usage WHERE country=?"
                      " AND started_at >= ?", (cc, db.now()[:10])).fetchone()
        w["usage_today"] = dict(u)
        out.append(w)
    return out


def status_flags(c, p: dict, d: dict) -> list:
    """Separate, honest readiness facts. A historical headless inspection is never shown as a filled visible form."""
    docs = d.get("documents") or []
    v = docs[0]["version"] if docs else None
    cur = [x for x in docs if x["version"] == v]
    have = lambda k: any(x["kind"] == k and x.get("path_pdf") for x in cur)
    br, h = d.get("browser"), d.get("handoff")
    bf = json.loads(br["fields_json"] or "[]") if br else []
    owner_req = [f for f in (h["owner_fields"] if h else []) if f.get("required") and f.get("type") != "file"] if h else \
        [f for f in bf if f.get("required") and f.get("status") not in ("VERIFIED", "DRAFT", "CANDIDATE_ATTACHES")]
    uploads = any(f.get("type") == "file" for f in bf) or bool(h and any(f.get("type") == "file" for f in h["owner_fields"]))
    sub = c.execute("SELECT 1 FROM applications WHERE posting_id=? AND status IN ('Submitted','SUBMITTED','Confirmed','CONFIRMED') LIMIT 1", (p["posting_id"],)).fetchone() \
        if c.execute("SELECT name FROM sqlite_master WHERE name='applications'").fetchone() else None
    manual = bool((h and h["status"] == "MANUAL_ENTRY_REQUIRED") or (br and br["status"] in ("AUTOMATION_NOT_PERMITTED", "AUTHENTICATION_REQUIRED", "FORM_NOT_FOUND")))
    live = bool(h and h["window_open"] and h["status"] in ("VISIBLE_FILLED_VERIFIED", "VISIBLE_PARTIAL"))
    ats_rep, ats_note = None, "not validated yet"
    rv = d.get("reviewed_version") if d.get("reviewed_version") is not None else v
    try:
        ats_rep = json.loads((config.artifacts() / p["country_code"] / p["posting_id"] / f"v{rv}" / "resume" / "ATS_VALIDATION.json").read_text())
        kw = ats_rep.get("keywords") or {}
        ats_note = (f"PDF and DOCX read back; {kw.get('printed', 0)} of {kw.get('verified_in_job_description', 0)} verified "
                    "job-description skills printed (a count, not an ATS score)") if ats_rep.get("ok") else \
            "; ".join(i["problem"] for i in ats_rep.get("issues", []))[:300]
    except (OSError, ValueError):
        pass
    return [
        {"k": "Documents ready", "on": have("resume") and have("cover_letter")},
        {"k": "Resume passed ATS validation", "on": bool(ats_rep and ats_rep.get("ok")), "note": ats_note},
        {"k": "Application answers reviewed", "on": d.get("reviewed_version") is not None,
         "note": f"package v{d.get('reviewed_version')} passed the independent gate" if d.get("reviewed_version") is not None else ""},
        {"k": "Browser preparation available", "on": bool(br) and not manual,
         "note": f"headless inspection {br['verified_at']} (closed; not your browser)" if br else ""},
        {"k": "Visible form populated and verified", "on": live and h["status"] == "VISIBLE_FILLED_VERIFIED",
         "note": (f"{h['status']} at {h['verified_at']}; window {'open' if h['window_open'] else 'closed'}") if h else "not opened yet"},
        {"k": "Awaiting owner answers", "on": bool(owner_req), "note": f"{len(owner_req)} required"},
        {"k": "Awaiting document uploads", "on": uploads and not sub},
        {"k": "Manual entry required", "on": manual},
        {"k": "Ready for owner submission", "on": live and not manual and d.get("reviewed_version") is not None,
         "note": "after you answer the outlined questions and attach the files"},
        {"k": "Submitted (confirmed evidence)", "on": bool(sub)},
    ]


def detail(c, pid) -> dict:
    p = c.execute("SELECT * FROM postings WHERE posting_id=?", (pid,)).fetchone()
    if not p:
        return {"error": "unknown"}
    p = dict(p)
    one = lambda q: (lambda r: dict(r) if r else None)(c.execute(q, (pid,)).fetchone())
    d = {"posting": p, "readiness": readiness(p),
         "jd": (c.execute("SELECT text FROM jd_versions WHERE posting_id=? ORDER BY id DESC LIMIT 1", (pid,)).fetchone() or {"text": ""})["text"],
         "eligibility": one("SELECT * FROM eligibility_assessments WHERE posting_id=? ORDER BY id DESC LIMIT 1"),
         "technical": one("SELECT * FROM technical_assessments WHERE posting_id=? ORDER BY id DESC LIMIT 1"),
         "documents": [dict(r) for r in c.execute("SELECT * FROM documents WHERE posting_id=? ORDER BY version DESC, kind", (pid,))],
         "answers": [dict(r) for r in c.execute("SELECT * FROM application_answers WHERE posting_id=? AND version=(SELECT MAX(version)"
                                                " FROM application_answers WHERE posting_id=?)", (pid, pid))],
         "contacts": [dict(r) for r in c.execute("SELECT * FROM contacts WHERE posting_id=?", (pid,))],
         "outreach": [dict(r) for r in c.execute("SELECT o.*, c.name FROM outreach_drafts o LEFT JOIN contacts c ON c.id=o.contact_id"
                                                 " WHERE o.posting_id=? AND o.version=(SELECT MAX(version) FROM outreach_drafts WHERE"
                                                 " posting_id=?)", (pid, pid))],
         "browser": one("SELECT * FROM browser_states WHERE posting_id=? ORDER BY id DESC LIMIT 1"),
         "quality": [dict(r) for r in c.execute("SELECT * FROM quality_audits WHERE posting_id=? ORDER BY id DESC", (pid,))],
         "events": [dict(r) for r in c.execute("SELECT * FROM status_events WHERE posting_id=? ORDER BY id", (pid,))],
         "sources": [dict(r) for r in c.execute("SELECT source, url, seen_at, seen_by FROM posting_sources WHERE posting_id=?", (pid,))]}
    r = c.execute("SELECT research_path FROM company_research WHERE company_norm IN (?, ?) ORDER BY id DESC LIMIT 1",
                  (f"{p['company_norm']}#{pid}", p["company_norm"])).fetchone()
    d["company_research"] = json.loads(Path(r["research_path"]).read_text()) if r else None
    if d["technical"]:
        d["technical"]["requirements"] = json.loads(d["technical"].pop("requirements_json"))
    if d["eligibility"]:
        d["eligibility"]["checks"] = json.loads(d["eligibility"].pop("checks_json"))
    from . import handoff
    d["handoff"] = handoff.live(c, pid)
    d["reviewed_version"] = handoff.reviewed_version(p)
    d["status_flags"] = status_flags(c, p, d)
    if d["documents"]:
        v = d["documents"][0]["version"]
        me = config.artifacts() / p["country_code"] / pid / f"v{v}" / "MANUAL_ENTRY.md"
        d["manual_entry"] = me.read_text() if me.exists() else None
    return d


class H(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def send(self, code, body, ctype="application/json", extra=None):
        b = body if isinstance(body, bytes) else (json.dumps(body, default=str).encode() if ctype == "application/json" else body.encode())
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(b)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Frame-Options", "DENY")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(b)

    def do_GET(self):
        u = urlparse(self.path)
        q = {k: v[0] for k, v in parse_qs(u.query).items()}
        c = con()
        try:
            if u.path == "/":
                return self.send(200, (STATIC / "index.html").read_text().replace("__TOKEN__", TOKEN), "text/html; charset=utf-8")
            if u.path in ("/app.js", "/app.css"):
                return self.send(200, (STATIC / u.path[1:]).read_text(), "text/javascript" if u.path.endswith("js") else "text/css")
            if u.path == "/api/ready":
                return self.send(200, ready(c, q.get("country")))
            if u.path == "/api/usage":
                return self.send(200, usage(c, int(q.get("hours", 24))))
            if u.path == "/api/decisions":
                return self.send(200, decisions(c, q.get("country")))
            if u.path == "/api/submitted":
                return self.send(200, submitted(c))
            if u.path == "/api/agents":
                return self.send(200, {"agents": agents(c), "estop": db.get_control(c, "estop") == "1",
                                       "rate_limits": [dict(r) for r in c.execute("SELECT * FROM rate_limits")]})
            if u.path.startswith("/api/posting/"):
                return self.send(200, detail(c, u.path.rsplit("/", 1)[1]))
            if u.path == "/file":
                p = Path(q.get("p", "")).resolve()
                if not str(p).startswith(str(config.artifacts().resolve())) or not p.is_file():
                    return self.send(403, {"error": "outside the artifact store"})
                disp = "inline" if q.get("inline") else f'attachment; filename="{p.name}"'
                return self.send(200, p.read_bytes(), mimetypes.guess_type(p.name)[0] or "application/octet-stream",
                                 {"Content-Disposition": disp})
            self.send(404, {"error": "not found"})
        finally:
            c.close()

    def do_POST(self):
        origin = self.headers.get("Origin") or ""
        port = config.load()["dashboard_port"]
        if self.headers.get("X-RAI3-Token") != TOKEN or (origin and origin not in (f"http://127.0.0.1:{port}", f"http://localhost:{port}")):
            return self.send(403, {"error": "forbidden"})
        body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))) or b"{}")
        c = con()
        try:
            return self.send(200, action(c, body))
        except (applications.Refused, db.TransitionError) as e:
            return self.send(409, {"error": str(e)})
        finally:
            c.close()


def action(c, b: dict) -> dict:
    a, pid = b.get("action"), b.get("posting_id")
    with db.tx(c):
        db.audit(c, "candidate-dashboard", a, pid or b.get("app_id") or b.get("country") or "", {k: v for k, v in b.items() if k != "action"})
    if a == "mark_submitted":
        if (b.get("confirm") or "").strip() != "I submitted it":
            raise applications.Refused('type "I submitted it" to record a submission you made yourself')
        return applications.record_submission(c, pid, "candidate", b.get("source") or "dashboard", b.get("notes", ""))
    if a == "reject":
        applications.reject(c, pid, "candidate", b.get("reason", "candidate decision"))
        return {"ok": True}
    if a == "regenerate":
        applications.request_regeneration(c, pid, "candidate", b.get("feedback", "regenerate"))
        return {"ok": True}
    if a == "continue":
        applications.continue_review(c, pid, "candidate", b.get("note", "candidate approved proceeding"))
        return {"ok": True}
    if a == "app_status":
        applications.set_status(c, b["app_id"], b["status"], "candidate", "dashboard", b.get("detail", ""), b.get("follow_up_at"))
        return {"ok": True}
    if a == "outreach_sent":
        with db.tx(c):
            c.execute("UPDATE outreach_drafts SET status='SENT_BY_CANDIDATE', sent_marked_at=? WHERE id=?", (db.now(), b["draft_id"]))
        return {"ok": True}
    if a in ("open_fill", "refill"):
        from . import handoff
        h = handoff.live(c, pid)
        if h and h.get("window_open"):
            return {"ok": False, "note": "This application is already open in a filled Chrome window. Use that window "
                                         "(closing it ends the session; then use Refill)."}
        overwrite = a == "refill" and (b.get("confirm_overwrite") or "") == "overwrite my entries"
        log = open(config.logs() / f"handoff_{pid}.out", "a")
        p = subprocess.Popen([sys.executable, "-m", "rai3.handoff", pid] + (["--overwrite"] if overwrite else []), cwd=str(config.REPO),
                             stdout=log, stderr=subprocess.STDOUT, start_new_session=True)
        import threading
        threading.Thread(target=p.wait, daemon=True).start()          # reap when the owner closes the window
        return {"ok": True, "pid": p.pid, "note": "A Chrome window opens on the real employer application and fills your verified "
                "profile fields and reviewed answers. Fields you already typed are kept" + (" (overwrite confirmed)" if overwrite else "")
                + ". Attach the documents, answer the outlined questions, and submit yourself. It never submits."}
    if a in ("pause", "resume"):
        cc = b["country"]
        ccs = list(config.COUNTRIES) if cc == "ALL" else [cc]
        with db.tx(c):
            for x in ccs:
                c.execute("UPDATE workers SET desired=? WHERE country=?", ("PAUSED" if a == "pause" else "RUNNING", x))
        return {"ok": True}
    if a in ("estop", "estop_clear"):
        with db.tx(c):
            db.set_control(c, "estop", "1" if a == "estop" else "0", "candidate-dashboard")
        return {"ok": True}
    raise applications.Refused(f"unknown action {a}")


def main():
    config.ensure_dirs()
    db.init().close()
    port = config.load()["dashboard_port"]
    srv = ThreadingHTTPServer(("127.0.0.1", port), H)
    (config.run_dir() / "dashboard.pid").write_text(str(os.getpid()))
    print(f"http://127.0.0.1:{port}", flush=True)
    srv.serve_forever()


if __name__ == "__main__":
    main()

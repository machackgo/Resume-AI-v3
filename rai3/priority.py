"""Deterministic pre-match prioritisation (owner 2026-12-16). No model calls.

Ranks postings waiting for the expensive Sonnet+Opus match so the strongest opportunities are processed first. It never
rejects: weak or ambiguous postings are DEFERRED (kept in the backlog with their checkpoints) and can be released later.
Signals: verified KB skills named in the posting (local KB, resume-eligible skills only), target role + early-career title,
stated professional-experience floor, eligibility verdict and sponsorship wording, 2027 graduation compatibility, posting
freshness. Salary is neutral: the owner profile records no salary preference yet."""
from __future__ import annotations

import json
import re
import time
from pathlib import Path

from . import config, db

TARGET = re.compile(r"\b(ai|a\.i\.|ml|machine learning|llm|genai|generative|applied (ai|scien)|research engineer|agent|agentic|nlp|"
                    r"deep learning|mlops|ai infra|data engineer|data scien|software engineer|software developer|full[- ]?stack|"
                    r"backend|platform engineer|forward deployed|"
                    # owner 2026-12-16: MLOps / DevOps / Cloud / ML-infrastructure / reliability families are target roles too
                    r"dev ?ops|devsecops|ml ?ops|site reliability|sre|reliability engineer|cloud|infrastructure|infra|platform|"
                    r"ml systems|ai systems|hpc|build (and|&) release|release engineer|ci/cd|production engineer|systems engineer|"
                    r"model (serving|deployment)|developer productivity|(test|software|cloud|infrastructure) automation)\b", re.I)
# Infrastructure tools the KB cannot verify (owner: never treat production Kubernetes/Terraform/... as demonstrated). A posting
# that REQUIRES them is ranked lower; matching still decides, and such skills are reported as gaps, never added.
UNVERIFIED_INFRA = re.compile(r"\b(kubernetes|k8s|terraform|ansible|helm|puppet|chef|pulumi|cloudformation|openshift|istio|argo ?cd)\b", re.I)
EARLY = re.compile(r"\b(graduate|new grad|entry|junior|jr\.?|early[- ]career|associate|campus|university|2027|i|1|level 1)\b", re.I)
SENIOR = re.compile(r"\b(senior|sr\.?|(?<!technical )staff|lead|principal|manager|director|head of|architect|vp)\b", re.I)
YEARS = re.compile(r"(\d{1,2})\s*\+?\s*(?:-|–|to)?\s*(?:\d{1,2}\s*)?\+?\s*years?", re.I)
NO_SPONSOR = re.compile(r"(not|unable to|cannot|can't|won't|will not|no)\s+(provide\s+|offer\s+)?(visa\s+)?sponsor|"
                        r"without (the need for )?(visa )?sponsorship|must (already )?(have|hold) (the )?(right|authori[sz]ation) to work", re.I)
SPONSOR = re.compile(r"(visa sponsorship (is )?(available|provided|offered)|we (will |can )?sponsor|sponsorship available|relocation and visa)", re.I)

_SKILLS: dict = {}


def kb_skills() -> list:
    path = config.kb_data_dir() / "CANONICAL" / "skills.jsonl"
    key = (str(path), path.stat().st_mtime)
    if _SKILLS.get("key") != key:
        out = []
        for line in path.read_text().splitlines():
            if line.strip():
                s = json.loads(line)
                if s.get("resume_eligible"):
                    terms = [t for t in [s["name"], *(s.get("aliases") or [])] if t and len(t) >= 3]
                    out.append((s["name"], re.compile(r"(?<![\w-])(" + "|".join(re.escape(t) for t in terms) + r")(?![\w-])", re.I)))
        _SKILLS.clear()
        _SKILLS.update(key=key, skills=out)
    return _SKILLS["skills"]


def score(con, p: dict) -> tuple[int, list]:
    jd = (con.execute("SELECT text FROM jd_versions WHERE posting_id=? ORDER BY id DESC LIMIT 1", (p["posting_id"],)).fetchone()
          or {"text": ""})["text"] or ""
    title, why, s = p["title"] or "", [], 0
    hits = sorted({n for n, rx in kb_skills() if rx.search(jd)})
    s += min(len(hits), 12) * 3                                              # up to 36
    why.append(f"{len(hits)} verified skills named")
    if TARGET.search(title):
        s += 15; why.append("target role")
    req = " ".join(l for l in jd.splitlines() if re.search(r"\b(required|must|minimum|you have|you will have|qualifications)\b", l, re.I))
    tools = sorted({m.group(1).lower() for m in UNVERIFIED_INFRA.finditer(req or jd)} - {t.lower() for t in hits})
    if tools:
        s -= min(12, 4 * len(tools)); why.append(f"unverified infra tooling named: {', '.join(tools[:4])}")
    if EARLY.search(title) or re.search(r"\b(new grad|graduate program|early career|entry[- ]level|2027)\b", jd, re.I):
        s += 10; why.append("early-career")
    if SENIOR.search(title):
        s -= 30; why.append("senior title")
    ys = [int(m.group(1)) for m in YEARS.finditer(jd[:20000]) if 0 < int(m.group(1)) < 20]
    y = min(ys) if ys else 0
    s += 15 if y <= 1 else 8 if y == 2 else -10 if y >= 4 else 0
    why.append(f"experience floor {y}y" if y else "no experience floor stated")
    el = con.execute("SELECT verdict, checks_json FROM eligibility_assessments WHERE posting_id=? ORDER BY id DESC LIMIT 1",
                     (p["posting_id"],)).fetchone()
    v = el["verdict"] if el else None
    s += {"ELIGIBLE_ON_TEXT": 10, "OWNER_OVERRIDE": 10, "UNCONFIRMED": 5}.get(v, 0)
    if el and any(c.get("check") == "graduation" and c.get("status") == "OK" for c in json.loads(el["checks_json"]).get("checks", [])):
        s += 5; why.append("2027 graduation compatible")
    text = (p.get("sponsorship_text") or "") + " " + jd
    if NO_SPONSOR.search(text):
        s -= 15; why.append("no-sponsorship wording")
    elif SPONSOR.search(text):
        s += 8; why.append("sponsorship offered")
    when = p.get("date_posted") or p.get("discovered_at") or ""
    age = (time.time() - db.ts(when[:10] + "T00:00:00Z")) / 86400 if re.match(r"\d{4}-\d\d-\d\d", when) else 999
    s += 10 if age <= 14 else 7 if age <= 30 else 4 if age <= 60 else 1 if age <= 120 else 0
    why.append(f"posted {int(age)}d ago" if age < 999 else "posting date unknown")
    return s, why


# tiers (owner 2026-12-16): A first, B after, C deferred (never rejected). Thresholds set from the measured backlog distribution
# (909 postings: median 50, 75th percentile 60); revisit only with measured outcomes.
TIER_A, TIER_B = 65, 50
DEADLINE = re.compile(r"(closing date|apply by|applications? (close|closes|deadline)|deadline( for applications)?|closes on)"
                      r"\W{0,5}(?:is\W{0,3})?(\d{1,2}(?:st|nd|rd|th)? \w+ 20\d\d|\w+ \d{1,2}(?:st|nd|rd|th)?,? 20\d\d|20\d\d-\d\d-\d\d|\d{1,2}/\d{1,2}/20\d\d)", re.I)


def deadline(con, p: dict) -> str | None:
    """Structured deadline, else a deadline sentence in the posting text (as written; not parsed into a date)."""
    if p.get("deadline"):
        return p["deadline"]
    jd = (con.execute("SELECT text FROM jd_versions WHERE posting_id=? ORDER BY id DESC LIMIT 1", (p["posting_id"],)).fetchone()
          or {"text": ""})["text"] or ""
    m = DEADLINE.search(jd)
    return m.group(4) if m else None


def held_tiers() -> set:
    return set(config.load().get("match_hold_tiers", ["C"]))
DEFER_S = 30 * 86400


def tier(sc: int) -> str:
    return "A" if sc >= TIER_A else "B" if sc >= TIER_B else "C"


def priority_offset(sc: int) -> int:
    return {"A": 0, "B": 10, "C": 40}[tier(sc)]


def rank_backlog(con, release_min: int | None = None, dry_run: bool = False) -> dict:
    """Re-rank every queued match task; defer tier C (kept, never rejected). release_min: release deferred tasks scoring >= it."""
    from . import queue
    out = {"A": 0, "B": 0, "C": 0, "deferred_now": 0, "released": 0}
    now = time.time()
    rows = [dict(r) for r in con.execute(
        "SELECT t.task_id, t.payload_json, t.priority, p.* FROM tasks t JOIN postings p USING(posting_id)"
        " WHERE t.kind='match' AND t.status IN ('QUEUED','RETRY_PENDING','RATE_LIMITED')")]
    upd = []
    for r in rows:
        pay = json.loads(r["payload_json"] or "{}")
        sc, why = score(con, r)
        t = tier(sc)
        if pay.get("deferred_score") is not None and release_min is not None and sc >= release_min:
            pay.pop("deferred_score", None); pay["release"] = True
            upd.append((json.dumps(pay), 30 + priority_offset(sc), db.iso(now), r["task_id"])); out["released"] += 1
        elif pay.get("deferred_score") is not None or pay.get("release"):
            continue
        elif t in held_tiers():
            pay.update(deferred_score=sc, tier=t, why=why[:6], deadline=deadline(con, r))
            upd.append((json.dumps(pay), 70, db.iso(now + DEFER_S), r["task_id"])); out[t] += 1; out["deferred_now"] += 1
        else:
            upd.append((json.dumps(pay), 30 + priority_offset(sc), None, r["task_id"])); out[t] += 1
    out["held_tiers"] = sorted(held_tiers())
    out["deferred_with_deadline"] = [
        {"posting_id": r["posting_id"], "deadline": json.loads(r["payload_json"] or "{}").get("deadline"), "score": json.loads(r["payload_json"] or "{}").get("deferred_score")}
        for r in con.execute("SELECT posting_id, payload_json FROM tasks WHERE kind='match' AND status='QUEUED' AND payload_json LIKE '%\"deadline\": \"%'")]
    if not dry_run:
        with db.tx(con):
            for pay, pr, ra, tid in upd:
                if ra:
                    con.execute("UPDATE tasks SET payload_json=?, priority=?, run_after=?, updated_at=? WHERE task_id=?",
                                (pay, pr, ra, db.now(), tid))
                else:
                    con.execute("UPDATE tasks SET payload_json=?, priority=?, updated_at=? WHERE task_id=?", (pay, pr, db.now(), tid))
            db.audit(con, "system-maintenance", "prioritize_backlog", "", out)
    return out


# ------------------------------------------------------------------ Tier B release (owner 2026-12-18, production mode)
ACTIVE_PIPE = ("TECHNICALLY_MATCHED", "EVIDENCE_RETRIEVED", "DOCUMENTS_GENERATED", "OUTREACH_PREPARED", "QUALITY_VERIFIED",
               "BROWSER_PREPARING")
JD_CUES = re.compile(r"\b(requirements?|qualifications?|you (will|have|bring)|responsibilit|what you|experience (with|in)|about the role|we.re looking)", re.I)
OK_ELIG = ("ELIGIBLE_ON_TEXT", "OWNER_OVERRIDE", "UNCONFIRMED")
_DATE_FMTS = ("%d %B %Y", "%d %b %Y", "%B %d %Y", "%b %d %Y", "%Y-%m-%d", "%d/%m/%Y")


def deadline_ts(text: str | None) -> float | None:
    import datetime as _dt
    if not text:
        return None
    t = re.sub(r"(\d)(st|nd|rd|th)\b", r"\1", str(text)).replace(",", " ")
    t = " ".join(t.split())[:40]
    for f in _DATE_FMTS:
        try:
            return _dt.datetime.strptime(t[:10] if f == "%Y-%m-%d" else t, f).replace(tzinfo=_dt.timezone.utc).timestamp()
        except ValueError:
            continue
    return None


def tier_b_candidates(con, cc: str) -> list:
    """Deferred Tier B match tasks for one country that pass the deterministic re-check (no model call): current score still
    Tier B, target role, not senior, experience floor <= 2 y, eligibility not in conflict/review, no failed eligibility check
    (graduation / availability / term), posting active and fresh (<= 60 d), deadline not passed, employer cap not full.
    Ordered: deadline before the 30-day deferral ends first, then score."""
    from .stages import capped_group_full
    now, out = time.time(), []
    rows = [dict(r) for r in con.execute(
        "SELECT t.task_id, t.payload_json, p.* FROM tasks t JOIN postings p USING(posting_id) WHERE t.kind='match'"
        " AND t.status='QUEUED' AND t.country=? AND t.payload_json LIKE '%\"tier\": \"B\"%' AND p.state='ELIGIBILITY_CHECKED'", (cc,))]
    for r in rows:
        if r.get("availability") not in (None, "ACTIVE") or SENIOR.search(r["title"] or "") or not TARGET.search(r["title"] or ""):
            continue
        sc, why = score(con, r)
        if tier(sc) != "B":
            continue
        jd = (con.execute("SELECT text FROM jd_versions WHERE posting_id=? ORDER BY id DESC LIMIT 1", (r["posting_id"],)).fetchone()
              or {"text": ""})["text"] or ""
        if not JD_CUES.search(jd) or jd.lstrip()[:400].count('{"') > 2:   # stored page is not a job description
            continue
        ys = [int(m.group(1)) for m in YEARS.finditer(jd[:20000]) if 0 < int(m.group(1)) < 20]
        if ys and min(ys) > 2:
            continue
        el = con.execute("SELECT verdict, checks_json FROM eligibility_assessments WHERE posting_id=? ORDER BY id DESC LIMIT 1",
                         (r["posting_id"],)).fetchone()
        if not el or el["verdict"] not in OK_ELIG:
            continue
        if any(c.get("status") in ("CONFLICT", "LIKELY_CONFLICT", "FAIL") for c in json.loads(el["checks_json"] or "{}").get("checks", [])):
            continue
        when = r.get("date_posted") or r.get("discovered_at") or ""
        age = (now - db.ts(when[:10] + "T00:00:00Z")) / 86400 if re.match(r"\d{4}-\d\d-\d\d", when) else 999
        if age > 60:
            continue
        dl = deadline_ts(deadline(con, r))
        if dl is not None and dl < now:
            continue
        if capped_group_full(con, r):
            continue
        urgent = dl is not None and dl < now + DEFER_S
        out.append({"task_id": r["task_id"], "posting_id": r["posting_id"], "score": sc, "urgent": urgent,
                    "deadline": deadline(con, r), "title": r["title"], "company": r["company"], "why": why[:6]})
    return sorted(out, key=lambda x: (not x["urgent"], -x["score"]))


def _slot_utilisation(con, minutes: int = 60) -> float:
    """Share of the last `minutes` in which the single shared model slot was busy (from provider_usage durations)."""
    since = time.time() - minutes * 60
    busy = 0.0
    for r in con.execute("SELECT started_at, duration_s FROM provider_usage WHERE started_at>=?", (db.iso(since - 3600),)):
        st = db.ts(r["started_at"])
        busy += max(0.0, min(st + (r["duration_s"] or 0), time.time()) - max(st, since))
    return min(1.0, busy / (minutes * 60))


def release_tier_b(con, dry_run: bool = False) -> dict:
    """Adaptive Tier B scheduler (owner 2026-12-18, replaces the fixed daily caps). Every supervisor run (5 min), no model call:
    - pauses while the provider is in a recorded usage-limit cooldown (tasks keep their checkpoints and resume after it);
    - capacity = max_active postings in preparation (released-but-unmatched included; held/stalled/owner-review excluded),
      lowered to 1 when the shared model slot was busy > busy_threshold of the last hour;
    - fills free capacity with the best re-checked Tier B postings from countries whose Tier A work is exhausted,
      deadline-urgent first, then score, round-robin across countries (max_per_country in flight).
    Writes run/tier_b_status.json for the live monitor."""
    cfg = {"enabled": True, "max_active": 3, "max_per_country": 2, "busy_threshold": 0.85,
           **(config.load().get("tier_b_release") or {})}
    now = time.time(); nowiso = db.iso(now)
    st = {"at": nowiso, "released": [], "countries": {}}
    lim = con.execute("SELECT limited_until FROM rate_limits WHERE provider='claude-subscription'").fetchone()
    cooldown = lim["limited_until"] if lim and lim["limited_until"] and lim["limited_until"] > nowiso else None
    held = {r[0] for r in con.execute("SELECT posting_id FROM tasks WHERE kind='documents' AND status='QUEUED' AND last_error LIKE 'held:%'")}
    def inflight(cc=None):
        q = f"SELECT posting_id, country_code FROM postings WHERE state IN ({','.join('?' * len(ACTIVE_PIPE))})"
        rows = [r for r in con.execute(q, ACTIVE_PIPE) if r[0] not in held and (cc is None or r[1] == cc)]
        rel = [r for r in con.execute("SELECT posting_id, country FROM tasks WHERE kind='match' AND status IN ('QUEUED','LEASED',"
                                      "'RETRY_PENDING','RATE_LIMITED') AND payload_json LIKE '%released_tier%'")
               if cc is None or r[1] == cc]
        return len(rows) + len(rel)
    util = _slot_utilisation(con)
    cap = 1 if util > cfg["busy_threshold"] else cfg["max_active"]
    active = inflight()
    st.update(provider_cooldown_until=cooldown, slot_utilisation_1h=round(util, 2), capacity=cap, active=active)
    plans = {}
    for cc in config.COUNTRIES:
        due_a = con.execute("SELECT COUNT(*) FROM tasks WHERE kind='match' AND country=? AND status IN ('QUEUED','RETRY_PENDING','LEASED')"
                            " AND run_after<=? AND payload_json NOT LIKE '%deferred_score%' AND payload_json NOT LIKE '%released_tier%'",
                            (cc, nowiso)).fetchone()[0]
        cands = tier_b_candidates(con, cc) if cfg["enabled"] and "B" in held_tiers() else []
        mine = inflight(cc)
        why = ("Tier A work runnable" if due_a else "no eligible Tier B postings" if not cands else
               "provider cooldown" if cooldown else f"country in-flight limit ({mine}/{cfg['max_per_country']})"
               if mine >= cfg["max_per_country"] else f"global preparation capacity full ({active}/{cap})" if active >= cap else "release")
        st["countries"][cc] = {"tier_a_runnable": due_a, "tier_b_eligible": len(cands), "in_flight": mine, "decision": why,
                               "next_candidate": ({k: cands[0][k] for k in ("posting_id", "company", "title", "score", "urgent")}
                                                  if cands else None)}
        if why == "release":
            plans[cc] = [dict(c, cc=cc, slot=n + mine) for n, c in enumerate(cands[:cfg["max_per_country"] - mine])]
    order = sorted((c for v in plans.values() for c in v), key=lambda c: (c["slot"], not c["urgent"], -c["score"]))
    for c in order:
        if active >= cap or cooldown or not cfg["enabled"]:
            break
        active += 1
        st["released"].append({k: c[k] for k in ("cc", "posting_id", "score", "urgent", "deadline")})
        if dry_run:
            continue
        with db.tx(con):
            pay = json.loads(con.execute("SELECT payload_json FROM tasks WHERE task_id=?", (c["task_id"],)).fetchone()[0] or "{}")
            pay.pop("deferred_score", None)
            pay.update(release=True, released_tier="B")
            con.execute("UPDATE tasks SET payload_json=?, priority=?, run_after=?, updated_at=? WHERE task_id=?",
                        (json.dumps(pay), 25 if c["urgent"] else 40, nowiso, db.now(), c["task_id"]))
            db.audit(con, "system-supervisor", "tier_b_released", c["posting_id"],
                     {"country": c["cc"], "score": c["score"], "urgent": c["urgent"], "deadline": c["deadline"], "why": c["why"],
                      "capacity": cap, "slot_utilisation_1h": round(util, 2)})
    st["active"] = active
    if not dry_run:
        try:
            (config.run_dir() / "tier_b_status.json").write_text(json.dumps(st, indent=1))
        except OSError:
            pass
    return {"released": st["released"], "active": active, "capacity": cap, "cooldown": cooldown}

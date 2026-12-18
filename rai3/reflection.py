"""Reflection: measured, validated self-improvement shared across the six countries.

Each reflection cycle (per country, recurring):
  1. MEASURE   deterministic metrics from the database since the previous cycle (discovery yield by source, eligibility and
               gate outcomes, recurring reviewer finding categories, owner decisions, errors, model calls per package).
  2. REFLECT   one Opus call over those metrics + the actual recent reviewer findings + owner decisions/notes -> proposed
               lessons, each with evidence and a typed action.
  3. VALIDATE  only low-risk, typed actions are applied automatically:
                 - generation_rule: a writing rule derived from >=2 independent reviewer findings of the same kind; it is
                   added to the shared rules every generation prompt receives (all countries unless scoped);
                 - research_focus: a discovery focus for that country's Deep Job Research;
               everything else (eligibility/matching/code changes) is recorded as a PROPOSAL for the coordinator; nothing
               weakens a mandatory requirement, changes owner policy or invents facts.
  4. EVALUATE  every active lesson stores the metric it should move and its baseline; later cycles compare; a lesson that
               made its metric worse is DEACTIVATED (rollback) and recorded as such, so reflection learns which lesson types work.
All state is in the shared database, so it survives restarts and usage-limit pauses.
"""
from __future__ import annotations

import json
import re

from . import db, llm

LESSON_SCHEMA = {
    "type": "object", "additionalProperties": False, "required": ["lessons", "self_assessment"],
    "properties": {
        "lessons": {"type": "array", "maxItems": 8, "items": {
            "type": "object", "additionalProperties": False,
            "required": ["scope", "category", "lesson", "evidence", "action_type", "action", "metric"],
            "properties": {"scope": {"type": "string", "enum": ["global", "country"]},
                           "category": {"type": "string", "enum": ["discovery", "eligibility", "matching", "generation", "quality",
                                                                   "operations"]},
                           "lesson": {"type": "string"}, "evidence": {"type": "string"},
                           "action_type": {"type": "string", "enum": ["generation_rule", "research_focus", "proposal", "none"]},
                           "action": {"type": "string"},
                           "metric": {"type": "string", "enum": ["gate_first_pass_rate", "gate_pass_rate", "verified_new_postings",
                                                                 "false_rejections", "none"]}}}},
        "self_assessment": {"type": "string"}}}

DDL = """
CREATE TABLE IF NOT EXISTS deep_research_runs (
  id INTEGER PRIMARY KEY, country TEXT, worker_id TEXT, started_at TEXT, finished_at TEXT, focus TEXT, candidates INTEGER,
  verified INTEGER, ingested INTEGER, duplicates INTEGER, boards_added INTEGER, rejected_json TEXT, sources_json TEXT);
CREATE TABLE IF NOT EXISTS reflection_cycles (
  id INTEGER PRIMARY KEY, country TEXT, at TEXT, metrics_json TEXT, self_assessment TEXT, evaluated_json TEXT);
CREATE TABLE IF NOT EXISTS lessons (
  id INTEGER PRIMARY KEY, cycle_id INTEGER, country TEXT, scope TEXT, category TEXT, lesson TEXT, evidence TEXT,
  action_type TEXT, action TEXT, metric TEXT, baseline REAL, status TEXT NOT NULL DEFAULT 'proposed', created_at TEXT,
  evaluated_at TEXT, outcome TEXT, CHECK (status IN ('proposed','active','rejected','rolled_back','superseded')));
"""


def ensure(con):
    con.executescript(DDL)
    cols = {r[1] for r in con.execute("PRAGMA table_info(lessons)")}
    if "priority" not in cols:              # owner 2026-12-18: mandatory rules must never be crowded out by newer ones
        con.execute("ALTER TABLE lessons ADD COLUMN priority TEXT")


# ------------------------------------------------------------------ rule selection (owner 2026-12-18)
# Mandatory = factual accuracy, numbers and their conditions, claim attribution (incl. AI-work), evidence, eligibility and
# owner authorization. They apply to every task they concern, whatever their age; recent/relevant rules only supplement them.
MANDATORY_RX = re.compile(
    r"ownership|attribut|candidate's (?:real )?(?:engineering )?role|implemented|ai (?:coding|agents?|systems)|ai-assisted|"
    r"authorship|disclosure|number|metric|denominator|count|ratio|condition|limitation|restriction|model name|"
    r"state only what|claim records|only (?:with )?words that appear|character-for-character|exactly as|"
    r"eligib|availability|start date|graduation|personal fact|candidate profile|authori[sz]|\bowner\b|never (?:say or )?imply", re.I)
OUTREACH_RX = re.compile(r"outreach|contact|recipient|linkedin|follow-up|message", re.I)
RESUME_RX = re.compile(r"resume|bullet|skills line|skills section|headline|tagline", re.I)
LETTER_RX = re.compile(r"cover letter|answer|why_qualified|motivation|application question|paragraph", re.I)
STOP = set("the a an and or of to in on for with that this its it is be as by at from any each every only must not never "
           "when a's than then their them they which who what where into same one other more most such should may".split())


def classify(action: str) -> str:
    return "mandatory" if MANDATORY_RX.search(action or "") else "normal"


def applies_to(action: str) -> set:
    """Which tasks a rule concerns: 'resume', 'documents' (letter/answers/repair), 'outreach'. Unspecific = all."""
    t = set()
    if OUTREACH_RX.search(action or ""):
        t.add("outreach")
    if RESUME_RX.search(action or ""):
        t.add("resume")
    if LETTER_RX.search(action or ""):
        t.add("documents")
    if "outreach" in t and not (t - {"outreach"}) and re.search(r"any document|every document|all documents|including", action or "", re.I):
        t |= {"resume", "documents"}
    return t or {"resume", "documents", "outreach"}


def _words(x: str) -> set:
    return {w for w in re.findall(r"[a-z][a-z0-9_-]{2,}", (x or "").lower()) if w not in STOP}


def _jaccard(a: set, b: set) -> float:
    return len(a & b) / max(1, len(a | b))


def select_rules(con, country: str | None = None, context: str = "", task: str = "documents",
                 budget_chars: int = 3500, extra_max: int = 8, dup_threshold: float = 0.6) -> list:
    """All mandatory rules for this task (never truncated), then the most relevant other active rules within a budget.
    Near-duplicates (word Jaccard >= dup_threshold) collapse into the newest; a mandatory rule is never dropped in favour
    of a normal one. Returns rows (id, priority, action)."""
    ensure(con)
    rows = [dict(r) for r in con.execute(
        "SELECT id, country, priority, action FROM lessons WHERE status='active' AND action_type='generation_rule'"
        " AND (scope='global' OR country=?) ORDER BY id DESC", (country,))]
    for r in rows:
        if not r["priority"]:
            r["priority"] = classify(r["action"])
            con.execute("UPDATE lessons SET priority=? WHERE id=? AND priority IS NULL", (r["priority"], r["id"]))
        r["mandatory"] = r["priority"] in ("mandatory", "mandatory_owner")
        r["w"] = _words(r["action"])
    rows = [r for r in rows if task in applies_to(r["action"])]
    kept = []
    for r in sorted(rows, key=lambda r: (not r["mandatory"], -r["id"])):      # mandatory first, newest first
        if r["priority"] != "mandatory_owner" and any(_jaccard(r["w"], k["w"]) >= dup_threshold and (k["mandatory"] or not r["mandatory"])
                                                      for k in kept):
            continue
        kept.append(r)
    mandatory = sorted([r for r in kept if r["mandatory"]], key=lambda r: r["id"])
    ctx = _words(context)
    def score(r):
        return len(r["w"] & ctx) / (len(r["w"]) ** 0.5 or 1) + (0.5 if r["country"] == country else 0) + r["id"] / 1e5
    others, used = [], 0
    for r in sorted([r for r in kept if not r["mandatory"]], key=score, reverse=True):
        if len(others) >= extra_max or used + len(r["action"]) > budget_chars:
            continue
        others.append(r)
        used += len(r["action"])
    return [{"id": r["id"], "priority": r["priority"], "action": r["action"]} for r in mandatory + others]


def metrics(con, country: str, since: str) -> dict:
    q = lambda sql, *a: con.execute(sql, a).fetchone()[0]
    gates = con.execute("SELECT q.posting_id, q.verdict, q.issues_json, q.created_at FROM quality_audits q JOIN postings p USING(posting_id)"
                        " WHERE p.country_code=? AND q.kind='gate' AND q.created_at >= ? ORDER BY q.id", (country, since)).fetchall()
    first = {}
    cats: dict = {}
    ats_fail: dict = {}
    for g in gates:
        first.setdefault(g["posting_id"], g["verdict"])
        for i in json.loads(g["issues_json"] or "{}").get("issues", []):
            if not str(i.get("document", "")).lower().startswith("outreach"):
                cats[i.get("category")] = cats.get(i.get("category"), 0) + 1
            if str(i.get("problem", "")).startswith("ATS:"):      # failures of the ATS gate on the rendered files
                k = str(i["problem"])[5:].split(":")[0][:80]
                ats_fail[k] = ats_fail.get(k, 0) + 1
    n_g = len(gates)
    return {
        "since": since,
        "discovered": q("SELECT COUNT(*) FROM postings WHERE country_code=? AND discovered_at >= ?", country, since),
        "deep_research_ingested": q("SELECT COALESCE(SUM(ingested),0) FROM deep_research_runs WHERE country=? AND finished_at >= ?", country, since),
        "rejected_eligibility": q("SELECT COUNT(*) FROM status_events e JOIN postings p USING(posting_id) WHERE p.country_code=? AND e.at >= ?"
                                  " AND e.to_state='REJECTED' AND e.reason LIKE 'eligibility%'", country, since),
        "rejected_matching": q("SELECT COUNT(*) FROM status_events e JOIN postings p USING(posting_id) WHERE p.country_code=? AND e.at >= ?"
                               " AND e.to_state='REJECTED' AND e.reason NOT LIKE 'eligibility%'", country, since),
        "owner_overrides": q("SELECT COUNT(*) FROM eligibility_assessments e JOIN postings p USING(posting_id) WHERE p.country_code=?"
                             " AND e.verdict='OWNER_OVERRIDE' AND e.created_at >= ?", country, since),
        "owner_rejects": q("SELECT COUNT(*) FROM status_events e JOIN postings p USING(posting_id) WHERE p.country_code=? AND e.at >= ?"
                           " AND e.actor='candidate' AND e.to_state='REJECTED'", country, since),
        "gates": n_g, "gate_pass_rate": round(sum(g["verdict"] == "PASS" for g in gates) / n_g, 3) if n_g else None,
        "gate_first_pass_rate": round(sum(v == "PASS" for v in first.values()) / len(first), 3) if first else None,
        "blocking_finding_categories": cats,
        "ats_gate_failures": ats_fail,
        "ready": q("SELECT COUNT(*) FROM postings WHERE country_code=? AND state='READY_FOR_REVIEW' AND state_at >= ?", country, since),
        "model_calls": q("SELECT COUNT(*) FROM provider_usage WHERE country=? AND started_at >= ? AND model <> 'MOCK'", country, since),
        "errors": q("SELECT COUNT(*) FROM errors e JOIN workers w USING(worker_id) WHERE w.country=? AND e.at >= ?", country, since),
    }


def recent_findings(con, country: str, since: str, n: int = 25) -> list:
    out = []
    for g in con.execute("SELECT q.posting_id, q.issues_json FROM quality_audits q JOIN postings p USING(posting_id) WHERE p.country_code=?"
                         " AND q.kind='gate' AND q.verdict='FAIL' AND q.created_at >= ? ORDER BY q.id DESC LIMIT 12", (country, since)):
        iss = json.loads(g["issues_json"] or "{}").get("issues", [])
        ats = [i for i in iss if str(i.get("problem", "")).startswith("ATS:")]
        for i in (ats + [i for i in iss if i not in ats])[:6]:           # ATS failures first: they are never cut off
            out.append({"posting": g["posting_id"], "doc": i.get("document"), "category": i.get("category"),
                        "problem": str(i.get("problem"))[:220]})
    return out[:n]


def owner_feedback(con, country: str, since: str) -> list:
    return [dict(r) for r in con.execute(
        "SELECT e.posting_id, e.to_state, substr(e.reason,1,200) reason FROM status_events e JOIN postings p USING(posting_id)"
        " WHERE p.country_code=? AND e.at >= ? AND e.actor='candidate' ORDER BY e.id DESC LIMIT 15", (country, since))]


def evaluate(con, country: str, m: dict) -> list:
    """Compare each active lesson's metric with its baseline; roll back lessons that made things worse."""
    out = []
    for l in con.execute("SELECT * FROM lessons WHERE status='active' AND action_type<>'generation_rule' AND (country=? OR scope='global')",
                         (country,)).fetchall():   # generation rules: per-rule evaluation (evaluate_rules), not the country-wide rate
        cur = m.get(l["metric"])
        if cur is None or l["baseline"] is None or l["metric"] == "none":
            continue
        better = cur >= l["baseline"]
        out.append({"lesson_id": l["id"], "metric": l["metric"], "baseline": l["baseline"], "now": cur, "improved": better})
        if not better and (m.get("gates") or 0) >= 4:
            with db.tx(con):
                con.execute("UPDATE lessons SET status='rolled_back', evaluated_at=?, outcome=? WHERE id=?",
                            (db.now(), f"{l['metric']} {l['baseline']} -> {cur}", l["id"]))
    return out


# ------------------------------------------------------------------ rule lifecycle (owner 2026-12-18)
# Tiers (lessons.priority): mandatory_owner = owner-pinned (never changed automatically); mandatory = policy (always applied,
# flagged for the owner if harmful, never auto-rolled back); normal = contextual guidance; experimental = new reflection
# lessons on trial (the only tier rolled back automatically, history kept). Superseded/rejected/rolled_back rows are kept
# and never selected.
QUOTED = re.compile(r"(?:^|(?<=[\s(\[:/]))[\'\"\u2018\u201c]([A-Za-z][^\'\"\u2019\u201d]{2,139}?)[\'\"\u2019\u201d](?=[\s.,;:)\]!?/]|$)")
NEGATION = re.compile(r"\b(?:never|not|don't|do not|avoid|no|without|instead of|rather than|banned|prohibited)\b", re.I)
MAX_RULE_CHARS = 450
MANDATORY_BUDGET_CHARS = 12000


def _main_clause_start(sent: str) -> int:
    """Offset where the instruction starts: after a leading 'When/If/For/Where/Unless ...,' condition (first comma outside
    parentheses); 0 if the sentence has no such condition."""
    if not re.match(r"\s*(?:when|if|for|where|unless)\b", sent, re.I):
        return 0
    depth = 0
    for i, ch in enumerate(sent):
        depth += ch == "("
        depth -= ch == ")"
        if ch == "," and depth <= 0:
            return i + 1
    return 0


def quoted_polarity(action: str) -> dict:
    """Quoted phrases a rule prescribes (+1) or forbids (-1). Only the instruction part of a sentence counts: a negation or
    phrase inside a leading condition ('If the claim gives no team size, write ...') does not make the instruction negative."""
    out, text = {}, action or ""
    for m in QUOTED.finditer(text):
        start = max(text.rfind(".", 0, m.start()), text.rfind(";", 0, m.start())) + 1
        sent = text[start:]
        main = start + _main_clause_start(sent)
        if m.start() < main:
            # a phrase quoted in the condition is still prescribed when the instruction points back to it ("use that wording")
            end = text.find(".", main)
            if not re.search(r"\b(?:use|write|copy|print|quote)\b[^.;]{0,25}\b(?:that|this|such|the prescribed|the same)\s+(?:wording|phrase|text|disclosure)",
                             text[main:end if end > 0 else None], re.I):
                continue                          # the phrase is part of the condition, not an instruction
        out[m.group(1).strip().lower()] = -1 if NEGATION.search(text[main:m.start()]) else 1
    return out


def prescriptive_text(action: str) -> str:
    """The instruction part of each sentence that contains no negation (a leading 'When/If/For/Where ...,' condition is
    skipped, so a condition that merely names banned wording is not read as prescribing it)."""
    out = []
    for sent in re.split(r"(?<=[.;])\s+", action or ""):
        main = sent[_main_clause_start(sent):]
        if NEGATION.search(main):
            continue
        out.append(main)
    return " ".join(out)


def vet_rule(con, action: str) -> dict:
    """Pre-activation checks, deterministic. Returns {'ok', 'status', 'reason', 'related'}."""
    from . import cv
    ensure(con)
    if len(action or "") > MAX_RULE_CHARS:
        return {"ok": False, "status": "rejected", "reason": f"too long ({len(action)} chars > {MAX_RULE_CHARS}): prompt growth", "related": None}
    pol = quoted_polarity(action)
    ai_ctx = bool(cv.AI_TOOLS_JD.search(action or "")) and bool(re.search(r"\bposting|employer|requirement", action or "", re.I))
    banned = [q for q, s in pol.items() if s > 0 and cv.boilerplate_hits(q, ai_ctx)] + cv.boilerplate_hits(prescriptive_text(action), ai_ctx)
    if banned:
        return {"ok": False, "status": "rejected", "reason": f"prescribes wording the CV policy check rejects: {banned}", "related": None}
    w = _words(action)
    for r in con.execute("SELECT id, status, priority, action FROM lessons WHERE action_type='generation_rule'"
                         " AND status IN ('active','rolled_back','rejected')").fetchall():
        if r["status"] == "active" and (r["priority"] or classify(r["action"])) in ("mandatory", "mandatory_owner"):
            other = quoted_polarity(r["action"])
            clash = [q for q, s in pol.items() if other.get(q, s) == -s]
            if clash:
                return {"ok": False, "status": "rejected", "reason": f"contradicts active {r['priority'] or 'mandatory'} rule {r['id']} on {clash}",
                        "related": r["id"]}
        if _jaccard(w, _words(r["action"])) >= 0.6:
            if r["status"] == "active":
                return {"ok": False, "status": "superseded", "reason": f"near-duplicate of active rule {r['id']}", "related": r["id"]}
            return {"ok": False, "status": "rejected", "reason": f"near-duplicate of {r['status']} rule {r['id']} (already tried)", "related": r["id"]}
    return {"ok": True, "status": "active", "reason": "passed pre-activation checks", "related": None}


RULE_TARGETS = [(r"number|metric|denominator|count|ratio|unit", "wrong_number"), (r"claim|evidence|state only|records", "unsupported_claim"),
                (r"ownership|attribut|verb|role|implemented|ai ", "attribution"), (r"story|repeat|same claim|reuse", "repetition"),
                (r"company fact|publisher|contact", "company_claim_unsupported"), (r"requirement", "missing_requirement"),
                (r"jargon|internal|readab|hedge|disclaimer", "readability"), (r"generic|specific to", "generic")]
BLOCKING = {"unsupported_claim", "wrong_number", "attribution", "privacy", "company_claim_unsupported", "professional_quality"}


def rule_targets(action: str) -> set:
    return {cat for rx, cat in RULE_TARGETS if re.search(rx, action or "", re.I)} or {"unsupported_claim"}


def record_rules_applied(con, pid: str, ids: list, task: str):
    db.audit(con, "system", "rules_applied", pid, {"task": task, "rules": sorted(set(ids))})


def rule_effects(con, rule_id: int, min_n: int = 20) -> dict:
    """Per-rule effect: findings per review in the rule's target categories (and in unrelated blocking categories) for
    packages generated with the rule applied vs packages generated without it (same period, plus the period before it
    existed). Conservative: no verdict below min_n reviews on either side."""
    lr = con.execute("SELECT id, action, created_at FROM lessons WHERE id=?", (rule_id,)).fetchone()
    if not lr:
        return {}
    targets = rule_targets(lr["action"])
    applied = {}
    for a in con.execute("SELECT target, detail, at FROM audit_log WHERE action='rules_applied'").fetchall():
        try:
            if rule_id in json.loads(a["detail"])["rules"]:
                applied.setdefault(a["target"], []).append(a["at"])
        except (ValueError, KeyError):
            continue
    exp, base = {"n": 0, "t": 0, "u": 0}, {"n": 0, "t": 0, "u": 0}
    for g in con.execute("SELECT posting_id, issues_json, doc_ids_json, created_at FROM quality_audits WHERE kind='gate'"
                         " AND created_at >= ?", (db.iso(db.ts(lr["created_at"]) - 14 * 86400),)).fetchall():
        ids = json.loads(g["doc_ids_json"] or "[]")
        gen = con.execute("SELECT MIN(created_at) FROM documents WHERE doc_id IN (%s)" % ",".join("?" * len(ids)), ids).fetchone()[0] if ids else None
        gen = gen or g["created_at"]
        hit = any(t <= gen and db.ts(gen) - db.ts(t) < 3600 for t in applied.get(g["posting_id"], []))
        bucket = exp if hit else base
        bucket["n"] += 1
        for x in json.loads(g["issues_json"] or "{}").get("issues", []):
            if str(x.get("document", "")).lower().startswith("outreach"):
                continue
            cat = x.get("category")
            if cat in targets:
                bucket["t"] += 1
            elif cat in BLOCKING:
                bucket["u"] += 1
    rate = lambda b, k: b[k] / b["n"] if b["n"] else None
    res = {"rule": rule_id, "targets": sorted(targets), "exposed_n": exp["n"], "base_n": base["n"],
           "target_rate": [rate(base, "t"), rate(exp, "t")], "unrelated_rate": [rate(base, "u"), rate(exp, "u")], "verdict": "insufficient data"}
    if exp["n"] >= min_n and base["n"] >= min_n:
        bt, et, bu, eu = rate(base, "t"), rate(exp, "t"), rate(base, "u"), rate(exp, "u")
        if et >= bt * 1.2 + 0.05 or eu >= bu * 1.3 + 0.1:
            res["verdict"] = "harmful"
        elif et <= bt * 0.8:
            res["verdict"] = "helpful"
        else:
            res["verdict"] = "no clear effect"
    return res


def evaluate_rules(con) -> list:
    """Per-rule lifecycle step: experimental rules judged harmful on enough data are rolled back (history kept);
    mandatory/contextual rules judged harmful are only flagged for the owner; owner-pinned rules are only measured."""
    ensure(con)
    out = []
    for r in con.execute("SELECT id, priority, action FROM lessons WHERE status='active' AND action_type='generation_rule'").fetchall():
        e = rule_effects(con, r["id"])
        e["priority"] = r["priority"]
        out.append(e)
        if e.get("verdict") != "harmful":
            continue
        with db.tx(con):
            if r["priority"] == "experimental":
                con.execute("UPDATE lessons SET status='rolled_back', evaluated_at=?, outcome=? WHERE id=? AND priority='experimental'",
                            (db.now(), f"per-rule evaluation: {json.dumps({k: e[k] for k in ('exposed_n', 'base_n', 'target_rate', 'unrelated_rate')})}", r["id"]))
            elif r["priority"] != "mandatory_owner":
                db.audit(con, "system", "rule_flagged_harmful", str(r["id"]), e)
    size = sum(len(x["action"]) for x in select_rules(con, None, "", "documents") if x["priority"].startswith("mandatory"))
    if size > MANDATORY_BUDGET_CHARS:
        with db.tx(con):
            db.audit(con, "system", "rule_prompt_growth", "mandatory", {"chars": size, "budget": MANDATORY_BUDGET_CHARS})
    return out


def active_generation_rules(con, country: str | None = None, context: str = "", task: str = "documents") -> list:
    """Priority-aware (owner 2026-12-18): every mandatory rule for the task plus the most relevant others (see select_rules).
    Replaces the old newest-12 selection, which silently dropped older critical rules."""
    return [r["action"] for r in select_rules(con, country, context, task)]


def research_foci(con, country: str) -> list:
    ensure(con)
    return [r["action"] for r in con.execute("SELECT action FROM lessons WHERE status='active' AND action_type='research_focus'"
                                             " AND country=? ORDER BY id DESC LIMIT 3", (country,))]


def reflect_prompt(country, m, findings, feedback, active, history):
    return f"""You are the reflection step of a job-application preparation system ({country}). Learn from evidence; do not
speculate. {llm.GUARD}
Metrics since last cycle: {json.dumps(m)}
Recent quality-gate blocking findings (independent reviewer): {json.dumps(findings, ensure_ascii=False)}
Owner decisions (approve/reject/override): {json.dumps(feedback, ensure_ascii=False)}
Currently active lessons: {json.dumps(active, ensure_ascii=False)}
Previous cycles' lesson outcomes (did they help?): {json.dumps(history, ensure_ascii=False)}
Propose at most 6 lessons. Rules:
- generation_rule: only for a problem the reviewer flagged at least twice (cite them in evidence); phrase it as one precise
  writing rule ("When a claim's contribution_type is team_implementation, ..."). Never a rule that adds facts or weakens checks.
- research_focus: a concrete discovery focus for this country's Deep Job Research when metrics show a gap.
- proposal: anything needing code or eligibility changes (the coordinator validates it). Resume content is built
  deterministically from the knowledge base, so an ATS gate failure (metrics ats_gate_failures, findings starting "ATS:")
  becomes a proposal naming the failing check and postings, never a generation_rule. Never propose adding a skill or term
  that lacks verified evidence, hiding text, or loosening a check to raise keyword coverage.
- Do not repeat an active lesson or one that was rolled back; do not turn a single owner decision into a broad rule.
- self_assessment: did previous lessons measurably help? which reflection patterns were useless?"""


def run(con, country: str, worker_id: str, runner=None) -> dict:
    ensure(con)
    last = con.execute("SELECT MAX(at) FROM reflection_cycles WHERE country=?", (country,)).fetchone()[0] or "2026-12-12T00:00:00Z"
    m = metrics(con, country, last)
    evals = evaluate(con, country, m)
    try:
        evals = evals + [e for e in evaluate_rules(con) if e.get("verdict") not in (None, "insufficient data")]
    except Exception as e:                                  # never block a reflection cycle on the evaluation
        evals.append({"evaluate_rules_error": str(e)[:200]})
    findings = recent_findings(con, country, last)
    active = [dict(r) for r in con.execute("SELECT id, action_type, action FROM lessons WHERE status='active' AND (country=? OR scope='global')",
                                           (country,))]
    history = [dict(r) for r in con.execute("SELECT action_type, substr(action,1,120) action, status, outcome FROM lessons WHERE country=?"
                                            " AND status IN ('rolled_back','active') ORDER BY id DESC LIMIT 10", (country,))]
    out = llm.run(con, reflect_prompt(country, m, findings, owner_feedback(con, country, last), active, history), LESSON_SCHEMA,
                  worker_id=worker_id, country=country, task_kind="reflection", runner=runner)
    with db.tx(con):
        cur = con.execute("INSERT INTO reflection_cycles(country, at, metrics_json, self_assessment, evaluated_json) VALUES (?,?,?,?,?)",
                          (country, db.now(), json.dumps(m), out.get("self_assessment", "")[:2000], json.dumps(evals)))
        cid = cur.lastrowid
    applied, proposed = [], []
    cats = m.get("blocking_finding_categories") or {}
    for l in out.get("lessons", []):
        dup = con.execute("SELECT 1 FROM lessons WHERE action=? AND status IN ('active','rolled_back')", (l["action"],)).fetchone()
        status, priority, vet = "proposed", None, None
        if l["action_type"] == "generation_rule":
            vet = vet_rule(con, l["action"])
            if not vet["ok"]:
                status, dup = vet["status"], None
            elif not dup and max(cats.values() or [0]) >= 2:
                status, priority = "active", "experimental"   # on trial: backed by >=2 reviewer findings; per-rule evaluation decides
        elif not dup and l["action_type"] == "research_focus" and len(l["action"]) < 200:
            status = "active"
        baseline = m.get(l["metric"]) if l["metric"] != "none" else None
        with db.tx(con):
            con.execute("INSERT INTO lessons(cycle_id, country, scope, category, lesson, evidence, action_type, action, metric, baseline,"
                        " status, created_at, priority, outcome) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                        (cid, country, l["scope"], l["category"], l["lesson"][:600], l["evidence"][:800], l["action_type"],
                         l["action"][:600], l["metric"], baseline, status if not dup else "superseded", db.now(), priority,
                         (vet or {}).get("reason") if vet and not vet["ok"] else None))
        (applied if status == "active" else proposed).append(l["action"][:120])
    return {"cycle": cid, "metrics": m, "evaluated": evals, "applied": applied, "proposed": proposed}

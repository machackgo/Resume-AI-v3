"""Stage handlers: one function per task kind. Each handler

  * checks the posting is still in the state the stage expects (a retried or duplicated task becomes a no-op),
  * does its work (network / KB / LLM / browser) OUTSIDE any database transaction,
  * then records results + moves the posting + enqueues the next stage in ONE transaction (`advance`).

Raising llm.RateLimited parks the task until the provider allows more; other exceptions retry with backoff.
"""
from __future__ import annotations

import hashlib
import json
import shutil
from dataclasses import dataclass, field
from pathlib import Path

from . import (browser_engine, config, cv, db, deep_research, discovery, eligibility, generate, kb_client, llm, matching, priority, quality,
               queue, reflection, states)


@dataclass
class Ctx:
    con: object
    worker_id: str
    country: str
    runner: object = None                 # fake LLM runner (tests / offline pilot only)
    log: object = print
    browser_headless: bool = True
    stats: dict = field(default_factory=dict)

    def audit(self, action, target, detail):
        with db.tx(self.con):
            db.audit(self.con, self.worker_id, action, target, detail)


class Skip(Exception):
    """The posting is no longer in this stage's source state (already done or moved by someone else)."""


STAGE_SRC = {"verify": ("DISCOVERED",), "eligibility": ("SOURCE_VERIFIED",), "match": ("ELIGIBILITY_CHECKED",),
             "evidence": ("TECHNICALLY_MATCHED",), "documents": ("EVIDENCE_RETRIEVED",), "outreach": ("DOCUMENTS_GENERATED",),
             "quality": ("OUTREACH_PREPARED",), "browser": ("QUALITY_VERIFIED", "BROWSER_PREPARING"),
             "register": ("FORM_VERIFIED", "MANUAL_ENTRY_READY")}
PRIORITY = {"register": 12, "browser": 14, "quality": 16, "outreach": 18, "documents": 20, "evidence": 22,
            "verify": 24, "eligibility": 26, "match": 30}   # finish started packages first; cheap checks before new matching


def posting(con, pid) -> dict:
    r = con.execute("SELECT * FROM postings WHERE posting_id=?", (pid,)).fetchone()
    return dict(r) if r else None


def jd_text(con, pid) -> str:
    r = con.execute("SELECT text FROM jd_versions WHERE posting_id=? ORDER BY id DESC LIMIT 1", (pid,)).fetchone()
    return r["text"] if r else ""


def expect(c: Ctx, kind: str, pid: str) -> dict:
    p = posting(c.con, pid)
    if not p or p["state"] not in STAGE_SRC[kind]:
        raise Skip(f"{pid} is {p and p['state']}, not {STAGE_SRC[kind]}")
    return p


def advance(c: Ctx, pid: str, dst: str, reason: str, src, extra=None, records=None, payload=None):
    """Atomically: write `records` (list of (sql, args)), transition, enqueue the next stage."""
    with db.tx(c.con):
        for sql, args in records or []:
            c.con.execute(sql, args)
        db.transition(c.con, pid, dst, "worker", c.worker_id, reason, expect=src, extra=extra, in_tx=True)
        ev = c.con.execute("SELECT MAX(id) FROM status_events WHERE posting_id=?", (pid,)).fetchone()[0]
        nk = states.NEXT_TASK.get(dst)
        if nk:
            p = c.con.execute("SELECT country_code, title, decision, city FROM postings WHERE posting_id=?", (pid,)).fetchone()
            pr = PRIORITY.get(nk, 50) + strength_penalty(p)
            if nk == "match":                                   # deterministic pre-match ranking (no model call)
                pr = PRIORITY["match"] + priority.priority_offset(priority.score(c.con, dict(c.con.execute(
                    "SELECT * FROM postings WHERE posting_id=?", (pid,)).fetchone()))[0])
            queue.enqueue(c.con, nk, f"{nk}:{pid}:{ev}", p["country_code"], pid, payload=payload, priority=pr, in_tx=True)


STRONG_TITLE = __import__("re").compile(r"\b(ai|ml|machine learning|llm|genai|generative|applied ai|agent\w*|research engineer|"
                                          r"mlops|new grad|early career|graduate)\b", __import__("re").I)


def strength_penalty(p) -> int:
    """Lower = sooner. Clean PASS and AI/ML/new-grad titles first; minor-gap postings after; others last."""
    pen = 0 if STRONG_TITLE.search(p["title"] or "") else 4
    pen += {"PASS": 0, "PASS_WITH_MINOR_GAPS": 2}.get(p["decision"] or "", 1)
    if p["country_code"] == "AE" and "dubai" in (p["city"] or "").lower():
        pen -= 2                                    # owner priority: Dubai first within the UAE
    return pen


def pkg_dir(p: dict, version: int) -> Path:
    return config.artifacts() / p["country_code"] / p["posting_id"] / f"v{version}"


def doc_version(con, pid) -> int:
    r = con.execute("SELECT MAX(version) FROM documents WHERE posting_id=? AND kind='resume'", (pid,)).fetchone()[0]
    return (r or 0) + 1


def latest_doc(con, pid, kind):
    r = con.execute("SELECT * FROM documents WHERE posting_id=? AND kind=? ORDER BY version DESC LIMIT 1", (pid, kind)).fetchone()
    return dict(r) if r else None


def sha_file(p) -> str:
    return hashlib.sha256(Path(p).read_bytes()).hexdigest()


# ----------------------------------------------------------------------------------------------------- discover
def h_discover(c: Ctx, task) -> dict:
    cc = config.country_config(c.country)
    cfg = config.load()
    # owner policy: no artificial discovery cap; 400 is a runaway guard only (boards rotate across cycles)
    max_new = task["payload"].get("max_new") or max(400, cc["discovery"].get("max_new_per_cycle", 0))
    stats, new = {}, []
    boards = task["payload"].get("boards") or discovery.boards_for(c.country)
    audit = lambda a, t, d: c.audit(a, t, d)
    # rotation: each cycle starts at the board after the last one polled, so boards appended to the list are never
    # starved by the per-cycle cap of new postings
    cur_key = f"discover_cursor:{c.country}"
    start = 0
    if not task["payload"].get("boards") and boards:
        try:
            start = int(db.get_control(c.con, cur_key, "0")) % len(boards)
        except ValueError:
            start = 0
        boards = boards[start:] + boards[:start]
    polled = 0
    for b in boards:
        if len(new) >= max_new or not cfg["live_discovery"] and not b.get("fixture"):
            continue
        polled += 1
        try:
            new += discovery.discover_board(c.con, b, c.country, c.worker_id, max_new - len(new), audit=audit, stats=stats)
        except Exception as e:                       # one board failing never stops the cycle
            stats.setdefault("board_errors", []).append(f"{b['ats']}:{b['board']}: {str(e)[:120]}")
    if not task["payload"].get("boards") and boards:
        with db.tx(c.con):
            db.set_control(c.con, cur_key, str((start + polled) % len(boards)), c.worker_id)
    if not task["payload"].get("once"):
        slot = int(db.ts(db.now()) // cfg["discovery_interval_s"]) + 1
        # a pass run early (e.g. a manual targeted pass) may itself hold the next slot's key: take the following slot,
        # never silently stop rescheduling
        while c.con.execute("SELECT 1 FROM tasks WHERE idempotency_key=?", (f"discover:{c.country}:{slot}",)).fetchone():
            slot += 1
        queue.enqueue(c.con, "discover", f"discover:{c.country}:{slot}", c.country, None, payload={},
                      priority=10, delay_s=cfg["discovery_interval_s"])
    return {"new": len(new), "stats": stats}


# ----------------------------------------------------------------------------------------------------- verify
def h_verify(c: Ctx, task) -> dict:
    p = expect(c, "verify", task["posting_id"])
    if p["ats"] in ("web", "workday"):
        # Deep-Job-Research postings: re-check the official page (or Workday CXS) without bypassing anything
        v, why = deep_research.verify_official({"official_url": p["source_url"], "title": p["title"], "location": p["location_raw"]})
        avail, note = ("ACTIVE", f"live on the official employer page ({why}) at {db.now()}") if v else \
            (("EXPIRED", why) if why in ("posting closed",) or why.startswith("HTTP 404") or why.startswith("HTTP 410") else ("UNVERIFIABLE", why))
    else:
        avail, note = discovery.verify(c.con, p["posting_id"], audit=lambda a, t, d: c.audit(a, t, d))
    if avail == "UNVERIFIABLE":
        raise RuntimeError(f"unverifiable: {note}")          # retried with backoff; dead-lettered after max attempts
    extra = {"availability": avail, "verified_at": db.now(), "verification_note": note}
    advance(c, p["posting_id"], "SOURCE_VERIFIED" if avail == "ACTIVE" else "EXPIRED", note, "DISCOVERED", extra)
    return {"availability": avail}


# ----------------------------------------------------------------------------------------------------- eligibility
def h_eligibility(c: Ctx, task) -> dict:
    p = expect(c, "eligibility", task["posting_id"])
    jd = jd_text(c.con, p["posting_id"])
    req, _ = discovery.sections(jd)
    e = eligibility.evaluate(jd, "\n".join(req) or jd, p["country_code"], title=p.get("title") or "")
    rec = [("INSERT INTO eligibility_assessments(posting_id, verdict, checks_json, rules_version, worker_id, created_at)"
            " VALUES (?,?,?,?,?,?)", (p["posting_id"], e["verdict"], json.dumps(e), e["rules_version"], c.worker_id, db.now()))]
    if e["verdict"] == "INELIGIBLE":
        advance(c, p["posting_id"], "REJECTED", "eligibility: " + e["summary"], "SOURCE_VERIFIED",
                {"decision": "REJECT"}, rec)
    elif e["verdict"] == "REVIEW":
        advance(c, p["posting_id"], "ELIGIBILITY_CHECKED", e["summary"], "SOURCE_VERIFIED", None, rec)
        with db.tx(c.con):
            db.transition(c.con, p["posting_id"], "NEEDS_CANDIDATE_INPUT", "worker", c.worker_id,
                          "eligibility needs your judgement: " + e["summary"], expect="ELIGIBILITY_CHECKED",
                          extra={"decision": "MANUAL_REVIEW_REQUIRED"}, in_tx=True)
            c.con.execute("UPDATE tasks SET status='CANCELLED', updated_at=? WHERE posting_id=? AND kind='match' AND status='QUEUED'",
                          (db.now(), p["posting_id"]))
    else:
        advance(c, p["posting_id"], "ELIGIBILITY_CHECKED", e["summary"], "SOURCE_VERIFIED", None, rec)
    return {"verdict": e["verdict"]}


# ----------------------------------------------------------------------------------------------------- match
def extraction(c: Ctx, p: dict) -> dict:
    jd = jd_text(c.con, p["posting_id"])
    sha = hashlib.sha256(jd.encode()).hexdigest()
    method = "heuristic" if (p["fixture"] and c.runner is None and config.load().get("fixture_heuristic", True)) else "llm"
    r = c.con.execute("SELECT req_json FROM requirements WHERE posting_id=? AND jd_sha256=? AND method=?",
                      (p["posting_id"], sha, method)).fetchone()
    if r:
        return json.loads(r["req_json"])
    if method == "llm":
        ex = llm.run(c.con, matching.extract_prompt(p, jd), matching.EXTRACT_SCHEMA, worker_id=c.worker_id,
                     country=c.country, task_kind="extract_requirements", posting_id=p["posting_id"], runner=c.runner)
    else:
        ex = matching.heuristic_extract(p, jd)
    with db.tx(c.con):
        c.con.execute("INSERT OR IGNORE INTO requirements(posting_id, jd_sha256, method, req_json, created_at) VALUES (?,?,?,?,?)",
                      (p["posting_id"], sha, method, json.dumps(ex), db.now()))
    return ex


def capped_group_full(con, p: dict) -> str | None:
    """Employer application cap: once the group already has `max` packages prepared or applications submitted, further
    postings of that group are deferred (no model usage), never rejected."""
    cn = (p.get("company_norm") or p.get("company") or "").lower()
    for g in config.load().get("employer_application_caps") or []:
        if any(m in cn for m in g["match"]):
            q = " OR ".join("lower(company) LIKE ?" for _ in g["match"])
            args = [f"%{m}%" for m in g["match"]]
            n = con.execute(f"SELECT COUNT(*) FROM postings WHERE duplicate_of IS NULL AND posting_id != ? AND ({q}) AND"
                            " (quality_passed_at IS NOT NULL OR state IN ('EVIDENCE_RETRIEVED','DOCUMENTS_GENERATED','OUTREACH_PREPARED',"
                            "'QUALITY_VERIFIED','READY_FOR_REVIEW','SUBMITTED'))", [p["posting_id"], *args]).fetchone()[0]
            if n >= g["max"]:
                return f"{g['name']}: {n} packages already prepared for a {g['max']}-application cap"
    return None


def h_match(c: Ctx, task) -> dict:
    p = expect(c, "match", task["posting_id"])
    last_elig = c.con.execute("SELECT verdict FROM eligibility_assessments WHERE posting_id=? ORDER BY id DESC LIMIT 1",
                              (p["posting_id"],)).fetchone()
    owner_override = bool(last_elig and last_elig["verdict"] == "OWNER_OVERRIDE")
    capped = None if owner_override or task["payload"].get("release") else capped_group_full(c.con, p)
    if capped:                                          # employer application cap reached: defer, never reject, no model call
        with db.tx(c.con):
            queue.enqueue(c.con, "match", f"match:{p['posting_id']}:capped", p["country_code"], p["posting_id"],
                          payload={"deferred_score": None, "tier": "CAP", "why": [capped]}, priority=70, delay_s=priority.DEFER_S, in_tx=True)
            db.audit(c.con, c.worker_id, "match_deferred", p["posting_id"], {"employer_cap": capped})
        return {"deferred": "employer_cap", "why": capped}
    if not owner_override and not task["payload"].get("release"):
        sc, why = priority.score(c.con, p)
        if priority.tier(sc) in priority.held_tiers():      # held tier (default C; owner may hold B): defer, never reject, no model call
            with db.tx(c.con):
                queue.enqueue(c.con, "match", f"match:{p['posting_id']}:deferred", p["country_code"], p["posting_id"],
                              payload={"deferred_score": sc, "tier": priority.tier(sc), "why": why[:6],
                                       "deadline": priority.deadline(c.con, p)}, priority=70, delay_s=priority.DEFER_S, in_tx=True)
                db.audit(c.con, c.worker_id, "match_deferred", p["posting_id"], {"score": sc, "why": why[:6]})
            return {"deferred": sc}
    if not owner_override and not c.con.execute("SELECT 1 FROM requirements WHERE posting_id=?", (p["posting_id"],)).fetchone():
        # zero-cost pre-screen: heuristic requirement parse + KB fit. Only HARD blockers (years, degree level, clearance,
        # people management) reject here; everything else goes on to the Opus extraction and the independent gate.
        hx = matching.heuristic_extract(p, jd_text(c.con, p["posting_id"]))
        if hx["requirements"]:
            pre = kb_client.match(matching.kb_jd(p, hx))
            if (pre.get("fit") or {}).get("verdict") == "not_eligible" and (pre["fit"].get("blockers")) \
                    and not matching.soft_experience_only(pre["fit"]["blockers"]):
                advance(c, p["posting_id"], "REJECTED", "pre-screen (no model call): " + "; ".join(
                    str(b.get("kind")) + ": " + str(b.get("text", ""))[:80] for b in pre["fit"]["blockers"][:3]),
                    "ELIGIBILITY_CHECKED", {"decision": "REJECT"})
                return {"decision": "REJECT", "prescreen": True}
    ex = extraction(c, p)
    if not ex["requirements"]:
        raise RuntimeError("no requirements extracted")
    jd = matching.kb_jd(p, ex)
    m = kb_client.match(jd)                                     # rule-based screening (signal only)
    e = json.loads(c.con.execute("SELECT checks_json FROM eligibility_assessments WHERE posting_id=? ORDER BY id DESC LIMIT 1",
                                 (p["posting_id"],)).fetchone()["checks_json"])
    screening = {"coverage": m["coverage"], "fit": m["fit"]}
    gate = None
    if config.load().get("layered_matching", True) and m["fit"].get("verdict") != "not_eligible":
        lm = matching.layered_assess(c.con, p, ex, c.worker_id, c.country, runner=c.runner)
        lm["coverage"] = matching.guard_languages(lm["coverage"])
        gate = matching.mandatory_gate(lm["coverage"])
        m = {"coverage": lm["coverage"], "fit": lm["fit"], "kb": m.get("kb")}
    m["coverage"] = matching.guard_languages(m["coverage"])
    d = matching.decide(m["coverage"], m["fit"], e, gate)
    d["fit"] = m["fit"]
    d["mandatory_gate"] = gate
    d["screening"] = {"fit": screening["fit"].get("verdict"),
                      "support": {r["requirement_id"]: r["support"] for r in screening["coverage"]}}
    d["template"] = matching.template_for(p["title"], matching.ROLE_TEMPLATE[ex["role_family"]])
    reqs = [{k: r.get(k) for k in ("requirement_id", "text", "mandatory", "support", "reason", "supporting_claim_ids",
                                   "terms_missing", "qualifiers", "layer_verdict", "screening_support", "missing")} for r in m["coverage"]]
    kbv = kb_version_id(c.con, m.get("kb"))
    rec = [("INSERT INTO technical_assessments(posting_id, decision, summary, requirements_json, kb_version_id, engine_version,"
            " worker_id, created_at) VALUES (?,?,?,?,?,?,?,?)",
            (p["posting_id"], d["decision"], d["summary"], json.dumps({"requirements": reqs, **d}), kbv, matching.ENGINE_VERSION,
             c.worker_id, db.now()))]
    if d["decision"] == "REJECT":
        advance(c, p["posting_id"], "REJECTED", "; ".join(d["reasons"]) or d["summary"], "ELIGIBILITY_CHECKED",
                {"decision": "REJECT"}, rec)
    elif not d["proceed"]:
        advance(c, p["posting_id"], "NEEDS_CANDIDATE_INPUT", "; ".join(d["reasons"]) or d["summary"], "ELIGIBILITY_CHECKED",
                {"decision": d["decision"]}, rec)
    else:
        advance(c, p["posting_id"], "TECHNICALLY_MATCHED", d["summary"], "ELIGIBILITY_CHECKED", {"decision": d["decision"]}, rec)
    return {"decision": d["decision"], "summary": d["summary"]}


def kb_version_id(con, manifest: dict | None):
    if not manifest:
        manifest = kb_client.health()
    with db.tx(con):
        con.execute("INSERT OR IGNORE INTO kb_versions(code_commit, index_dir, corpus_sha256, kb_built_at, pinned_at, active)"
                    " VALUES (?,?,?,?,?,1)", (manifest["code_commit"], manifest["index_dir"], manifest["corpus_sha256"],
                                               manifest.get("kb_built_at"), db.now()))
        return con.execute("SELECT id FROM kb_versions WHERE code_commit=? AND index_dir=? AND corpus_sha256=?",
                           (manifest["code_commit"], manifest["index_dir"], manifest["corpus_sha256"])).fetchone()["id"]


def augment_with_layers(ctx: dict, a: dict) -> dict:
    """Merge the layered (Opus-reasoned, KB-verified) evidence into the context package: requirement support and claim ids
    come from Layer 3 where available, and verified claims the initial retrieval missed are added."""
    layered = {r["text"]: r for r in a.get("requirements", []) if r.get("layer_verdict")}
    if not layered:
        return ctx
    have = {cl["claim_id"] for cl in ctx.get("claims", [])}
    need = set()
    for r in ctx.get("requirements", []):
        L = layered.get(r["text"])
        if L:
            r["support"] = L["support"]
            r["supporting_claim_ids"] = L.get("supporting_claim_ids") or []
            need |= set(r["supporting_claim_ids"]) - have
    if need:
        ctx["claims"] = list(ctx.get("claims", [])) + kb_client.claims(sorted(need))
    ctx["unsupported_requirements"] = [t for t, L in layered.items() if L["layer_verdict"] in ("not_supported", "needs_owner")]
    ctx["layered"] = True
    return ctx


def assessment(con, pid) -> dict:
    r = con.execute("SELECT requirements_json FROM technical_assessments WHERE posting_id=? ORDER BY id DESC LIMIT 1", (pid,)).fetchone()
    return json.loads(r["requirements_json"]) if r else {}


def latest_extraction(con, pid) -> dict:
    r = con.execute("SELECT req_json FROM requirements WHERE posting_id=? ORDER BY id DESC LIMIT 1", (pid,)).fetchone()
    return json.loads(r["req_json"])


# ----------------------------------------------------------------------------------------------------- evidence
def h_evidence(c: Ctx, task) -> dict:
    p = expect(c, "evidence", task["posting_id"])
    ex = latest_extraction(c.con, p["posting_id"])
    jd = matching.kb_jd(p, ex)
    health = kb_client.health()
    key = hashlib.sha256(json.dumps([jd, health["corpus_sha256"], health["code_commit"], "pkg-v2-enriched"], sort_keys=True).encode()).hexdigest()[:32]
    row = c.con.execute("SELECT package_path FROM evidence_packages WHERE cache_key=?", (key,)).fetchone()
    if row:
        path = row["package_path"]
        tokens = json.loads(Path(path).read_text()).get("context_tokens_est")
        recs = []
    else:
        ctx = kb_client.context(jd)
        ctx = augment_with_layers(ctx, assessment(c.con, p["posting_id"]))
        d = config.artifacts() / p["country_code"] / p["posting_id"]
        d.mkdir(parents=True, exist_ok=True)
        path = str(d / f"evidence_{key[:12]}.json")
        Path(path).write_text(json.dumps(ctx, indent=1, ensure_ascii=False))
        tokens = ctx.get("context_tokens_est")
        recs = [("INSERT OR IGNORE INTO evidence_packages(posting_id, cache_key, kb_version_id, package_path, tokens_est, created_at)"
                 " VALUES (?,?,?,?,?,?)", (p["posting_id"], key, kb_version_id(c.con, health), path, tokens, db.now()))]
    advance(c, p["posting_id"], "EVIDENCE_RETRIEVED", f"evidence package {tokens} tokens est.", "TECHNICALLY_MATCHED", None, recs,
            payload=task["payload"])
    return {"tokens_est": tokens, "path": path}


def widen_with_resume(ctx: dict, resume_audit: dict | None) -> dict:
    """The evidence a letter/answer/reviewer may rely on = this job's retrieved claims + claims behind the approved bullets
    in the package + claims behind the bullets actually printed on the resume (all resume layer)."""
    ids = {c["claim_id"] for c in ctx.get("claims", [])}
    for b in ctx.get("approved_bullets", []):
        ids |= set(b.get("claim_ids") or [])
    printed = []
    for b in (resume_audit or {}).get("bullets", []):
        ids |= set(b.get("claim_ids") or [])
        printed.append({"bullet_id": b["bullet_id"], "text": b["text"], "claim_ids": b["claim_ids"],
                        "required_limitations": b.get("required_limitations")})
    have = {c["claim_id"] for c in ctx.get("claims", [])}
    extra = kb_client.claims([i for i in ids if i not in have]) if ids - have else []
    w = dict(ctx)
    w["claims"] = list(ctx.get("claims", [])) + extra
    w["resume_bullets"] = printed
    return w


def solo_projects(ctx: dict) -> set:
    """Projects with no team members on record (independent solo work): 'we/our' would invent a team."""
    pids = sorted({c["project_id"] for c in ctx.get("claims", [])})
    prov = kb_client.resume_provenance(pids, [])
    return {pid for pid, v in prov["projects"].items()
            if not (v.get("record") or {}).get("team_members") and "team" not in str((v.get("display") or {}).get("context", "")).lower()}


def solo_we_issues(text: str, stories, solo: set) -> list:
    import re as _re
    projs = {st.get("project_id") for st in (stories or []) if st}
    if len(projs) == 1 and projs & solo and _re.search(r"\b(we|our|us)\b", text, _re.I):
        return [f"uses 'we/our' for a solo project ({next(iter(projs))}); write in the first person"]
    return []


def evidence_pkg(con, pid) -> dict:
    r = con.execute("SELECT package_path FROM evidence_packages WHERE posting_id=? ORDER BY id DESC LIMIT 1", (pid,)).fetchone()
    return json.loads(Path(r["package_path"]).read_text())


# ----------------------------------------------------------------------------------------------------- documents
def _validated_llm(c: Ctx, p, prompt_fn, schema, kind, check, tries=3):
    """Generate, validate deterministically, and retry with the validator's findings (bounded)."""
    feedback = None
    last = None
    for _ in range(tries):
        out = llm.run(c.con, prompt_fn(feedback), schema, worker_id=c.worker_id, country=c.country, task_kind=kind,
                      posting_id=p["posting_id"], runner=c.runner)
        problems = check(out)
        if not problems:
            return out, []
        feedback, last = problems, (out, problems)
    return last


def h_documents(c: Ctx, task) -> dict:
    p = expect(c, "documents", task["posting_id"])
    pid = p["posting_id"]
    _rctx = f"{p['title']}\n{jd_text(c.con, pid)[:6000]}"
    generate.LESSONS[:] = reflection.active_generation_rules(c.con, c.country, _rctx, "documents")
    _ids = [r["id"] for t in ("resume", "documents") for r in reflection.select_rules(c.con, c.country, _rctx, t)]
    with db.tx(c.con):                        # per-rule effectiveness needs to know which rules shaped this package
        reflection.record_rules_applied(c.con, pid, _ids, "documents")
    ex = latest_extraction(c.con, pid)
    a = assessment(c.con, pid)
    ctx = evidence_pkg(c.con, pid)
    jd_t = jd_text(c.con, pid)
    review_feedback = task["payload"].get("review_feedback")
    v = doc_version(c.con, pid)
    out = pkg_dir(p, v)
    claim_ids = [x["claim_id"] for x in ctx.get("claims", [])]

    # 1. resume. Professional CV policy V2 (owner 2026-12-16): the deterministic KB build is the fit/eligibility baseline
    #    (kept under resume/kb_baseline); the printed resume is synthesised from the KB's technical records and verified
    #    claims (rai3/cv.py), bound back to evidence deterministically.
    jd = matching.kb_jd(p, ex)
    a["template"] = matching.template_for(p["title"], a["template"])
    v2 = config.load().get("cv_policy", cv.POLICY) == cv.POLICY
    ra = generate.generate_resume(c.con, p, jd, a["template"], out / "resume" / ("kb_baseline" if v2 else ""))
    if not ra.get("generated", True) or (ra.get("fit") or {}).get("verdict") == "not_eligible":
        advance(c, pid, "REJECTED", "KB fit policy at resume build: not_eligible", "EVIDENCE_RETRIEVED", {"decision": "REJECT"})
        return {"rejected": True}
    approved = (config.load().get("approved_resumes") or {}).get(pid)
    if v2 and approved:                                  # owner-approved resume: reused as is, letters/answers still checked
        ra = cv.use_approved(approved, ra, out / "resume", f"{pid}_{a['template']}")
    elif v2 and _carry_resume(p, v, out, a["template"], review_feedback):
        # targeted repair (owner 2026-12-18): the reviewer flagged no resume issue -> keep the reviewed resume unchanged;
        # rewriting it cost ~3 Opus calls per round and brought new findings (23% of overnight repair rounds)
        ra = json.loads((out / "resume" / "AUDIT.json").read_text())
    elif v2:
        resume_fb = [f for f in (review_feedback or []) if str(f.get("document", "")).lower().startswith("resume")]
        ra = cv.build(c.con, p, jd, a["template"], ra, out / "resume", jd_t, worker_id=c.worker_id,
                      feedback=resume_fb or None, runner=c.runner)
    stem = out / "resume" / f"{pid}_{a['template']}"
    (out / "resume" / "AUDIT.json").write_text(json.dumps(ra, indent=1, ensure_ascii=False))
    ctx = widen_with_resume(ctx, ra)
    claim_ids = [x["claim_id"] for x in ctx["claims"]]
    (out / "evidence_used.json").write_text(json.dumps(ctx, indent=1, ensure_ascii=False))

    # 2. company research (cached per company)
    research = generate.company_research(c.con, p, jd_t, c.worker_id, runner=c.runner)

    # numbers may also come from verified company facts (quoted public sources); solo projects never take "we/our"
    fact_text = " ".join(f"{f.get('statement', '')} {f.get('quote', '')}" for f in research.get("facts", []) if f.get("verified"))
    jd_ctx = jd_t + "\n" + fact_text
    solo = solo_projects(ctx)

    if task["payload"].get("resume_only"):
        reused, why = _reuse_unchanged_documents(c, p, v, out, ctx, jd_ctx, claim_ids)
        if reused:
            lfiles, letter, ltxt, answers = reused
            return _record_package(c, p, v, out, stem, ra, lfiles, letter, ltxt, answers, [], [],
                                   note=f"package v{v}: resume-only correction; letter/answers carried from {letter['reused_from']}")
        review_feedback = [{"document": "cover_letter/answers", "problem": f"current evidence invalidates carried text: {x}",
                            "quote": "", "fix": "repair only this"} for x in why[:10]]
        c.log("resume-only correction fell back to targeted repair", posting=pid, problems=why[:5]) if hasattr(c, "log") else None

    # 3. cover letter
    def letter_check(o):
        text = "\n\n".join(o["paragraphs"])
        val = kb_client.validate_text(text, "cover_letter", jd_ctx, claim_ids)
        return val["issues"] + generate.check_company_citations(o, research) + solo_we_issues(text, plan.get("letter"), solo) + \
            [f"cover letter: {h}" for h in cv.boilerplate_hits(text, cv.employer_asks_ai_tools(jd_t))]
    gen_q, personal_q = generate.answer_questions(p, ex)
    prev_dir = pkg_dir(p, v - 1) if v > 1 else None
    prev_plan = prev_dir / "story_plan.json" if prev_dir else None
    plan = json.loads(prev_plan.read_text()) if (review_feedback and prev_plan and prev_plan.exists()) else \
        generate.plan_stories(ctx, [k for k, _, _ in gen_q])
    (out / "story_plan.json").write_text(json.dumps(plan, indent=1, ensure_ascii=False))
    # every claim a story may use must be in the evidence the validators and the independent reviewer see
    have = {cl["claim_id"] for cl in ctx["claims"]}
    plan_ids = {cl["claim_id"] for st in ([*plan.get("letter", [])] + [v for k, v in plan.items() if k != "letter"])
                if isinstance(st, dict) for cl in st.get("claims", [])}
    if plan_ids - have:
        ctx["claims"] = ctx["claims"] + kb_client.claims(sorted(plan_ids - have))
        claim_ids = [x["claim_id"] for x in ctx["claims"]]
        (out / "evidence_used.json").write_text(json.dumps(ctx, indent=1, ensure_ascii=False))
    repaired = None
    if review_feedback and prev_dir and (prev_dir / "cover_letter" / "AUDIT.json").exists() and (prev_dir / "answers.json").exists():
        # targeted repair: edit only what the reviewer flagged; unflagged text stays identical
        prev_letter = json.loads((prev_dir / "cover_letter" / "AUDIT.json").read_text())["paragraphs"]
        prev_answers = [a for a in json.loads((prev_dir / "answers.json").read_text()) if a.get("generated")]
        qmap = {a["key"]: a for a in prev_answers}

        def repair_check(o):
            fake_letter = {"paragraphs": o["paragraphs"], "company_fact_ids": []}
            probs = letter_check(fake_letter)
            for x in o["answers"]:
                pl = plan.get(x["key"]) or {}
                allowed_ids = [cl["claim_id"] for cl in pl.get("claims", [])] or claim_ids
                val = kb_client.validate_text(x["answer"], "answer", jd_ctx, allowed_ids)
                probs += [f"{x['key']}: {i}" for i in val["issues"]]
                probs += [f"{x['key']}: {h}" for h in cv.boilerplate_hits(x["answer"], cv.employer_asks_ai_tools(jd_t))]
            return probs
        repaired, rprob = _validated_llm(c, p, lambda fb: generate.repair_prompt(p, ctx, research, prev_letter, prev_answers,
                                                                                 (review_feedback or []) + (fb or []), plan),
                                         generate.REPAIR_SCHEMA, "repair", repair_check, tries=2)
        if rprob:
            repaired = None                      # repair did not validate: fall back to full regeneration
    if repaired:
        lo, lprob = {"paragraphs": repaired["paragraphs"], "company_fact_ids": [], "claim_ids": [], "hypotheses": [],
                     "repair_changes": repaired.get("changes", [])}, []
    else:
        lo, lprob = _validated_llm(c, p, lambda fb: generate.letter_prompt(p, ex, ctx, research, fb or review_feedback, plan),
                                   generate.LETTER_SCHEMA, "cover_letter", letter_check)
    lo["paragraphs"] = [generate.strip_marks(x) for x in lo["paragraphs"]]
    lfiles = generate.render_letter(lo["paragraphs"], p, out / "cover_letter", f"{pid}_cover_letter")
    ltxt = generate.pdf_text(Path(lfiles["pdf"]))
    (out / "cover_letter" / f"{pid}_cover_letter.txt").write_text(ltxt)
    letter = {"paragraphs": lo["paragraphs"], "text": ltxt, "pages": generate.pdf_pages(Path(lfiles["pdf"])),
              "validation": kb_client.validate_text("\n\n".join(lo["paragraphs"]), "cover_letter", jd_ctx, claim_ids),
              "citation_issues": generate.check_company_citations(lo, research), "company_fact_ids": lo.get("company_fact_ids"),
              "claim_ids": lo.get("claim_ids"), "hypotheses": lo.get("hypotheses"), "files": lfiles}
    (out / "cover_letter" / "AUDIT.json").write_text(json.dumps(letter, indent=1, ensure_ascii=False))

    # 4. application answers (common + posting questions); personal questions are left to the candidate
    def ans_check(o):
        probs = []
        lim = {k: l for k, _, l in gen_q}
        for x in o["answers"]:
            allowed_ids = [cl["claim_id"] for cl in (plan.get(x["key"]) or {}).get("claims", [])] or claim_ids
            stray = set(x.get("claim_ids") or []) - set(allowed_ids)
            if stray:
                probs.append(f"{x['key']}: uses claims outside its assigned story: {sorted(stray)}")
            val = kb_client.validate_text(x["answer"], "answer", jd_ctx, allowed_ids)
            probs += [f"{x['key']}: {i}" for i in val["issues"]]
            probs += [f"{x['key']}: {i}" for i in solo_we_issues(x["answer"], [plan.get(x["key"])], solo)]
            probs += [f"{x['key']}: {h}" for h in cv.boilerplate_hits(x["answer"], cv.employer_asks_ai_tools(jd_t))]
            if len(x["answer"]) > lim.get(x["key"], 1500):
                probs.append(f"{x['key']}: {len(x['answer'])} chars > {lim.get(x['key'])}")
        return probs
    if repaired:
        ao = {"answers": [{**qmap[x["key"]], "answer": x["answer"]} for x in repaired["answers"] if x["key"] in qmap]}
        aprob = ans_check(ao)
    else:
        ao, aprob = _validated_llm(c, p, lambda fb: generate.answers_prompt(p, gen_q, ctx, research, fb or review_feedback, plan),
                                   generate.ANSWERS_SCHEMA, "application_answers", ans_check)
    lim = {k: l for k, _, l in gen_q}
    answers = []
    for x in ao["answers"]:
        x["answer"] = generate.trim_to_limit(generate.strip_marks(x["answer"]), lim.get(x["key"], 1500))
        allowed_ids = [cl["claim_id"] for cl in (plan.get(x["key"]) or {}).get("claims", [])] or claim_ids
        answers.append({**x, "generated": True, "char_limit": lim.get(x["key"], 1500),
                        "validation": kb_client.validate_text(x["answer"], "answer", jd_ctx, allowed_ids)})
    for k, q in personal_q:
        answers.append({"key": k, "question": q, "answer": "", "generated": False, "status": "NEEDS_CANDIDATE"})
    (out / "answers.json").write_text(json.dumps(answers, indent=1, ensure_ascii=False))

    return _record_package(c, p, v, out, stem, ra, lfiles, letter, ltxt, answers, lprob, aprob)


def _carry_resume(p, v, out, template, review_feedback) -> bool:
    """Repair round whose feedback names no resume issue: copy the previous version's resume (files + audit) as is."""
    if not review_feedback or v <= 1 or any(str(f.get("document", "")).lower().startswith("resume") for f in review_feedback):
        return False
    src = pkg_dir(p, v - 1) / "resume"
    stem = f"{p['posting_id']}_{template}"
    if not ((src / "AUDIT.json").exists() and (src / f"{stem}.pdf").exists() and (src / f"{stem}.docx").exists()):
        return False
    a = json.loads((src / "AUDIT.json").read_text())
    if a.get("cv_policy") != cv.POLICY or a.get("template") != template:
        return False
    (out / "resume").mkdir(parents=True, exist_ok=True)
    for f in src.iterdir():
        if f.is_file():
            shutil.copy2(f, out / "resume" / f.name)
    a.setdefault("validation", {}).setdefault("warnings", []).append(f"resume carried unchanged from v{v - 1}: review flagged no resume issue")
    (out / "resume" / "AUDIT.json").write_text(json.dumps(a, indent=1, ensure_ascii=False))
    return True


def _record_package(c: Ctx, p, v, out, stem, ra, lfiles, letter, ltxt, answers, lprob, aprob, note=None) -> dict:
    pid = p["posting_id"]
    sim = generate.similarity_to_previous(c.con, ltxt, pid)
    now = db.now()
    recs = [("INSERT INTO documents(doc_id, posting_id, kind, version, path_pdf, path_docx, path_json, path_txt, sha256, validation_json,"
             " generator, kb_version_id, created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
             (f"{pid}-resume-v{v}", pid, "resume", v, f"{stem}.pdf", f"{stem}.docx", str(out / "resume" / "AUDIT.json"),
              f"{stem}.txt", sha_file(f"{stem}.pdf"), json.dumps({"validation": ra["validation"], "ats": ra["ats"]}),
              f"{ra.get('generator') or 'career_kb.build_resume'}@{config.load()['kb_runtime_commit']}", None, now)),
            ("INSERT INTO documents(doc_id, posting_id, kind, version, path_pdf, path_docx, path_json, path_txt, sha256, validation_json,"
             " generator, kb_version_id, created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
             (f"{pid}-cover_letter-v{v}", pid, "cover_letter", v, lfiles["pdf"], lfiles["docx"],
              str(out / "cover_letter" / "AUDIT.json"), str(out / "cover_letter" / f"{pid}_cover_letter.txt"),
              sha_file(lfiles["pdf"]), json.dumps({"validation": letter["validation"], "similarity": sim,
                                                   "unresolved": lprob}), f"{generate.GEN_VERSION}/{config.load()['model']}", None, now)),
            ("INSERT INTO documents(doc_id, posting_id, kind, version, path_json, sha256, validation_json, generator, created_at)"
             " VALUES (?,?,?,?,?,?,?,?,?)",
             (f"{pid}-answers-v{v}", pid, "answers", v, str(out / "answers.json"), sha_file(out / "answers.json"),
              json.dumps({"unresolved": aprob}), f"{generate.GEN_VERSION}/{config.load()['model']}", now))]
    for x in answers:
        st = "DRAFT" if x["generated"] else "NEEDS_CANDIDATE"
        recs.append(("INSERT OR REPLACE INTO application_answers(posting_id, version, question, question_key, field_type, required,"
                     " char_limit, answer, status, source, created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                     (pid, v, x["question"], x["key"], "textarea", None, x.get("char_limit"), x.get("answer"), st,
                      "generated+validated" if x["generated"] else "candidate only", now)))
    advance(c, pid, "DOCUMENTS_GENERATED", note or f"package v{v}", "EVIDENCE_RETRIEVED", None, recs, payload={"version": v})
    return {"version": v, "letter_similarity": sim, "unresolved": len(lprob) + len(aprob), **({"resume_only": True} if note else {})}


def _reviewed_src(p, v):
    """Newest earlier package version that passed the independent gate and has a letter and answers."""
    for k in range(v - 1, 0, -1):
        d = pkg_dir(p, k)
        qa = d / "QUALITY_AUDIT.json"
        if qa.exists() and (d / "cover_letter" / "AUDIT.json").exists() and (d / "answers.json").exists() \
                and json.loads(qa.read_text()).get("verdict") == "PASS":
            return d
    return None


def _reuse_unchanged_documents(c: Ctx, p, v, out, ctx, jd_ctx, claim_ids):
    """Resume-only correction (owner 2026-12-16): a KB change touched only resume bullets. Carry the last independently
    reviewed letter, answers and story plan forward unchanged if they still validate against the CURRENT evidence.
    Returns (lfiles, letter, ltxt, answers) or (None, problems) -> caller falls back to the targeted-repair path."""
    pid = p["posting_id"]
    src = _reviewed_src(p, v)
    if not src:
        return None, ["no independently reviewed earlier version"]
    letter = json.loads((src / "cover_letter" / "AUDIT.json").read_text())
    answers = json.loads((src / "answers.json").read_text())
    prev_ctx = json.loads((src / "evidence_used.json").read_text()) if (src / "evidence_used.json").exists() else {"claims": []}
    have = set(claim_ids)
    extra = sorted({x["claim_id"] for x in prev_ctx.get("claims", [])} - have)
    if extra:                                    # claims the reviewed letter/answers cite must stay visible to validator + reviewer
        ctx["claims"] = ctx["claims"] + kb_client.claims(extra)
        claim_ids = [x["claim_id"] for x in ctx["claims"]]
        (out / "evidence_used.json").write_text(json.dumps(ctx, indent=1, ensure_ascii=False))
    probs = []
    lv = kb_client.validate_text("\n\n".join(letter["paragraphs"]), "cover_letter", jd_ctx, claim_ids)
    probs += [f"cover_letter: {i}" for i in lv["issues"]]
    probs += [f"cover_letter: {h} (CV policy V2: replace with the candidate's actual engineering role)"
              for h in cv.boilerplate_hits("\n\n".join(letter["paragraphs"]), cv.employer_asks_ai_tools(jd_ctx))]
    for a in answers:
        if a.get("generated"):
            a["validation"] = kb_client.validate_text(a["answer"], "answer", jd_ctx, claim_ids)
            probs += [f"{a['key']}: {i}" for i in a["validation"]["issues"]]
            probs += [f"{a['key']}: {h} (CV policy V2: replace with the candidate's actual engineering role)"
                      for h in cv.boilerplate_hits(a["answer"], cv.employer_asks_ai_tools(jd_ctx))]
    if probs:
        return None, probs
    shutil.copytree(src / "cover_letter", out / "cover_letter", dirs_exist_ok=True)
    for f in ("answers.json", "story_plan.json"):
        if (src / f).exists():
            shutil.copy2(src / f, out / f)
    (out / "answers.json").write_text(json.dumps(answers, indent=1, ensure_ascii=False))
    letter["files"] = {k: str(val).replace(str(src), str(out)) for k, val in (letter.get("files") or {}).items()}
    letter["validation"], letter["reused_from"] = lv, src.name
    (out / "cover_letter" / "AUDIT.json").write_text(json.dumps(letter, indent=1, ensure_ascii=False))
    ltxt = (out / "cover_letter" / f"{pid}_cover_letter.txt").read_text()
    return (letter["files"], letter, ltxt, answers), []


# ----------------------------------------------------------------------------------------------------- outreach
def used_evidence(con, p) -> dict:
    v = latest_doc(con, p["posting_id"], "resume")
    f = pkg_dir(p, v["version"]) / "evidence_used.json" if v else None
    return json.loads(f.read_text()) if f and f.exists() else evidence_pkg(con, p["posting_id"])


def h_outreach(c: Ctx, task) -> dict:
    p = expect(c, "outreach", task["posting_id"])
    pid = p["posting_id"]
    generate.LESSONS[:] = reflection.active_generation_rules(c.con, c.country, f"{p['title']}\n{jd_text(c.con, pid)[:6000]}", "outreach")
    ex = latest_extraction(c.con, pid)
    ctx = used_evidence(c.con, p)
    jd_t = jd_text(c.con, pid)
    claim_ids = [x["claim_id"] for x in ctx.get("claims", [])]
    research = generate.company_research(c.con, p, jd_t, c.worker_id, runner=c.runner)
    v_now = doc_version(c.con, pid) - 1
    prev = pkg_dir(p, v_now - 1) / "outreach.json" if v_now > 1 else None
    reusable = None
    if prev and prev.exists():
        r_ = json.loads(prev.read_text())
        if r_.get("drafts") and all((d.get("validation") or {}).get("ok") for d in r_["drafts"]):
            reusable = r_                         # reuse only drafts that passed validation; invalid ones are regenerated
    if reusable:
        # regeneration round: contacts and drafts do not depend on the letter/answers wording -> reuse (no model calls)
        reused = reusable
        out = pkg_dir(p, max(v_now, 1))
        out.mkdir(parents=True, exist_ok=True)
        (out / "outreach.json").write_text(json.dumps(reused, indent=1, ensure_ascii=False))
        advance(c, pid, "OUTREACH_PREPARED", f"outreach reused from v{v_now - 1} ({len(reused.get('drafts', []))} drafts)",
                "DOCUMENTS_GENERATED", None, payload=task["payload"])
        return {"reused": True}
    known = c.con.execute("SELECT name, public_role, team, profile_url, evidence_url, evidence_quote, relevance, recipient_kind"
                          " FROM contacts WHERE company_norm=? AND evidence_verified=1 AND created_at >= ? ORDER BY id DESC LIMIT 4",
                          (p["company_norm"], db.iso(db.ts(db.now()) - 14 * 86400))).fetchall()
    if known:
        co = {"contacts": [dict(k) | {"team": k["team"] or ""} for k in known]}
    else:
        co = llm.run(c.con, generate.contacts_prompt(p, ex), generate.CONTACTS_SCHEMA, worker_id=c.worker_id, country=c.country,
                     task_kind="research_professionals", posting_id=pid, tools=["WebSearch", "WebFetch"], runner=c.runner)
    contacts = []
    for x in co.get("contacts", [])[:4]:
        x["evidence_verified"] = (generate.quote_on_page(x["evidence_quote"], x["evidence_url"], lambda a, t, d: c.audit(a, t, d))
                                  and x["name"].split()[-1].lower() in x["evidence_quote"].lower())
        x["team_verified"] = bool(x.get("team")) and x["evidence_verified"] and x["team"].lower() in x["evidence_quote"].lower()
        contacts.append(x)
    v = doc_version(c.con, pid) - 1
    drafts_all = []
    recs = []
    for x in contacts:
        recs.append(("INSERT OR REPLACE INTO contacts(posting_id, company_norm, name, public_role, team, team_verified, profile_url,"
                     " evidence_url, evidence_quote, evidence_verified, relevance, recipient_kind, verified_at, created_at)"
                     " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                     (pid, p["company_norm"], x["name"], x["public_role"], x.get("team") if x["team_verified"] else None,
                      int(x["team_verified"]), x.get("profile_url"), x["evidence_url"], x["evidence_quote"],
                      int(x["evidence_verified"]), x["relevance"], x["recipient_kind"], db.now(), db.now())))
    for x in [y for y in contacts if y["evidence_verified"]][:2]:
        kinds = generate.kinds_for(x["recipient_kind"])

        def chk(o, kinds=kinds):
            probs = []
            for d in o["drafts"]:
                val = kb_client.validate_text(d["text"], "outreach", jd_t, claim_ids)
                probs += [f"{d['kind']}: {i}" for i in val["issues"]]
                if len(d["text"]) > generate.OUTREACH_LIMITS[d["kind"]]:
                    probs.append(f"{d['kind']}: {len(d['text'])} > {generate.OUTREACH_LIMITS[d['kind']]} chars")
            return probs
        oo, oprob = _validated_llm(c, p, lambda fb, x=x, kinds=kinds: generate.outreach_prompt(p, x, kinds, ctx, research, fb),
                                   generate.OUTREACH_SCHEMA, "outreach_drafts", chk)
        for d in oo["drafts"]:
            d["text"] = generate.sign_off(generate.strip_marks(d["text"]), d["kind"])
            if len(d["text"]) > generate.OUTREACH_LIMITS[d["kind"]]:
                d["text"] = generate.trim_to_limit(d["text"], generate.OUTREACH_LIMITS[d["kind"]])
            val = kb_client.validate_text(d["text"], "outreach", jd_t, claim_ids)
            if generate.PLACEHOLDER.search(d["text"]):
                val = {**val, "ok": False, "issues": val["issues"] + [f"unfilled placeholder: {generate.PLACEHOLDER.search(d['text']).group(0)}"]}
            dd = {"contact": x["name"], "kind": d["kind"], "text": d["text"], "char_count": len(d["text"]),
                  "char_limit": generate.OUTREACH_LIMITS[d["kind"]], "validation": val}
            drafts_all.append(dd)
    out = pkg_dir(p, max(v, 1))
    out.mkdir(parents=True, exist_ok=True)
    (out / "outreach.json").write_text(json.dumps({"contacts": contacts, "drafts": drafts_all}, indent=1, ensure_ascii=False))
    # contacts rows must exist before drafts reference them: insert contacts first, then drafts by name lookup
    with db.tx(c.con):
        for sql, args in recs:
            c.con.execute(sql, args)
        for d in drafts_all:
            cid = c.con.execute("SELECT id FROM contacts WHERE posting_id=? AND name=?", (pid, d["contact"])).fetchone()["id"]
            c.con.execute("INSERT INTO outreach_drafts(posting_id, contact_id, kind, text, char_count, char_limit, validation_json,"
                          " version, created_at) VALUES (?,?,?,?,?,?,?,?,?)",
                          (pid, cid, d["kind"], d["text"], d["char_count"], d["char_limit"], json.dumps(d["validation"]), v, db.now()))
    note = f"{sum(x['evidence_verified'] for x in contacts)}/{len(contacts)} contacts with verified public evidence; {len(drafts_all)} drafts"
    advance(c, pid, "OUTREACH_PREPARED", note, "DOCUMENTS_GENERATED", None, payload=task["payload"])
    return {"contacts": len(contacts), "drafts": len(drafts_all)}


# ----------------------------------------------------------------------------------------------------- quality
MAX_REGENERATIONS = 2          # legacy name kept for imports
MAX_REPAIR_ROUNDS = 3
BLOCKING = ("unsupported_claim", "wrong_number", "attribution", "privacy", "company_claim_unsupported", "generic", "missing_requirement",
            "professional_quality")


def blocking_signatures(issues) -> set:
    """Identity of a blocking finding across rounds: document + category + the quoted text (normalised)."""
    out = set()
    for i in issues or []:
        doc = str(i.get("document", "")).lower()
        if doc.startswith("outreach") or i.get("category") not in BLOCKING:
            continue
        q = " ".join(str(i.get("quote") or i.get("problem") or "").lower().split())[:120]
        out.add(f"{doc.split(' ')[0]}|{i.get('category')}|{q}")
    return out


def h_quality(c: Ctx, task) -> dict:
    p = expect(c, "quality", task["posting_id"])
    pid = p["posting_id"]
    ex = latest_extraction(c.con, pid)
    ctx = used_evidence(c.con, p)
    jd_t = jd_text(c.con, pid)
    rd, ld, ad = latest_doc(c.con, pid, "resume"), latest_doc(c.con, pid, "cover_letter"), latest_doc(c.con, pid, "answers")
    v = rd["version"]
    ra = json.loads(Path(rd["path_json"]).read_text())
    letter = json.loads(Path(ld["path_json"]).read_text())
    answers = json.loads(Path(ad["path_json"]).read_text())
    outreach_p = pkg_dir(p, v) / "outreach.json"
    outreach = json.loads(outreach_p.read_text()) if outreach_p.exists() else {"contacts": [], "drafts": []}
    research = generate.company_research(c.con, p, jd_t, c.worker_id, runner=c.runner)
    sim = json.loads(ld["validation_json"]).get("similarity", 0)
    det = quality.deterministic(p, ra, letter, answers, outreach["drafts"], [rd["path_docx"], ld["path_docx"]], sim,
                                generate.candidate_header())
    det += quality.context_lines_rendered(ra, Path(rd["path_txt"]).read_text(), config.kb_data_dir())
    det += quality.boilerplate(Path(rd["path_txt"]).read_text(), letter, answers, jd_t)
    av = config.load().get("availability") or {}
    if av.get("confirmed") and cv.AVAILABILITY_ASKED.search(jd_t or "") and \
            "available for full-time employment" not in Path(rd["path_txt"]).read_text().lower():
        det.append({"document": "resume", "category": "other",
                    "problem": "the posting asks for availability; the resume must print the owner-confirmed line: " + av.get("statement", "")})
    # ATS gate (owner 2026-12-13): read the rendered PDF and DOCX back; no package is Ready with a resume that fails it
    ats_report = quality.ats_validation(ra, rd, matching.kb_jd(p, ex), generate.candidate_header())
    det += ats_report["issues"]
    (pkg_dir(p, v) / "resume" / "ATS_VALIDATION.json").write_text(json.dumps(ats_report, indent=1, ensure_ascii=False))
    docs = {"resume_text": Path(rd["path_txt"]).read_text()[:9000], "cover_letter": "\n\n".join(letter["paragraphs"]),
            "answers": [{"q": a["question"], "a": a["answer"]} for a in answers if a.get("generated")],
            "outreach": [{"to": d["contact"], "kind": d["kind"], "text": d["text"]} for d in outreach["drafts"]]}
    prov = kb_client.resume_provenance([x["project_id"] for x in ra.get("projects", [])], ra.get("skills") or [])
    extra = {"resume_provenance": prov, "jd_text": jd_t, "cv_policy": ra.get("cv_policy"),
             "project_records": cv.records_for_review(ra) if ra.get("cv_policy") == cv.POLICY else {},
             "review_rubric": cv.patterns()["rubric"] if ra.get("cv_policy") == cv.POLICY else "",
             "contacts": [{k: x.get(k) for k in ("name", "public_role", "evidence_url", "evidence_quote", "evidence_verified")}
                          for x in outreach.get("contacts", [])]}
    det_block = [i for i in det if not str(i.get("document", "")).lower().startswith("outreach")]
    if det_block:
        # deterministic failures are certain: skip the (expensive) independent review and repair these first
        rev = {"verdict": "FAIL", "issues": [], "strengths": [], "skipped": "deterministic failures"}
    else:
        rev = quality.independent_review(c.con, p, ex, ctx, research, docs, c.worker_id, runner=c.runner, extra=extra)
    verdict, issues = quality.gate(det, rev, pid)
    out_issues = [i for i in issues if str(i.get("document", "")).lower().startswith("outreach")]
    if out_issues:                       # outreach is optional: withhold the drafts, never block the application package
        with db.tx(c.con):
            c.con.execute("UPDATE outreach_drafts SET status='DISCARDED' WHERE posting_id=? AND version=? AND status='DRAFT'", (pid, v))
            db.audit(c.con, c.worker_id, "outreach_withheld", pid, {"issues": out_issues[:10]})
    rec = [("INSERT INTO quality_audits(posting_id, kind, verdict, issues_json, doc_ids_json, reviewer, created_at)"
            " VALUES (?,?,?,?,?,?,?)", (pid, "gate", verdict, json.dumps({"issues": issues, "strengths": rev.get("strengths", []),
                                                                         "deterministic": det}),
                                        json.dumps([rd["doc_id"], ld["doc_id"], ad["doc_id"]]),
                                        f"{quality.GATE_VERSION} + independent {config.load()['reviewer_model']} pass", db.now()))]
    (pkg_dir(p, v) / "QUALITY_AUDIT.json").write_text(json.dumps({"verdict": verdict, "issues": issues, "review": rev,
                                                                  "deterministic": det, "ats": ats_report},
                                                                 indent=1, ensure_ascii=False))
    if verdict == "PASS":
        advance(c, pid, "QUALITY_VERIFIED", "quality gate PASS (deterministic + independent review)", "OUTREACH_PREPARED",
                {"quality_passed_at": db.now()}, rec)
        return {"verdict": "PASS"}
    # repair-round cap (owner 2026-12-16): counted since the last PASS or the owner's own regeneration request, NOT reset
    # by maintenance re-queues; stop early when the same blocking finding survives a repair (a KB/retrieval/reviewer defect)
    since = max(c.con.execute("SELECT MAX(created_at) FROM quality_audits WHERE posting_id=? AND kind='gate' AND verdict='PASS'",
                              (pid,)).fetchone()[0] or "",
                c.con.execute("SELECT MAX(at) FROM status_events WHERE posting_id=? AND actor='candidate'", (pid,)).fetchone()[0] or "",
                # explicit, audited reset when the generation engine itself changed (cli regenerate --engine-reset)
                c.con.execute("SELECT MAX(at) FROM audit_log WHERE target=? AND action='repair_cap_engine_reset'", (pid,)).fetchone()[0] or "")
    prior = [json.loads(r["issues_json"]).get("issues", []) for r in c.con.execute(
        "SELECT issues_json FROM quality_audits WHERE posting_id=? AND kind='gate' AND verdict='FAIL' AND created_at >= ?"
        " ORDER BY id", (pid, since))]
    fails = len(prior)
    persistent = blocking_signatures(issues) & blocking_signatures(prior[-1]) if prior else set()
    advance(c, pid, "QUALITY_FAILED", f"quality gate FAIL ({len(issues)} issues)", "OUTREACH_PREPARED", None, rec)
    if persistent or fails + 1 > MAX_REPAIR_ROUNDS:
        with db.tx(c.con):
            db.audit(c.con, c.worker_id, "repair_stalled", pid, {"rounds": fails + 1, "persistent": sorted(persistent)[:10],
                                                                 "action": "held for targeted investigation; no further automatic repair"})
        return {"verdict": "FAIL", "issues": len(issues), "held": "persistent finding" if persistent else "repair-round cap"}
    fb = [{"document": i.get("document"), "problem": i.get("problem"), "quote": i.get("quote"), "fix": i.get("fix")}
          for i in issues][:20]
    ai_ok = cv.employer_asks_ai_tools(jd_text(c.con, pid))
    for f in fb:      # the reviewer's suggested wording can contain phrases the CV policy check rejects ('self-specified'):
        hits = cv.boilerplate_hits(f"{f.get('fix') or ''}", ai_ok)          # say so, or the repair fails the policy check again
        if hits:
            f["policy_note"] = ("keep the reviewer's meaning but do not use this wording, which the CV policy check rejects: "
                                + "; ".join(hits) + " (e.g. 'own criteria' instead of 'self-specified criteria')")
    advance(c, pid, "EVIDENCE_RETRIEVED", "regenerating with reviewer feedback", "QUALITY_FAILED",
            payload={"review_feedback": fb})
    return {"verdict": "FAIL", "issues": len(issues)}


# ----------------------------------------------------------------------------------------------------- browser
def h_browser(c: Ctx, task) -> dict:
    p = expect(c, "browser", task["posting_id"])
    pid = p["posting_id"]
    if p["state"] == "QUALITY_VERIFIED":
        with db.tx(c.con):
            db.transition(c.con, pid, "BROWSER_PREPARING", "worker", c.worker_id, "opening the application form",
                          expect="QUALITY_VERIFIED", in_tx=True)
    v = latest_doc(c.con, pid, "resume")["version"]
    out = pkg_dir(p, v)
    answers = {a["key"]: a for a in json.loads((out / "answers.json").read_text()) if a.get("generated")}
    header = generate.candidate_header()
    ctx = used_evidence(c.con, p)
    jd_t = jd_text(c.con, pid)
    claim_ids = [x["claim_id"] for x in ctx.get("claims", [])]

    def gen_missing(questions):
        qs = [(f"form_q{i + 1}", q[:300], 1500) for i, q in enumerate(questions[:6])
              if not generate.SENSITIVE_Q.search(q) and not browser_engine.candidate_only(q)]
        if not qs:
            return {}
        research = generate.company_research(c.con, p, jd_t, c.worker_id, runner=c.runner)
        fplan = generate.plan_stories(ctx, [k for k, _, _ in qs], letter_slots=0)
        o = llm.run(c.con, generate.answers_prompt(p, qs, ctx, research, None, fplan), generate.ANSWERS_SCHEMA, worker_id=c.worker_id,
                    country=c.country, task_kind="form_answers", posting_id=pid, runner=c.runner)
        got = {}
        for x in o["answers"]:
            val = kb_client.validate_text(x["answer"], "answer", jd_t, claim_ids)
            if val["ok"] and not browser_engine.PLACEHOLDER_A.search(x["answer"]):
                got[x["key"]] = {**x, "generated": True, "validation": val}
        if got:
            # form-stage answers get the same independent review as package answers; any blocking finding withholds it
            ex = latest_extraction(c.con, pid)
            rev = quality.independent_review(c.con, p, ex, ctx, research, {"answers": [{"q": a["question"], "a": a["answer"]}
                                                                                    for a in got.values()]}, c.worker_id, runner=c.runner)
            bad = [i for i in rev.get("issues", []) if i.get("category") in quality.BLOCKING + ("generic",)]
            for k, a in list(got.items()):
                if any(a["question"][:40].lower() in (str(i.get("document", "")) + str(i.get("quote", ""))).lower()
                       or (i.get("quote") and i["quote"][:40] in a["answer"]) for i in bad) or (bad and len(got) == 1):
                    got.pop(k)
            c.audit("form_answers_review", pid, {"generated": len(o["answers"]), "kept": len(got), "blocking": len(bad)})
        return got

    slot = None
    holder = f"{c.worker_id}:browser"
    for _ in range(300):
        slot = queue.acquire_slot(c.con, "browser", config.load()["slots"]["browser"], holder, ttl_s=900)
        if slot is not None:
            break
        __import__("time").sleep(2)
    try:
        b = browser_engine.prepare(p, answers, header, out / "browser", headless=c.browser_headless, generate_missing=gen_missing)
    finally:
        if slot is not None:
            queue.release_slot(c.con, "browser", slot, holder)
    all_answers = json.loads((out / "answers.json").read_text())
    known = {a["key"] for a in all_answers}
    for k, a in answers.items():
        if k not in known:
            all_answers.append(a)
    (out / "answers.json").write_text(json.dumps(all_answers, indent=1, ensure_ascii=False))
    docs = {"resume_pdf": latest_doc(c.con, pid, "resume")["path_pdf"], "cover_letter_pdf": latest_doc(c.con, pid, "cover_letter")["path_pdf"]}
    browser_engine.manual_entry_package(p, answers, header, docs, out, b)
    st = b["status"]
    dst = {"FORM_VERIFIED": "FORM_VERIFIED", "PARTIALLY_FILLED": "MANUAL_ENTRY_READY", "AUTHENTICATION_REQUIRED": "AUTHENTICATION_REQUIRED",
           "EXPIRED": "EXPIRED"}.get(st, "MANUAL_ENTRY_READY")
    rec = [("INSERT INTO browser_states(posting_id, platform, status, url, fields_json, filled_json, blockers_json, screenshot_path,"
            " context_dir, verified_at, created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            (pid, p["ats"], st if st != "ERROR" else "ERROR", b["url"], json.dumps(b["fields"]), json.dumps(b["filled"]),
             json.dumps(b["blockers"] + [f"awaiting candidate: {x['label'][:80]}" for x in b.get("awaiting_candidate", [])]),
             str(out / "browser"), f"run/browser/{p['ats']}", b["verified_at"], db.now()))]
    awaiting = len([x for x in b.get("awaiting_candidate", []) if x.get("required")])
    readiness = {"form": st, "awaiting_candidate_required": awaiting, "verified_at": b["verified_at"]}
    advance(c, pid, dst, f"browser: {st}; {len(b['filled'])} fields filled; {awaiting} required fields await you",
            "BROWSER_PREPARING", {"readiness": json.dumps(readiness)}, rec)
    return {"browser": st, "filled": len(b["filled"]), "awaiting": awaiting}


def h_register(c: Ctx, task) -> dict:
    p = expect(c, "register", task["posting_id"])
    advance(c, p["posting_id"], "READY_FOR_REVIEW", "registered in Applications Ready", p["state"])
    return {"ready": True}


def h_research(c: Ctx, task) -> dict:
    """Deep Job Research for this country (recurring). Model-dependent: parks on genuine provider limits like any model task."""
    cfg = config.load()
    if not task["payload"].get("once"):
        slot = int(db.ts(db.now()) // cfg["deep_research_interval_s"]) + 1
        queue.enqueue(c.con, "research", f"research:{c.country}:{slot}", c.country, None, priority=11,
                      delay_s=cfg["deep_research_interval_s"])
    last = c.con.execute("SELECT MAX(started_at) FROM deep_research_runs WHERE country=?", (c.country,)).fetchone()[0]
    if last and not task["payload"].get("once") and db.ts(db.now()) - db.ts(last) < 0.9 * cfg["deep_research_interval_s"]:
        return {"skipped": f"deep research ran at {last}; next run is due one interval later (no model call)"}
    res = deep_research.run(c.con, c.country, c.worker_id, runner=c.runner, lessons=reflection.research_foci(c.con, c.country))
    if res["boards_added"]:                      # newly validated boards get a standard discovery pass right away
        queue.enqueue(c.con, "discover", f"discover:{c.country}:after-research:{db.now()}", c.country, None,
                      payload={"once": True}, priority=10)
    return {k: (v if not isinstance(v, list) else len(v)) for k, v in res.items()}


def h_reflect(c: Ctx, task) -> dict:
    cfg = config.load()
    if not task["payload"].get("once"):
        slot = int(db.ts(db.now()) // cfg["reflection_interval_s"]) + 1
        queue.enqueue(c.con, "reflect", f"reflect:{c.country}:{slot}", c.country, None, priority=60, delay_s=cfg["reflection_interval_s"])
    r = reflection.run(c.con, c.country, c.worker_id, runner=c.runner)
    return {"cycle": r["cycle"], "applied": len(r["applied"]), "proposed": len(r["proposed"]), "evaluated": len(r["evaluated"])}


HANDLERS = {"research": h_research, "reflect": h_reflect, "discover": h_discover, "verify": h_verify, "eligibility": h_eligibility, "match": h_match, "evidence": h_evidence,
            "documents": h_documents, "outreach": h_outreach, "quality": h_quality, "browser": h_browser, "register": h_register}

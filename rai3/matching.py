"""Technical qualification matching (Stage 2b): atomic requirements -> KB evidence -> explainable decision.

1. Opus decomposes the JD (untrusted) into atomic requirements with mandatory/preferred flags (structured output).
2. The KB service classifies each requirement against resume-layer evidence. The labels are the brief's categories:
   directly_demonstrated, demonstrated_independent, demonstrated_academic, demonstrated_professional,
   transferable_adjacent, theoretical_exposure, not_demonstrated, unknown.
3. KB fit policy (career_kb.resume.fit_assessment: good_fit / partial_fit / stretch / not_eligible) and the separate
   eligibility verdict combine into PASS / PASS_WITH_MINOR_GAPS / MANUAL_REVIEW_REQUIRED / REJECT.
No percentage score is produced; the summary lists which mandatory requirements are evidenced and which are not.
"""
from __future__ import annotations

import json
import re
from pathlib import Path

from resume_ai.discovery import sections

from . import config, llm

ENGINE_VERSION = "match-3.0"

ROLE_TEMPLATE = {"ai_ml": "A_AI_ML_ENGINEER", "llm_genai": "B_LLM_GENAI_ENGINEER", "research": "C_AI_RESEARCH_ENGINEER",
                 "software": "D_SOFTWARE_ENGINEER", "mlops_infra": "E_MLOPS_AI_INFRA", "data": "F_DATA_ENGINEER",
                 "agentic": "G_AGENTIC_AI_ENGINEER"}

# Owner 2026-12-16 (MLOps/DevOps/Cloud/Infrastructure expansion): infrastructure-family titles get the MLOps / AI
# Infrastructure resume template even when the extractor files the role under software / ML / LLM / data.
INFRA_TITLE = re.compile(r"\b(dev ?ops|devsecops|ml ?ops|mlops|site reliability|sre|reliability engineer|platform engineer|"
                         r"(ml|ai|llm|gpu|cloud|data|research|software) (platform|infrastructure|infra|systems) engineer|"
                         r"infrastructure|infra engineer|cloud (engineer|infrastructure|automation)|build (and|&) release|"
                         r"release engineer|ci/cd|hpc|high[- ]performance computing|production engineer|model (serving|deployment)|"
                         r"ai deployment|developer productivity|automation engineer|systems engineer)\b", re.I)


def template_for(title: str, family_template: str) -> str:
    if family_template in ("C_AI_RESEARCH_ENGINEER", "G_AGENTIC_AI_ENGINEER", "E_MLOPS_AI_INFRA"):
        return family_template
    return "E_MLOPS_AI_INFRA" if INFRA_TITLE.search(title or "") else family_template


EXTRACT_SCHEMA = {
    "type": "object", "additionalProperties": False,
    "required": ["requirements", "responsibilities", "role_family", "seniority", "two_page_ok", "application_questions"],
    "properties": {
        "requirements": {"type": "array", "maxItems": 30, "items": {
            "type": "object", "additionalProperties": False, "required": ["text", "mandatory", "category"],
            "properties": {"text": {"type": "string"}, "mandatory": {"type": "boolean"},
                           "category": {"type": "string", "enum": ["language", "framework", "algorithm", "model_training", "fine_tuning",
                                                                   "distributed_training", "infrastructure", "cloud", "database",
                                                                   "architecture", "research", "evaluation", "security",
                                                                   "professional_experience", "degree", "other"]}}}},
        "responsibilities": {"type": "array", "maxItems": 10, "items": {"type": "string"}},
        "role_family": {"type": "string", "enum": list(ROLE_TEMPLATE)},
        "seniority": {"type": "string", "enum": ["new_grad", "entry", "early_career", "mid", "senior", "staff", "principal", "unspecified"]},
        "two_page_ok": {"type": "boolean"},
        "application_questions": {"type": "array", "maxItems": 10, "items": {"type": "string"}},
    }}


def extract_prompt(p: dict, jd_text: str) -> str:
    return f"""You decompose one job posting into atomic, checkable requirements for an evidence-matching system.
{llm.GUARD}

Rules:
- One requirement = one checkable capability or qualifier (split "Python and Go" into two). Keep the employer's wording.
  Do NOT split alternatives: "one or more of Golang / Java / Python" or "Java or Python" stays ONE requirement.
- mandatory=true only for minimum/basic/required qualifications; preferred/nice-to-have/bonus => false.
- Include degree, years-of-experience, clearance, language and location requirements as their own items.
- responsibilities: up to 8 short technical responsibilities.
- role_family: the best single family for resume emphasis.
- seniority: ONLY from explicit statements — a level in the title (Senior, Staff, II, New Grad), a stated number of
  years, or words like "senior"/"entry-level"/"new graduate" in the text. Never infer it from responsibilities or tone.
  If nothing explicit: "unspecified".
- two_page_ok: true only for research roles where a longer CV is clearly appropriate.
- application_questions: any questions the posting says applicants must answer (verbatim), else [].
- Do not invent requirements that are not in the text.

Job: {p['company']} — {p['title']} ({p.get('location_raw') or ''})
{llm.untrusted('job_description', jd_text)}"""


# Programming languages the KB can verify (resume-eligible 'language' skills). Owner 2026-12-17: never mark another named
# language as demonstrated; an alternative list ("Golang / Java / Python") is satisfied only through a verified member.
VERIFIED_LANGS = {"python", "sql", "javascript", "typescript"}
LANG_RX = re.compile(r"(?<![\w#+])(golang|java(?!script)|rust|scala|kotlin|swift|ruby|php|c\+\+|c#|objective-c|perl|haskell|erlang|"
                     r"elixir|julia|matlab)(?![\w#+])", re.I)
GO_RX = re.compile(r"(?<![\w-])(Go|C)(?=\s*(?:/|,|\bor\b|\band\b|\)|$))")      # case-sensitive: 'Go' / 'C' in a language list


def guard_languages(coverage: list) -> list:
    """Deterministic language guard over requirement-level support (after any model judgement)."""
    for r in coverage:
        text = str(r.get("text") or "")
        scope = text.rsplit(" — ", 1)[1] if " — " in text else text      # a split alternative: judge only that member
        named = {m.group(1).lower() for m in LANG_RX.finditer(scope)} | {m.group(1).lower() for m in GO_RX.finditer(scope)}
        verified = {w for w in VERIFIED_LANGS if re.search(rf"(?<![\w#+]){w}(?![\w#+])", scope, re.I)}
        unverified = named - VERIFIED_LANGS
        if " — " not in text:
            # open-ended wording ('such as Go', 'any other modern language', 'at least one language') is satisfiable by a
            # verified language; a list is guarded only when EVERY alternative is an unverified language
            if re.search(r"\b(such as|like|e\.g|any|at least one|other|similar)\b", scope, re.I):
                continue
            alts = [a for a in re.split(r",|/|\bor\b|\band\b", scope) if a.strip()]
            if len(alts) > 1 and not all(LANG_RX.search(a) or GO_RX.search(a.strip()) for a in alts if len(a.split()) <= 4):
                continue
            if len(alts) > 1 and any(len(a.split()) > 4 and not (LANG_RX.search(a) or GO_RX.search(a)) for a in alts):
                continue
        if unverified and not verified and str(r.get("support", "")).startswith(("directly", "demonstrated")):
            r["support"] = "not_demonstrated"
            r["layer_verdict"] = "not_supported"
            r["reason"] = f"language guard: no verified evidence for {', '.join(sorted(unverified))} (owner 2026-12-17)"
    return coverage


def heuristic_extract(p: dict, jd_text: str) -> dict:
    """Offline fallback used only for clearly-marked fixtures and tests (method='heuristic')."""
    req, pref = sections(jd_text)
    t = p["title"].lower()
    fam = ("agentic" if "agent" in t else "llm_genai" if re.search(r"llm|generative|genai", t) else
           "research" if "research" in t else "mlops_infra" if INFRA_TITLE.search(t) or re.search(r"mlops|infra|platform|cloud", t) else
           "data" if "data" in t else "ai_ml" if re.search(r"\b(ai|ml|machine learning)\b", t) else "software")
    return {"requirements": [{"text": r, "mandatory": True, "category": "other"} for r in req if r.strip()] +
                            [{"text": r, "mandatory": False, "category": "other"} for r in pref if r.strip()],
            "responsibilities": [], "role_family": fam, "seniority": "unspecified", "two_page_ok": False,
            "application_questions": []}


def kb_jd(p: dict, ex: dict) -> dict:
    return {"jd_id": p["posting_id"], "company": p["company"], "title": p["title"], "url": p.get("source_url"),
            "seniority": ex.get("seniority"), "role_family": ex.get("role_family"), "location": p.get("location_raw"),
            "mandatory": [r["text"].strip() for r in ex["requirements"] if r["mandatory"] and (r.get("text") or "").strip()][:20],
            "preferred": [r["text"].strip() for r in ex["requirements"] if not r["mandatory"] and (r.get("text") or "").strip()][:15],
            "responsibilities": ex.get("responsibilities", [])[:8], "two_page_ok": bool(ex.get("two_page_ok"))}


DEMONSTRATED = ("directly_demonstrated", "demonstrated_independent", "demonstrated_academic", "demonstrated_professional")


HARD_EXP_WORDS = re.compile(r"\b(professional|industry|industrial|commercial|paid|full[- ]time|post[- ]?grad\w*|as an? employee|work experience)\b", re.I)


def experience_only(blockers: list) -> bool:
    """Every blocker is an experience-years floor (no clearance, citizenship, degree level, language, management)."""
    return bool(blockers) and all(re.match(r"\d+\+? years", str(b.get("kind", ""))) for b in blockers)


def soft_experience_only(blockers: list) -> bool:
    """Owner directive 2026-12-13: a floor of at most 2 years that does not say professional/industry/commercial/paid/
    full-time experience may be met by research or projects -> owner decision, never an automatic reject."""
    if not blockers:
        return False
    for b in blockers:
        kind, text = str(b.get("kind", "")), str(b.get("text", ""))
        m = re.match(r"(\d+)\+? years", kind)
        if not m or int(m.group(1)) > 2 or HARD_EXP_WORDS.search(text):
            return False
    return True


def decide(coverage: list, fit: dict | None, elig: dict, gate: dict | None = None) -> dict:
    mand = [r for r in coverage if r.get("mandatory")]
    met = [r for r in mand if r["support"] in DEMONSTRATED]
    adj = [r for r in mand if r["support"] in ("transferable_adjacent", "theoretical_exposure")]
    miss = [r for r in mand if r["support"] == "not_demonstrated"]
    unk = [r for r in mand if r["support"] == "unknown"]
    pref_met = [r for r in coverage if not r.get("mandatory") and r["support"] in DEMONSTRATED]
    fv = (fit or {}).get("verdict")
    ev = elig["verdict"]
    reasons = []
    stretch = (fit or {}).get("stretch") or []
    loc_only = fv == "stretch" and stretch and all(str(s.get("kind", "")).startswith("location outside") for s in stretch)
    if loc_only:
        # KB flags non-US location as a work-authorization stretch; that question is owned by the separate eligibility
        # engine (shown on every package, decided by the candidate before submitting), so the technical fit is re-derived
        # from the demonstrated ratio the KB reported.
        ratio = (fit or {}).get("mandatory_coverage") or 0
        fv = "good_fit" if ratio >= 0.6 else "partial_fit" if ratio >= 0.4 else "weak_fit"
        reasons.append("KB location flag (work authorization outside the US) — handled by the eligibility assessment")
    if ev == "INELIGIBLE":
        decision = "REJECT"
        reasons.append("employment eligibility conflict: " + elig["summary"])
    elif fv == "not_eligible" and ev == "OWNER_OVERRIDE" and experience_only((fit or {}).get("blockers") or []):
        decision = "PASS_WITH_MINOR_GAPS"          # the owner explicitly chose to proceed despite this experience floor
        reasons.append("owner override of an experience floor (documents never claim it): "
                       + "; ".join(str(b.get("text"))[:120] for b in fit["blockers"]))
    elif fv == "not_eligible" and soft_experience_only((fit or {}).get("blockers") or []):
        decision = "MANUAL_REVIEW_REQUIRED"
        reasons.append("flexible experience floor (≤2 years, not stated as professional): research/projects may satisfy it — owner "
                       "decision: " + "; ".join(str(b.get("text"))[:120] for b in fit["blockers"]))
        if ev == "OWNER_OVERRIDE":
            decision = "PASS_WITH_MINOR_GAPS"
            reasons.append("owner already chose to proceed despite this floor")
    elif fv == "not_eligible":
        decision = "REJECT"
        reasons.append("KB fit policy: not eligible — " + "; ".join(str(b) for b in (fit or {}).get("blockers", [])[:3]))
    elif gate and len(gate["unsupported"]) >= 2:
        decision = "REJECT"
        reasons.append("mandatory qualifications not supported by evidence: " + "; ".join(gate["unsupported"])[:400])
    elif gate and gate["unsupported"]:
        decision = "MANUAL_REVIEW_REQUIRED"
        reasons.append("mandatory qualification not supported by evidence (no documents are generated to cover it): "
                       + gate["unsupported"][0][:200])
    elif gate and gate["too_many_transferable"]:
        decision = "MANUAL_REVIEW_REQUIRED"
        reasons.append(f"{len(gate['transferable'])} mandatory requirements only transferable: " + "; ".join(gate["transferable"])[:300])
    elif ev == "REVIEW" or fv == "stretch":
        decision = "MANUAL_REVIEW_REQUIRED"
        reasons.append("needs your judgement: " + (elig["summary"] if ev == "REVIEW" else
                       "stretch — " + "; ".join(str(x.get("kind")) for x in stretch)[:300]))
    elif fv == "good_fit" and not miss:
        decision = "PASS"
    elif fv in ("good_fit", "partial_fit"):
        decision = "PASS_WITH_MINOR_GAPS"
    else:
        decision = "MANUAL_REVIEW_REQUIRED"
        reasons.append(f"fit verdict '{fv}'")
    if ev == "OWNER_OVERRIDE":
        reasons.append("eligibility review overridden by the owner — still verify before submitting")
    if ev == "UNCONFIRMED" and decision in ("PASS", "PASS_WITH_MINOR_GAPS"):
        reasons.append("employment eligibility not stated by the employer (sponsorship/authorization unconfirmed)")
    # documents are prepared for PASS / PASS_WITH_MINOR_GAPS, including UNCONFIRMED eligibility (owner policy 2026-10-12)
    proceed = decision in ("PASS", "PASS_WITH_MINOR_GAPS")
    summary = (f"{len(met)}/{len(mand)} mandatory requirements evidenced"
               + (f", {len(adj)} adjacent/theoretical" if adj else "") + (f", {len(miss)} not demonstrated" if miss else "")
               + (f", {len(unk)} need profile/candidate check" if unk else "") + f"; {len(pref_met)} preferred evidenced;"
               f" KB fit: {fv}; eligibility: {ev}")
    return {"decision": decision, "proceed": proceed, "summary": summary, "reasons": reasons,
            "matching": [r["text"] for r in met], "gaps": [r["text"] for r in miss + adj],
            "needs_check": [r["text"] for r in unk]}


# ------------------------------------------------------------------ independent mandatory-qualification gate (KB L1-L3 + Opus)
QUALIFY_SCHEMA = {
    "type": "object", "additionalProperties": False, "required": ["judgements"],
    "properties": {"judgements": {"type": "array", "items": {
        "type": "object", "additionalProperties": False, "required": ["id", "verdict", "claim_ids", "missing", "rationale"],
        "properties": {"id": {"type": "string"}, "verdict": {"type": "string", "enum": ["direct", "transferable", "not_supported", "needs_owner"]},
                       "claim_ids": {"type": "array", "items": {"type": "string"}}, "missing": {"type": "array", "items": {"type": "string"}},
                       "rationale": {"type": "string"}}}}}}
EV_FIELDS = ("claim_id", "project_id", "claim_text", "algorithm", "implementation_details", "result", "metric_value",
             "evaluation_conditions", "hardware", "limitations", "contribution_type", "similarity")


def qualify_prompt(p: dict, rubric: str, items: list) -> str:
    reqs = []
    for it in items:
        ev = [{k: (str(e.get(k))[:260] if isinstance(e.get(k), str) else e.get(k)) for k in EV_FIELDS if e.get(k) not in (None, "", [])}
              for e in it["l1"]["evidence"][:10]]
        reqs.append({"id": it["id"], "requirement": it["text"], "mandatory": it["mandatory"],
                     "rule_based_screening": it["l1"]["screening"], "evidence": ev})
    return f"""Independent qualification assessment for {p['company']} — {p['title']}.
{llm.GUARD}
Judge EACH requirement separately with this rubric (it is binding):
{rubric}
Additional rules: a requirement listing alternatives ("X or Y", "such as", "e.g.") is met if ANY alternative is supported.
A screening flag is only a hint — re-check it against the evidence; never upgrade beyond what a cited claim shows.
Answer one judgement per requirement id.
{owner_facts()}
<requirements>{json.dumps(reqs, ensure_ascii=False)}</requirements>"""


def owner_facts() -> str:
    """Owner-approved profile facts (owner_profile.json + confirmed availability): degree and availability requirements are
    judged against these instead of being sent back to the owner (2026-12-18). Location, right to work, visa and sponsorship
    stay owner-only (eligibility assessment)."""
    import json as _j
    from . import config
    try:
        prof = _j.loads((config.home() / "owner_profile.json").read_text())
    except (OSError, ValueError):
        return ""
    edu = [{k: e.get(k) for k in ("degree", "discipline", "school", "start", "end")} for e in prof.get("education") or []]
    av = config.load().get("availability") or {}
    facts = {"education": edu, "expected_graduation": prof.get("expected_graduation")}
    if av.get("confirmed"):
        facts["availability"] = av.get("statement")
    return ("<owner_approved_profile>" + _j.dumps(facts, ensure_ascii=False) + "</owner_approved_profile>\n"
            "These profile facts are owner-approved and verified: judge degree / field-of-study / graduation-date / start-date "
            "requirements against them (direct when they satisfy the requirement). They say nothing about skills, location, right "
            "to work, visa or sponsorship: those stay as before.")


def layered_assess(con, p: dict, ex: dict, worker_id: str, country: str, runner=None) -> dict:
    """L1 broad retrieval per requirement -> one Opus call judging all of them -> L3 deterministic verification + KB fit."""
    from . import kb_client
    jd = kb_jd(p, ex)
    reqs = [{"id": f"M{i}", "text": t, "mandatory": True} for i, t in enumerate(jd["mandatory"], 1)] + \
           [{"id": f"P{i}", "text": t, "mandatory": False} for i, t in enumerate(jd["preferred"], 1)]
    l1 = kb_client.layer1(reqs)
    out = llm.run(con, qualify_prompt(p, l1["rubric"], l1["items"]), QUALIFY_SCHEMA, worker_id=worker_id, country=country,
                  task_kind="qualification_gate", posting_id=p["posting_id"], runner=runner)
    by = {j["id"]: j for j in out.get("judgements", [])}
    # second pass (retrieval-gap recovery): a mandatory requirement judged not_supported/transferable is re-judged against the
    # posting-wide evidence pool, because per-requirement retrieval can miss a claim that was retrieved for a sibling
    # requirement (known KB weakness: testing / agentic / design-to-production evidence). Layer 3 still verifies every citation.
    weak = [it for it in l1["items"] if it["mandatory"] and (by.get(it["id"]) or {}).get("verdict") in ("not_supported", "transferable")]
    if weak:
        pool, seen = [], set()
        for it in sorted(l1["items"], key=lambda x: not x["mandatory"]):
            for e in it["l1"]["evidence"][:6]:
                if e["claim_id"] not in seen:
                    seen.add(e["claim_id"])
                    pool.append(e)
        widened = []
        for it in weak:
            own = {e["claim_id"] for e in it["l1"]["evidence"]}
            ev = it["l1"]["evidence"][:8] + [e for e in pool if e["claim_id"] not in own][:16]
            widened.append({**it, "l1": {**it["l1"], "evidence": ev}})
        out2 = llm.run(con, qualify_prompt(p, l1["rubric"], widened) + "\nSecond pass: evidence now includes claims retrieved for "
                       "other requirements of this posting. Cite them only if they genuinely show this requirement.",
                       QUALIFY_SCHEMA, worker_id=worker_id, country=country, task_kind="qualification_gate_pass2",
                       posting_id=p["posting_id"], runner=runner)
        by2 = {j["id"]: j for j in out2.get("judgements", [])}
        rank = {"direct": 3, "transferable": 2, "needs_owner": 1, "not_supported": 0}
        wid = {w["id"]: w for w in widened}
        for i, it in enumerate(l1["items"]):
            j2 = by2.get(it["id"])
            if j2 and rank.get(j2["verdict"], 0) > rank.get((by.get(it["id"]) or {}).get("verdict"), 0):
                by[it["id"]] = j2
                l1["items"][i] = wid[it["id"]]           # Layer 3 validates citations against the widened evidence
    items = [{**it, "response": by.get(it["id"], {"verdict": "needs_owner", "claim_ids": [], "rationale": "no judgement returned"})}
             for it in l1["items"]]
    return kb_client.layer3(jd, items)


SOFT_SKILL = re.compile(r"\b(communicat\w*|collaborat\w*|team ?player|interpersonal|ownership mindset|ambigu\w*|fast[- ]paced|"
                        r"curious|curiosity|passion\w*|self[- ]starter|growth mindset|attention to detail|hold your own|"
                        r"thrive|adaptab\w*|humble|empath\w*|keep up with|eager to learn|work ethic|asynchronous\w*|"
                        r"(?:learning|performance|product|builder'?s?|open and curious) mindset|mindset|pragmatic|product[- ]minded|"
                        r"learn(?:ing)? quickly|pick(?:ing)? up new|strive to improve|ethical considerations)\b", re.I)
HARD_EXPERIENCE = re.compile(r"\b(customer|client|stakeholder|enterprise|production|years?|degree|certif\w*|licen[cs]\w*)\b", re.I)


def is_soft_skill(text: str) -> bool:
    """Behavioural traits the KB cannot evidence and no document claims. Verifiable experience (customer-facing,
    production, years, credentials) is never treated as soft."""
    return bool(SOFT_SKILL.search(text)) and not HARD_EXPERIENCE.search(text)


_UNDEMONSTRATED = None


def undemonstrated_skills() -> list:
    """(skill name, aliases) the pinned KB records as not demonstrated / not resume-eligible (e.g. Java)."""
    global _UNDEMONSTRATED
    if _UNDEMONSTRATED is None:
        cfg = config.load()
        snap = cfg.get("kb_data_snapshot")
        path = config.snapshot_root(cfg) / "kb_data" / str(snap) / "CANONICAL" / "skills.jsonl"
        out = []
        if snap and path.exists():
            for line in path.open():
                sk = json.loads(line)
                if sk.get("proficiency") == "not_demonstrated" and sk.get("resume_eligible") is False:
                    out.append([sk.get("name", "")] + list(sk.get("aliases") or []))
        _UNDEMONSTRATED = out
    return _UNDEMONSTRATED


def names_undemonstrated_skill(text: str, skills: list | None = None) -> str | None:
    """A single-path requirement (no 'or' alternative) that names a skill the KB records as not demonstrated."""
    if re.search(r"\bor\b|/|\betc\b|similar|equivalent|such as|e\.g\.", text, re.I):
        return None
    for names in (undemonstrated_skills() if skills is None else skills):
        for n in names:
            if n and len(n) > 1 and re.search(rf"(?<![\w+#.]){re.escape(n)}(?![\w+#])", text, re.I):
                return names[0]
    return None


DEGREE_REQ = re.compile(r"\b(bachelor'?s?|b\.?s\.?c?|b\.?e\.?|b\.?tech|undergraduate|university|college|degree)\b", re.I)
DEGREE_FIELD = re.compile(r"\b(computer science|computer engineering|software engineering|engineering|cs|stem|technical|quantitative|"
                          r"related (field|discipline|area)|mathematics|data science|information technology)\b", re.I)
DEGREE_BEYOND = re.compile(r"\b(ph\.?d|doctora\w*|master'?s? degree (is )?required|ms required)\b", re.I)
NON_DEGREE = re.compile(r"\b(years?|experience (in|with)|proficien\w*|skills?|knowledge of|familiar\w*)\b", re.I)


def profile_degree_ok(text: str) -> bool:
    """A bachelor-level CS/engineering/technical degree requirement is met by the owner-approved profile (B.E. Computer Science
    and Engineering, 2025). PhD / completed-master requirements and requirements bundling skills or years are not."""
    t = text or ""
    core = re.sub(r"equivalent (practical |hands-on |work |professional )?experience( in)?", "", t, flags=re.I)
    if len(t) > 220 or not DEGREE_REQ.search(t) or not DEGREE_FIELD.search(t) or NON_DEGREE.search(core):
        return False
    if DEGREE_BEYOND.search(t) and not re.search(r"\b(bachelor|undergraduate|b\.?s|or equivalent)", t, re.I):
        return False
    return "degree" in t.lower() or bool(re.search(r"\b(bachelor|undergraduate|b\.?s\.?c?)\b", t, re.I))


def _bachelor_note() -> str:
    """From KB 00_PROFILE/RESUME_PRESENTATION.json (bachelor_degree_note); empty = never auto-satisfied."""
    try:
        from . import profile
        return profile.get()["bachelor_degree_note"]
    except Exception:
        return ""


def mandatory_gate(coverage: list, skills: list | None = None) -> dict:
    """Hard gate: every mandatory requirement is evaluated on its own. Unsupported => no automatic preparation.
    Soft-skill requirements are reported (owner sees them) but do not block, because no document claims them.
    A 'transferable' rating cannot stand for a single-path requirement naming a skill the KB records as not
    demonstrated (e.g. "Very strong Java programming skills"): it counts as unsupported."""
    for r in coverage:
        note = _bachelor_note()
        if note and r.get("mandatory") and r.get("layer_verdict") != "direct" and profile_degree_ok(r.get("text", "")):
            r["layer_verdict"] = "direct"
            r["gate_note"] = "candidate profile: " + note
        if r.get("mandatory") and r.get("layer_verdict") == "transferable":
            sk = names_undemonstrated_skill(r.get("text", ""), skills)
            if sk:
                r["layer_verdict"] = "not_supported"
                r["gate_note"] = f"names {sk}, which the KB records as not demonstrated"
    mand = [r for r in coverage if r.get("mandatory")]
    soft = [r for r in mand if r.get("layer_verdict") == "not_supported" and is_soft_skill(r["text"])]
    unsupported = [r for r in mand if r.get("layer_verdict") == "not_supported" and r not in soft]
    owner = [r for r in mand if r.get("layer_verdict") == "needs_owner" and not (r.get("qualifiers") or []) == []]
    transferable = [r for r in mand if r.get("layer_verdict") == "transferable"]
    return {"unsupported": [r["text"] for r in unsupported], "soft_skill_gaps": [r["text"] for r in soft],
            "owner_checks": [r["text"] for r in owner],
            "transferable": [r["text"] for r in transferable], "passed": not unsupported,
            "too_many_transferable": len(transferable) > max(1, len(mand) // 3)}

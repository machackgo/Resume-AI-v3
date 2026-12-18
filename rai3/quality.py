"""Stage 6: technical and recruiter quality gate.

Two independent layers; a package is QUALITY_VERIFIED only if BOTH pass:
  1. deterministic checks (cannot be argued with): KB resume validator 0 issues and 0 unsupported claims, page budget,
     the ATS gate (rai3/ats.py: the rendered PDF and DOCX are read back — single-column plain layout, name and contact
     at the top of the body, standard section headings in the same order in both files, no missing/corrupted/hidden text,
     consistent dates and degrees, every job-description skill the KB can verify printed and none it cannot),
     DOCX opens, letter/answers/outreach validator
     0 issues, character limits, cited company facts verified, letter not a near-copy of another letter, posting still
     ACTIVE, candidate identity consistent across documents.
  2. an independently prompted reviewer pass (separate Opus call; sees only outputs + evidence, not the generator's
     prompt or reasoning; instructed to find faults). Any `unsupported_claim`, `wrong_number` or `attribution` finding
     fails the gate.
This is automated verification, not human review: the candidate's own review in the Ready section is the final check.
"""
from __future__ import annotations

import json
import re
from pathlib import Path

from . import ats, kb_client, llm

GATE_VERSION = "gate-4.0-cv2"
BLOCKING = ("unsupported_claim", "wrong_number", "attribution", "privacy", "company_claim_unsupported", "professional_quality")
# Professional CV policy V2 (owner 2026-12-16): ATS and factual checks are not sufficient; the reviewer also judges whether the
# resume communicates real engineering ability. Any 'weak' criterion -> NOT_READY -> the gate fails (repair cap applies).
PRO_CRITERIA = ["professional_presentation", "job_relevance", "project_selection", "algorithmic_architectural_depth",
                "contribution_clarity", "achievement_quality", "quantitative_results", "conciseness", "readability",
                "skills_shown_in_context", "attribution_accuracy", "no_internal_audit_language", "competitiveness_for_role"]

REVIEW_SCHEMA = {
    "type": "object", "additionalProperties": False, "required": ["verdict", "issues", "strengths"],
    "properties": {
        "verdict": {"type": "string", "enum": ["PASS", "FAIL"]},
        "issues": {"type": "array", "items": {
            "type": "object", "additionalProperties": False, "required": ["document", "category", "quote", "problem", "fix"],
            "properties": {"document": {"type": "string"},
                           "category": {"type": "string", "enum": list(BLOCKING) + ["generic", "irrelevant", "readability",
                                                                                     "repetition", "missing_requirement", "other"]},
                           "quote": {"type": "string"}, "problem": {"type": "string"}, "fix": {"type": "string"}}}},
        "strengths": {"type": "array", "items": {"type": "string"}},
        "professional": {"type": "object", "additionalProperties": False, "required": ["verdict", "criteria", "summary"],
                         "properties": {"verdict": {"type": "string", "enum": ["READY", "NOT_READY"]},
                                        "criteria": {"type": "object", "additionalProperties": False, "required": PRO_CRITERIA,
                                                     "properties": {k: {"type": "string", "enum": ["strong", "adequate", "weak"]}
                                                                    for k in PRO_CRITERIA}},
                                        "summary": {"type": "string"}}},
    }}
REVIEW_SCHEMA["required"] = ["verdict", "issues", "strengths", "professional"]
# Owner calibration 2026-12-17: only these professional criteria can block; the rest are advisory (recorded, shown to the owner,
# never a reason for another regeneration round).
MATERIAL_CRITERIA = ("attribution_accuracy", "no_internal_audit_language", "job_relevance", "algorithmic_architectural_depth")


def adjudicated(posting_id: str) -> set:
    """Evidence-backed owner/maintainer adjudications (class E false positive or F stylistic) for one posting: signatures the
    gate no longer counts. File: <data>/adjudications.jsonl  {posting_id, signature, class, evidence, by, at}."""
    from . import config
    f = config.home() / "adjudications.jsonl"
    if not f.exists():
        return set()
    out = set()
    for line in f.read_text().splitlines():
        if line.strip():
            r = json.loads(line)
            if r.get("posting_id") == posting_id and r.get("class") in ("E", "F"):
                out.add(r["signature"])
    return out


def signature(i: dict) -> str:
    q = " ".join(str(i.get("quote") or i.get("problem") or "").lower().split())[:120]
    return f"{str(i.get('document', '')).lower().split(' ')[0]}|{i.get('category')}|{q}"


def _availability_exception() -> str:
    """Owner decision 2026-12-17: where the posting asks for availability, the resume prints the owner-confirmed line."""
    from . import config
    av = config.load().get("availability") or {}
    if not av.get("confirmed"):
        return ""
    return ("EXCEPTION (owner-confirmed 2026-12-17): the candidate personally confirmed and approved the statement '"
            + av.get("statement", "") + "' (any shortening of it, e.g. 'Available for full-time employment from Sep 2027, "
            "subject to work authorization') and the education line 'Expected graduation: Aug 2027 (coursework completes May "
            "2027)'. These lines are printed on purpose where the posting asks for availability; they are owner facts, not "
            "privacy, unsupported or repetition issues. Never report them.")


def review_prompt(posting, ex, ctx, research, docs: dict, extra: dict | None = None) -> str:
    extra = extra or {}
    return f"""You are an independent senior technical recruiter AND a skeptical hiring-manager reviewer. Another system wrote the
application package below. Your job is to find what is wrong with it, not to approve it.
{llm.GUARD}
Check every sentence of every document against <evidence> (the ONLY true facts about the candidate) and <company_facts>.
Report an issue for: any claim not supported by a specific evidence claim (unsupported_claim); any number that differs from the
evidence or drops its conditions (wrong_number); team work presented as individual, or AI-assisted/limited work overstated
(attribution); private/visa/personal data disclosed (privacy); statements about the company not in company_facts and not framed
as hypothesis (company_claim_unsupported); generic text that could be sent to any company (generic); content that does not address
this role (irrelevant); the same story reused across answers (repetition); a mandatory requirement the evidence supports but the
package ignores (missing_requirement). Also read the resume as a recruiter would: for each project it should be clear what
engineering problem was addressed, which technologies and algorithms were used, what the candidate's own contribution was, what
result was achieved (with its conditions) and why it matters for THIS role; report an unclear, robotic or keyword-stuffed passage
as readability, and a skill or keyword that the evidence does not support as unsupported_claim. Quote the exact offending text.
Label each issue's document precisely ("resume", "cover_letter", "answers (…)", "outreach (…)").
verdict = FAIL if there is ANY unsupported_claim, wrong_number, attribution, privacy or company_claim_unsupported issue, or if the
package is generic; otherwise PASS.

PROFESSIONAL RESUME REVIEW (owner policy V2 — a resume is not ready merely because it is factually supported and parses):
judge the RESUME as a hiring manager for this exact role and rate each criterion strong / adequate / weak:
professional_presentation, job_relevance, project_selection (the strongest verified projects for THIS role, not the same
three every time), algorithmic_architectural_depth (does it explain how the systems work: algorithms, architecture, pipeline,
optimisation), contribution_clarity (what the candidate personally designed/led/decided), achievement_quality (action +
problem + approach + result), quantitative_results (numbers used well, conditions concise), conciseness, readability,
skills_shown_in_context (key skills demonstrated inside bullets, skills section concise and role-specific),
attribution_accuracy (truthful ownership WITHOUT repetitive AI-tool boilerplate), no_internal_audit_language (no evidence
ids, run ids, audit/approval/gate wording, defensive disclaimers, "code written by AI coding agents", "... decisions mine"),
competitiveness_for_role. professional.verdict = NOT_READY if any criterion is weak, else READY (only attribution, audit
language, job relevance and technical depth block; the others are advisory for the candidate).
READ STATED SCOPE LITERALLY: a statement that names its own scope ("one look-ahead leakage path", "single run", "on one
synthetic candidate", "in simulation") is NOT an overclaim of a broader scope; report it only if the evidence contradicts the
stated scope itself. For every weak criterion add an
issue with category professional_quality, document "resume", the exact quote and a concrete fix. Do not invent ATS scores or
hiring probabilities. Do not require AI-tool disclosure on the resume unless this employer explicitly asks for it.
ATTRIBUTION UNDER CV POLICY V2 (supersedes the printed-disclosure part of any KB restriction that prescribes AI-development
provenance wording): a missing "built by AI coding agents /
under my direction" phrase is NOT an attribution issue. Where the project's ownership record says the candidate set the design
and direction and reviewed the work, the verbs designed, architected, specified, led, built, integrated, evaluated and
validated are accurate. DO report as attribution: a claim of personally writing/coding the implementation ("wrote", "coded",
"single-handedly", "from scratch"); a teammate's part presented as the candidate's; a discovery credited to the candidate
("identified", "discovered", "diagnosed", "found") when the evidence says an automated or agent review found it (fixing or
remediating it under the candidate's approval is fine); work called independent when it was a team's.
OWNER-ONLY FACTS: availability, start date, onboarding date, notice period, work authorization, visa/sponsorship, relocation
and location preferences are the candidate's own answers and are deliberately left out of generated documents. Never report
their absence (in any document) as an issue; the printed expected graduation date is the only date the documents state.
{_availability_exception()}

Role: {posting['company']} — {posting['title']} ({posting.get('country')})
Requirements: {json.dumps([(r['text'], r['mandatory']) for r in ex['requirements']][:20], ensure_ascii=False)}
<evidence>{json.dumps({'claims': ctx.get('claims', []), 'approved_bullets': ctx.get('approved_bullets', []), 'resume_bullets_printed': ctx.get('resume_bullets', []), 'projects': ctx.get('projects', []), 'restrictions': [r['rule'] for r in ctx.get('restrictions', [])][:40]}, ensure_ascii=False)}</evidence>
Note: {('the resume was SYNTHESISED from the technical records in <project_records> and the claims in <evidence>; each printed bullet and the claim_ids it relies on are listed in resume_bullets_printed. Check every bullet against its cited claims and that project record: numbers only from the cited claims, material conditions kept (dev-only, synthetic, paper trading, simulation, team result), no hand-written-code claim (the code was largely produced with AI coding tools under the candidate design and direction, so verbs like wrote/coded/single-handedly are attribution errors; designed/architected/led/built/integrated/evaluated are fine), team work said to be team work.' if extra.get('cv_policy') == 'cv-v2' else 'resume bullets come from a curated, KB-approved bullet bank; still check each printed bullet against its claim_ids.')}
<project_records>{json.dumps(extra.get('project_records') or {}, ensure_ascii=False)}</project_records>
{('<review_rubric>' + extra.get('review_rubric', '') + '</review_rubric> (Apply the three perspectives of this rubric inside the PROFESSIONAL RESUME REVIEW below; map them onto the professional criteria; never output ATS scores or hiring probabilities.)') if extra.get('review_rubric') else ''}
<company_facts>{json.dumps([f for f in research.get('facts', []) if f.get('verified')], ensure_ascii=False)}</company_facts>
<resume_provenance>{json.dumps(extra.get('resume_provenance'), ensure_ascii=False)}</resume_provenance>
(The resume is rendered by the knowledge base's deterministic builder: project titles, dates, context lines, links and skill
lines come from resume_provenance; bullets from approved bullet variants linked to claims. Check them against that data.)
<contacts_evidence>{json.dumps(extra.get('contacts'), ensure_ascii=False)}</contacts_evidence>
(Statements about an outreach recipient are supported only by that recipient's verified evidence quote.)
{llm.untrusted('job_posting', extra.get('jd_text', ''), 8000)}
<package>{json.dumps(docs, ensure_ascii=False)}</package>"""


def deterministic(posting, resume_audit: dict, letter: dict | None, answers: list, drafts: list, docx_paths: list,
                  letter_similarity: float, header: dict) -> list:
    issues = []
    v = resume_audit.get("validation", {})
    if v.get("issues"):
        issues.append({"document": "resume", "category": "unsupported_claim", "problem": f"KB validator: {v['issues'][:5]}"})
    if v.get("unsupported_claims"):
        issues.append({"document": "resume", "category": "unsupported_claim", "problem": f"{v['unsupported_claims']} unsupported claims"})
    ats = resume_audit.get("ats", {})
    if ats.get("pages", 99) > resume_audit.get("max_pages", 1):
        issues.append({"document": "resume", "category": "readability", "problem": f"{ats.get('pages')} pages > budget"})
    for k in ("name_extracted", "email_extracted", "standard_headings_extracted"):
        if not ats.get(k):
            issues.append({"document": "resume", "category": "other", "problem": f"ATS extraction failed: {k}"})
    if ats.get("selectable_text_chars", 0) < 1500:
        issues.append({"document": "resume", "category": "other", "problem": "too little selectable text (ATS)"})
    for p in docx_paths:
        try:
            import docx
            docx.Document(p)
        except Exception as e:
            issues.append({"document": Path(p).name, "category": "other", "problem": f"DOCX does not open: {e}"})
    if letter:
        if not letter["validation"]["ok"]:
            issues.append({"document": "cover_letter", "category": "unsupported_claim", "problem": f"validator: {letter['validation']['issues']}"})
        issues += [{"document": "cover_letter", "category": "company_claim_unsupported", "problem": x} for x in letter.get("citation_issues", [])]
        if letter.get("pages", 1) > 1:
            issues.append({"document": "cover_letter", "category": "readability", "problem": f"{letter['pages']} pages"})
        wc = len(" ".join(letter["paragraphs"]).split())
        if not 180 <= wc <= 480:
            issues.append({"document": "cover_letter", "category": "readability", "problem": f"{wc} words"})
        if letter_similarity >= 0.5:
            issues.append({"document": "cover_letter", "category": "generic", "problem": f"{letter_similarity:.2f} shingle overlap with another letter"})
        if header.get("name") and header["name"] not in letter.get("text", header["name"]):
            issues.append({"document": "cover_letter", "category": "other", "problem": "candidate name missing/inconsistent"})
    projects = [a.get("primary_project_id") for a in answers if a.get("generated")]
    if len(projects) >= 4 and len(set(projects)) < 3:
        issues.append({"document": "answers", "category": "repetition", "problem": f"only {len(set(projects))} distinct projects across {len(projects)} answers"})
    for a in answers:
        if not a.get("generated"):
            continue
        if not a["validation"]["ok"]:
            issues.append({"document": f"answer:{a['key']}", "category": "unsupported_claim", "problem": f"validator: {a['validation']['issues']}"})
        if a.get("char_limit") and len(a["answer"]) > a["char_limit"]:
            issues.append({"document": f"answer:{a['key']}", "category": "readability", "problem": f"{len(a['answer'])} > {a['char_limit']} chars"})
    for d in drafts:
        if not d["validation"]["ok"]:
            issues.append({"document": f"outreach:{d['kind']}", "category": "unsupported_claim", "problem": f"validator: {d['validation']['issues']}"})
        if d["char_count"] > d["char_limit"]:
            issues.append({"document": f"outreach:{d['kind']}", "category": "readability", "problem": f"{d['char_count']} > {d['char_limit']} chars"})
    if posting.get("availability") != "ACTIVE":
        issues.append({"document": "posting", "category": "other", "problem": f"posting availability {posting.get('availability')}"})
    return issues


def ats_validation(resume_audit: dict, resume_doc: dict, jd: dict, header: dict) -> dict:
    """ATS gate on the files the candidate would upload. A validator crash is itself a blocking finding (never a pass)."""
    from . import config
    # Heading wording and hyphen wrapping are enforced for resumes from the current builder; a resume an earlier builder
    # rendered (in flight at the switch) gets those two as notes. Everything else is enforced for every resume.
    current = str(resume_doc.get("generator") or "").endswith("@" + config.load()["kb_runtime_commit"])
    try:
        return ats.validate(resume_audit, resume_doc["path_pdf"], resume_doc["path_docx"], jd, config.kb_data_dir(), header,
                            strict_headings=current)
    except Exception as e:                                # noqa: BLE001 - any failure to read the files back must block
        return {"version": ats.VERSION, "ok": False, "notes": [],
                "issues": [{"document": "resume", "category": "other", "problem": f"ATS: validation could not run ({type(e).__name__}: {e})"}]}


def boilerplate(resume_text: str, letter: dict | None, answers: list, jd_text: str = "") -> list:
    """CV policy V2: routine AI-coding-tool boilerplate and internal provenance never reach a recruiter-facing document
    (AI-tool wording is allowed where the employer explicitly asks about building with AI tools)."""
    from . import cv
    ok = cv.employer_asks_ai_tools(jd_text)
    out = [{"document": "resume", "category": "professional_quality", "problem": f"CV policy V2: {h}"}
           for h in cv.boilerplate_hits(resume_text, ok)]
    if letter:
        out += [{"document": "cover_letter", "category": "professional_quality", "problem": f"CV policy V2: {h}"}
                for h in cv.boilerplate_hits("\n".join(letter.get("paragraphs") or []), ok)]
    for a in answers or []:
        if a.get("generated"):
            out += [{"document": f"answer:{a['key']}", "category": "professional_quality", "problem": f"CV policy V2: {h}"}
                    for h in cv.boilerplate_hits(a.get("answer") or "", ok)]
    return out


def context_lines_rendered(resume_audit: dict, resume_text: str, kb_dir) -> list:
    """KB contract obligation for KB-built resumes: every printed project shows its context line. A CV-V2 resume writes its
    own context lines (team/role facts verified in rai3/cv.py; AI-tool boilerplate removed by owner policy)."""
    import re as _re
    if resume_audit.get("cv_policy") == "cv-v2":
        return []
    disp = json.loads((Path(kb_dir) / "17_RESUME_TEMPLATES" / "project_display.json").read_text())
    norm = lambda t: _re.sub(r"[^a-z0-9]+", " ", (t or "").lower()).strip()
    txt = norm(resume_text)
    out = []
    for pr in resume_audit.get("projects", []):
        ctxl = (disp.get(pr["project_id"]) or {}).get("context")
        if ctxl and norm(ctxl)[:60] not in txt:
            out.append({"document": "resume", "category": "attribution",
                        "problem": f"project context line not rendered for {pr['project_id']}: {ctxl[:120]}"})
    return out


def independent_review(con, posting, ex, ctx, research, docs, worker_id, runner=None, extra=None) -> dict:
    from . import config
    return llm.run(con, review_prompt(posting, ex, ctx, research, docs, extra), REVIEW_SCHEMA, worker_id=worker_id,
                   country=posting["country_code"], task_kind="quality_review", posting_id=posting["posting_id"],
                   model=config.load()["reviewer_model"], runner=runner)


def gate(det_issues: list, review: dict, posting_id: str | None = None) -> tuple[str, list]:
    """Application documents must be clean. Outreach findings never block the application: those drafts are withheld.
    Calibration (owner 2026-12-17): a reviewer's professional_quality finding and a NOT_READY verdict block only through the
    MATERIAL criteria; adjudicated false positives / stylistic findings for this posting do not count."""
    app = lambda i: not str(i.get("document", "")).lower().startswith("outreach")
    adj = adjudicated(posting_id) if posting_id else set()
    rev = [i for i in review.get("issues", []) if signature(i) not in adj]
    for i in review.get("issues", []):
        if signature(i) in adj:
            i["adjudicated"] = True
    crit = (review.get("professional") or {}).get("criteria") or {}
    material_weak = [k for k in MATERIAL_CRITERIA if crit.get(k) == "weak"]
    review["material_weak"] = material_weak
    rev_block = [i for i in rev if i["category"] in BLOCKING and i["category"] != "professional_quality" and app(i)]
    blocking = [i for i in det_issues if app(i) and i["category"] in BLOCKING + ("readability", "other", "generic", "repetition")] + rev_block
    app_review_fail = any(app(i) and i["category"] in BLOCKING + ("generic",) and i["category"] != "professional_quality" for i in rev) or \
        bool(material_weak)
    verdict = "PASS" if not blocking and not app_review_fail else "FAIL"
    return verdict, det_issues + review.get("issues", [])

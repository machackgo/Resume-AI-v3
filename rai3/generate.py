"""Evidence-grounded generation (Stages 3–8): company research, resume, cover letter, application answers,
professional research and outreach drafts.

Division of labour ("the model selects and phrases; deterministic code owns the facts"):
  * Resume facts come only from the KB's approved bullet variants (career_kb.build_resume); Opus is not asked to write
    resume bullets at all. The KB validator must report 0 issues and fit.verdict must not be not_eligible.
  * Cover letters, answers and outreach are written by Opus from (a) this job's retrieved evidence package and
    (b) company statements whose quoted source text was re-fetched and found on the cited public page. Every text is then
    checked by the KB service's validator (never-claims, scoped restrictions, numbers traced to this job's claims).
  * Company statements that could not be verified are dropped; hypotheses must be framed as hypotheses.
Nothing is sent: outreach is stored as DRAFT for the candidate.
"""
from __future__ import annotations

import html
import json
import re
from pathlib import Path

from . import config, db, dedup, kb_client, llm, net

GEN_VERSION = "gen-3.1-cv2"
RESEARCH_TTL_DAYS = 14


def _norm(t: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"[^a-z0-9 ]", " ", (t or "").lower())).strip()


def quote_on_page(quote: str, url: str, audit=None) -> bool:
    """True only if the quote (normalised, >= 6 words) appears on the public page. LinkedIn is not fetched (login wall)."""
    if not quote or len(quote.split()) < 6 or not url or "linkedin.com" in url:
        return False
    try:
        st, body = net.fetch(url, ttl_s=86400, accept="text/html,application/xhtml+xml", audit=audit)
    except net.FetchError:
        return False
    if st != 200:
        return False
    text = _norm(html.unescape(re.sub(r"<[^>]+>", " ", body)))
    q = _norm(quote)
    if q in text:
        return True
    w = q.split()                              # tolerate small edits: any 8-word window of the quote present
    return any(" ".join(w[i:i + 8]) in text for i in range(0, max(1, len(w) - 7)))


# ------------------------------------------------------------------------------------------ company research
RESEARCH_SCHEMA = {
    "type": "object", "additionalProperties": False,
    "required": ["summary", "facts", "hypotheses"],
    "properties": {
        "summary": {"type": "string"},
        "facts": {"type": "array", "maxItems": 12, "items": {
            "type": "object", "additionalProperties": False, "required": ["statement", "kind", "source_url", "quote"],
            "properties": {"statement": {"type": "string"},
                           "kind": {"type": "string", "enum": ["product", "technical_direction", "engineering_blog", "research",
                                                               "open_source", "mission", "team", "announcement"]},
                           "source_url": {"type": "string"}, "quote": {"type": "string"}}}},
        "hypotheses": {"type": "array", "maxItems": 5, "items": {"type": "string"}},
    }}


def research_prompt(company: str, title: str, jd_excerpt: str) -> str:
    return f"""Research the company {company!r} for a candidate preparing an application to the role {title!r}.
{llm.GUARD}
Use WebSearch and WebFetch on PUBLIC pages only (company site, engineering blog, docs, GitHub, papers, press releases).
Do not use or fetch LinkedIn. Do not look for anyone's private information.

Return:
- summary: 2-3 sentences on what the company builds, from sources.
- facts: up to 10 statements relevant to this role's engineering work (products, technical directions, engineering blog
  posts, research, open source, documented technical challenges). For EACH: the exact public source_url and a VERBATIM
  quote of 8-40 words copied from that page that supports the statement, and `published` = the page's date (YYYY-MM or
  "unknown"). Prefer the employer's own pages; label third-party sources in the statement ("according to a 2024 ByteByteGo
  article"). Facts without a verbatim quote will be discarded.
- hypotheses: up to 4 reasonable, explicitly hypothetical ideas about where an engineer with LLM training/evaluation,
  full-stack AI product and cloud deployment experience might contribute. Phrase each as a hypothesis ("may", "could").
Never claim knowledge of confidential or internal problems.

Role context:
{llm.untrusted('job_description_excerpt', jd_excerpt, 4000)}"""


def company_research(con, posting: dict, jd_text: str, worker_id: str, runner=None) -> dict:
    # keyed per posting: research framed by one team's role must not leak into another role at the same company
    cn = f"{posting['company_norm']}#{posting['posting_id']}"
    row = con.execute("SELECT * FROM company_research WHERE company_norm=? AND expires_at > ? ORDER BY id DESC LIMIT 1",
                      (cn, db.now())).fetchone()
    if row:
        return json.loads(Path(row["research_path"]).read_text())
    out = llm.run(con, research_prompt(posting["company"], posting["title"], jd_text), RESEARCH_SCHEMA, worker_id=worker_id,
                  country=posting["country_code"], task_kind="research_company", posting_id=posting["posting_id"],
                  tools=["WebSearch", "WebFetch"], runner=runner)
    audit = lambda a, t, d: _audit(con, worker_id, a, t, d)
    facts = []
    for i, f in enumerate(out.get("facts", [])):
        f["id"] = f"F{i + 1}"
        f["verified"] = quote_on_page(f.get("quote", ""), f.get("source_url", ""), audit)
        facts.append(f)
    res = {"company": posting["company"], "summary": out.get("summary", ""), "facts": facts,
           "hypotheses": out.get("hypotheses", []), "researched_at": db.now(),
           "verified_count": sum(f["verified"] for f in facts), "method": "claude WebSearch/WebFetch + quote re-fetch"}
    d = config.artifacts() / "company" / re.sub(r"[^a-z0-9]+", "-", cn)
    d.mkdir(parents=True, exist_ok=True)
    p = d / f"research_{db.now().replace(':', '')}.json"
    p.write_text(json.dumps(res, indent=1, ensure_ascii=False))
    with db.tx(con):
        con.execute("INSERT INTO company_research(company_norm, research_path, sources_verified, sources_total, created_at, expires_at)"
                    " VALUES (?,?,?,?,?,?)", (cn, str(p), res["verified_count"], len(facts), db.now(),
                                              db.iso(db.ts(db.now()) + RESEARCH_TTL_DAYS * 86400)))
    return res


def _audit(con, actor, action, target, detail):
    with db.tx(con):
        db.audit(con, actor, action, target, detail)


def usable_facts(research: dict) -> list:
    return [{"id": f["id"], "statement": f["statement"], "kind": f["kind"], "source_url": f["source_url"],
             "published": f.get("published", "unknown")}
            for f in research.get("facts", []) if f.get("verified")]


# ------------------------------------------------------------------------------------------ evidence digest for prompts
def evidence_digest(ctx: dict) -> dict:
    """The only candidate facts a generation prompt sees: this job's retrieved resume-layer claims + approved bullets."""
    return {"requirements": [{k: r.get(k) for k in ("requirement_id", "text", "mandatory", "support", "supporting_claim_ids")}
                             for r in ctx.get("requirements", [])],
            "claims": ctx.get("claims", []), "projects": ctx.get("projects", []),
            "approved_bullets": ctx.get("approved_bullets", []),
            "restrictions": [r["rule"] for r in ctx.get("restrictions", [])][:40],
            "unsupported_requirements": ctx.get("unsupported_requirements", []),
            "resume_bullets_printed": ctx.get("resume_bullets", [])}


WRITING_RULES = """Writing rules (hard):
- Use ONLY the candidate facts in <evidence>. Every number must appear in a claim. Keep each claim's limitations and
  conditions (e.g. "dev set", "pilot", "team project"). Say "team" or "with teammates" for team contributions.
- Never state or imply: professional employment that is not listed, founder/CEO roles, a completed master's degree, a PhD,
  years of professional experience, Kubernetes/Terraform/Ansible/IaC, Java, CUDA kernel programming, RLHF/GRPO, internships,
  GPA, visa/sponsorship/work-authorization status, willingness or plans to relocate or be based somewhere, a start date or
  availability (these are the owner's own answers; if a reviewer asks for them, leave them out). Do not use the words "founder", "co-founder" or "CEO" at all
  (a knowledge-base rule; address a startup founder by name and role-neutral wording). If the job asks for something not in the evidence, either omit it or
  state the gap honestly ("I have not yet used X in production").
- Company statements: only the verified facts in <company_facts>; put their ids ONLY in company_fact_ids, never in the
  text (no "[F1]" markers in anything a reader sees). A fact published more than 12 months ago, or of unknown date, must be
  stated with its date/source ("in a 2024 interview, …"), never as the current state. Anything else about the company must be
  framed as a hypothesis ("I expect...", "it may be that...") and must not claim insider knowledge.
- Stay consistent with resume_bullets_printed (same facts, same numbers, same conditions); do not repeat them verbatim.
- Ownership (Professional CV policy V2, owner 2026-12-16): team work is said to be team work ("in a team project",
  "with my teammates"). Describe the candidate's actual role — designed, architected, led, specified, integrated, debugged,
  evaluated, validated — and never claim personally hand-written code ("wrote", "coded", "single-handedly", "from scratch").
  Do NOT add routine AI-coding-tool boilerplate ("code written by AI coding agents", "directed AI agents to build",
  "with AI coding assistants under my direction", "... decisions mine", "AI-session review"); mention AI-assisted
  development only if the employer explicitly asks about AI use. Never print evidence ids, run ids or audit wording.
- Use different stories across documents; do not tell the same project story more than twice in one package.
- First person throughout ("I", "my", "our team"); never "the candidate".
- Address this role's MANDATORY requirements first; leave out facts that do not bear on this role (e.g. hosting cost for a
  front-end role) even if they are true.
- Specific, technical and plain. No clichés ("passionate", "excited to apply", "perfect fit", "fast-paced", "cutting-edge").
"""


LESSONS: list = []          # validated generation rules from Reflection, set per task by stages (shared across countries)


def writing_rules() -> str:
    if not LESSONS:
        return WRITING_RULES
    return WRITING_RULES + "Lessons validated by previous quality reviews (follow them):\n" + "\n".join(f"- {x}" for x in LESSONS) + "\n"


# ------------------------------------------------------------------------------------------ resume (deterministic, KB)
def generate_resume(con, posting: dict, jd: dict, template: str, out_dir: Path) -> dict:
    out_dir.mkdir(parents=True, exist_ok=True)
    a = kb_client.resume(jd, template, str(out_dir))
    return a


# ------------------------------------------------------------------------------------------ cover letter
LETTER_SCHEMA = {
    "type": "object", "additionalProperties": False, "required": ["paragraphs", "company_fact_ids", "claim_ids", "hypotheses"],
    "properties": {"paragraphs": {"type": "array", "minItems": 3, "maxItems": 5, "items": {"type": "string"}},
                   "company_fact_ids": {"type": "array", "items": {"type": "string"}},
                   "claim_ids": {"type": "array", "items": {"type": "string"}},
                   "hypotheses": {"type": "array", "items": {"type": "string"}}}}


def letter_prompt(posting, ex, ctx, research, feedback=None, plan=None):
    return f"""Write a one-page cover letter (250-380 words, 3-5 paragraphs, no header/signature — those are added by code)
for {posting['company']} — {posting['title']} ({posting.get('country')}).
{llm.GUARD}
{writing_rules()}
Structure: (1) the specific role and what about the team's documented work it connects to (cite verified facts);
(2)-(3) two engineering problems the candidate actually solved that transfer to this role: problem, approach, constraints,
how it was verified, result with its context; (4) a concrete, modest statement of how this could contribute (hypothesis
framing where needed) and a short close. Do not repeat the resume line by line.
Paragraphs (2)-(3) must use the two ASSIGNED stories in <story_plan> (claims whitelist + how_to_attribute for each);
do not add facts from other projects and do not invent causes, dates or practices the claims do not state.
<story_plan>{json.dumps((plan or {}).get('letter'), ensure_ascii=False)}</story_plan>
Return the claim_ids you relied on and the company_fact_ids you cited.
{('Reviewer feedback on the previous draft (fix all of it): ' + json.dumps(feedback)) if feedback else ''}
<evidence>{json.dumps(evidence_digest(ctx), ensure_ascii=False)}</evidence>
<company_facts>{json.dumps(usable_facts(research), ensure_ascii=False)}</company_facts>
<company_summary>{research.get('summary', '')}</company_summary>
Role requirements (from the posting): {json.dumps([r['text'] for r in ex['requirements']][:20], ensure_ascii=False)}"""


def check_company_citations(out: dict, research: dict) -> list:
    ok = {f["id"] for f in research.get("facts", []) if f.get("verified")}
    bad = [i for i in out.get("company_fact_ids", []) if i not in ok]
    return [f"cites unverified/unknown company fact {i}" for i in bad]


# ------------------------------------------------------------------------------------------ answers
# Core answers prepared for every package; posting- and form-specific questions are added on top. The rest of the
# brief's question list (LLM / cloud / system design / proudest project / contribution) is generated only when the
# employer actually asks it (posting text or form inventory), which avoids telling the same stories nine times.
COMMON_QUESTIONS = [
    ("why_company", "Why do you want to join {company}?", 1200),
    ("why_qualified", "Why are you qualified for this role?", 1500),
    ("hard_challenge", "Tell us about a difficult engineering challenge you solved.", 1500),
]
OPTIONAL_QUESTIONS = {
    "llm_experience": "Describe your experience with large language models.",
    "cloud_experience": "Explain your experience with cloud infrastructure.",
    "system_design": "Describe a system you designed.",
    "proudest_project": "What project are you most proud of?",
    "contribution": "How would your experience contribute to our team?",
    "technical_experience": "Describe your technical experience relevant to this role.",
}
ANSWERS_SCHEMA = {
    "type": "object", "additionalProperties": False, "required": ["answers"],
    "properties": {"answers": {"type": "array", "items": {
        "type": "object", "additionalProperties": False,
        "required": ["key", "question", "answer", "primary_project_id", "claim_ids", "company_fact_ids"],
        "properties": {"key": {"type": "string"}, "question": {"type": "string"}, "answer": {"type": "string"},
                       "primary_project_id": {"type": "string"}, "claim_ids": {"type": "array", "items": {"type": "string"}},
                       "company_fact_ids": {"type": "array", "items": {"type": "string"}}}}}}}

SENSITIVE_Q = re.compile(r"\b(preferred (first )?name|name pronunciation|pronounc\w*|nickname|transgender|lgbt\w*|gender identity|religio\w*|marital|pregnan\w*|national origin|union member\w*|family status|current \W*(?:or most recent\W*)?(?:company|employer|title)|most recent (?:company|employer|title)|current company|employer name|job title|school|university|college|degree|gpa|graduation|years of experience|notice|visa status|authori[sz]\w*|sponsor\w*|visa|citizen\w*|right to work|work permit|salary|compensation|"
                         r"pay expectations?|disab\w*|veteran|gender|race|ethnic\w*|hispanic|sexual|pronouns?|age|date of birth|"
                         r"criminal|convict\w*|background check|declar\w*|certify|attest|signature|relocat\w*|notice period|"
                         r"start date|earliest|clearance|legal name|address|phone|referr\w*|how did you hear|"
                         r"previously (worked|applied)|non-compete)\b", re.I)


OWNERSHIP_PHRASE = {
    "individual_implementation": "first person is accurate (\"I built…\")",
    "ai_assisted_under_direction": "state the candidate's real engineering role (\"I designed / specified / integrated / "
                                   "debugged / evaluated…\"); do not name AI tools or agents as authors (owner CV policy V2); "
                                   "never \"I wrote\", \"I coded\" or \"single-handedly\"",
    "team_implementation": "team work: \"in a team project, our team…\"; only use \"I\" for a part the claim attributes to the candidate",
    "led_or_supervised": "\"I led…\" / \"I supervised…\"",
}


def plan_stories(ctx: dict, keys: list, letter_slots: int = 2, max_uses: int = 1) -> dict:
    """Deterministic story plan: each document slot gets a primary project and a whitelist of claims (with ownership
    phrasing). Projects are ranked by how many of this job's requirements they support; no project is used more than
    `max_uses` times across the letter and the answers."""
    # stories come from engineering work: coursework-exposure claims (course lists) are never a story
    claims = {c["claim_id"]: c for c in ctx.get("claims", []) if (c.get("claim_category") or "") != "coursework_exposure"}
    score: dict = {}
    for r in ctx.get("requirements", []):
        w = (1.0 if r.get("mandatory") else 0.25) * (1.5 if r.get("support") == "directly_demonstrated" else 1.0)
        for rank, cid in enumerate(r.get("supporting_claim_ids") or []):
            if cid in claims:
                score[claims[cid]["project_id"]] = score.get(claims[cid]["project_id"], 0) + w / (1 + rank)
    for c in claims.values():
        score.setdefault(c["project_id"], 0.1)
    ranked = sorted(score, key=lambda p: -score[p])
    top = score[ranked[0]] if ranked else 0
    relevant = [p for p in ranked if score[p] >= 0.25 * top] or ranked[:1]
    uses = {p: 0 for p in ranked}

    def pack(p, part=0):
        cs = [c for c in claims.values() if c["project_id"] == p]
        sup = {cid: (1.0 if r.get("mandatory") else 0.25) for r in ctx.get("requirements", [])
               for cid in (r.get("supporting_claim_ids") or [])}
        cs.sort(key=lambda c: (-sup.get(c["claim_id"], 0), c.get("metric_value") is None, len(c.get("claim_text") or "")))
        chunk = cs[part * 3: part * 3 + 4] or cs[:4]          # a reused project tells a different part of its story
        return {"project_id": p, "story_part": part, "claims": [
            {k: c.get(k) for k in ("claim_id", "claim_text", "result", "metric_name", "metric_value", "denominator",
                                   "evaluation_conditions", "limitations", "contribution_type")}
            | {"required_conditions": [r["rule"] for r in ctx.get("restrictions", [])
                                       if c["claim_id"] in (r.get("applies_to") or []) and r.get("kind") in
                                       ("metric_condition_required", "context_required", "team_attribution_required")][:3]}
            | {"how_to_attribute": OWNERSHIP_PHRASE.get(c.get("contribution_type"), "state ownership precisely")} for c in chunk]}

    def take():
        p = min(relevant, key=lambda x: (uses[x], relevant.index(x)))   # least-used relevant project, strongest first
        part = uses[p]
        uses[p] += 1
        return pack(p, part)

    n_letter = letter_slots if len(relevant) >= letter_slots + len(keys) else min(1, letter_slots)
    plan = {"letter": [take() for _ in range(n_letter)] if ranked else []}
    for k in keys:
        plan[k] = take() if ranked else {"project_id": None, "claims": []}
    return plan


FACT_MARK = re.compile(r"\s*\[(?:F\d+(?:\s*,\s*F\d+)*)\]")


def strip_marks(text: str) -> str:
    return FACT_MARK.sub("", text or "")


def trim_to_limit(text: str, limit: int) -> str:
    """Deterministic fit to a character limit: cut at the last sentence end that fits (removing text adds no claims)."""
    if len(text) <= limit:
        return text
    cut = text[:limit]
    m = max(cut.rfind(". "), cut.rfind(".\n"), cut.rfind("! "), cut.rfind("? "))
    return cut[: m + 1].rstrip() if m > limit * 0.6 else cut[: cut.rfind(" ")].rstrip() + "…"


PLACEHOLDER = re.compile(r"\[[^\]]{1,40}\]|\{[^}]{1,40}\}|<[A-Za-z ]{1,30}>|\bYOUR NAME\b|\bNAME HERE\b", re.I)


def sign_off(text: str, kind: str) -> str:
    """Outreach drafts end with the candidate's first name (from the profile header), never a placeholder."""
    if kind == "linkedin_connection_note":
        return text
    first = (candidate_header().get("name") or "").split()[0] if candidate_header().get("name") else ""
    t = re.sub(r"\[(?:your|my) (?:full |first )?name\]|<(?:your|my) name>|\{(?:your|my)_?name\}", first, text, flags=re.I).rstrip()
    if first and not t.endswith(first):
        closing = re.search(r"(best( regards)?|regards|thanks( again)?|thank you|sincerely|cheers|warm regards)[,.!]?\s*$", t, re.I)
        t = t + ("\n" if closing else "\n\nBest,\n") + first
    return t


def answers_prompt(posting, questions, ctx, research, feedback=None, plan=None):
    qs = [{"key": k, "question": q, "char_limit": lim} for k, q, lim in questions]
    return f"""Write application-question answers for {posting['company']} — {posting['title']}.
{llm.GUARD}
{writing_rules()}
For technical questions communicate: problem, objective, approach/architecture, algorithms, constraints, implementation,
validation, results (with conditions), lessons learned — as fits the length. Stay under each char_limit (count characters).
Each answer has an ASSIGNED story (project + claim whitelist) in <story_plan>. Build the answer from those claims only
(numbers, results, conditions) and follow each claim's how_to_attribute. Every required_conditions entry of a claim you
use MUST be stated in the same sentence or the next one. You may name skills from <evidence> in general
terms but must not add facts from other projects. Never invent causes, motivations, dates or team practices that the
claims do not state. Report primary_project_id = the assigned project and claim_ids ⊆ its whitelist.
<story_plan>{json.dumps({q[0]: (plan or {}).get(q[0]) for q in questions}, ensure_ascii=False)}</story_plan>
{('Reviewer feedback to fix: ' + json.dumps(feedback)) if feedback else ''}
Questions: {json.dumps(qs, ensure_ascii=False)}
<evidence>{json.dumps(evidence_digest(ctx), ensure_ascii=False)}</evidence>
<company_facts>{json.dumps(usable_facts(research), ensure_ascii=False)}</company_facts>"""


def answer_questions(posting, ex) -> tuple[list, list]:
    """Split into (generated questions, candidate-only questions). Personal/legal/eligibility questions are never generated."""
    gen, personal = [], []
    for k, q, lim in COMMON_QUESTIONS:
        gen.append((k, q.format(company=posting["company"]), lim))
    asked = " ".join(ex.get("application_questions", [])).lower()
    for k, q in OPTIONAL_QUESTIONS.items():
        if any(w in asked for w in k.split("_")[:1]):
            gen.append((k, q, 1500))
    for i, q in enumerate(ex.get("application_questions", [])[:8]):
        if SENSITIVE_Q.search(q):
            personal.append((f"posting_q{i + 1}", q))
        else:
            gen.append((f"posting_q{i + 1}", q, 1500))
    return gen, personal


# ------------------------------------------------------------------------------------------ professionals + outreach
CONTACTS_SCHEMA = {
    "type": "object", "additionalProperties": False, "required": ["contacts"],
    "properties": {"contacts": {"type": "array", "maxItems": 5, "items": {
        "type": "object", "additionalProperties": False,
        "required": ["name", "public_role", "recipient_kind", "team", "profile_url", "evidence_url", "evidence_quote", "relevance"],
        "properties": {"name": {"type": "string"}, "public_role": {"type": "string"},
                       "recipient_kind": {"type": "string", "enum": ["technical_recruiter", "engineering_manager", "researcher",
                                                                     "senior_engineer", "founder_ceo"]},
                       "team": {"type": "string"}, "profile_url": {"type": "string"}, "evidence_url": {"type": "string"},
                       "evidence_quote": {"type": "string"}, "relevance": {"type": "string"}}}}}}


def contacts_prompt(posting, ex, company_size_hint=""):
    return f"""Find up to 4 PUBLICLY documented professionals genuinely relevant to the role {posting['title']!r} at {posting['company']!r}.
{llm.GUARD}
Priority: the technical recruiter for this area, the engineering manager / team lead of the relevant team, researchers or senior
engineers who publicly work on this role's technical area (papers, engineering blog posts, talks, open-source repos).
Founder/CEO only for small companies/startups. Use WebSearch/WebFetch on public pages; do NOT fetch LinkedIn pages
(you may return a LinkedIn profile URL that appeared in search results as profile_url, but the evidence must come from a
non-LinkedIn public page). No emails, phone numbers, home locations or personal information.
For each person: evidence_url = a public page tying the person to the company AND the technical area; evidence_quote = a
VERBATIM 8-40 word excerpt from that page that contains the person's name. team = the team ONLY if that page states it, else "".
relevance = one sentence on why this person relates to the role. If you cannot find anyone with such evidence, return [].
Role requirements: {json.dumps([r['text'] for r in ex['requirements']][:12], ensure_ascii=False)}"""


OUTREACH_SCHEMA = {
    "type": "object", "additionalProperties": False, "required": ["drafts"],
    "properties": {"drafts": {"type": "array", "items": {
        "type": "object", "additionalProperties": False, "required": ["kind", "text", "claim_ids"],
        "properties": {"kind": {"type": "string", "enum": ["linkedin_connection_note", "linkedin_message", "recruiter_introduction",
                                                           "engineering_manager_introduction", "follow_up"]},
                       "text": {"type": "string"}, "claim_ids": {"type": "array", "items": {"type": "string"}}}}}}}
OUTREACH_LIMITS = {"linkedin_connection_note": 300, "linkedin_message": 1500, "recruiter_introduction": 1300,
                   "engineering_manager_introduction": 1300, "follow_up": 700}


def outreach_prompt(posting, contact, kinds, ctx, research, feedback=None):
    return f"""Draft professional outreach (the candidate will review and send it personally; nothing is sent automatically)
to {contact['name']} ({contact['public_role']}) about {posting['company']} — {posting['title']}.
{llm.GUARD}
{writing_rules()}
Each message must connect: (1) the publicly documented role or company technical direction (verified facts only),
(2) a relevant engineering problem, (3) the candidate's verified experience solving a similar or transferable problem,
(4) the approach used, (5) a modest potential contribution, (6) a short respectful request for consideration or a brief
conversation. Do not imply prior contact, insider knowledge or employment. No flattery, no "please give me a job".
Why this person is relevant: {contact.get('relevance', '')}
Their verified public evidence (the ONLY thing you may say about them): {contact.get('evidence_quote', '')!r} ({contact.get('evidence_url', '')})
Do not attribute writing, opinions or projects to them beyond that quote; do not name technologies of the company that are
not in the posting or the verified company facts.
Use ONE concrete fact per message and vary it across the messages (do not repeat the same story in every draft); state
results with their conditions (date/run/environment) exactly as in the claim.
Kinds and HARD character limits: {json.dumps({k: OUTREACH_LIMITS[k] for k in kinds})}
{('Reviewer feedback to fix: ' + json.dumps(feedback)) if feedback else ''}
<evidence>{json.dumps(evidence_digest(ctx), ensure_ascii=False)}</evidence>
<company_facts>{json.dumps(usable_facts(research), ensure_ascii=False)}</company_facts>"""


def kinds_for(recipient_kind: str) -> list:
    if recipient_kind == "technical_recruiter":
        return ["linkedin_connection_note", "recruiter_introduction", "follow_up"]
    if recipient_kind == "engineering_manager":
        return ["linkedin_connection_note", "engineering_manager_introduction", "follow_up"]
    return ["linkedin_connection_note", "linkedin_message", "follow_up"]


# ------------------------------------------------------------------------------------------ rendering (letters)
def candidate_header() -> dict:
    prof = json.loads((config.kb_data_dir() / "18_RAG_INGESTION" / "resume_ai_profile_v2.json").read_text())
    return prof.get("header", {})


def render_letter(paragraphs: list, posting: dict, out_dir: Path, stem: str) -> dict:
    """DOCX via python-docx and PDF via headless Chromium (the same renderer the KB uses for resumes)."""
    import docx
    from docx.shared import Pt
    h = candidate_header()
    name = h.get("name", "")
    contact = " · ".join(str(h[k]) for k in ("email", "phone", "location", "linkedin", "github") if h.get(k))
    out_dir.mkdir(parents=True, exist_ok=True)
    d = docx.Document()
    st = d.styles["Normal"]
    st.font.name, st.font.size = "Calibri", Pt(10.5)
    d.add_paragraph().add_run(name).bold = True
    d.add_paragraph(contact)
    d.add_paragraph(f"{posting['company']} — {posting['title']}")
    d.add_paragraph("Dear Hiring Team,")
    for p in paragraphs:
        d.add_paragraph(p)
    d.add_paragraph("Sincerely,")
    d.add_paragraph(name)
    docx_p = out_dir / f"{stem}.docx"
    d.save(docx_p)
    body = "".join(f"<p>{html.escape(p)}</p>" for p in paragraphs)
    page = f"""<!doctype html><html><head><meta charset="utf-8"><style>
    @page {{ size: Letter; margin: 0.8in; }} body {{ font-family: Calibri, Arial, sans-serif; font-size: 10.5pt; line-height: 1.35; }}
    .n {{ font-weight: bold; font-size: 13pt; }} .c {{ color:#333; margin-bottom: 14px; }} p {{ margin: 0 0 9px 0; }}</style></head>
    <body><div class="n">{html.escape(name)}</div><div class="c">{html.escape(contact)}</div>
    <p>{html.escape(posting['company'])} — {html.escape(posting['title'])}</p><p>Dear Hiring Team,</p>{body}
    <p>Sincerely,<br>{html.escape(name)}</p></body></html>"""
    hp = out_dir / f"{stem}.html"
    hp.write_text(page, encoding="utf-8")
    pdf_p = out_dir / f"{stem}.pdf"
    html_to_pdf(hp, pdf_p)
    return {"docx": str(docx_p), "pdf": str(pdf_p), "html": str(hp)}


def html_to_pdf(html_path: Path, pdf_path: Path):
    from playwright.sync_api import sync_playwright
    with sync_playwright() as p:
        b = p.chromium.launch(headless=True)
        pg = b.new_page()
        pg.goto(html_path.resolve().as_uri())
        pg.pdf(path=str(pdf_path), format="Letter", print_background=True)
        b.close()


def pdf_text(pdf: Path) -> str:
    import subprocess
    return subprocess.run(["pdftotext", "-layout", str(pdf), "-"], capture_output=True, text=True, timeout=60).stdout


def pdf_pages(pdf: Path) -> int:
    import subprocess
    out = subprocess.run(["pdfinfo", str(pdf)], capture_output=True, text=True, timeout=60).stdout
    m = re.search(r"Pages:\s+(\d+)", out)
    return int(m.group(1)) if m else 0


def similarity_to_previous(con, text: str, posting_id: str, kind: str = "cover_letter") -> float:
    """Max word-shingle Jaccard against the candidate's other recent letters (detects company-name-swapped templates)."""
    sh = dedup.shingles(text, 6)
    best = 0.0
    for r in con.execute("SELECT path_txt FROM documents WHERE kind=? AND posting_id<>? AND path_txt IS NOT NULL ORDER BY created_at"
                         " DESC LIMIT 30", (kind, posting_id)):
        try:
            best = max(best, dedup.jaccard(sh, dedup.shingles(Path(r["path_txt"]).read_text(), 6)))
        except OSError:
            pass
    return round(best, 3)


# ------------------------------------------------------------------------------------------ targeted repair (regeneration)
REPAIR_SCHEMA = {
    "type": "object", "additionalProperties": False, "required": ["paragraphs", "answers", "changes"],
    "properties": {"paragraphs": {"type": "array", "minItems": 2, "maxItems": 5, "items": {"type": "string"}},
                   "answers": {"type": "array", "items": {"type": "object", "additionalProperties": False,
                                                          "required": ["key", "answer"],
                                                          "properties": {"key": {"type": "string"}, "answer": {"type": "string"}}}},
                   "changes": {"type": "array", "items": {"type": "string"}}}}


def repair_prompt(posting, ctx, research, letter_paras, answers, findings, plan=None):
    return f"""Repair an application package for {posting['company']} — {posting['title']}. An independent reviewer found the
problems listed in <findings>. Make the SMALLEST edits that resolve every finding:
- edit only the sentences a finding points at; leave every other sentence byte-identical;
- if a sentence cannot be made accurate from the evidence, delete it;
- restore dropped conditions/limitations exactly as the claim states them; fix attribution to match each claim's
  contribution_type, ownership and limitations (e.g. course-provided scaffolding, AI-assisted work, AI reviewers are not people);
- never add new facts, numbers or projects;
- the letter must end up 250-450 words (cut the least relevant sentences if it is longer).
{llm.GUARD}
{writing_rules()}
Return the full letter paragraphs and every answer (unchanged ones verbatim) plus a short list of the changes you made.
<findings>{json.dumps(findings, ensure_ascii=False)}</findings>
<letter>{json.dumps(letter_paras, ensure_ascii=False)}</letter>
<answers>{json.dumps([{"key": a["key"], "question": a["question"], "answer": a["answer"]} for a in answers], ensure_ascii=False)}</answers>
<evidence>{json.dumps(evidence_digest(ctx), ensure_ascii=False)}</evidence>
<story_plan>{json.dumps(plan or {}, ensure_ascii=False)}</story_plan>
<company_facts>{json.dumps(usable_facts(research), ensure_ascii=False)}</company_facts>"""

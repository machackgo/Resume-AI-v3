"""Professional CV Generation Policy V2 (owner 2026-12-16, all six countries).

The Career Intelligence KB is the private evidence system, not the resume. The recruiter-facing resume is synthesised by
Opus from the KB's deeper technical knowledge for the projects that matter to THIS job (technical project record:
problem, algorithm, architecture, pipeline, constraints, results; resume-eligible claims with implementation details,
conditions and ownership), then bound back to evidence deterministically:

  * every bullet cites resume-eligible claims of its own project; every number traces to those claims (KB validator);
    KB never-claim / wording patterns apply; skills come only from the resume-eligible skill catalogue;
  * no internal provenance on the page: no evidence/run ids, hashes, audit wording or routine AI-coding-tool boilerplate
    ("code written by AI coding agents", "directed AI agents to build", "... decisions mine", "AI-session review");
  * attribution stays truthful without the boilerplate: no verb that asserts personal hand-written code ("wrote",
    "hand-coded", "single-handedly", "from scratch"); team projects say "team"; the substance of every KB restriction
    (conditions such as dev-only, synthetic, paper trading, simulation) still applies;
  * deterministic code owns header, education, dates, links and page fit (the pinned KB renderer, rai3/cv_render.py).
Internal provenance (claim ids per bullet, evidence ids, ownership notes) is kept in the resume AUDIT.json only.
"""
from __future__ import annotations

import json
import re
import subprocess
import sys
import tempfile
from functools import lru_cache
from pathlib import Path

from . import ats, config, kb_client, llm

POLICY = "cv-v2"
GENERATOR = "cv-v2/professional-synthesis"
PUBLICATION_OK = {"public", "public_with_conditions", "private_ok_for_resume"}
def GLOBAL_PROJECTS_SET():
    from . import profile
    return profile.get()["global_projects"]
MAX_BULLET_CHARS = 245          # prompt asks for <= 210; small overruns are not worth a retry

# Routine development-tool boilerplate and internal provenance: never on a recruiter-facing document (owner policy V2).
BOILERPLATE = [
    (r"\bAI[- ]coding[- ](?:agents?|assistants?|tools?)\b", "AI coding-tool boilerplate"),
    (r"\bcoding[- ]agents?\b(?! (?:product|platform|team|tools? for|startup))", "AI coding-tool boilerplate"),
    (r"\b(?:directed|commissioned|instructed)\s+(?:an?\s+)?(?:AI[- ])?(?:coding[- ])?agents?\b|(?<![\w-])supervised\s+(?:AI|coding)[- ]agents?\b",
     "AI-agent authorship boilerplate"),
    (r"\bcommissioned\b", "authorship boilerplate"),
    (r"\bagent[- ](?:implemented|run|built|written|authored)\b", "AI-agent authorship boilerplate"),
    (r"\bAI[- ]session\b", "internal review wording"),
    (r"\bAI[- ](?:agent[- ])?(?:assisted|assistance|help)\b", "AI-assistance boilerplate"),
    (r"\bwith (?:substantial )?(?:AI|Claude|agent)\b[^.;]{0,30}\b(?:assistance|help)\b", "AI-assistance boilerplate"),
    (r"\b(?:written|built|implemented|developed|drafted) (?:by|with) (?:AI|Claude|Codex|agents?)\b", "AI-authorship boilerplate"),
    # a coding tool as the author is boilerplate; Claude Code CLI as a component of an engineered system (Resume AI runs it
    # as a tool-restricted subprocess) is technical substance
    (r"\bClaude Code\b(?! (?:CLI|subprocess|child|process|headless|worker))|\bOpenAI Codex\b|\bCursor\b", "coding-tool name"),
    (r"\b(?:decisions?|approvals?|direction|scope|sign-?off|acceptance|design)\b[^.;|·]{0,60}\bmine\b", "ownership boilerplate ('... mine')"),
    (r"\bunder my direction\b|\bdirected and reviewed by me\b|\bdirected by me\b", "ownership boilerplate"),
    (r"\bself-specified\b|\bacceptance gate\b|\bgate decisions?\b|\brun approvals?\b", "internal audit wording"),
    (r"\b(?:CLM|EV|BUL|RST|CNF|CMP|CON|SKL|DEC|CHL|EXP|PRJ)-[A-Z0-9][A-Z0-9-]*", "internal evidence id"),
    (r"(?<![\w/.-])(?=[0-9a-f]*\d)(?=[0-9a-f]*[a-f])[0-9a-f]{7,40}\b", "commit hash / run id"),
    (r"\b(?:job|run|task)\s*(?:id\s*)?#?\d{6,}\b", "internal job/run id"),
]
AI_TOOLS_JD = re.compile(r"ai[- ]native|build(?:ing)? with ai|ai (?:coding )?(?:tools|assistants|agents)|copilot|cursor|claude code|codex|"
                         r"(?:ai|llm)[- ]assisted (?:development|coding|engineering|programming|software)|vibe[- ]cod|coding assistants?", re.I)
AI_TOOL_KINDS = ("AI coding-tool boilerplate", "AI-assistance boilerplate", "AI-authorship boilerplate", "coding-tool name")


def employer_asks_ai_tools(jd_text: str) -> bool:
    """Owner policy V2: keep a concise AI-development disclosure where the employer explicitly asks about AI-tool use."""
    return bool(AI_TOOLS_JD.search(jd_text or ""))


# Ownership without boilerplate: never assert personally hand-written code (the KB records AI-assisted implementation).
HANDCODE = re.compile(r"\b(?:wrote|hand[- ]?(?:wrote|written|coded|crafted|built)|coded|programmed|single[- ]?handedly|"
                      r"by myself|solely|sole (?:author|developer|engineer)|from scratch|personally (?:implemented|wrote|coded))\b", re.I)
# per-candidate (KB 00_PROFILE/RESUME_PRESENTATION.json, no_developed_projects): never described as 'developed'
def _no_developed_sentence() -> str:
    names = list(NO_DEVELOPED_MAP().values())
    return f' Never "Developed" for {", ".join(names)}.' if names else ""


def NO_DEVELOPED_MAP() -> dict:
    from . import profile
    return profile.get()["no_developed_projects"]

ROLE_FOCUS = {
    "A": "AI / ML Engineer: model training and evaluation, ML pipelines, data handling, deployment of models, measured results.",
    "B": "LLM / GenAI Engineer: fine-tuning (LoRA/QLoRA), knowledge distillation, quantization, inference under memory limits, "
         "RAG and retrieval, LLM evaluation methodology.",
    "C": "AI Research Engineer: research question, method and its mathematics, experimental design and controls, evaluation "
         "methodology, GPU/HPC engineering, honest findings.",
    "D": "Software Engineer: system design, APIs, databases and data models, algorithms, concurrency and queues, testing, "
         "debugging, reliability, deployment.",
    "E": "MLOps / AI Infrastructure: deployment pipelines, containers, cloud services, CI/CD, monitoring, reproducibility, "
         "HPC job execution, checkpoint integrity and recovery.",
    "F": "Data Engineer: data transformation and validation pipelines, SQL and database architecture, retrieval/indexing "
         "pipelines, data quality and leakage control.",
    "G": "Agentic AI Engineer: agent architecture, tool calling and dispatch, planning/execution loops, state and memory, "
         "reflection, retrieval, guardrails and deterministic safety controls, evaluation of agent behaviour.",
}

SCHEMA = {
    "type": "object", "additionalProperties": False,
    "required": ["positioning", "projects", "skills"],
    "properties": {
        "positioning": {"type": "string"},
        "projects": {"type": "array", "minItems": 2, "maxItems": 5, "items": {
            "type": "object", "additionalProperties": False,
            "required": ["project_id", "heading", "context", "stack", "bullets"],
            "properties": {
                "project_id": {"type": "string"}, "heading": {"type": "string"}, "context": {"type": "string"},
                "stack": {"type": "array", "maxItems": 4, "items": {"type": "string"}},
                "bullets": {"type": "array", "minItems": 2, "maxItems": 4, "items": {
                    "type": "object", "additionalProperties": False, "required": ["text", "claim_ids"],
                    "properties": {"text": {"type": "string"}, "claim_ids": {"type": "array", "minItems": 1,
                                                                             "items": {"type": "string"}}}}}}}},
        "skills": {"type": "array", "minItems": 3, "maxItems": 5, "items": {
            "type": "object", "additionalProperties": False, "required": ["label", "items"],
            "properties": {"label": {"type": "string"}, "items": {"type": "array", "minItems": 1, "maxItems": 9,
                                                                  "items": {"type": "string"}}}}},
    }}


# ------------------------------------------------------------------------------------------ presentation pattern library
# Owner 2026-12-16: HOW to communicate (rai3/patterns/, researched from university career services, employer and recruiter
# guidance; registry in ~/resume-ai-v3-ops/resume_patterns/) is kept separate from WHAT the candidate did (the KB).
PATTERNS = Path(__file__).with_name("patterns")
ROLE_PICK = {
    "E": [(r"dev ?ops|devsecops|ci/cd|release", "DevOps Engineer"), (r"\bcloud\b", "Cloud Engineer"),
          (r"site reliability|\bsre\b|reliability|production engineer", "Reliability Engineer (SRE)"),
          (r"platform|developer productivity", "Platform Engineer"),
          (r"infra|gpu|hpc|ml systems|ai systems|serving|research infrastructure", "ML Infrastructure Engineer"), (r".", "MLOps Engineer")],
    "D": [(r"front[- ]?end|ui engineer", "Frontend Engineer"), (r"back[- ]?end", "Backend Engineer"),
          (r"full[- ]?stack", "Full-Stack Engineer"), (r".", "Software Engineer")],
    "A": [(r"machine learning|\bml\b", "Machine Learning Engineer"), (r".", "AI Engineer")],
    "B": [(r".", "LLM/Generative AI Engineer")], "C": [(r".", "AI Research Engineer")],
    "F": [(r".", "Data Engineer")], "G": [(r".", "Agentic AI Engineer")],
}


# Owner-approved presentation standard (2026-12-17): short truthful headline per role (only verified capabilities), role-relevant
# coursework (a subset of the recorded list), short clickable link labels (URLs kept as link annotations).
def DEGREE() -> str:
    from . import profile
    return profile.get()["degree_line"]


def DEGREE_DATES() -> str:
    from . import profile
    return profile.get()["graduation_note"]
AVAILABILITY_ASKED = re.compile(r"state your availability|availability and graduation date|include your availability", re.I)
HEADLINE = {
    "MLOps Engineer": "ML deployment, CI/CD, containers and monitoring",
    "DevOps Engineer": "Cloud deployment, CI/CD, containers and monitoring",
    "Cloud Engineer": "Cloud deployment on Azure and Google Cloud, containers and CI/CD",
    "ML Infrastructure Engineer": "GPU-constrained training, HPC scheduling and reproducible ML pipelines",
    "Platform Engineer": "Containerised services, CI/CD, deployment automation and reliability",
    "Reliability Engineer (SRE)": "Production verification, incident diagnosis, CI/CD and monitoring",
    "Machine Learning Engineer": "Classification, feature engineering and model evaluation",
    "AI Engineer": "Machine learning, LLM fine-tuning and evaluation, and AI systems",
    "LLM/Generative AI Engineer": "LLM fine-tuning, distillation, retrieval and evaluation",
    "AI Research Engineer": "Reasoning-model distillation, experimental design and GPU-constrained training",
    "Agentic AI Engineer": "LLM agents, tool calling, orchestration and guardrails",
    "Software Engineer": "Backend services, APIs, databases, testing and deployment",
    "Backend Engineer": "Backend services, APIs, databases, testing and deployment",
    "Full-Stack Engineer": "Full-stack web applications, APIs, databases and deployment",
    "Frontend Engineer": "React / Next.js front ends, TypeScript and browser testing",
    "Data Engineer": "Data pipelines, SQL, data validation and retrieval",
}
LINK_LABELS = [("linkedin.com/in/", "LinkedIn"), ("github.com", "GitHub"), ("huggingface.co", "Hugging Face")]


# Evidence-aware headline (owner 2026-12-18): each capability in the role headline must be shown by the printed resume, through
# verified equivalents (QLoRA/LoRA/PEFT support fine-tuning, KD/teacher-student supports distillation, ...), and backed by the
# cited KB claims. Unsupported phrases are dropped from the HEADLINE only (presentation); skills are never removed for this.
_FT = r"fine-?tun|\blora\b|qlora|\bpeft\b|\bsft\b|instruction[- ]tun"
_EVAL = r"evaluat|benchmark|pass@|\bf1\b|\bmrr\b|accuracy|recall@|precision@|ablation"
HEADLINE_EVIDENCE = {
    "machine learning": r"machine learning|classif|regress|lightgbm|xgboost|neural|pytorch|scikit|trained",
    "llm fine-tuning": _FT, "fine-tuning": _FT, "distillation": r"distill|\bkd\b|teacher|student model",
    "reasoning-model distillation": r"distill|\bkd\b|teacher", "retrieval": r"retriev|\brag\b|bm25|embedding|rerank|vector",
    "evaluation": _EVAL, "model evaluation": _EVAL, "ai systems": r"\bllm|agent|\bai\b|language model|model",
    "classification": r"classif", "feature engineering": r"feature", "experimental design": r"pre-?regist|ablation|controlled|baseline|experiment",
    "gpu-constrained training": r"\bgpu|a30|cuda|vram|gib", "hpc scheduling": r"slurm|\bhpc\b|cluster|job array",
    "reproducible ml pipelines": r"reproduc|determinis|seed|pipeline", "ml deployment": r"deploy|serving|inference api|fastapi|container",
    "ci/cd": r"\bci\b|ci/cd|github actions|continuous integration", "containers": r"docker|container|apptainer|kubernetes|\becs\b",
    "monitoring": r"monitor|prometheus|grafana|alert|observab", "cloud deployment": r"\baws\b|azure|gcp|google cloud|cloud run|\becs\b|container apps",
    "cloud deployment on azure": r"azure", "google cloud": r"\bgcp\b|google cloud|cloud run|vertex",
    "containerised services": r"docker|container|apptainer", "deployment automation": r"deploy|github actions|\bci\b|script",
    "reliability": r"reliab|retry|recover|lease|dead-letter|fail-?closed|rollback|health", "production verification": r"production|smoke|verif",
    "incident diagnosis": r"diagnos|root cause|debug|traced|incident", "llm agents": r"agent", "tool calling": r"tool[- ]call|function call|tool use|tool-restricted",
    "orchestration": r"orchestrat|supervisor|scheduler|queue|workflow", "guardrails": r"guardrail|sandbox|injection|safety|validator|fail-?closed",
    "backend services": r"backend|fastapi|service|server|\bapi", "apis": r"\bapis?\b|endpoint|fastapi|rest", "databases": r"database|postgres|\bsql|sqlite|supabase",
    "testing": r"\btests?\b|pytest|testing|playwright", "deployment": r"deploy", "full-stack web applications": r"full-?stack|next\.js|react|web app",
    "react / next.js front ends": r"react|next\.js", "typescript": r"typescript", "browser testing": r"playwright|browser|e2e",
    "data pipelines": r"pipeline|etl|ingest", "sql": r"\bsql|postgres|sqlite", "data validation": r"validat",
}


def headline_phrases(text: str) -> list:
    return [x.strip() for x in re.split(r",\s*(?:and\s+)?|\s+and\s+", text or "") if x.strip()]


PROPER_START = ("React", "TypeScript", "Azure", "Google", "Next.js", "LLM", "ML", "GPU", "HPC", "CI/CD", "SQL", "APIs", "AI")


def join_phrases(ph: list) -> str:
    ph = [x if i == 0 or x.startswith(PROPER_START) else x[:1].lower() + x[1:] for i, x in enumerate(ph)]
    t = ph[0] if len(ph) == 1 else ", ".join(ph[:-1]) + " and " + ph[-1] if ph else ""
    return t[:1].upper() + t[1:]


def fallback_phrases(K: dict, out: dict, allowed_projects: list, context: str, keep: list, limit: int = 4) -> list:
    """When most of the role headline is unsupported (e.g. a kernel-library role mapped to the MLOps headline), use the
    capabilities from the other role headlines that this printed resume DOES support, most relevant to the posting first."""
    have = {x.lower() for x in keep}
    cand = []
    for ph in dict.fromkeys(p for v in HEADLINE.values() for p in headline_phrases(v)):
        if ph.lower() in have or ph.lower() in ("deployment", "ai systems", "machine learning"):
            continue
        hs = headline_support(K, out, allowed_projects, ph)
        if hs and hs[0]["status"] == "printed":
            score = sum(w in (context or "").lower() for w in re.findall(r"[a-z]{4,}", ph.lower()))
            cand.append((score, ph))
    cand.sort(key=lambda x: -x[0])
    return keep + [ph for _, ph in cand[:max(0, limit - len(keep))]]


def headline_support(K: dict, out: dict, allowed_projects: list, headline: str) -> list:
    """Per headline phrase: {'phrase', 'status': printed|kb_only|none|unchecked, 'claims': [...]}. 'printed' needs both a
    printed bullet/stack match and a match in the claims those bullets cite (genuine, not keyword stuffing)."""
    projs = out.get("projects") or []
    printed = " ".join(b["text"] for pr in projs for b in pr.get("bullets") or []) + " " + " ".join(x for pr in projs for x in pr.get("stack") or [])
    cited = {cid for pr in projs for b in pr.get("bullets") or [] for cid in b.get("claim_ids") or []}
    ctext = lambda c: " ".join(str(c.get(k) or "") for k in ("claim_text", "implementation_details", "metric_name", "evaluation_conditions", "algorithm", "technical_summary"))
    cited_text = " ".join(ctext(K["claims"][x]) for x in cited if x in K["claims"]) + " " + " ".join(
        " ".join(K["projects"].get(pr["project_id"], {}).get("tech_stack") or []) for pr in projs)
    res = []
    for ph in headline_phrases(headline):
        rx = HEADLINE_EVIDENCE.get(ph.lower())
        if not rx:
            res.append({"phrase": ph, "status": "unchecked", "claims": []})
            continue
        r = re.compile(rx, re.I)
        if r.search(printed) and r.search(cited_text):
            res.append({"phrase": ph, "status": "printed", "claims": []})
            continue
        kb = [cid for cid, c in K["claims"].items() if c.get("project_id") in allowed_projects and c.get("resume_eligible")
              and r.search(ctext(c))][:3]
        res.append({"phrase": ph, "status": "kb_only" if kb else "none", "claims": kb})
    return res


def role_headline(template: str, title: str) -> str:
    return HEADLINE.get(role_for(template, title), HEADLINE["Software Engineer"])


def presentation(template: str, title: str) -> dict:
    role = role_for(template, title)
    links = []
    prof = json.loads((config.kb_data_dir() / "00_PROFILE" / "MASTER_CAREER_PROFILE.json").read_text())
    for x in prof["header"].get("links", []):
        lab = next((l for k, l in LINK_LABELS if k in x["url"]), x["label"])
        links.append({"label": lab, "url": x["url"]})
    from . import profile
    cw = profile.get()["coursework"]
    return {"headline": f"{DEGREE()} · {HEADLINE.get(role, HEADLINE['Software Engineer'])}" if DEGREE() else HEADLINE.get(role, HEADLINE['Software Engineer']),
            "coursework": cw.get(template[:1]) or cw.get("default") or [], "links": links}


@lru_cache(maxsize=1)
def patterns() -> dict:
    lib = json.loads((PATTERNS / "PROFESSIONAL_RESUME_PATTERN_LIBRARY.json").read_text())
    roles = json.loads((PATTERNS / "ROLE_SPECIFIC_PRESENTATION_POLICIES.json").read_text())
    return {"principles": [f"{x['id']}: {x['principle']}" for x in lib["principles"]], "forms": lib.get("snippets", {}),
            "roles": roles["roles"], "rubric": (PATTERNS / "RECRUITER_AND_TECHNICAL_REVIEW_RUBRIC.md").read_text()}


def role_for(template: str, title: str) -> str:
    for rx, role in ROLE_PICK.get(template[:1], [(r".", "Software Engineer")]):
        if re.search(rx, title or "", re.I):
            return role
    return "Software Engineer"


def role_policy(template: str, title: str) -> dict:
    r = role_for(template, title)
    pol = dict(patterns()["roles"].get(r, {}))
    pol.pop("source_ids", None)
    return {"role": r, **pol}


# ------------------------------------------------------------------------------------------ KB access (read-only files)
@lru_cache(maxsize=4)
def _kb(kb_dir: str) -> dict:
    root = Path(kb_dir)
    rd = lambda n: [json.loads(l) for l in (root / "CANONICAL" / f"{n}.jsonl").read_text().splitlines() if l.strip()]
    disp = json.loads((root / "17_RESUME_TEMPLATES" / "project_display.json").read_text())
    return {"root": root, "claims": {c["claim_id"]: c for c in rd("claims")}, "projects": {p["project_id"]: p for p in rd("projects")},
            "skills": rd("skills"), "contributions": rd("contributions"), "restrictions": rd("restrictions"),
            "display": {k: v for k, v in disp.items() if isinstance(v, dict)}}


def kb() -> dict:
    return _kb(str(config.kb_data_dir()))


def eligible(c: dict) -> bool:
    return bool(c.get("resume_eligible")) and c.get("publication_status") in PUBLICATION_OK


def record_text(K: dict, pid: str, limit: int = 6500) -> str:
    f = K["root"] / "04_PROJECTS" / "COMPLETE_TECHNICAL_PROJECT_RECORDS" / f"PROJECT_{pid}.md"
    t = f.read_text() if f.exists() else ""
    t = re.sub(r"\s*\[(?:EV|CNF|CLM|DEC|CHL|EXP|CMP|RST)-[^\]]*\]", "", t)      # evidence brackets: noise for synthesis
    return t[:limit]


def restriction_rules(K: dict, pid: str) -> list:
    ids = {c for c, x in K["claims"].items() if x["project_id"] == pid}
    return [r["rule"] for r in K["restrictions"]
            if pid in (r.get("applies_to") or []) or ids & set(r.get("applies_to") or [])][:25]


def team_fact(K: dict, pid: str) -> str:
    return (K["display"].get(pid) or {}).get("context") or ""


CLAIM_FIELDS = {"claim_id": 40, "claim_text": 320, "implementation_details": 240, "algorithm": 160, "metric_name": 60,
                "metric_value": 40, "denominator": 40, "dataset": 100, "evaluation_kind": 30, "evaluation_conditions": 180,
                "limitations": 240, "contribution_type": 40, "result": 160}
MAX_CLAIMS = 12              # per project: job-relevant first (cost: the full claim set was ~75% of the prompt)


def dossier(K: dict, pid: str, relevant: set | None = None) -> dict:
    p = K["projects"].get(pid, {})
    d = K["display"].get(pid, {})
    rel = relevant or set()
    cl = sorted((c for c in K["claims"].values() if c["project_id"] == pid and eligible(c)),
                key=lambda c: (c["claim_id"] not in rel, c.get("metric_value") in (None, "", "unknown") and not c.get("result"),
                               {"strong": 0, "moderate": 1}.get(c.get("evidence_strength"), 2), c["claim_id"]))[:MAX_CLAIMS]
    return {"project_id": pid, "name": p.get("name"), "display_title": d.get("title") or p.get("name"),
            "dates": d.get("dates"), "classification": p.get("classification"),
            "team_and_role_facts": " · ".join(x for x in team_fact(K, pid).split(" · ") if not boilerplate_hits(x)),
            "tech_stack": (p.get("tech_stack") or [])[:20],
            "ownership_summary": ownership_summary(K, pid),
            "candidate_contributions": [x.get("description") for x in K["contributions"] if x.get("project_id") == pid
                                        and x.get("is_candidate")][:6],
            "restrictions": restriction_rules(K, pid),
            "claims": [{k: str(c.get(k))[:n] for k, n in CLAIM_FIELDS.items() if c.get(k) not in (None, "", [])} for c in cl],
            "technical_record": record_text(K, pid)}


def ownership_summary(K: dict, pid: str) -> str:
    """The project's recorded ownership statement(s) (most common first): decides which verbs are accurate."""
    from collections import Counter
    c = Counter(str(x.get("ownership") or "").strip() for x in K["claims"].values() if x["project_id"] == pid and eligible(x))
    c.pop("", None)
    return " | ".join(t[:260] for t, _ in c.most_common(2))


def shortlist(K: dict, baseline: dict, n: int = 6) -> list:
    """Projects worth considering for this job: the KB selector's picks, then projects whose eligible claims support the
    job's requirements (mandatory weighted double). The model chooses 3-4 of these."""
    score: dict[str, float] = {}
    for i, p in enumerate(baseline.get("projects") or []):
        score[p["project_id"]] = score.get(p["project_id"], 0) + 6 - i
    for r in baseline.get("requirements") or []:
        for cid in r.get("claims") or []:
            c = K["claims"].get(cid)
            if c and eligible(c):
                score[c["project_id"]] = score.get(c["project_id"], 0) + (2 if r.get("mandatory") else 1)
    pids = [p for p in sorted(score, key=lambda x: -score[x]) if p not in GLOBAL_PROJECTS_SET() and p in K["projects"]
            and any(eligible(c) and c["project_id"] == p for c in K["claims"].values())]
    return pids[:n]


def skill_forms(K: dict) -> dict:
    """normalised name/alias -> canonical name, resume-eligible skills only."""
    out = {}
    for s in K["skills"]:
        if s.get("resume_eligible"):
            for a in [s["name"], *(s.get("aliases") or [])]:
                if len(a) > 1:
                    out[ats.norm(a)] = s["name"]
    return out


def required_keywords(K: dict, jd: dict) -> list:
    kw = ats.keyword_report(K["skills"], jd, "", "")
    return kw["mandatory_verified"] + kw["preferred_verified"]


def catalogue(K: dict) -> dict:
    cat: dict[str, list] = {}
    for s in K["skills"]:
        if s.get("resume_eligible") and not boilerplate_hits(s["name"]):
            cat.setdefault(s.get("category") or "other", []).append(s["name"])
    return cat


# ------------------------------------------------------------------------------------------ prompt
def prompt(posting: dict, jd: dict, template: str, dossiers: list, required: list, cat: dict, jd_text: str,
           feedback=None, rules=None) -> str:
    focus = ROLE_FOCUS.get(template[:1], "")
    rules_block = ("RULES VALIDATED BY PREVIOUS INDEPENDENT REVIEWS (hard; they never add facts):\n"
                   + "\n".join(f"- {r}" for r in rules) + "\n") if rules else ""
    return f"""You are a senior technical resume writer for competitive AI, ML, LLM and software engineering roles. Write the
PROJECTS / RESEARCH content and the TECHNICAL SKILLS section of a one-page engineering resume for the candidate below,
for {posting['company']} — {posting['title']}. Header, education, dates and links are added by code.
{llm.GUARD}
{rules_block}
WHAT A RECRUITER AND A HIRING MANAGER MUST LEARN FROM THIS RESUME: which engineering problems the candidate can solve, the
algorithms and methods the candidate understands, the systems the candidate designed, how they work internally, the technical
decisions the candidate made, the constraints and optimisations, and the verified results — all relevant to THIS role.
Role focus ({template}): {focus}
PRINTED HEADLINE (fixed by role, under the degree): "{role_headline(template, posting['title'])}". Where the dossiers support a
capability in it, show it visibly in a bullet that cites the supporting claim (equivalents count: QLoRA/LoRA = fine-tuning,
teacher-student KD = distillation). Never stretch a claim to cover it: code removes unsupported capabilities from the headline.
<role_presentation_policy>{json.dumps(role_policy(template, posting['title']), ensure_ascii=False)}</role_presentation_policy>
<presentation_principles>{json.dumps(patterns()['principles'], ensure_ascii=False)}
Bullet forms (choose per bullet, never one formula for all): {json.dumps(patterns()['forms'], ensure_ascii=False)}</presentation_principles>
(The principles and role policy say HOW to present; they never add facts. Where they mention internships, employment,
GPA, publications, certifications, on-call or production scale, apply them only if <dossiers> supports it. Layout,
fonts, section order and page size are fixed by code.)

SOURCE OF TRUTH: <dossiers> holds, for each candidate project, the private technical record (problem, algorithm,
mathematics, architecture, data flow, pipeline, constraints, trade-offs, testing, results) and the resume-eligible claims
(each with implementation details, evaluation conditions, limitations and contribution type). It is internal evidence,
NOT resume text: understand it, then write concise professional engineering achievements. Never copy evidence wording
wholesale, never print ids, hashes, run/job ids, file names, audit findings, reviewer decisions or internal process notes.

Every material condition in a cited claim's limitations / evaluation_conditions / the project's restrictions that changes
how impressive a number looks (e.g. host-memory requirements behind a GPU-memory result, a gain that comes mostly from output
format, single synthetic candidate, single run) must stay in the bullet in a few words — or choose a different achievement.
ACCURACY OF SCOPE: never present the candidate's own internal acceptance tests, qualifications, gates or pass criteria as
achievements; describe what the engineering enabled instead (what was scored, trained, served or fixed, at what scale).
State each number with its exact scope ("in a single resume test", "on calibration sequences", "one synthetic candidate");
never generalise one test into a general capability. Say "CI" unless a claim states that deployment itself is automated
("CI/CD"). Do not add qualifiers or facts that no cited claim states (e.g. whether something was used in a demo).
SELECTION: choose the 3-4 projects (at most 5 if they are short) that best prove this role's mandatory requirements.
Do not include a project just because it is large; omit projects that do not help this role. 2-4 bullets per project
(more for the most relevant project), each bullet ONE engineering capability shown through real project context.

PAGE BUDGET (one US-Letter page, 10.5 pt): after header, education and skills there is room for about 10-11 bullets of
at most two printed lines each. Plan for exactly that: e.g. 4 + 3 + 3, or 3 + 3 + 2 + 2. Anything beyond is cut by code.
BULLET STYLE: ACTION + ENGINEERING PROBLEM + TECHNICAL APPROACH (algorithm / architecture / method) + VERIFIED RESULT or
purpose. 120-210 characters each (hard limit {MAX_BULLET_CHARS}). One idea per bullet; leave out side details (why a vendor
API was not used, file formats, internal procedure) unless they ARE the engineering point. Specific and technical ("Designed a termination-aware
distillation objective combining cross-entropy with bucketed forward-KL ..."), never generic ("Used Python",
"Worked with AI models", "Ran experiments"). Demonstrate the important skills inside bullets, not only in the skills list.
Use numbers only from the claims the bullet cites, with their essential condition stated briefly and professionally
("dev-set", "synthetic benchmark", "paper-trading", "simulation", "bench-tested", "team result"). If a result needs a
long chain of qualifications to stay accurate, choose a stronger achievement instead. Never drop a material condition.

ATTRIBUTION (truthful, without boilerplate): describe exactly the role each project's <ownership_summary> records. Where it
records AI-assisted implementation that the candidate directed and reviewed, the candidate's role is designing, specifying,
leading, integrating, evaluating and validating — not writing the code. Therefore:
- If the posting explicitly values building with AI tools (AI-native, AI coding assistants, Copilot/Claude Code/Cursor),
  one concise, truthful line is appropriate, e.g. "Built … with AI coding agents (Claude Code) while owning architecture,
  review and testing"; otherwise:
- DO NOT mention AI coding tools or agents as the authors of the code, and do not write any provenance phrase such as
  "code written by AI coding agents", "directed AI agents to build", "commissioned", "agent-implemented", "agent-run",
  "AI-session review", "scope/approvals/decisions mine", "under my direction". (Genuine AI-engineering content — agents,
  multi-agent orchestration, tool calling, LLM routing — is technical substance and is welcome.)
- Verbs must match each project's <ownership_summary>: where it says the candidate designed / set the design, use
  Designed / Architected; where it only says the candidate requested, scoped, set limits and approved, use Specified / Defined / Led /
  Scoped — not Architected or Designed.
- DO NOT claim personally hand-written code: never "wrote", "coded", "programmed", "hand-built", "single-handedly",
  "solely", "from scratch". Choose verbs from the documented contribution: Designed, Specified, Led,
  Integrated, Evaluated, Validated, Diagnosed, "Directed development of". Use "Built", "Implemented" or "Engineered" ONLY
  where <ownership_summary> says the candidate implemented the work personally (no AI coding assistance recorded) — swapping
  "Implemented" for "Built" does not fix attribution.{_no_developed_sentence()}
- Discoveries: if a claim says a problem was found by an automated or agent review, the candidate "resolved"/"remediated"/
  "hardened" it — never "identified", "discovered", "diagnosed" or "found" it — unless the claim credits the candidate with finding it.
- Team projects must say so in the context line ("team of 4", "team project", "hackathon team") and team results must
  read as team results; the candidate's own role (e.g. "team lead, 27B track", "software integration lead") is stated.
- Academic and independent projects are substantial engineering work but are never presented as paid employment.
- Each project's <restrictions> still bind (never-claims, required conditions). Where a restriction asks for an
  AI-assistance disclosure, owner policy V2 (2026-12-16) replaces the printed disclosure with the rules above.

LENGTH AND PRECISION (owner standard): about 400-470 words for the whole page; stack 3-4 key technologies per project;
round numbers when rounding keeps the result (0.4384 -> 0.44, 19.02 GiB -> ~19 GiB) but keep exact counts (378/378, 19 merges).
Lead each project with its strongest technical achievement.
PER PROJECT RETURN: project_id; heading (concise, recognisable, at most 80 chars, no course codes); context (one short
line, at most 110 chars: project type and team/role, e.g. "Graduate deep-learning research · team of 4 · team lead,
evaluation track", "Independent full-stack project · live at example.com", no AI-tool wording, no course codes like
CS501); stack (3-4 key technologies from the project's tech_stack or the skills catalogue); bullets (text + the claim_ids
of THAT project that support every fact and number in the bullet).

TECHNICAL SKILLS: 4-5 lines, concise and role-specific (not every skill; prefer short standard names), grouped by labels such as "Languages",
"AI/ML Methods", "LLM Engineering", "Frameworks & Libraries", "Software Engineering", "Cloud & Infrastructure",
"Databases & Retrieval", "Testing & Validation"; no repeated items; at most 8 items per line. EVERY item must be demonstrated
by a project you print (named in a bullet or stack line, or behind a claim you cite) — a list of 20-28 well-chosen items
beats 45 unsupported ones. Keep formulas and notation out of bullets: say what the method does and why it matters. Translate internal evidence
vocabulary into plain engineering language: never "contrast", "arm", "registered", "eligibility", "qualification v3",
"stage 3H", "prep change", "gate", "rollout timing" — say what was compared, measured or decided. Copy every item EXACTLY
as written in <skills_catalogue> (only those skills are verified). The following job-relevant verified skills MUST appear
in the skills section or a bullet: {json.dumps(required)}.
positioning: 1-2 internal sentences on how this resume positions the candidate for the role (not printed).

Role requirements: {json.dumps({'mandatory': jd.get('mandatory'), 'preferred': jd.get('preferred'), 'responsibilities': jd.get('responsibilities')}, ensure_ascii=False)}
{llm.untrusted('job_posting', jd_text, 6000)}
<skills_catalogue>{json.dumps(cat, ensure_ascii=False)}</skills_catalogue>
<dossiers>{json.dumps(dossiers, ensure_ascii=False)}</dossiers>
{('Fix ALL of these problems found in the previous draft (keep what was not criticised): ' + json.dumps(feedback, ensure_ascii=False)) if feedback else ''}"""


# ------------------------------------------------------------------------------------------ deterministic verification
def boilerplate_hits(text: str, allow_ai_tools: bool = False) -> list:
    out = []
    for pat, why in BOILERPLATE:
        if allow_ai_tools and why in AI_TOOL_KINDS:
            continue
        m = re.search(pat, text or "", re.I if "[0-9a-f]{7,40}" not in pat else 0)
        if m:
            out.append(f"{why}: {m.group(0)!r}")
    return out


def rounded_from(n: str, cited: set) -> bool:
    """Owner 2026-12-17: rounding that preserves the result is allowed ('0.44' for 0.4384, '19' for 19.02) — the printed
    value must equal a cited value rounded to the printed precision, never a different number."""
    try:
        v = float(n)
    except ValueError:
        return False
    d = len(n.split(".")[1]) if "." in n else 0
    for c in cited:
        try:
            x = float(c)
        except ValueError:
            continue
        if x != v and round(x, d) == v and (d > 0 or abs(x) >= 10):
            return True
    return False


def _nums(t: str) -> set:
    return {n.rstrip(".,%") for n in re.findall(r"(?<![\w/#.-])\d[\d,.]*%?", t or "")} - {""}


def verify(K: dict, out: dict, allowed_projects: list, required: list, allow_ai_tools: bool = False, headline: str | None = None) -> list:
    issues = []
    for h in headline_support(K, out, allowed_projects, headline) if headline else []:
        if h["status"] == "kb_only":
            issues.append(f"headline: {h['phrase']!r} is not shown by any printed bullet; KB claims {h['claims']} support it — show it in a"
                          f" bullet citing one of them only if that fits this role (otherwise code drops it from the headline)")
        elif h["status"] == "none":
            issues.append(f"headline: {h['phrase']!r} has no supporting evidence in the selected projects (code drops it from the headline)")
    bh = lambda t: boilerplate_hits(t, allow_ai_tools)
    forms = skill_forms(K)
    projs = out.get("projects") or []
    if not 3 <= len(projs) <= 5 and len(allowed_projects) >= 3:
        issues.append(f"select 3-4 projects (got {len(projs)})")
    seen = set()
    for pr in projs:
        pid = pr["project_id"]
        if pid not in allowed_projects:
            issues.append(f"{pid}: not one of the dossier projects")
            continue
        if pid in seen:
            issues.append(f"{pid}: listed twice")
        seen.add(pid)
        name = K["projects"][pid].get("name") or pid
        facts = team_fact(K, pid) + " " + record_text(K, pid, 60000) + " " + (K["display"].get(pid, {}).get("title") or "")
        for field, lim in (("heading", 80), ("context", 110)):
            t = pr.get(field) or ""
            if len(t) > lim + 10:
                issues.append(f"{pid} {field}: {len(t)} chars > {lim}")
            issues += [f"{pid} {field}: {h}" for h in bh(t)]
            bad = {n for n in _nums(t) if not re.fullmatch(r"(19|20)\d\d", n)} - _nums(facts)
            if bad:
                issues.append(f"{pid} {field}: number(s) {sorted(bad)} not in the project record")
        if re.search(r"\bteam\b", team_fact(K, pid), re.I) and not re.search(r"\bteam\b", pr.get("context", ""), re.I):
            issues.append(f"{pid} context: this is a team project; the context line must say so (e.g. 'team of N', 'team project')")
        if re.search(r"hackathon", team_fact(K, pid), re.I) and not re.search(r"hackathon", pr.get("context", "") + pr.get("heading", ""), re.I):
            issues.append(f"{pid} context: say it was a hackathon project")
        stack_ok = {ats.norm(x) for x in K["projects"][pid].get("tech_stack") or []} | set(forms)
        rec = ats.norm(record_text(K, pid, 60000) + " " + json.dumps([c for c in K["claims"].values() if c["project_id"] == pid]))
        for s in pr.get("stack") or []:
            # a combined entry ("Next.js / React") is checked name by name; each part must be supported
            parts = [x for x in re.split(r"\s+/\s+", s) if x.strip()] or [s]
            for part in parts if len(parts) > 1 and ats.norm(s) not in stack_ok else [s]:
                core = ats.norm(re.sub(r"\s*\([^)]*\)", "", part))
                if ats.norm(part) not in stack_ok and core not in stack_ok and not (len(core) > 2 and core in rec):
                    issues.append(f"{pid} stack: {s!r} is neither in the project's tech stack nor a verified skill")
                    break
        for i, b in enumerate(pr.get("bullets") or [], 1):
            t = b["text"].strip()
            tag = f"{pid} bullet {i}"
            if len(t) > MAX_BULLET_CHARS:
                issues.append(f"{tag}: {len(t)} chars > {MAX_BULLET_CHARS}")
            issues += [f"{tag}: {h}" for h in bh(t)]
            m = HANDCODE.search(t)
            if m:
                issues.append(f"{tag}: '{m.group(0)}' asserts personally hand-written code (use Designed/Built/Led/...)")
            if pid in NO_DEVELOPED_MAP() and re.search(r"\bdevelop(?:ed|ing)?\b", t, re.I):
                issues.append(f"{tag}: never 'developed' for {pid} (KB restriction); use Designed/Specified/Built/Led")
            cids = b.get("claim_ids") or []
            for cid in cids:
                c = K["claims"].get(cid)
                if not c:
                    issues.append(f"{tag}: unknown claim {cid}")
                elif not eligible(c):
                    issues.append(f"{tag}: claim {cid} is not resume-eligible")
                elif c["project_id"] != pid:
                    issues.append(f"{tag}: claim {cid} belongs to {c['project_id']}, not {pid}")
            ok_ids = [x for x in cids if x in K["claims"]]
            if ok_ids:
                val = kb_client.validate_text(f"{name}: {t}", "resume", "", ok_ids)
                # numbers may come from ANY field of the cited claims (limitations, implementation details, conditions),
                # never from uncited claims or the narrative record
                cited = json.dumps([K["claims"][x] for x in ok_ids], ensure_ascii=False).replace(",", "")
                cited_nums = _nums(cited) | set(re.findall(r"\d+(?:\.\d+)?", cited))
                for x in val.get("issues", []):
                    m = re.match(r"untraceable number: (.+)$", x)
                    if m and (m.group(1).rstrip(".,%").replace(",", "") in cited_nums
                              or rounded_from(m.group(1).rstrip(".,%").replace(",", ""), cited_nums)):
                        continue
                    issues.append(f"{tag}: {x}")
    # principle B13/B14 (pattern library): every skills-section item is VISIBLY demonstrated by a printed project — named in a
    # bullet or stack line (a reader cannot see claim tags). Required verified JD skills are exempt (ATS gate).
    sid = {x["skill_id"]: x["name"] for x in K["skills"] if x.get("skill_id")}
    shown = set()
    for pr in projs:
        for b in pr.get("bullets") or []:
            for cid in b.get("claim_ids") or []:
                shown |= {sid[x] for x in (K["claims"].get(cid) or {}).get("skill_ids") or [] if x in sid}
    shown_text = ats.norm(" ".join(b["text"] for pr in projs for b in pr.get("bullets") or []) + " " +
                          " ".join(x for pr in projs for x in pr.get("stack") or []))
    printed_items = set()
    for line in out.get("skills") or []:
        issues += [f"skills label {line['label']!r}: {h}" for h in bh(line["label"])]
        for it in line["items"]:
            n = ats.norm(it)
            issues += [f"skills item {it!r}: {h}" for h in bh(it)]
            if n not in forms:
                issues.append(f"skills: {it!r} is not in the verified skills catalogue (copy names exactly)")
            elif n in printed_items:
                issues.append(f"skills: {it!r} repeated")
            elif forms[n] not in required and not any(ats._skill_rx(a).search(shown_text) for a, canon in forms.items() if canon == forms[n]) \
                    and not (forms[n] in shown and stem_shown(forms[n], shown_text)):
                issues.append(f"skills: {it!r} is not demonstrated by any printed project (drop it, or show it in a bullet)")
            printed_items.add(n)
    body = ats.norm(" ".join(b["text"] for pr in projs for b in pr.get("bullets") or []) + " " +
                    " ".join(x for pr in projs for x in pr.get("stack") or []))
    for r in required:
        f = [a for a, canon in forms.items() if canon == r]
        if not any(a in printed_items for a in f) and not any(ats._skill_rx(a).search(body) for a in f):
            issues.append(f"required verified skill {r!r} is not printed (add it to the skills section)")
    return issues


def stem_shown(name: str, text: str) -> bool:
    """A skill tagged on a cited claim is visibly demonstrated when a content word of its name appears in the printed text in
    any inflection ('classifier' for Classification, 'feature leakage' for Data-leakage prevention)."""
    words = [w for w in re.findall(r"[a-z]{5,}", name.lower()) if w not in ("prevention", "engineering", "learning", "systems")]
    return any(w[:6] in text for w in words)


CATEGORY_HINT = {"cloud-devops": ("cloud", "deploy", "ci", "devops", "infra", "monitor"), "language": ("language",),
                 "backend-web": ("backend", "web", "framework"), "ml-framework": ("framework", "librar"),
                 "ml-technique": ("ml", "method", "learning", "classif"), "genai-systems": ("llm", "ai", "agent"),
                 "data": ("data", "database", "retrieval")}


def ensure_required(K: dict, out: dict, required: list) -> list:
    """Last resort after the retries: add any still-missing verified job skill to the skills section (never unverified),
    on the line whose label fits the skill's category."""
    forms = skill_forms(K)
    cat = {s["name"]: s.get("category") for s in K["skills"]}
    printed = {ats.norm(i) for l in out["skills"] for i in l["items"]}
    added = []
    for r in required:
        if not any(a in printed for a, canon in forms.items() if canon == r):
            hints = CATEGORY_HINT.get(cat.get(r), ())
            line = next((l for l in out["skills"] if any(h in l["label"].lower() for h in hints)), out["skills"][-1])
            line["items"].append(r)
            added.append(r)
    return added


# ------------------------------------------------------------------------------------------ build
def render(spec: dict) -> dict:
    with tempfile.TemporaryDirectory() as td:
        sp, rp = Path(td) / "spec.json", Path(td) / "result.json"
        sp.write_text(json.dumps(spec, ensure_ascii=False))
        subprocess.run([config.load().get("render_python") or config.python_bin(), "-I",
                        str(Path(__file__).with_name("cv_render.py")), str(sp), str(rp)], check=True, timeout=600,
                       capture_output=True)
        return json.loads(rp.read_text())


def _tolerated(x: str) -> bool:
    m = re.search(r"bullet \d+: (\d+) chars > \d+", x)
    return bool(m) and int(m.group(1)) <= MAX_BULLET_CHARS + 15


def _headline_fixable(x: str, attempt: int) -> bool:
    """'none' is resolved by dropping the phrase; 'kb_only' earns one retry (attempt 1), then the phrase is dropped."""
    return x.startswith("headline:") and ("has no supporting evidence" in x or attempt >= 2)


def substantive(K: dict, out: dict, problems: list, pids: list, required: list, allow_ai: bool, attempt: int = 1,
                headline: str | None = None) -> list:
    """Problems that would remain after the deterministic, presentation-only clean-up `build` applies after its last
    attempt (required skills added, skills no printed project demonstrates dropped, small bullet overruns accepted).
    Applied to a copy; empty means another synthesis call cannot improve on the clean-up (owner 2026-12-18: 39% of
    retries were for such issues only). Content pruning is not simulated: a bullet problem always earns a retry."""
    ok = lambda x: re.match(r"skills: '.+' is not demonstrated", x) or _tolerated(x) or _headline_fixable(x, attempt)
    if any(not ok(x) for x in problems):
        return [x for x in problems if not (_tolerated(x) or _headline_fixable(x, attempt))]
    trial = json.loads(json.dumps(out))
    ensure_required(K, trial, required)
    left = verify(K, trial, pids, required, allow_ai)
    undemo = {m.group(1) for x in left for m in [re.match(r"skills: '(.+)' is not demonstrated", x)] if m}
    for line in trial.get("skills") or []:
        line["items"] = [i for i in line["items"] if i not in undemo]
    trial["skills"] = [l for l in trial.get("skills") or [] if l["items"]]
    return [x for x in verify(K, trial, pids, required, allow_ai, headline) if not (_tolerated(x) or _headline_fixable(x, attempt))]


def build(con, posting: dict, jd: dict, template: str, baseline: dict, out_dir: Path, jd_text: str, *, worker_id: str,
          feedback=None, runner=None, tries: int = 3) -> dict:
    """Synthesise, verify (bounded retries with the verifier's findings), render, and write the V2 resume audit."""
    K = kb()
    pids = shortlist(K, baseline)
    relevant = {cid for r in baseline.get("requirements") or [] for cid in r.get("claims") or []}
    dossiers = [dossier(K, p, relevant) for p in pids]
    required = required_keywords(K, jd)
    cat = catalogue(K)
    fb = list(feedback or [])
    allow_ai = employer_asks_ai_tools(jd_text + " " + json.dumps(jd, ensure_ascii=False))
    from . import reflection                       # owner 2026-12-18: the resume writer gets the mandatory + relevant rules too
    rules = reflection.active_generation_rules(con, posting.get("country_code"), f"{posting['title']}\n{(jd_text or '')[:6000]}", "resume")
    hl = role_headline(template, posting["title"])
    out, problems, attempts = None, [], 0
    for attempts in range(1, tries + 1):
        out = llm.run(con, prompt(posting, jd, template, dossiers, required, cat, jd_text, fb or None, rules), SCHEMA,
                      worker_id=worker_id, country=posting["country_code"], task_kind="resume_synthesis",
                      posting_id=posting["posting_id"], runner=runner)
        problems = verify(K, out, pids, required, allow_ai, hl)
        out_dir.mkdir(parents=True, exist_ok=True)
        log = out_dir / "CV_ATTEMPTS.jsonl"
        with log.open("a") as fh:
            fh.write(json.dumps({"attempt": attempts, "problems": problems, "draft": out}, ensure_ascii=False) + "\n")
        if not problems:
            break
        if attempts < tries and not substantive(K, out, problems, pids, required, allow_ai, attempts, hl):
            break  # only issues the deterministic clean-up below removes: another model call would not change the result
        fb = (list(feedback or []) + [{"document": "resume", "problem": p} for p in problems])[:40]
    problems = [x for x in problems if not x.startswith("headline:")]
    added = ensure_required(K, out, required)
    if added:
        problems = verify(K, out, pids, required, allow_ai)
    # still failing: remove the offending bullets (content removal only, never rewriting) while every project keeps >= 2
    # bullets; a project whose heading/context fails, or that would fall below 2 bullets, is dropped if >= 3 remain
    pruned = []
    if problems:
        bad_b = {(m.group(1), int(m.group(2))) for x in problems for m in [re.match(r"(PRJ-\S+) bullet (\d+):", x)] if m}
        bad_p = {m.group(1) for x in problems for m in [re.match(r"(PRJ-\S+) (?:heading|context|stack)\b", x)] if m}
        for pr in out["projects"]:
            keep = [b for i, b in enumerate(pr["bullets"], 1) if (pr["project_id"], i) not in bad_b]
            if len(keep) >= 2:
                pruned += [f"{pr['project_id']} bullet {i}" for i in range(1, len(pr["bullets"]) + 1) if (pr["project_id"], i) in bad_b]
                pr["bullets"] = keep
            else:
                bad_p.add(pr["project_id"])
        if bad_p and len(out["projects"]) - len(bad_p) >= 3:
            pruned += sorted(bad_p)
            out["projects"] = [pr for pr in out["projects"] if pr["project_id"] not in bad_p]
        problems = [x for x in verify(K, out, pids, required, allow_ai)
                    if not (re.search(r"bullet \d+: (\d+) chars > \d+", x) and int(re.search(r": (\d+) chars", x).group(1)) <= MAX_BULLET_CHARS + 15)]
    # safe deterministic clean-up after the last attempt (presentation only, never facts): drop skills items no printed
    # project demonstrates; a bullet a few characters over the hard limit is accepted (page fit still applies)
    if problems:
        undemo = {m.group(1) for x in problems for m in [re.match(r"skills: '(.+)' is not demonstrated", x)] if m}
        for line in out["skills"]:
            keep = [i for i in line["items"] if i not in undemo]
            pruned += [i for i in line["items"] if i in undemo]
            line["items"] = keep
        out["skills"] = [l for l in out["skills"] if l["items"]]
        problems = [x for x in verify(K, out, pids, required, allow_ai)
                    if not (re.search(r"bullet \d+: (\d+) chars > \d+", x) and int(re.search(r": (\d+) chars", x).group(1)) <= MAX_BULLET_CHARS + 15)]
    disp = K["display"]
    projects = []
    for pr in out["projects"]:
        pid = pr["project_id"]
        if pid not in K["projects"]:
            continue
        d = disp.get(pid, {})
        projects.append({"project_id": pid, "title": pr["heading"], "context": pr["context"], "stack": pr["stack"],
                         "dates": d.get("dates") or "", "url": d.get("url"),
                         "section": d.get("section") or ("research" if K["projects"][pid].get("classification") == "academic_research" else "projects"),
                         "bullets": [{"bullet_id": f"CV2-{pid[4:]}-{i}", "text": b["text"].strip(), "claim_ids": b["claim_ids"]}
                                     for i, b in enumerate(pr["bullets"], 1)]})
    max_pages = 1        # policy: one page; a half-empty second page reads as overflow
    stem = f"{posting['posting_id']}_{template}"
    skills = [[l["label"], l["items"]] for l in out["skills"]]
    lead = projects[0]["section"] if projects else "projects"           # evidence sections in relevance order
    ev = ["research", "projects"] if lead == "research" else ["projects", "research"]
    # skills directly after education for every role (approved reference layout)
    sections = ["education", "skills"] + ev + ["experience"]
    pres = presentation(template, posting["title"])
    hs = headline_support(K, out, pids, hl)
    keep = [h["phrase"] for h in hs if h["status"] in ("printed", "unchecked")]
    headline_dropped = [h["phrase"] for h in hs if h["status"] not in ("printed", "unchecked")]
    if len(headline_dropped) * 2 >= len(hs) and hs:      # most of the role headline unsupported: strongest truthful alternative
        keep = fallback_phrases(K, out, pids, f"{posting['title']} {jd_text or ''}", keep)
    pres["headline"] = " · ".join(x for x in (DEGREE(), join_phrases(keep)) if x)
    av = config.load().get("availability") or {}
    if av.get("confirmed") and AVAILABILITY_ASKED.search(jd_text or ""):     # owner-confirmed availability, only where asked
        pres["education_extra"] = [x for x in (f"Expected graduation: {DEGREE_DATES()}" if DEGREE_DATES() else "",
                                                   av.get('statement', '').replace('September', 'Sep')) if x]
    res = render({"kb_runtime": str(config.kb_runtime_dir()), "kb_dir": str(config.kb_data_dir()), "template": template,
                  "sections": sections, **pres,
                  "out_dir": str(out_dir), "stem": stem, "max_pages": max_pages, "min_bullets": 2,
                  "projects": projects, "skills": skills})
    kept = {b["bullet_id"] for p in res["projects"] for b in p["bullets"]}
    if res["dropped"]:                         # a bullet cut for page fit may have been a headline phrase's only support
        fitted = {"projects": [{"project_id": p["project_id"], "stack": p["stack"],
                                "bullets": [b for b in p["bullets"] if b["bullet_id"] in kept]} for p in projects]}
        hs2 = headline_support(K, fitted, pids, join_phrases(keep)) if keep else []
        lost = [h["phrase"] for h in hs2 if h["status"] not in ("printed", "unchecked")]
        if lost:
            keep = [x for x in keep if x not in lost]
            headline_dropped += lost
            hs = hs2
            pres["headline"] = " · ".join(x for x in (DEGREE(), join_phrases(keep)) if x)
            res = render({"kb_runtime": str(config.kb_runtime_dir()), "kb_dir": str(config.kb_data_dir()), "template": template,
                          "sections": sections, **pres, "out_dir": str(out_dir), "stem": stem, "max_pages": max_pages,
                          "min_bullets": 2, "projects": projects, "skills": skills})
            kept = {b["bullet_id"] for p in res["projects"] for b in p["bullets"]}
    bullets = []
    for p in projects:
        for b in p["bullets"]:
            if b["bullet_id"] in kept:
                cs = [K["claims"][c] for c in b["claim_ids"] if c in K["claims"]]
                bullets.append({"bullet_id": b["bullet_id"], "project_id": p["project_id"], "text": b["text"],
                                "claim_ids": b["claim_ids"], "evidence_ids": sorted({e for c in cs for e in c.get("evidence_ids") or []}),
                                "required_limitations": "; ".join(sorted({c.get("limitations") for c in cs if c.get("limitations")}))[:600]})
    printed = [p for p in projects if any(b["project_id"] == p["project_id"] for b in bullets)]
    issues = list(problems)
    audit = {"cv_policy": POLICY, "generator": GENERATOR, "jd": baseline.get("jd"), "template": template, "max_pages": max_pages,
             "dropped_for_fit": res["dropped"], "ats": res["ats"],
             "validation": {"issues": issues, "warnings": ([f"added required verified skills after retries: {added}"] if added else []) +
                                                          ([f"removed after retries (skills / bullets / projects): {pruned}"] if pruned else []),
                            "unsupported_claims": len([i for i in issues if "number" not in i]),
                            "untraceable_numbers": len([i for i in issues if "untraceable number" in i])},
             "projects": [{"project_id": p["project_id"], "name": K["projects"][p["project_id"]].get("name"), "heading": p["title"],
                           "context": p["context"], "stack": p["stack"], "dates": p["dates"], "url": p["url"]} for p in printed],
             "bullets": bullets, "skills": skills, "positioning": out.get("positioning"),
             "shortlist": pids, "required_verified_skills": required, "synthesis_attempts": attempts,
             "headline": pres["headline"], "headline_support": hs, "headline_dropped": headline_dropped,
             "employer_asks_ai_tools": allow_ai,
             "presentation_role": role_for(template, posting["title"]), "sections": sections,
             "pattern_library": json.loads((PATTERNS / "PROFESSIONAL_RESUME_PATTERN_LIBRARY.json").read_text())["meta"].get("version"),
             "requirements": baseline.get("requirements"), "fit": baseline.get("fit"), "generated": True,
             "eligibility_risk": baseline.get("eligibility_risk", []),
             "kb_baseline": {"bullets": [b["bullet_id"] for b in baseline.get("bullets", [])],
                             "projects": [p["project_id"] for p in baseline.get("projects", [])]}}
    (out_dir / f"{stem}_AUDIT.json").write_text(json.dumps(audit, indent=1, ensure_ascii=False))
    (out_dir / "AUDIT.json").write_text(json.dumps(audit, indent=1, ensure_ascii=False))
    return audit


def records_for_review(audit: dict, limit: int = 9000) -> dict:
    K = kb()
    out = {p["project_id"]: record_text(K, p["project_id"], limit) for p in audit.get("projects", [])}
    # the reviewer sees every cited claim with the same fields the writer saw (implementation_details, algorithm, ...):
    # without them a detail the writer took from a cited claim was reported as unsupported (2026-12-18)
    cited = sorted({cid for b in audit.get("bullets", []) for cid in b.get("claim_ids", [])})
    out["cited_claims_as_given_to_the_writer"] = [
        {k: str(c.get(k))[:n] for k, n in CLAIM_FIELDS.items() if c.get(k) not in (None, "", [])}
        for c in (K["claims"].get(cid) for cid in cited) if c]
    return out


def use_approved(src_dir: str, baseline: dict, out_dir: Path, stem: str) -> dict:
    """Owner-approved resume (2026-12-17): reuse the approved files exactly; never regenerate them. The audit keeps the claim
    ids per bullet so letters, answers, the ATS gate and the reviewer see the same evidence."""
    import shutil
    src = Path(src_dir)
    a = json.loads((src / "OWNER_REVIEW_AUDIT.json").read_text())
    out_dir.mkdir(parents=True, exist_ok=True)
    for ext in ("pdf", "docx", "txt", "html"):
        f = next(src.glob(f"*.{ext}"), None)
        if f:
            shutil.copy2(f, out_dir / f"{stem}.{ext}")
    audit = {"cv_policy": POLICY, "generator": "cv-v2/owner-approved", "approved_from": str(src), "jd": baseline.get("jd"),
             "template": a["template"], "max_pages": 1, "dropped_for_fit": [], "ats": a["ats"],
             "validation": {"issues": [], "warnings": [], "unsupported_claims": 0, "untraceable_numbers": 0},
             "projects": a["projects"], "bullets": a["bullets"], "skills": a["skills"], "requirements": baseline.get("requirements"),
             "fit": baseline.get("fit"), "generated": True, "eligibility_risk": baseline.get("eligibility_risk", [])}
    (out_dir / f"{stem}_AUDIT.json").write_text(json.dumps(audit, indent=1, ensure_ascii=False))
    (out_dir / "AUDIT.json").write_text(json.dumps(audit, indent=1, ensure_ascii=False))
    return audit

"""Evidence-bound resume assembly, rendering (HTML->PDF via Chromium, DOCX via python-docx) and audit.

    python -m career_kb.resume --kb KB --jd JD.json --template B_LLM_GENAI_ENGINEER --out DIR [--provider minilm]

Selection (documented in RESUME_AI_INTEGRATION_GUIDE.md):
  relevance  per claim from requirement-level retrieval (mandatory 1.0, preferred 0.6; 1/rank decay) + role-tag fit
  score      = Σ WEIGHTS · features − redundancy penalty (shared claims / skill overlap with chosen bullets)
  projects   ranked by best bullets + template prior; bullets per project capped by importance;
  fit        render, count pages, drop the lowest-scoring bullet until the page budget holds.
Every bullet line in the output is an approved bullet-bank variant (traceable by id); the candidate-facing
document carries no ids; the audit report carries all of them.
"""
from __future__ import annotations

import argparse
import html
import json
import re
import subprocess
import sys
import tempfile
from pathlib import Path

from .adapter import RESUME_PUBLICATION_OK, CareerCorpus
from .retrieve import CareerRetriever
from .templates import LAYOUT, OWNERSHIP_SCORE, TEMPLATES, WEIGHTS

# Too granular / internal / vendor-branded for a skills line (still retrievable as evidence).
SKILL_HIDE = {"SKL-claude-code", "SKL-launchd", "SKL-macos-seatbelt", "SKL-numerical-verification", "SKL-bootstrap-statistics",
              "SKL-debugging", "SKL-technical-writing", "SKL-technical-planning", "SKL-product-planning", "SKL-research-methodology",
              "SKL-data-labeling", "SKL-statistical-analysis", "SKL-ghcr", "SKL-docker-compose", "SKL-gradio", "SKL-mediapipe",
              "SKL-unittest", "SKL-alpaca-api", "SKL-google-maps-api", "SKL-threejs", "SKL-safety-critical-design",
              "SKL-embedded-serial-protocols", "SKL-imbalanced-learn", "SKL-classification", "SKL-reproducibility",
              "SKL-checkpointing", "SKL-model-selection", "SKL-git", "SKL-hugging-face-hub", "SKL-llama-cpp", "SKL-ollama",
              "SKL-gcs", "SKL-cloud-sql", "SKL-gcp-secret-manager", "SKL-linux-security", "SKL-matplotlib", "SKL-claude-api",
              "SKL-gemini-api", "SKL-openai-api", "SKL-qwen", "SKL-gemma", "SKL-exploratory-data-analysis",
              "SKL-backtesting", "SKL-financial-data", "SKL-inference-optimization"}
# Thin evidence: listed only when the JD names them.
SKILL_JD_ONLY = {"SKL-grafana", "SKL-prometheus", "SKL-reranking", "SKL-multi-gpu", "SKL-monitoring"}
STRENGTH = {"none": 0, "weak": 0.3, "moderate": 0.7, "strong": 1.0}
CAT_LABEL = {"language": "Languages", "ml-framework": "ML frameworks", "ml-technique": "ML / LLM methods",
             "genai-systems": "LLM systems", "backend-web": "Backend & web", "data": "Data",
             "cloud-devops": "Cloud & DevOps", "hpc": "HPC & GPU", "testing-security": "Testing & security",
             "robotics": "Robotics", "cs-fundamentals": "CS fundamentals"}
NUM_RE = re.compile(r"(?<![\w.])\d[\d,]*(?:\.\d+)?")
PY_RENDER = __import__("os").environ.get("RAI3_PYTHON") or __import__("sys").executable   # interpreter with Playwright + Chromium (--pdf-python)


def load_profile(kb: Path) -> dict:
    prof = json.loads((kb / "00_PROFILE" / "MASTER_CAREER_PROFILE.json").read_text())
    disp = kb / "17_RESUME_TEMPLATES" / "project_display.json"
    prof["_display"] = json.loads(disp.read_text()) if disp.exists() else {}
    return prof


def display(profile: dict, p: dict) -> dict:
    d = profile.get("_display", {}).get(p["project_id"], {})
    return {"title": d.get("title") or p["name"], "dates": d.get("dates") or " – ".join(x for x in (p.get("start_date"), p.get("end_date")) if x),
            "context": d.get("context"), "stack": d.get("stack"), "url": d.get("url", (p.get("repository_urls") or [None])[0]),
            "section": d.get("section") or ("research" if p.get("classification") == "academic_research" else "projects")}


# ------------------------------------------------------------------------- selection
def claim_relevance(retriever: CareerRetriever, jd: dict) -> tuple[dict, list]:
    reqs = [{"id": f"M{i}", "text": t, "mandatory": True} for i, t in enumerate(jd.get("mandatory", []), 1)] + \
           [{"id": f"P{i}", "text": t, "mandatory": False} for i, t in enumerate(jd.get("preferred", []), 1)] + \
           [{"id": f"R{i}", "text": t, "mandatory": False} for i, t in enumerate(jd.get("responsibilities", [])[:8], 1)]
    cov = retriever.coverage(reqs, per_req=6)
    rel: dict[str, float] = {}
    for r in cov:
        w = 1.0 if r["mandatory"] else 0.6
        for rank, cid in enumerate(r["supporting_claim_ids"], 1):
            rel[cid] = rel.get(cid, 0.0) + w / rank
    top = max(rel.values(), default=1.0)
    return {k: v / top for k, v in rel.items()}, cov


def _strip_scheme(url: str) -> str:
    return re.sub(r"^https?://(www\.)?", "", url)


def bullet_text(b: dict, variant: str, long: bool) -> str:
    v = b.get(variant) if variant else None
    return v or (b["medium"] if long else b["short"])


def select(corpus: CareerCorpus, retriever: CareerRetriever, jd: dict, template: str, max_projects=4,
           bullets_cap=None) -> dict:
    from .templates import project_priors
    tpl = {**TEMPLATES[template], "project_prior": project_priors(getattr(corpus, "kb", None) or getattr(corpus, "root", "."), template)}
    rel, cov = claim_relevance(retriever, jd)
    claims = corpus.records["claims"]
    projects = corpus.records["projects"]
    jd_text = " ".join(jd.get("mandatory", []) + jd.get("preferred", []) + jd.get("responsibilities", [])).lower()
    cands = []
    for b in corpus.records["bullets"].values():
        if b.get("status") not in ("approved", "approved_with_context"):
            continue
        cs = [claims[c] for c in b["claim_ids"] if c in claims]
        if not cs or not all(c["resume_eligible"] and c.get("publication_status") in RESUME_PUBLICATION_OK for c in cs):
            continue
        tags = set(b.get("role_tags") or []) | {t for c in cs for t in c.get("role_tags") or []}
        f = {"relevance": max(rel.get(c["claim_id"], 0.0) for c in cs),
             "project_prior": tpl["project_prior"].get(b.get("project_id") or cs[0]["project_id"], 0.3),
             "strength": max(STRENGTH[c["evidence_strength"]] for c in cs),
             "ownership": max(OWNERSHIP_SCORE.get(c["contribution_type"], 0.3) for c in cs),
             "result": (0.5 if all(c.get("claim_category") == "experimental" or c.get("evaluation_kind") in ("exploratory", "dev_only")
                                   for c in cs) else 1.0)
                       if any(c.get("metric_value") not in (None, "", "unknown") or c.get("result") for c in cs) else 0.3,
             "depth": 1.0 if any(c.get("implementation_details") or c.get("algorithm") for c in cs) else 0.4,
             "recency": 1.0 if any(str(c.get("date") or "").startswith("2026") for c in cs) else 0.6}
        f["relevance"] = min(1.0, f["relevance"] + 0.25 * len(tags & set(tpl["role_tags"])) / max(1, len(tpl["role_tags"])))
        score = sum(WEIGHTS[k] * v for k, v in f.items())
        cands.append({"bullet": b, "claims": cs, "score": score, "features": f,
                      "skills": {s for c in cs for s in c.get("skill_ids") or []},
                      "project_id": b.get("project_id") or cs[0]["project_id"]})
    by_proj: dict[str, list] = {}
    for c in sorted(cands, key=lambda x: -x["score"]):
        by_proj.setdefault(c["project_id"], []).append(c)
    proj_rank = sorted(by_proj, key=lambda p: -(sum(x["score"] for x in by_proj[p][:3]) / 3 + 0.3 * tpl["project_prior"].get(p, 0.3)))
    chosen_proj = proj_rank[:max_projects]
    picked = []
    for p in chosen_proj:
        imp = projects.get(p, {}).get("importance")
        cap = (bullets_cap or {}).get(p) or {"flagship": 5, "major": 4}.get(imp, 3)
        mine = []
        for c in by_proj[p]:
            red = 0.0
            for o in picked + mine:
                if set(c["bullet"]["claim_ids"]) & set(o["bullet"]["claim_ids"]):
                    red = 1.0
                    break
                if c["skills"] and o["skills"]:
                    red = max(red, len(c["skills"] & o["skills"]) / len(c["skills"] | o["skills"]))
            c["adjusted"] = c["score"] - WEIGHTS["redundancy_penalty"] * red
            if red < 1.0:
                mine.append(c)
        mine = sorted(mine, key=lambda x: -x["adjusted"])[:cap]
        picked += mine
    return {"template": template, "coverage": cov, "relevance": rel, "projects": chosen_proj,
            "bullets": picked, "jd_terms": jd_text}


# One-word aliases that are ordinary English in a job description: they still order the default skill lines, but they never
# pull in a hidden or out-of-template skill. (The V3 ATS gate, rai3/ats.py, enforces coverage with the same list.)
GENERIC_ALIASES = {"security", "evaluation", "evals", "statistics", "containers", "containerization", "rest", "sandbox",
                   "grounding", "transformers", "distillation", "ablation", "bootstrap", "interpretability", "observability",
                   "agentic", "github", "torch", "seatbelt", "ts", "js", "mil"}


def _acronym_of(short: str, long: str) -> bool:
    """'rag' is the acronym of 'retrieval-augmented generation'; 'llms' of 'large language models'."""
    words = [w for w in re.split(r"[\s\-/]+", long.lower()) if w]
    sh = re.sub(r"[^a-z0-9]", "", short.lower())
    return len(words) >= 2 and len(sh) >= 2 and "".join(w[0] for w in words) in (sh, sh.rstrip("s"))


def _title(long: str) -> str:
    return re.sub(r"(^|[\s\-])([a-z])", lambda m: m.group(1) + m.group(2).upper(), long)


def skill_display(s: dict, jd_text: str) -> str:
    """ATS wording for a JD-named skill: print the abbreviation AND the full term when the KB records both
    ('Retrieval-Augmented Generation (RAG)'). Only forms already recorded for this verified skill are used."""
    name, forms = s["name"], [s["name"], *s.get("aliases", [])]
    def in_jd(a):
        return bool(re.search(r"(?<![\w+#])" + re.escape(a.lower()) + r"(?![\w+#])", jd_text))
    for long in forms:                                  # the printed name is the abbreviation
        if long != name and _acronym_of(name, long):
            return f"{_title(long)} ({name})"
    for short in forms:                                 # the printed name is the full term
        if short != name and _acronym_of(short, name):
            return f"{name} ({short.upper()})"
    for short in s.get("aliases", []):                  # the JD uses an abbreviation recorded as another alias (GCP, SFT)
        if in_jd(short) and any(_acronym_of(short, o) for o in forms if o != short):
            return f"{name} ({short.upper()})"
    return name


def choose_skills(corpus: CareerCorpus, template: str, jd_text: str, picked: list, per_line=8) -> list[tuple[str, list[str]]]:
    """Skill lines. Every resume-eligible skill the JD names is printed (never cut by the per-line budget, and added under
    its own category when the template would not list that category); nothing that is not resume-eligible is ever printed.
    Returns display names; SKILL_CANON maps a display name back to the canonical skill name for validation."""
    tpl = TEMPLATES[template]
    def in_jd(a):
        return bool(re.search(r"(?<![\w+#])" + re.escape(a.lower()) + r"(?![\w+#])", jd_text))
    def named(s):
        return any(in_jd(a) for a in [s["name"], *s.get("aliases", [])] if len(a) > 1)
    def named_exactly(s):                              # by its own name or a specific alias, not an everyday one-word synonym
        return any(in_jd(a) for a in [s["name"], *[x for x in s.get("aliases", []) if " " in x or "-" in x or x.lower() not in GENERIC_ALIASES]]
                   if len(a) > 1)
    # A skill kept off the default skills line (too granular / internal) is still printed when the JD asks for it by name.
    skills = [s for s in corpus.records["skills"].values()
              if s.get("resume_eligible") and (s["skill_id"] not in SKILL_HIDE or named_exactly(s))]
    used = {s for p in picked for s in p["skills"]}
    def show(s):
        d = skill_display(s, jd_text) if named(s) else s["name"]
        SKILL_CANON[d] = s["name"]
        return d
    lines = []
    for cat in tpl["skill_categories"]:
        cs = [s for s in skills if s["category"] == cat]
        cs.sort(key=lambda s: (not named(s), s["skill_id"] not in used, {"strong": 0, "moderate": 1}.get(s["best_evidence_strength"], 2), s["name"].lower()))
        cs = [s for s in cs if named(s) or (s["skill_id"] not in SKILL_HIDE and s["skill_id"] not in SKILL_JD_ONLY
                                            and (s["skill_id"] in used or s["best_evidence_strength"] == "strong"))]
        keep = max(per_line, min(12, sum(1 for s in cs if named_exactly(s))))   # JD-named skills are not truncated (bounded)
        if cs:
            lines.append((CAT_LABEL.get(cat, cat), [show(s) for s in cs[:keep]]))
    # JD-named verified skills whose category this template does not list: one compact line, so they cost one line at most
    extra = sorted((s for s in skills if s["category"] not in tpl["skill_categories"] and named_exactly(s)), key=lambda s: s["name"].lower())
    if extra:
        lines.append(("Additional", [show(s) for s in extra[:12]]))
    return lines


SKILL_CANON: dict = {}


# ------------------------------------------------------------------------- rendering
CSS = """
@page { size: Letter; margin: %(t)sin %(r)sin %(b)sin %(l)sin; }
body { font-family: %(font)s; font-size: %(body)spt; line-height: 1.22; color: #111; margin: 0; }
h1 { font-size: %(name)spt; margin: 0 0 2pt 0; text-align: center; letter-spacing: 0.5pt; }
.contact { text-align: center; font-size: 9.2pt; margin-bottom: 4pt; }
.contact a { color: #111; text-decoration: none; }
h2 { font-size: %(head)spt; text-transform: uppercase; border-bottom: 0.8pt solid #333; margin: 7pt 0 3pt 0; padding-bottom: 1pt; letter-spacing: 0.4pt; }
.row { display: flex; justify-content: space-between; align-items: baseline; }
.row .l { font-weight: bold; } .row .r { white-space: nowrap; padding-left: 8pt; }
.sub { display: flex; justify-content: space-between; font-style: italic; font-size: 9.4pt; }
.ctx { font-style: italic; font-size: 9.2pt; }
.nw { white-space: nowrap; }
a { white-space: nowrap; hyphens: none; }
body { hyphens: manual; }
ul { margin: 1pt 0 4pt 0; padding-left: 13pt; } li { margin: 0 0 1.2pt 0; }
.skills p { margin: 0 0 1.2pt 0; } .stack { font-weight: normal; font-style: italic; font-size: 9.2pt; }
a { color: #111; }
"""


def esc(s):
    return html.escape(s or "")


def nw_hyphens(escaped: str) -> str:
    """Keep hyphenated terms on one line: text extractors read a hyphen at a line end as soft hyphenation and return
    'selftraining' / 'finetuning', which breaks keyword matching in an ATS."""
    return re.sub(r"(?<![\w&;/-])([A-Za-z0-9.]+(?:-[A-Za-z0-9.]+)+)(?![\w-])", r"<span class='nw'>\1</span>", escaped)


def edu_details(e: dict, corpus) -> list:
    """Education lines: always-on resume_details plus conditional_details whose claim is resume-eligible (official record
    ingested via _tools/ingest_record.py). Withheld facts never print while their claim is not eligible."""
    claims = corpus.records["claims"]
    extra = [d["text"] for d in e.get("conditional_details") or [] if claims.get(d.get("claim_id"), {}).get("resume_eligible")]
    return list(e.get("resume_details") or []) + extra


def verified_experience(profile: dict, corpus) -> list:
    """Experience entries print only when every linked claim is resume-eligible (documents on file)."""
    claims = corpus.records["claims"]
    return [x for x in profile.get("experience") or []
            if x.get("claim_ids") and all(claims.get(c, {}).get("resume_eligible") for c in x["claim_ids"])]


def render_html(profile: dict, sel: dict, corpus: CareerCorpus, template: str, long: bool, skill_lines) -> str:
    tpl, L = TEMPLATES[template], LAYOUT
    m = L["margins_in"]
    css = CSS % {"t": m["top"], "r": m["right"], "b": m["bottom"], "l": m["left"], "font": L["font_family"],
                 "body": L["body_pt"], "name": L["name_pt"], "head": L["heading_pt"]}
    h = profile["header"]
    links = " &nbsp;|&nbsp; ".join(f'<a href="{esc(x["url"])}">{esc(x["label"])}</a>' for x in h.get("links", []))
    out = [f"<!DOCTYPE html><html><head><meta charset='utf-8'><title>{esc(h['name'])} — Resume</title><style>{css}</style></head><body>",
           f"<h1>{esc(h['name'])}</h1>",
           f"<div class='contact'>{esc(h.get('location'))} &nbsp;|&nbsp; {esc(h.get('phone'))} &nbsp;|&nbsp; "
           f"<a href='mailto:{esc(h['email'])}'>{esc(h['email'])}</a><br>{links}</div>"]
    projects = corpus.records["projects"]
    groups = {"research": [], "projects": []}
    for pid in sel["projects"]:
        bl = [b for b in sel["bullets"] if b["project_id"] == pid]
        if not bl:
            continue
        key = display(profile, projects[pid])["section"]
        key = key if key in tpl["sections"] else "projects"
        groups[key].append((pid, bl))
    for section in tpl["sections"]:
        if section == "education":
            out.append("<h2>Education</h2>")
            for e in profile["education"]:
                out.append(f"<div class='row'><span class='l'>{esc(e['school'])}</span><span class='r'>{esc(e['place'])}</span></div>")
                out.append(f"<div class='sub'><span>{esc(e['degree'])}</span><span>{esc(e['dates'])}</span></div>")
                details = edu_details(e, corpus)
                if details:
                    out.append("<ul>" + "".join(f"<li>{esc(d)}</li>" for d in details) + "</ul>")
        elif section == "skills":
            out.append("<h2>Technical Skills</h2><div class='skills'>")
            out += [f"<p><b>{esc(lbl)}:</b> " + ", ".join(f"<span class='nw'>{esc(n)}</span>" for n in names) + "</p>" for lbl, names in skill_lines]
            if profile.get("disclosure_line"):
                out.append(f"<p><b>Engineering practice:</b> {esc(profile['disclosure_line'])}</p>")
            out.append("</div>")
        elif section in ("projects", "research") and groups[section]:
            out.append("<h2>" + ("Research Projects" if section == "research" else "Projects") + "</h2>")
            for pid, bl in groups[section]:
                dp = display(profile, projects[pid])
                url = dp["url"]
                link = f"<a href='{esc(url)}'>{esc(_strip_scheme(url))}</a>" if url else ""
                out.append(f"<div class='row'><span class='l'>{esc(dp['title'])}</span><span class='r'>{esc(dp['dates'])}</span></div>")
                sub = " · ".join(esc(x) for x in (dp["context"], ", ".join(dp["stack"] or [])) if x)
                out.append(f"<div class='ctx'>{nw_hyphens(sub)}{' · ' + link if link else ''}</div>")
                out.append("<ul>" + "".join(f"<li>{nw_hyphens(esc(bullet_text(b['bullet'], tpl['variant'], long)))}</li>" for b in bl) + "</ul>")
        elif section == "experience" and verified_experience(profile, corpus):
            out.append("<h2>Professional Experience</h2>")
            for x in verified_experience(profile, corpus):
                out.append(f"<div class='row'><span class='l'>{esc(x['title'])}, {esc(x['org'])}</span><span class='r'>{esc(x['dates'])}</span></div>")
                if x.get("bullets"):
                    out.append("<ul>" + "".join(f"<li>{esc(t)}</li>" for t in x["bullets"]) + "</ul>")
    out.append("</body></html>")
    return "\n".join(out)


def html_to_pdf(html_path: Path, pdf_path: Path, py=PY_RENDER):
    code = ("import sys;from playwright.sync_api import sync_playwright as s\n"
            "p=s().start();b=p.chromium.launch();pg=b.new_page();pg.goto('file://'+sys.argv[1]);"
            "pg.pdf(path=sys.argv[2],format='Letter',prefer_css_page_size=True,print_background=False);b.close();p.stop()")
    subprocess.run([py, "-I", "-c", code, str(Path(html_path).resolve()), str(Path(pdf_path).resolve())], check=True, timeout=120)


def pdf_info(pdf: Path) -> dict:
    info = subprocess.run(["pdfinfo", str(pdf)], capture_output=True, text=True).stdout
    pages = int(re.search(r"Pages:\s+(\d+)", info).group(1))
    text = subprocess.run(["pdftotext", "-layout", str(pdf), "-"], capture_output=True, text=True).stdout
    raw = subprocess.run(["pdftotext", str(pdf), "-"], capture_output=True, text=True).stdout
    uris = len(re.findall(rb"/URI", pdf.read_bytes()))
    fonts = subprocess.run(["pdffonts", str(pdf)], capture_output=True, text=True).stdout
    return {"pages": pages, "text_layout": text, "text": raw, "uri_annotations": uris, "fonts": fonts,
            "page_size": re.search(r"Page size:\s+(.*)", info).group(1).strip()}


def render_docx(profile: dict, sel: dict, corpus: CareerCorpus, template: str, long: bool, skill_lines, path: Path):
    from docx import Document
    from docx.enum.text import WD_ALIGN_PARAGRAPH
    from docx.shared import Inches, Pt
    tpl, L = TEMPLATES[template], LAYOUT
    d = Document()
    cp = d.core_properties
    cp.author = profile['header']['name']; cp.title = 'Resume'; cp.comments = ''
    import datetime as _dt
    cp.created = cp.modified = _dt.datetime.now(_dt.timezone.utc).replace(tzinfo=None)
    for s in d.sections:
        s.page_width, s.page_height = Inches(8.5), Inches(11)
        s.top_margin = s.bottom_margin = Inches(L["margins_in"]["top"])
        s.left_margin = s.right_margin = Inches(L["margins_in"]["left"])
    st = d.styles["Normal"]
    st.font.name, st.font.size = "Arial", Pt(L["body_pt"])

    def para(text="", bold=False, size=None, center=False, italic=False, after=0):
        p = d.add_paragraph()
        p.paragraph_format.space_after, p.paragraph_format.space_before = Pt(after), Pt(0)
        if center:
            p.alignment = WD_ALIGN_PARAGRAPH.CENTER
        if text:
            r = p.add_run(text)
            r.bold, r.italic = bold, italic
            r.font.size = Pt(size or L["body_pt"])
            r.font.name = "Arial"
        return p

    def heading(t):
        p = para(t.upper(), bold=True, size=L["heading_pt"], after=1)
        p.paragraph_format.space_before = Pt(5)

    def bullet(t):
        p = para("• " + t)
        p.paragraph_format.left_indent, p.paragraph_format.first_line_indent = Inches(0.18), Inches(-0.13)

    def hyperlink(p, url, text, size=9.2):
        from docx.opc.constants import RELATIONSHIP_TYPE as RT
        from docx.oxml import OxmlElement
        from docx.oxml.ns import qn
        rid = p.part.relate_to(url, RT.HYPERLINK, is_external=True)
        hl = OxmlElement("w:hyperlink"); hl.set(qn("r:id"), rid)
        r = OxmlElement("w:r"); rpr = OxmlElement("w:rPr")
        sz = OxmlElement("w:sz"); sz.set(qn("w:val"), str(int(size * 2))); rpr.append(sz)
        u = OxmlElement("w:u"); u.set(qn("w:val"), "single"); rpr.append(u)
        r.append(rpr); t = OxmlElement("w:t"); t.text = text; r.append(t); hl.append(r); p._p.append(hl)

    h = profile["header"]
    para(h["name"], bold=True, size=L["name_pt"], center=True)
    para(f"{h.get('location')} | {h.get('phone')} | {h['email']}", size=9.2, center=True)
    lp = para(center=True, after=2)
    for i, x in enumerate(h.get("links", [])):
        if i:
            r = lp.add_run(" | "); r.font.size = Pt(9.2)
        hyperlink(lp, x["url"], x["label"])
    projects = corpus.records["projects"]
    for section in tpl["sections"]:
        if section == "education":
            heading("Education")
            for e in profile["education"]:
                para(f"{e['school']}, {e['place']}", bold=True)
                para(f"{e['degree']} | {e['dates']}", italic=True)
                for x in edu_details(e, corpus):
                    bullet(x)
        elif section == "skills":
            heading("Technical Skills")
            for lbl, names in skill_lines:
                p = para()
                r = p.add_run(lbl + ": "); r.bold = True; r.font.size = Pt(L["body_pt"])
                r2 = p.add_run(", ".join(names)); r2.font.size = Pt(L["body_pt"])
            if profile.get("disclosure_line"):
                p = para()
                r = p.add_run("Engineering practice: "); r.bold = True; r.font.size = Pt(L["body_pt"])
                r2 = p.add_run(profile["disclosure_line"]); r2.font.size = Pt(L["body_pt"])
        elif section in ("projects", "research"):
            items = []
            for pid in sel["projects"]:
                bl = [b for b in sel["bullets"] if b["project_id"] == pid]
                sec = display(profile, projects[pid])["section"]
                sec = sec if sec in tpl["sections"] else "projects"
                if bl and sec == section:
                    items.append((pid, bl))
            if not items:
                continue
            heading("Research Projects" if section == "research" else "Projects")
            for pid, bl in items:
                dp = display(profile, projects[pid])
                para(f"{dp['title']} | {dp['dates']}", bold=True)
                sub = " · ".join(x for x in (dp["context"], ", ".join(dp["stack"] or []), (dp["url"] or "").replace("https://", "")) if x)
                if sub:
                    para(sub, italic=True, size=9.2)
                for b in bl:
                    bullet(bullet_text(b["bullet"], tpl["variant"], long))
        elif section == "experience" and verified_experience(profile, corpus):
            heading("Professional Experience")
            for x in verified_experience(profile, corpus):
                para(f"{x['title']}, {x['org']} | {x['dates']}", bold=True)
                for t in x.get("bullets") or []:
                    bullet(t)
    d.save(path)


# ------------------------------------------------------------------------- validation
def validate_resume(text: str, sel: dict, corpus: CareerCorpus, profile: dict, skill_lines, jd: dict) -> dict:
    issues = []
    claims = corpus.records["claims"]
    allowed_nums = set()
    blobs = [json.dumps(profile, ensure_ascii=False)]
    for b in sel["bullets"]:
        blobs.append(json.dumps(b["bullet"], ensure_ascii=False))
        blobs += [json.dumps(c, ensure_ascii=False) for c in b["claims"]]
    for pid in sel["projects"]:
        blobs.append(json.dumps(corpus.records["projects"].get(pid, {}), ensure_ascii=False))
    hay = " ".join(blobs).replace(",", "")
    flat = " ".join(text.split())
    for n in sorted(set(NUM_RE.findall(flat))):
        if n.replace(",", "") not in hay:
            issues.append(f"untraceable number: {n}")
    claims_all = corpus.records["claims"]
    GLOBAL = {"PRJ-PUBLICPROFILE", "PRJ-EMPLOYMENT", "PRJ-EDUCATION", "PRJ-COURSEWORK"}
    by_proj: dict[str, list[tuple[str, dict]]] = {}
    for b in sel["bullets"]:
        by_proj.setdefault(b["project_id"], []).append(
            (" ".join(bullet_text(b["bullet"], TEMPLATES[sel["template"]]["variant"], False).split()), b["bullet"]))
    warnings = []
    for r in corpus.records["restrictions"].values():
        if not r.get("pattern") or r["kind"] not in ("never_claim", "wording_rule", "metric_condition_required", "context_required"):
            continue
        scope = set()
        for x in r.get("applies_to") or []:
            if x.startswith("PRJ-"):
                scope.add(x)
            elif x in claims_all:
                scope.add(claims_all[x]["project_id"])
        scoped = bool(scope) and not scope & GLOBAL and bool(scope & set(corpus.records["projects"]))
        texts = [(t, b) for p in scope for t, b in by_proj.get(p, [])] if scoped else [(flat, None)]
        try:
            rx = re.compile(r["pattern"], re.I)
        except re.error:
            warnings.append(f"bad pattern {r['restriction_id']}")
            continue
        for t, b in texts:
            m = rx.search(t)
            if not m:
                continue
            msg = f"{r['kind']} {r['restriction_id']}: {m.group(0)[:60]!r}"
            if r["kind"] in ("never_claim", "wording_rule"):
                issues.append(msg)
            elif b is not None and "[conditions-in-text]" not in (b.get("notes") or ""):
                # Condition-bearing metric in a bullet whose text was never reviewed for its condition: hard fail.
                issues.append(msg + f" in {b['bullet_id']} (condition not reviewed in text)")
            else:
                warnings.append(msg)
            break
    eligible = {s["name"] for s in corpus.records["skills"].values() if s.get("resume_eligible")}
    for _, names in skill_lines:
        for n in names:
            if SKILL_CANON.get(n, n) not in eligible:
                issues.append(f"skill not resume-eligible: {n}")
    for b in sel["bullets"]:
        for c in b["claims"]:
            if not c["resume_eligible"]:
                issues.append(f"non-eligible claim {c['claim_id']}")
    return {"issues": issues, "warnings": warnings, "unsupported_claims": len([i for i in issues if not i.startswith("untraceable number")]),
            "untraceable_numbers": len([i for i in issues if i.startswith("untraceable number")])}


SENIOR_TITLE = re.compile(r"\b(senior|sr\.?|staff|principal|lead|manager|director|head of)\b", re.I)
PHD = re.compile(r"\bph\.?\s?d\b|\bdoctora", re.I)


# Owner policy (2026-12-12): no professional experience yet, so an explicit minimum of 2+ years is a hard blocker;
# exactly 1 year is a stretch the owner decides. Configurable.
REJECT_MIN_YEARS = 2


def fit_assessment(coverage: list[dict], jd: dict, profile: dict, reject_min_years: int = REJECT_MIN_YEARS) -> dict:
    """Decide whether a resume should be generated at all. Hard blockers come from mandatory requirements only.
    verdict: not_eligible (do not generate) | stretch (owner decides; missing required tech, location, clearance) |
    review (experience wording needs owner judgement) | weak_fit | partial_fit | good_fit.
    Experience: only an explicit mandatory professional-experience minimum >= REJECT_MIN_YEARS rejects; "or equivalent",
    flexible ("typically/ideally"), skill-years and 1-year requirements go to review; preferred-only years are notes."""
    from .lexicon import HARD_QUALIFIERS, experience_requirement
    blockers, stretch, review = [], [], []
    title = jd.get("title") or ""
    if SENIOR_TITLE.search(re.sub(r"member of (the )?technical staff", "", title, flags=re.I)) or jd.get("seniority") in ("senior", "staff", "principal"):
        blockers.append({"kind": "seniority", "text": title})
    loc = str(jd.get("location") or "")
    NON_US = r"\b(canada|toronto|vancouver|montreal|china|shanghai|beijing|hong kong|singapore|india|bangalore|bengaluru|hyderabad|" \
             r"united kingdom|uk|london|europe|emea|germany|berlin|munich|france|paris|netherlands|amsterdam|ireland|dublin|" \
             r"sweden|stockholm|switzerland|zurich|spain|poland|israel|tel aviv|japan|tokyo|korea|seoul|australia|sydney|mexico|brazil)\b"
    if loc and re.search(NON_US, loc, re.I) and not re.search(r"\b(united states|usa|remote[- ]us)\b", loc, re.I):
        stretch.append({"kind": "location outside the US (work authorization decided by owner)", "text": loc[:160]})
    if re.search(r"preference for senior|seeking experienced|senior engineers preferred", " ".join(
            [str(jd.get("seniority") or "")] + [r["text"] for r in coverage]), re.I):
        stretch.append({"kind": "posting prefers senior/experienced engineers", "text": str(jd.get("seniority") or "")[:160]})
    for r in coverage:
        if not r.get("mandatory", True):
            continue
        q = set(r.get("qualifiers") or [])
        yrs = None
        xr = experience_requirement(r["text"], True) if "years_of_experience" in q else None
        if xr:
            item = {"id": r["requirement_id"], "text": r["text"][:160], "years": xr["years"], "experience_kind": xr["kind"]}
            if xr["kind"] == "mandatory_professional" and xr["years"] >= reject_min_years:
                blockers.append({"kind": f"{xr['years']}+ years professional experience (mandatory)", **item})
            elif xr["kind"] in ("mandatory_professional", "mandatory_skill_years", "mandatory_with_equivalent", "flexible"):
                review.append({"kind": {"mandatory_professional": "1 year professional experience (mandatory; projects do not convert)",
                                        "mandatory_skill_years": f"{xr['years']}+ years with a skill: project/course duration is not professional years",
                                        "mandatory_with_equivalent": f"{xr['years']}+ years or equivalent: owner judges whether academic/project work qualifies",
                                        "flexible": f"flexible wording ('typically/ideally {xr['years']}+ years')"}[xr["kind"]], **item})
        # PhD is a blocker only when it is the sole acceptable degree ("B.S., M.S., or Ph.D." / "Master/PhD" are not).
        if PHD.search(r["text"]) and not re.search(r"\b(bachelor\w*|master\w*|b\.?s\.?|m\.?s\.?|b\.?e\.?|undergraduate)(?![a-z])", r["text"], re.I):
            blockers.append({"kind": "phd_required", "id": r["requirement_id"], "text": r["text"][:160]})
        if r["support"] in ("not_demonstrated", "theoretical_exposure") and r.get("terms_missing"):
            stretch.append({"kind": "required technology not evidenced: " + ", ".join(r["terms_missing"][:4]),
                            "id": r["requirement_id"], "text": r["text"][:160]})
        for h in sorted(q & (HARD_QUALIFIERS - {"years_of_experience", "advanced_degree"} - ({"industry_employment"} if xr else set()))):
            if r["support"] == "not_demonstrated":
                (blockers if h in ("people_management",) else stretch).append(
                    {"kind": h, "id": r["requirement_id"], "text": r["text"][:160]})
    mand = [r for r in coverage if r.get("mandatory", True) and r["support"] != "unknown"]
    dem = [r for r in mand if r["support"].startswith("demonstrated") or r["support"] == "directly_demonstrated"]
    ratio = len(dem) / len(mand) if mand else 0.0
    pending = [f"{e.get('degree')} ({e.get('school')}): {e.get('status')}" for e in profile.get("education", [])
               if e.get("status") not in ("verified",)]
    notes = [{"id": r["requirement_id"], "text": r["text"][:160], "experience_kind": "preferred_only"} for r in coverage
             if not r.get("mandatory", True) and (experience_requirement(r["text"], False) or {}).get("kind") == "preferred_only"]
    verdict = "not_eligible" if blockers else ("stretch" if stretch else "review" if review else
                                               ("good_fit" if ratio >= 0.6 else "partial_fit" if ratio >= 0.4 else "weak_fit"))
    return {"verdict": verdict, "blockers": blockers, "stretch": stretch, "review": review, "notes": notes,
            "mandatory_demonstrated": len(dem),
            "mandatory_assessed": len(mand), "mandatory_coverage": round(ratio, 3), "pending_documents": pending}


def build_resume(kb: Path, jd: dict, template: str, out: Path, provider="minilm", max_pages=None, long=False,
                 retriever=None, corpus=None, max_projects=4, force=False) -> dict:
    from .index import open_index
    corpus = corpus or CareerCorpus.load(kb)
    idx = None
    if retriever is None:
        idx = open_index(kb, "resume", provider, corpus)
        retriever = CareerRetriever(idx)
    profile = load_profile(kb)
    max_pages = max_pages or (2 if TEMPLATES[template].get("allow_two_pages") and jd.get("two_page_ok") else LAYOUT["max_pages_default"])
    sel = select(corpus, retriever, jd, template, max_projects=max_projects)
    out.mkdir(parents=True, exist_ok=True)
    stem = f"{jd.get('jd_id', 'jd')}_{template}"
    fit = fit_assessment(sel["coverage"], jd, profile)
    if fit["verdict"] == "not_eligible" and not force:
        rej = {"jd": {k: jd.get(k) for k in ("jd_id", "company", "title", "url", "role_family", "seniority")}, "template": template,
               "fit": fit, "generated": False,
               "requirements": [{"id": r["requirement_id"], "text": r["text"], "mandatory": r["mandatory"], "support": r["support"],
                                 "reason": r.get("reason")} for r in sel["coverage"]]}
        (out / f"{stem}_REJECTED.json").write_text(json.dumps(rej, indent=2, ensure_ascii=False))
        if idx:
            idx.close()
        return rej
    dropped = []
    for _ in range(40):
        skill_lines = choose_skills(corpus, template, sel["jd_terms"], sel["bullets"])
        page = render_html(profile, sel, corpus, template, long, skill_lines)
        hp, pp = out / f"{stem}.html", out / f"{stem}.pdf"
        hp.write_text(page, encoding="utf-8")
        html_to_pdf(hp, pp)
        info = pdf_info(pp)
        if info["pages"] <= max_pages or len(sel["bullets"]) <= 3:
            break
        worst = min(sel["bullets"], key=lambda b: b.get("adjusted", b["score"]))
        sel["bullets"].remove(worst)
        dropped.append(worst["bullet"]["bullet_id"])
        sel["projects"] = [p for p in sel["projects"] if any(b["project_id"] == p for b in sel["bullets"])]
    render_docx(profile, sel, corpus, template, long, skill_lines, out / f"{stem}.docx")
    val = validate_resume(info["text"], sel, corpus, profile, skill_lines, jd)
    headings_ok = all(re.search(r"(?m)^\s*" + h.upper() + r"\s*$", info["text"].upper()) for h in ("Education", "Technical Skills"))
    headings_ok = headings_ok and bool(re.search(r"(?m)^\s*(RESEARCH PROJECTS|PROJECTS)\s*$", info["text"].upper()))
    ats = {"pages": info["pages"], "page_size": info["page_size"], "selectable_text_chars": len(info["text"]),
           "uri_annotations": info["uri_annotations"], "standard_headings_extracted": headings_ok,
           "name_extracted": profile["header"]["name"] in info["text"], "email_extracted": profile["header"]["email"] in info["text"],
           "fonts": [l.split()[0] for l in info["fonts"].splitlines()[2:] if l.strip()]}
    audit = {"jd": {k: jd.get(k) for k in ("jd_id", "company", "title", "url", "role_family")}, "template": template,
             "max_pages": max_pages, "dropped_for_fit": dropped, "ats": ats, "validation": val,
             "projects": [{"project_id": p, "name": corpus.records["projects"][p]["name"],
                           "why": f"top bullet scores {[round(b['score'], 3) for b in sel['bullets'] if b['project_id'] == p]}"}
                          for p in sel["projects"]],
             "bullets": [{"bullet_id": b["bullet"]["bullet_id"], "text": bullet_text(b["bullet"], TEMPLATES[template]["variant"], long),
                          "claim_ids": b["bullet"]["claim_ids"], "evidence_ids": sorted({e for c in b["claims"] for e in c["evidence_ids"]}),
                          "score": round(b["score"], 4), "features": {k: round(v, 3) for k, v in b["features"].items()},
                          "required_limitations": b["bullet"].get("required_limitations")} for b in sel["bullets"]],
             "requirements": [{"id": r["requirement_id"], "text": r["text"], "mandatory": r["mandatory"], "support": r["support"],
                               "terms_missing": r["terms_missing"], "claims": r["supporting_claim_ids"]} for r in sel["coverage"]],
             "skills": skill_lines,
             "fit": fit, "generated": True,
             "eligibility_risk": [{"id": r["requirement_id"], "text": r["text"], "reason": r.get("reason")} for r in sel["coverage"]
                                  if r["mandatory"] and r.get("qualifiers") and r["support"] == "not_demonstrated"]}
    (out / f"{stem}_AUDIT.json").write_text(json.dumps(audit, indent=2, ensure_ascii=False))
    (out / f"{stem}.txt").write_text(info["text_layout"])
    if idx:
        idx.close()
    return audit


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--kb", required=True)
    ap.add_argument("--jd", required=True)
    ap.add_argument("--template", required=True, choices=sorted(TEMPLATES))
    ap.add_argument("--out", required=True)
    ap.add_argument("--provider", default="minilm")
    ap.add_argument("--pages", type=int)
    a = ap.parse_args(argv)
    audit = build_resume(Path(a.kb), json.loads(Path(a.jd).read_text()), a.template, Path(a.out), a.provider, a.pages)
    print(json.dumps({k: audit[k] for k in ("ats", "validation", "dropped_for_fit")}, indent=2))
    return 0 if not audit["validation"]["issues"] else 1


if __name__ == "__main__":
    sys.exit(main())

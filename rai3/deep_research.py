"""Deep Job Research: discovery BEYOND the configured ATS boards, feeding the same pipeline.

Per country, on a recurring schedule:
  1. Opus (WebSearch + WebFetch, public pages only) looks for currently open full-time early-career AI/ML/software roles in the
     country at employers that are NOT already covered by configured boards: official career sites, Workday / iCIMS /
     SuccessFactors / Oracle / Eightfold / Phenom career pages, graduate programmes, startups, research labs.
  2. Every candidate is VERIFIED at the official employer posting before it enters the pipeline:
       - supported public ATS (Greenhouse/Ashby/Lever/SmartRecruiters) -> the board is validated through its API and
         added to boards_extra_research_<CC>.json, then polled by standard discovery (full board coverage, not one job);
       - Workday career sites -> the public CXS JSON endpoint used by the site itself (title, description, time type);
       - any other official page -> fetched over plain HTTP; must return 200, contain the title, not say it is closed.
     Login walls, CAPTCHAs, 401/403/429 and JavaScript-only pages are never bypassed: such leads are recorded as
     unverifiable for the owner.
  3. Verified postings are ingested with the same dedup (canonical URL / requisition / repost similarity), title and
     full-time filters, and then follow DISCOVERED -> verify -> eligibility -> match -> ... like every other posting.
"""
from __future__ import annotations

import hashlib
import html
import json
import re
from urllib.parse import urlparse

from . import config, db, dedup, discovery, llm, net

RESEARCH_SCHEMA = {
    "type": "object", "additionalProperties": False, "required": ["postings", "boards", "sources_searched"],
    "properties": {
        "postings": {"type": "array", "maxItems": 30, "items": {
            "type": "object", "additionalProperties": False,
            "required": ["company", "title", "location", "official_url", "employment_type", "why_relevant", "sponsorship_evidence"],
            "properties": {"company": {"type": "string"}, "title": {"type": "string"}, "location": {"type": "string"},
                           "official_url": {"type": "string"}, "employment_type": {"type": "string"},
                           "why_relevant": {"type": "string"}, "sponsorship_evidence": {"type": "string"}}}},
        "boards": {"type": "array", "maxItems": 20, "items": {
            "type": "object", "additionalProperties": False, "required": ["ats", "board", "company"],
            "properties": {"ats": {"type": "string", "enum": ["greenhouse", "ashby", "lever", "smartrecruiters"]},
                           "board": {"type": "string"}, "company": {"type": "string"}}}},
        "sources_searched": {"type": "array", "items": {"type": "string"}},
    }}

TARGETS = ("AI Engineer, Machine Learning Engineer, Generative AI / LLM Engineer, Applied AI Engineer, Research Engineer, "
           "NLP Engineer, Deep Learning Engineer, MLOps / ML Platform / AI Infrastructure Engineer, AI Agent Engineer, "
           "AI-focused Software Engineer, relevant Data Scientist / Data Engineer, graduate and early-career technology programmes, "
           # owner 2026-12-16: permanent MLOps / DevOps / Cloud / ML-infrastructure / reliability search families
           "MLOps / Machine Learning Operations / ML Platform / ML Systems / ML Infrastructure / Model Deployment or Serving Engineer, "
           "DevOps / Cloud / Cloud Infrastructure / Platform / CI/CD / Build and Release / Cloud Automation Engineer, "
           "AI Infrastructure / AI Platform / LLM Infrastructure / GPU Infrastructure / HPC Software / Research Infrastructure / "
           "AI Deployment / AI Systems Engineer, junior or graduate Site Reliability Engineer, Infrastructure Software Engineer, "
           "Production Engineer, Developer Productivity Engineer, Software or Test Automation Engineer "
           "(including regional equivalents such as 'Graduate Cloud Engineer', 'Junior DevOps Engineer (m/w/d)', 'Platform Engineer - Graduate Scheme')")


def research_prompt(country: str, covered: list, focus: str, lessons: list) -> str:
    cc = config.country_config(country)
    return f"""Find currently OPEN, FULL-TIME job postings in {cc['name']} suitable for a candidate graduating in 2027
(master's in AI; early-career; strong LLM / ML / full-stack AI project work; no multi-year professional experience).
Target roles: {TARGETS}.
{llm.GUARD}
Rules:
- Use WebSearch/WebFetch on PUBLIC pages only. Never use LinkedIn, Indeed, Glassdoor or any page requiring login.
- Prefer the employer's OFFICIAL posting URL (company career site, Workday myworkdayjobs.com, iCIMS, SuccessFactors, Oracle,
  Eightfold, Phenom, Greenhouse/Ashby/Lever/SmartRecruiters). Aggregator links only to find the official URL.
- Go BEYOND these already-covered employers: {", ".join(covered[:120])}.
- Include startups, established tech companies, banks/industry with AI teams, research labs, and graduate programmes
  (e.g. "Graduate Technology Program 2027", "Early Careers Software Engineer").
- Exclude internships, co-ops, part-time, contract, senior/staff/lead/manager roles, and roles requiring 3+ years.
- Location must be in {cc['name']} (or remote explicitly allowing employment from {cc['name']}).
- sponsorship_evidence: quote the posting or employer page if it states visa sponsorship / relocation for visas; else "".
- boards: if an employer uses Greenhouse/Ashby/Lever/SmartRecruiters, also return its board slug (e.g. greenhouse "acme").
- Search focus for this run: {focus}
{('Lessons from previous runs: ' + json.dumps(lessons)) if lessons else ''}
Budget: use at most 8 WebSearch calls and 10 WebFetch calls in total; stop as soon as you have 12 strong candidates.
Do not re-verify employers listed above and do not fetch pages you already fetched in this run.
Return up to 12 postings, the boards, and the list of sources you searched."""


FOCI = ["official career sites of mid-size and large technology employers", "AI and ML startups and scale-ups",
        "graduate / early-career technology programmes for 2027", "Workday / SuccessFactors / iCIMS career sites of enterprises with AI teams",
        "research labs, universities' industry partners and applied-AI companies", "employers with visa sponsorship evidence"]


# --------------------------------------------------------------------------------------- verification at the official posting
def text_of_html(body: str) -> str:
    body = re.sub(r"(?is)<(script|style|noscript)[^>]*>.*?</\1>", " ", body)
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", body))).strip()


def workday(url: str, audit=None):
    """Public Workday CXS JSON (the endpoint the career site itself calls): title, description, location, time type."""
    u = urlparse(url)
    m = re.match(r"^(?:/[a-z]{2}-[A-Z]{2})?/([^/]+)/job/(.+)$", u.path)
    if not m or "myworkdayjobs.com" not in u.netloc:
        return None
    tenant = u.netloc.split(".")[0]
    api = f"https://{u.netloc}/wday/cxs/{tenant}/{m.group(1)}/job/{m.group(2)}"
    d = net.fetch_json(api, ttl_s=3600, audit=audit).get("jobPostingInfo") or {}
    if not d:
        return None
    return {"title": d.get("title", ""), "text": text_of_html(d.get("jobDescription", "")),
            "location": d.get("location") or "", "time_type": d.get("timeType") or "", "posted": d.get("startDate"),
            "external_id": d.get("jobReqId") or d.get("id") or m.group(2)}


CLOSED = re.compile(r"no longer (accepting|available)|position has been filled|job (is )?closed|this job has expired|"
                    r"posting (is )?no longer|page not found", re.I)


def verify_official(c: dict, audit=None) -> tuple[dict | None, str]:
    """Return (verified posting dict, note) or (None, reason). Never bypasses access controls."""
    url = (c.get("official_url") or "").strip()
    if not url.startswith("http"):
        return None, "no official URL"
    host = urlparse(url).netloc.lower()
    if re.search(r"linkedin\.com|indeed\.|glassdoor\.|seek\.com|bayt\.com|naukri", host):
        return None, "aggregator/login platform (manual source)"
    try:
        if "myworkdayjobs.com" in host:
            w = workday(url, audit)
            if not w:
                return None, "workday page not parseable"
            if w["time_type"] and not re.search(r"full", w["time_type"], re.I):
                return None, f"time type {w['time_type']}"
            return {"title": w["title"], "text": w["text"], "location": w["location"] or c.get("location", ""),
                    "external_id": str(w["external_id"]), "ats": "workday", "board": host, "posted": w["posted"]}, "workday cxs"
        st, body = net.fetch(url, ttl_s=3600, accept="text/html,application/xhtml+xml", audit=audit)
    except net.FetchError as e:
        return None, f"fetch failed: {str(e)[:80]}"
    if st != 200:
        return None, f"HTTP {st} (not bypassed)"
    text = text_of_html(body)
    if CLOSED.search(text[:20000]):
        return None, "posting closed"
    words = [w for w in re.findall(r"[a-z]{3,}", (c.get("title") or "").lower()) if w not in ("and", "the", "for", "with")]
    if len(text) < 400 or (words and sum(w in text.lower() for w in words) < max(1, len(words) // 2)):
        return None, "title not found on page (JavaScript-only page or wrong URL)"
    return {"title": c["title"], "text": text[:30000], "location": c.get("location", ""),
            "external_id": hashlib.sha1(url.encode()).hexdigest()[:16], "ats": "web", "board": host, "posted": None}, "official page"


def validate_board(b: dict, audit=None) -> bool:
    try:
        rows = list(discovery.ADAPTERS[b["ats"]](b, audit=audit, ttl=3600))
        return len(rows) > 0
    except Exception:
        return False


def add_research_boards(country: str, boards: list) -> list:
    """Persist validated boards for standard discovery (own file per country: never overwrites agents' files)."""
    p = config.home() / f"boards_extra_research_{country}.json"
    cur = json.loads(p.read_text()) if p.exists() else {"note": "boards found and validated by Deep Job Research", "boards": []}
    have = {(x["ats"], x["board"].lower()) for x in cur["boards"]} | {(x["ats"], x["board"].lower()) for x in discovery.boards_for(country)}
    added = []
    for b in boards:
        k = (b["ats"], b["board"].lower())
        if k not in have:
            cur["boards"].append({"ats": b["ats"], "board": b["board"], "company": b["company"], "countries": [country],
                                  "added_by": f"deep_research {db.now()}"})
            have.add(k)
            added.append(b)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(cur, indent=1))
    tmp.replace(p)
    return added


def covered_companies(con, country: str) -> list:
    names = {b["company"] for b in discovery.boards_for(country)}
    names |= {r[0] for r in con.execute("SELECT DISTINCT company FROM postings WHERE country_code=?", (country,))}
    return sorted(names)


def run(con, country: str, worker_id: str, runner=None, lessons=None) -> dict:
    """One Deep Job Research cycle for a country. Returns a run summary (also stored in deep_research_runs)."""
    audit = lambda a, t, d: (lambda: None)()
    n_prev = con.execute("SELECT COUNT(*) FROM deep_research_runs WHERE country=?", (country,)).fetchone()[0]
    focus = FOCI[n_prev % len(FOCI)]
    started = db.now()
    out = llm.run(con, research_prompt(country, covered_companies(con, country), focus, lessons or []), RESEARCH_SCHEMA,
                  worker_id=worker_id, country=country, task_kind="deep_research", tools=["WebSearch", "WebFetch"], runner=runner,
                  timeout_s=600)
    pats = discovery.country_patterns()
    res = {"focus": focus, "candidates": len(out.get("postings", [])), "verified": 0, "ingested": [], "duplicates": 0,
           "rejected": {}, "boards_added": [], "sources": out.get("sources_searched", [])[:40]}
    # boards first: validated boards give FULL coverage of that employer through standard discovery
    good = [b for b in out.get("boards", []) if validate_board(b, audit)]
    res["boards_added"] = [f"{b['ats']}:{b['board']}" for b in add_research_boards(country, good)]
    for c in out.get("postings", []):
        ok, why = discovery.title_ok(c.get("title", ""))
        if not ok:
            res["rejected"][why] = res["rejected"].get(why, 0) + 1
            continue
        if re.search(r"intern|part[- ]time|contract|temporary", c.get("employment_type", ""), re.I):
            res["rejected"]["not full-time"] = res["rejected"].get("not full-time", 0) + 1
            continue
        v, note = verify_official(c, audit)
        if not v:
            res["rejected"][note] = res["rejected"].get(note, 0) + 1
            continue
        cs = discovery.classify_countries([v["location"], c.get("location", "")], pats)
        if not cs or cs[0] != country:
            res["rejected"]["location not in country"] = res["rejected"].get("location not in country", 0) + 1
            continue
        res["verified"] += 1
        raw = discovery.Raw(v["ats"], v["board"], c["company"], v["external_id"], v["title"] or c["title"],
                            [v["location"] or c.get("location", "")], c["official_url"], c["official_url"], v["text"],
                            v.get("posted"), None, "Full-time", None, None,
                            raw={"deep_research": True, "sponsorship_evidence": c.get("sponsorship_evidence", ""),
                                 "why_relevant": c.get("why_relevant", "")})
        pid, outcome = discovery.ingest(con, raw, country, cs, worker_id)
        if outcome == "new":
            res["ingested"].append(pid)
        else:
            res["duplicates"] += 1
    with db.tx(con):
        con.execute("INSERT INTO deep_research_runs(country, worker_id, started_at, finished_at, focus, candidates, verified,"
                    " ingested, duplicates, boards_added, rejected_json, sources_json) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                    (country, worker_id, started, db.now(), focus, res["candidates"], res["verified"], len(res["ingested"]),
                     res["duplicates"], len(res["boards_added"]), json.dumps(res["rejected"]), json.dumps(res["sources"])))
    return res

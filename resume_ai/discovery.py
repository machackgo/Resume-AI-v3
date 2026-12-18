"""Discovery from public, documented ATS job-board APIs (no login, no scraping behind auth).

  Greenhouse  https://boards-api.greenhouse.io/v1/boards/<board>/jobs?content=true   (EU: boards-api.eu.greenhouse.io)
  Ashby       https://api.ashbyhq.com/posting-api/job-board/<board>
  Lever       https://api.lever.co/v0/postings/<board>?mode=json

A posting returned by the employer's own board API is the official source, so it counts as verified-live at
discovery time. Requirements are extracted heuristically from the JD text; the verification note says so.
"""
import html
import json
import re
import time
import urllib.request

UA = "ResumeAI-local/1.0 (personal job search; contact via candidate)"
INCLUDE = re.compile(r"new grad|graduate|university grad|early career|entry[- ]level|junior|\b2027\b|campus|emerging talent|college grad"
                     r"|\b(engineer|scientist|developer)\s+(i|1)\b|\bassociate\b.*\b(engineer|scientist)\b", re.I)
ROLE = re.compile(r"engineer|scientist|research|developer|\bml\b|\bai\b|machine learning|llm|data", re.I)
EXCLUDE = re.compile(r"intern|internship|co-op|phd|immediate start|public sector|clearance|senior|staff|principal|lead\b|manager|director|head of|sales|recruit|account"
                     r"|hardware|mechanical|electrical|design verification|commissioning|support engineer|solutions? engineer|technician", re.I)
COUNTRY = {"united states": "United States", "usa": "United States", ", us": "United States", "san francisco": "United States",
           "new york": "United States", "seattle": "United States", "remote - us": "United States", "palo alto": "United States",
           "mountain view": "United States", "boston": "United States", "canada": "Canada", "toronto": "Canada", "vancouver": "Canada",
           "london": "United Kingdom", "united kingdom": "United Kingdom", "cambridge, uk": "United Kingdom", "uk": "United Kingdom",
           "germany": "Germany", "berlin": "Germany", "munich": "Germany", "amsterdam": "Netherlands", "netherlands": "Netherlands",
           "dublin": "Ireland", "ireland": "Ireland", "paris": "France", "france": "France", "zurich": "Switzerland",
           "switzerland": "Switzerland", "stockholm": "Sweden", "copenhagen": "Denmark", "sydney": "Australia", "milan": "Italy",
           "melbourne": "Australia", "australia": "Australia", "montreal": "Canada", "hamburg": "Germany", "frankfurt": "Germany",
           "rotterdam": "Netherlands", "eindhoven": "Netherlands", "geneva": "Switzerland", "lausanne": "Switzerland", "sweden": "Sweden",
           "gothenburg": "Sweden", "denmark": "Denmark", "aarhus": "Denmark", "lyon": "France", "madrid": "Spain", "barcelona": "Spain",
           "spain": "Spain", "lisbon": "Portugal", "portugal": "Portugal", "warsaw": "Poland", "krakow": "Poland", "poland": "Poland",
           "vienna": "Austria", "austria": "Austria", "brussels": "Belgium", "belgium": "Belgium", "helsinki": "Finland",
           "finland": "Finland", "oslo": "Norway", "norway": "Norway", "luxembourg": "Luxembourg", "prague": "Czech Republic"}


def fetch_json(url, timeout=20):
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode())


def text_of(h):
    h = re.sub(r"(?i)<\s*(br|/p|/li|/h\d|/div)\s*/?>", "\n", html.unescape(html.unescape(h or "")))   # Greenhouse double-escapes
    h = re.sub(r"(?i)<li[^>]*>", "\n• ", h)
    return re.sub(r"[ \t\xa0]+", " ", re.sub(r"<[^>]+>", "", h)).strip()


def sections(text):
    req, pref, cur = [], [], None
    for line in text.splitlines():
        s = line.strip()
        if not s:
            continue
        low = s.lower()
        if len(s) < 90 and re.search(r"(minimum|basic|required|requirements|qualifications|you have|what we.re looking for|about you|you might be a fit|you.ll bring|you.ll need|what you bring|who you are|skills and experience|what we need)", low) and not s.startswith("•"):
            cur = pref if re.search(r"prefer|nice|bonus|plus", low) else req
            continue
        if len(s) < 90 and re.search(r"(nice to have|preferred|bonus|plus)", low) and not s.startswith("•"):
            cur = pref
            continue
        if len(s) < 60 and not s.startswith("•") and cur is not None and s.endswith(":"):
            cur = None
        if cur is not None and s.startswith("•") and len(cur) < 12:
            cur.append(s.lstrip("• ").strip()[:240])
    return req, pref


def sentences(text, pat):
    return " ".join(x.strip() for x in re.split(r"(?<=[.!?])\s+|\n", text) if re.search(pat, x, re.I))[:600] or None


US_STATE = re.compile(r",\s*(ca|ny|wa|ma|tx|il|co|ga|nc|va|pa|or|nj|dc|mi|mn|az|ut)\b|\bremote[ ,-]+(us|usa|united states)\b|\bus[- ]remote\b", re.I)


def country_of(location):
    low = (location or "").lower()
    if US_STATE.search(low):
        return "United States"
    for k, v in COUNTRY.items():
        if k in low:
            return v
    return None


# words that are ordinary English or company boilerplate when found outside a requirements list
JD_SCAN_SKIP = {"c", "go", "evaluation", "inference", "testing", "monitoring", "recommendation", "speech", "statistics", "classifiers",
                "cloud", "benchmarks", "retrieval", "networking", "storage", "scheduling", "node", "diffusion", "sap", "git", "e2e", "js", "edge ai"}


def jd_terms(jd_text):
    """Known skill terms mentioned anywhere in the posting. Used as key_tech so a posting whose requirement section could not
    be parsed is still scored on its content instead of the engine's flat no-information score of 50."""
    from .engine import ALIASES, _term_present
    low = (jd_text or "").lower()
    return [t for t in ALIASES if t not in JD_SCAN_SKIP and _term_present(t, low)][:25]


def normalize(company, title, location, url, ats, board, jd_text, posted=None, salary=None):
    req, pref = sections(jd_text)
    return {
        "company": company, "title": title.strip(), "country": country_of(location) or "Unknown", "city": location,
        "work_arrangement": "remote" if re.search(r"remote", location or "", re.I) else None, "employment_type": "full-time",
        "posting_url": url, "ats": ats, "date_posted": (posted or "")[:10] or None, "deadline": None, "salary": salary,
        "start_date_text": sentences(jd_text, r"\bstart\b.*20\d\d|20\d\d.*\bstart\b"),
        "graduation_requirement_text": sentences(jd_text, r"graduat|degree in|bachelor|master"),
        "sponsorship_text": sentences(jd_text, r"sponsor|visa|authori[sz]ed to work|right to work"),
        "required_qualifications": req, "preferred_qualifications": pref, "key_tech": jd_terms(jd_text),
        "jd_summary": re.sub(r"\s+", " ", jd_text)[:400],
        "verification_note": f"Auto-discovered {time.strftime('%Y-%m-%d')} via the public {ats} board API ({board}); live at discovery. "
                             "Requirements parsed heuristically from the JD — review before preparing.",
        "region_agent": "local-worker", "category": "auto-discovered",
    }


def greenhouse(board, company, eu=False):
    host = "boards-api.eu.greenhouse.io" if eu else "boards-api.greenhouse.io"
    d = fetch_json(f"https://{host}/v1/boards/{board}/jobs?content=true")
    for j in d.get("jobs", []):
        yield j["title"], (j.get("location") or {}).get("name"), j["absolute_url"], lambda j=j: text_of(j.get("content")), j.get("updated_at"), None


def ashby(board, company):
    d = fetch_json(f"https://api.ashbyhq.com/posting-api/job-board/{board}?includeCompensation=true")
    for j in d.get("jobs", []):
        if j.get("employmentType") not in (None, "FullTime"):
            continue
        comp = (j.get("compensation") or {}).get("compensationTierSummary")
        yield j["title"], j.get("location"), j["jobUrl"], lambda j=j: j.get("descriptionPlain") or text_of(j.get("descriptionHtml")), j.get("publishedAt"), comp


def lever(board, company):
    d = fetch_json(f"https://api.lever.co/v0/postings/{board}?mode=json")
    for j in d:
        if (j.get("categories") or {}).get("commitment", "Full-time").lower().startswith("intern"):
            continue
        body = (j.get("descriptionPlain") or "") + "\n" + "\n".join(
            l.get("text", "") + ":\n" + text_of(l.get("content")) for l in j.get("lists", []))
        yield j["text"], (j.get("categories") or {}).get("location"), j["hostedUrl"], lambda b=body: b, None, None


ADAPTERS = {"greenhouse": greenhouse, "ashby": ashby, "lever": lever}


def discover(boards, countries, max_new=10, pause_s=2.0, should_continue=lambda: True, log=print, is_known=lambda job: False):
    """Yield normalized candidate jobs that pass the title/country filters. Postings for which is_known(job) is true are
    skipped without counting toward max_new, so already-tracked jobs on early boards never starve boards later in the list.
    Caller still dedupes on ingest."""
    found = 0
    for b in boards:
        if not should_continue() or found >= max_new:
            return
        try:
            kw = {"eu": True} if b.get("eu") else {}
            rows = list(ADAPTERS[b["ats"]](b["board"], b["company"], **kw))
        except Exception as e:
            log(f"discovery: {b['company']} ({b['ats']}/{b['board']}) failed: {e}")
            yield {"_error": f"{b['company']}: {e}"}
            continue
        for title, loc, url, jd, posted, comp in rows:
            if not (INCLUDE.search(title) and ROLE.search(title)) or EXCLUDE.search(title):
                continue
            c = country_of(loc)
            if c not in countries:           # unmapped locations are skipped rather than guessed
                continue
            job = normalize(b["company"], title, loc, url, b["ats"], b["board"], jd(), posted, comp)
            if is_known(job):
                continue
            found += 1
            yield job
            if found >= max_new:
                return
        time.sleep(pause_s)

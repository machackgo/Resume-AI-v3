"""Deep job discovery and posting verification (Stage 1).

Sources actually automated: employer-owned ATS boards with documented public JSON APIs (Greenhouse, Ashby, Lever,
SmartRecruiters). A posting returned by the employer's own board API is the official posting. LinkedIn, Indeed, Workday
tenants, SEEK, StepStone, Bayt and similar are login/anti-bot platforms: they are listed per country as MANUAL sources
and are never scraped. A candidate may paste a URL from them with `rai3 add-url`; it is then verified against the employer.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field

from resume_ai.discovery import sections, text_of

from . import config, db, dedup, net, queue

FULLTIME_BAD = re.compile(r"\b(intern(ship)?|co-?op|part[- ]time|contract(or)?|temporary|fixed[- ]term|working student|werkstudent|"
                          r"apprentice(ship)?|praktikum|freelance|seasonal|pre-?master|abschlussarbeit|thesis|masterarbeit|bachelorarbeit)\b", re.I)
GENERIC_GRAD = re.compile(r"\b(graduate|grad|early[- ]careers?|university|campus|2027|trainee|associate)\b", re.I)
TECH_JD = re.compile(r"\b(python|machine learning|deep learning|software engineering|data science|llm|pytorch|tensorflow|"
                     r"artificial intelligence|cloud|kubernetes|sql|algorithms?|computer science|nlp|data engineering)\b", re.I)


def relevant_by_description(title: str, jd_text: str) -> bool:
    """Generic graduate / early-career programme titles qualify when the description is clearly technical."""
    return bool(GENERIC_GRAD.search(title or "")) and len(set(m.lower() for m in TECH_JD.findall(jd_text or ""))) >= 3
SENIOR = re.compile(r"\b(senior|sr\.?|staff|principal|lead|manager|director|head of|vp|vice president|architect|distinguished|"
                    r"gestionnaire|directeur|directrice|responsable|leiter|leiterin|teamleiter|abteilungsleiter|s[ée]nior|cto|cio|ciso|"
                    r"fellow|chief|intermediate|mid[- ]level|iii|iv|v)\b|\b(engineer|developer|scientist)\s+[3-9]\b", re.I)
ROLE = re.compile(r"\b(ai|a\.i\.|ml|machine learning|llm|genai|generative|agentic|deep learning|software|backend|back-end|full[- ]?stack|"
                  r"mlops|ml ?ops|data engineer|platform engineer|infrastructure engineer|cloud engineer|research engineer|"
                  r"applied scientist|forward deployed engineer|developer|nlp|natural language processing|computer vision|"
                  r"speech recognition|inference engineer|member of technical staff|data scientist|data warehouse engineer|"
                  # owner 2026-12-16: MLOps / DevOps / Cloud / ML infrastructure / HPC / reliability and automation families
                  # (qualified forms only: bare "infrastructure", "cloud" or "systems engineer" also name civil-engineering,
                  # IT-support and defence systems-engineering jobs)
                  r"dev ?ops|devsecops|site reliability|sre|reliability engineer|"
                  r"cloud (engineer|infrastructure|platform|automation|native|devops)|platform engineer|platform (software|infrastructure)|"
                  r"(software|cloud|ml|ai|llm|gpu|data|compute|research|production|backend) infrastructure|infrastructure (software )?engineer|"
                  r"infra engineer|ml systems|ai systems|ml platform|ai platform|hpc|high[- ]performance computing|gpu|"
                  r"build (and|&) release|release engineer|ci/cd|production engineer|"
                  r"(software|linux|platform|infrastructure|distributed|production|ml|ai) systems engineer|"
                  r"model (serving|deployment)|ai deployment|developer productivity|(test|software|cloud|qa|infrastructure) automation)\b"
                  r"|\bc\+\+", re.I)
# "Member of Technical Staff" is the all-levels engineering title at AI labs (OpenAI, Thinking Machines, xAI, ...), not seniority
MTS = re.compile(r"\bmember of (the )?technical staff\b", re.I)
NOT_ROLE = re.compile(r"\b(business development|surveyor|inspector|civil|construction|qa/qc|bridges?|utilities|c5isr|tactical|"
                      r"change management|business systems|it systems|it support|support tech\w*|technician|technicien\w*|help ?desk|"
                      r"sales\w*|sell\w*|account\w*|recruit\w*|talent|marketing|designer|counsel|legal|finance|support engineer|"
                      r"solutions? (engineer|architect|consultant)|customer|hardware|mechanical|electrical|firmware|asic|fpga|"
                      r"verification engineer|technician|security clearance|quant(itative)? (trader|researcher)|trader|specialist|"
                      r"developer relations|devrel|advocate|people analytics|program manager|product manager|analyst)\b", re.I)


@dataclass
class Raw:
    ats: str
    board: str
    company: str
    external_id: str
    title: str
    locations: list
    url: str
    apply_url: str | None = None
    jd_text: str = ""
    posted: str | None = None
    updated: str | None = None
    employment_type: str | None = None
    workplace: str | None = None
    salary: str | None = None
    raw: dict = field(default_factory=dict)


def _api_base(b: dict, default: str) -> str:
    return b.get("api_base") or default


def gh_list(b, audit=None, ttl=1800):
    base = _api_base(b, "https://boards-api.greenhouse.io")
    d = net.fetch_json(f"{base}/v1/boards/{b['board']}/jobs?content=true", ttl_s=ttl, audit=audit)
    for j in d.get("jobs", []):
        locs = [(j.get("location") or {}).get("name", "")] + [o.get("name", "") for o in j.get("offices", []) or []]
        yield Raw("greenhouse", b["board"], b["company"], str(j["id"]), j["title"], [l for l in locs if l],
                  j["absolute_url"], j["absolute_url"], text_of(j.get("content")), j.get("first_published"),
                  j.get("updated_at"), raw={**{k: j.get(k) for k in ("id", "requisition_id", "internal_job_id")}, "api_base": b.get("api_base")})


def ashby_list(b, audit=None, ttl=1800):
    base = _api_base(b, "https://api.ashbyhq.com")
    d = net.fetch_json(f"{base}/posting-api/job-board/{b['board']}?includeCompensation=true", ttl_s=ttl, audit=audit)
    for j in d.get("jobs", []):
        locs = [j.get("location", "")] + [s.get("location", "") for s in j.get("secondaryLocations") or []]
        addr = ((j.get("address") or {}).get("postalAddress") or {})
        if addr.get("addressCountry"):
            locs.append(addr["addressCountry"])
        yield Raw("ashby", b["board"], b["company"], j["id"], j["title"], [l for l in locs if l], j["jobUrl"],
                  j.get("applyUrl"), j.get("descriptionPlain") or text_of(j.get("descriptionHtml")), j.get("publishedAt"),
                  None, j.get("employmentType"), j.get("workplaceType") or ("Remote" if j.get("isRemote") else None),
                  (j.get("compensation") or {}).get("compensationTierSummary"))


def lever_list(b, audit=None, ttl=1800):
    base = _api_base(b, "https://api.lever.co")
    d = net.fetch_json(f"{base}/v0/postings/{b['board']}?mode=json", ttl_s=ttl, audit=audit)
    for j in d:
        cat = j.get("categories") or {}
        body = (j.get("descriptionPlain") or "") + "\n" + "\n".join(
            l.get("text", "") + ":\n" + text_of(l.get("content")) for l in j.get("lists", [])) + "\n" + (j.get("additionalPlain") or "")
        sal = j.get("salaryRange") or {}
        yield Raw("lever", b["board"], b["company"], j["id"], j["text"], [cat.get("location", "")] + (cat.get("allLocations") or []),
                  j["hostedUrl"], j.get("applyUrl"), body, None, None, cat.get("commitment"), j.get("workplaceType"),
                  f"{sal.get('min')}-{sal.get('max')} {sal.get('currency')}" if sal else None)


# SmartRecruiters returns lowercase ISO codes ("ca"); ", ca" would otherwise read as California
ISO_COUNTRY = {"us": "United States", "ca": "Canada", "gb": "United Kingdom", "uk": "United Kingdom", "de": "Germany",
               "ae": "United Arab Emirates", "au": "Australia", "ie": "Ireland", "fr": "France", "nl": "Netherlands", "in": "India"}


def sr_list(b, audit=None, ttl=1800):
    base = _api_base(b, "https://api.smartrecruiters.com")
    items, offset = [], 0
    while True:                                          # paginate: boards with more than 100 postings were truncated
        d = net.fetch_json(f"{base}/v1/companies/{b['board']}/postings?limit=100&offset={offset}", ttl_s=ttl, audit=audit)
        page = d.get("content", [])
        items += page
        offset += len(page)
        if not page or offset >= int(d.get("totalFound") or 0) or offset >= 2000:
            break
    for j in items:
        loc = j.get("location") or {}
        yield Raw("smartrecruiters", b["board"], b["company"], str(j["id"]), j["name"],
                  [", ".join(filter(None, [loc.get("city"), loc.get("region"), ISO_COUNTRY.get((loc.get("country") or "").lower(),
                                                                                                 loc.get("country"))]))],
                  f"https://jobs.smartrecruiters.com/{b['board']}/{j['id']}", None, "", j.get("releasedDate"), None,
                  (j.get("typeOfEmployment") or {}).get("label"), "Remote" if loc.get("remote") else None,
                  raw={"ref": j.get("ref")})


def sr_detail(raw: Raw, b, audit=None):
    base = _api_base(b, "https://api.smartrecruiters.com")
    d = net.fetch_json(f"{base}/v1/companies/{b['board']}/postings/{raw.external_id}", ttl_s=3600, audit=audit)
    secs = (d.get("jobAd") or {}).get("sections") or {}
    raw.jd_text = "\n".join(text_of((secs.get(k) or {}).get("text")) for k in ("jobDescription", "qualifications", "additionalInformation"))
    raw.apply_url = d.get("applyUrl") or raw.url
    return raw


ADAPTERS = {"greenhouse": gh_list, "ashby": ashby_list, "lever": lever_list, "smartrecruiters": sr_list}


def classify_countries(locations: list, patterns: dict) -> list[str]:
    """Country codes whose location patterns match any listed location, in listing order. Unmatched -> []."""
    out = []
    for loc in locations:
        low = (loc or "").lower()
        for code, pats in patterns.items():
            if code not in out and any(re.search(p, low) for p in pats):
                out.append(code)
    return out


def country_patterns() -> dict:
    return {c: config.country_config(c)["location_patterns"] for c in config.COUNTRIES}


GRAD_PROGRAM = re.compile(r"\b(graduate|grad|early[- ]career|new grad)\b.*\b(program\w*|scheme|technologist|engineer\w*|technology|software|data|developer)\b|"
                          r"\b(technology|software|engineering|data)\b.*\b(graduate program\w*|graduate scheme)\b", re.I)


def title_ok(title: str) -> tuple[bool, str]:
    if FULLTIME_BAD.search(title):
        return False, "not full-time (title)"
    if SENIOR.search(MTS.sub("member of technical", title)):
        return False, "seniority above early career (title)"
    if NOT_ROLE.search(title):
        return False, "non-target function"
    if not ROLE.search(title) and not GRAD_PROGRAM.search(title):
        return False, "not a target AI/ML/software role"
    return True, ""


def employment_ok(r: Raw) -> tuple[bool, str]:
    et = (r.employment_type or "").lower()
    if et and not re.search(r"full", et):
        return False, f"employment type '{r.employment_type}'"
    head = (r.jd_text or "")[:1500]
    if re.search(r"\bthis is an? (?:paid )?(?:internship|contract|part[- ]time|temporary)\b", head, re.I):
        return False, "JD states non-full-time"
    return True, ""


def workplace_of(r: Raw) -> str | None:
    if r.workplace:
        return r.workplace
    blob = " ".join(r.locations).lower()
    return "Remote" if "remote" in blob else ("Hybrid" if "hybrid" in blob else None)


def boards_for(country: str) -> list[dict]:
    reg = json.loads((config.PKG / "boards.json").read_text())["boards"]
    # private additions (owner/agent research): the shared boards_extra.json plus one file per country agent,
    # boards_extra_<CC>.json, so agents never overwrite each other's lists; duplicates are merged by (ats, board)
    seen = {(b["ats"], b["board"]) for b in reg}
    for extra in [config.home() / "boards_extra.json", *sorted(config.home().glob("boards_extra_*.json"))]:
        try:
            for b in json.loads(extra.read_text()).get("boards", []):
                k = (b.get("ats"), b.get("board"))
                if k in seen:
                    for x in reg:
                        if (x["ats"], x["board"]) == k:
                            x.setdefault("countries", [])
                            x["countries"] = sorted(set(x["countries"]) | set(b.get("countries", [])) | set((b.get("country_counts") or {}).keys()))
                    continue
                seen.add(k)
                reg.append(b)
        except (OSError, ValueError):
            continue
    return [b for b in reg if country in (b.get("country_counts") or {}) or country in b.get("countries", [])]


# --------------------------------------------------------------------------------- ingest (dedup + insert)
def next_posting_id(con) -> str:
    n = con.execute("SELECT COUNT(*) FROM postings").fetchone()[0] + 1
    while con.execute("SELECT 1 FROM postings WHERE posting_id=?", (f"P{n:05d}",)).fetchone():
        n += 1
    return f"P{n:05d}"


def ingest(con, r: Raw, country_code: str, all_countries: list, worker_id: str, fixture=False) -> tuple[str, str]:
    """Insert or link one discovered posting. Returns (posting_id, outcome) with outcome in
    new | known_source | same_requisition | repost. Runs in one write transaction (atomic across workers)."""
    key = dedup.canonical_key(r.url, r.ats, r.board, r.external_id)
    jd_sha = __import__("hashlib").sha256((r.jd_text or "").encode()).hexdigest()
    req_id = (r.raw or {}).get("requisition_id") or dedup.requisition_id(r.jd_text)
    rkey = dedup.requisition_key(r.company, r.title, country_code, req_id, key)
    cn, tn = dedup.company_norm(r.company), dedup.title_norm(r.title)
    with db.tx(con):
        hit = con.execute("SELECT posting_id FROM posting_sources WHERE canonical_url=?", (key,)).fetchone()
        if hit:
            return hit["posting_id"], "known_source"
        ids = dedup.wildcard_match_keys(key)
        gh = re.match(r"greenhouse:([^:*]+):(\d+)$", key)
        if ids:
            hit = con.execute("SELECT posting_id FROM posting_sources WHERE canonical_url LIKE 'greenhouse:%:' || ?",
                              (ids[0],)).fetchone()
        elif gh:                                          # board key arriving after a career-site gh_jid key (same job)
            hit = con.execute("SELECT posting_id FROM posting_sources WHERE canonical_url=?",
                              (f"greenhouse:*:{gh.group(2)}",)).fetchone()
        if ids or gh:
            if hit:
                con.execute("INSERT INTO posting_sources(posting_id, source, url, canonical_url, external_id, seen_at, seen_by)"
                            " VALUES (?,?,?,?,?,?,?)", (hit["posting_id"], r.ats, r.url, key, r.external_id, db.now(), worker_id))
                return hit["posting_id"], "known_source"
        dup_of, outcome = None, "new"
        same = req_id and con.execute("SELECT posting_id FROM postings WHERE requisition_key=? AND duplicate_of IS NULL",
                                      (rkey,)).fetchone()
        if same:
            dup_of, outcome = same["posting_id"], "same_requisition"
        else:
            sh = dedup.shingles(r.jd_text)
            for row in con.execute("SELECT p.posting_id, j.text FROM postings p JOIN jd_versions j ON j.posting_id=p.posting_id"
                                   " WHERE p.company_norm=? AND p.title_norm=? AND p.country_code=? AND p.duplicate_of IS NULL",
                                   (cn, tn, country_code)):         # same JD in another country = separate requisition
                if dedup.jaccard(sh, dedup.shingles(row["text"])) >= dedup.REPOST_THRESHOLD:
                    dup_of, outcome = row["posting_id"], "repost"
                    break
        if dup_of:
            # record the extra source against the original; keep a DUPLICATE row only for reposts (new id, same job)
            con.execute("INSERT OR IGNORE INTO posting_sources(posting_id, source, url, canonical_url, external_id, seen_at, seen_by)"
                        " VALUES (?,?,?,?,?,?,?)", (dup_of, r.ats, r.url, key, r.external_id, db.now(), worker_id))
            db.audit(con, worker_id, "dedup", dup_of, {"outcome": outcome, "key": key, "title": r.title})
            return dup_of, outcome
        pid = next_posting_id(con)
        cc = config.country_config(country_code)
        city = next((l for l in r.locations if any(re.search(p, l.lower()) for p in cc["location_patterns"])), r.locations[0] if r.locations else None)
        spons = " ".join(x.strip() for x in re.split(r"(?<=[.!?])\s+|\n", r.jd_text or "")
                         if re.search(r"sponsor|visa|authori[sz]ed to work|right to work|work permit|citizen", x, re.I))[:1200] or None
        con.execute(
            "INSERT INTO postings(posting_id, requisition_key, company, company_norm, title, title_norm, country, country_code, city,"
            " location_raw, workplace, employment_type, seniority, date_posted, discovered_at, salary, sponsorship_text, ats, board,"
            " external_id, req_id, source_url, apply_url, canonical_url, availability, jd_sha256, content_sig, state, state_at,"
            " discovered_by, fixture) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (pid, rkey, r.company, cn, r.title, tn, cc["name"], country_code, city, json.dumps(r.locations), workplace_of(r),
             r.employment_type or "Full-time (not contradicted)", "early_career_or_unspecified", (r.posted or "")[:10] or None,
             db.now(), r.salary, spons, r.ats, r.board, r.external_id, req_id, r.url, r.apply_url or r.url, key, "UNKNOWN",
             jd_sha, dedup.content_sig(r.jd_text), "DISCOVERED", db.now(), worker_id, 1 if fixture else 0))
        con.execute("INSERT INTO posting_sources(posting_id, source, url, canonical_url, external_id, seen_at, seen_by)"
                    " VALUES (?,?,?,?,?,?,?)", (pid, r.ats, r.url, key, r.external_id, db.now(), worker_id))
        con.execute("INSERT INTO jd_versions(posting_id, sha256, text, raw_json, fetched_at) VALUES (?,?,?,?,?)",
                    (pid, jd_sha, r.jd_text or "", json.dumps({"locations": r.locations, "countries": all_countries,
                                                                "raw": r.raw}), db.now()))
        con.execute("INSERT INTO status_events(posting_id, from_state, to_state, actor, worker_id, reason, at) VALUES"
                    " (?,?,?,?,?,?,?)", (pid, None, "DISCOVERED", "worker", worker_id, f"{r.ats}:{r.board}", db.now()))
        queue.enqueue(con, "verify", f"verify:{pid}:1", country_code, pid, priority=20, in_tx=True)
    return pid, "new"


def discover_board(con, b: dict, country: str, worker_id: str, max_new: int, audit=None, stats=None, fixture=False) -> list:
    """Poll one board for one country worker. Other countries' postings are left for their own workers (each worker
    reads the same cached board response, so a board is fetched once per TTL however many workers poll it)."""
    pats = country_patterns()
    stats = stats if stats is not None else {}
    out = []
    for r in ADAPTERS[b["ats"]](b, audit=audit):
        cs = classify_countries(r.locations, pats)
        if not cs or cs[0] != country:          # the first-listed of our six countries owns the posting
            continue
        ok, why = title_ok(r.title)
        if not ok and why == "not a target AI/ML/software role" and relevant_by_description(r.title, r.jd_text):
            ok = True                                   # e.g. "Graduate Programme 2027" with a technical description
        if not ok:
            stats[why] = stats.get(why, 0) + 1
            continue
        ok, why = employment_ok(r)
        if not ok:
            stats[why] = stats.get(why, 0) + 1
            continue
        key = dedup.canonical_key(r.url, r.ats, r.board, r.external_id)
        if con.execute("SELECT 1 FROM posting_sources WHERE canonical_url=?", (key,)).fetchone():
            stats["already known"] = stats.get("already known", 0) + 1
            continue
        if r.ats == "smartrecruiters" and not r.jd_text:
            try:
                sr_detail(r, b, audit)
            except net.FetchError as e:
                stats["detail fetch failed"] = stats.get("detail fetch failed", 0) + 1
                continue
        pid, outcome = ingest(con, r, country, cs, worker_id, fixture=fixture or b.get("fixture", False))
        stats[outcome] = stats.get(outcome, 0) + 1
        if outcome == "new":
            out.append(pid)
            if len(out) >= max_new:
                break
    return out


# --------------------------------------------------------------------------------- verification
def verify(con, pid: str, audit=None) -> tuple[str, str]:
    """Re-check the posting at the employer's own source. Returns (availability, note):
    ACTIVE | EXPIRED | UNVERIFIABLE."""
    p = con.execute("SELECT * FROM postings WHERE posting_id=?", (pid,)).fetchone()
    reg = {(b["ats"], b["board"]): b for b in json.loads((config.PKG / "boards.json").read_text())["boards"]}
    b = reg.get((p["ats"], p["board"])) or {"ats": p["ats"], "board": p["board"], "company": p["company"]}
    extra = json.loads(con.execute("SELECT raw_json FROM jd_versions WHERE posting_id=? ORDER BY id LIMIT 1", (pid,))
                       .fetchone()["raw_json"] or "{}")
    api_base = (extra.get("raw") or {}).get("api_base")
    if api_base:
        b = {**b, "api_base": api_base}
    try:
        if p["ats"] == "greenhouse":
            base = _api_base(b, "https://boards-api.greenhouse.io")
            st, body = net.fetch(f"{base}/v1/boards/{p['board']}/jobs/{p['external_id']}", audit=audit)
        elif p["ats"] == "lever":
            base = _api_base(b, "https://api.lever.co")
            st, body = net.fetch(f"{base}/v0/postings/{p['board']}/{p['external_id']}", audit=audit)
        elif p["ats"] == "smartrecruiters":
            base = _api_base(b, "https://api.smartrecruiters.com")
            st, body = net.fetch(f"{base}/v1/companies/{p['board']}/postings/{p['external_id']}", audit=audit)
        elif p["ats"] == "ashby":
            ids = {r.external_id for r in ashby_list(b, audit=audit, ttl=600)}
            st, body = (200, "") if p["external_id"] in ids else (404, "")
        else:
            st, body = net.fetch(p["source_url"], accept="text/html", audit=audit)
    except net.FetchError as e:
        return "UNVERIFIABLE", f"fetch failed: {e}"
    if st in (404, 410):
        return "EXPIRED", f"employer source returned HTTP {st}"
    if st != 200:
        return "UNVERIFIABLE", f"employer source returned HTTP {st} (not bypassed)"
    if re.search(r"no longer (?:accepting|available)|position has been filled|job (?:is )?closed", body[:20000], re.I):
        return "EXPIRED", "posting page says it is closed"
    return "ACTIVE", f"live on the employer's own {p['ats']} board at {db.now()}"

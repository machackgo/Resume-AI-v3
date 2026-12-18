"""Global duplicate detection across country workers, job sites, URLs, reposts and restarts.

Three layers, strongest first:
  1. canonical source key  — the ATS's own posting id (greenhouse:<board>:<id>, ashby:<board>:<uuid>, lever:...,
     smartrecruiters:..., linkedin:<id>) or a normalised URL. UNIQUE in posting_sources, so the same posting seen
     through two URLs (company site ?gh_jid=, boards., job-boards.) or by two workers is one row.
  2. requisition key       — company + explicit requisition id when the JD states one (R12345, JR-2026-001, "Req ID");
     otherwise company + normalised title + country + source identity. One application per requisition key (UNIQUE in applications).
  3. repost similarity     — same company + normalised title with JD word-shingle Jaccard >= 0.85 is a repost of an
     earlier posting (new ATS id, same job), linked via duplicate_of.
"""
from __future__ import annotations

import hashlib
import re
from urllib.parse import parse_qs, urlparse

COMPANY_SUFFIX = re.compile(r"\b(inc|llc|ltd|limited|gmbh|ag|corp|corporation|co|plc|pty|se|s\.a|bv|technologies|labs?|ai)\b\.?", re.I)


def company_norm(name: str) -> str:
    s = re.sub(r"[^a-z0-9 ]", " ", (name or "").lower())
    s = COMPANY_SUFFIX.sub(" ", s)
    return re.sub(r"\s+", " ", s).strip() or (name or "").lower().strip()


TITLE_SUBS = [(r"\bsr\b\.?", "senior"), (r"\bjr\b\.?", "junior"), (r"\beng\b\.?", "engineer"), (r"\bml\b", "machine learning"),
              (r"\bswe\b", "software engineer"), (r"\b(i|1)\b$", "i"), (r"\bnew grad(uate)?\b", "new grad"),
              (r"\bgen ?ai\b", "generative ai"), (r"&", " and ")]


def title_norm(title: str) -> str:
    s = (title or "").lower()
    s = re.sub(r"\s[-–—|]\s.*\b(remote|hybrid|onsite|on-site)\b.*$", "", s)     # trailing location/arrangement
    s = re.sub(r"\((?:[^)]*\b(remote|hybrid|onsite|on-site|london|berlin|dubai|toronto|sydney|nyc|sf)\b[^)]*)\)", "", s)
    for a, b in TITLE_SUBS:
        s = re.sub(a, b, s)
    s = re.sub(r"[^a-z0-9 /+]", " ", s)
    return re.sub(r"\s+", " ", s).strip()


def canonical_key(url: str, ats: str | None = None, board: str | None = None, external_id: str | None = None) -> str:
    if ats in ("greenhouse", "ashby", "lever", "smartrecruiters", "fixture") and board and external_id:
        return f"{ats}:{board.lower()}:{str(external_id).lower()}"
    u = urlparse((url or "").strip())
    host = (u.netloc or "").lower().removeprefix("www.")
    path = re.sub(r"/+$", "", u.path)
    q = parse_qs(u.query)
    if "gh_jid" in q:                                             # company career site embedding a Greenhouse job
        return f"greenhouse:*:{q['gh_jid'][0]}"
    m = re.search(r"greenhouse\.io$", host) and re.match(r"/([^/]+)/jobs/(\d+)", path)
    if m:
        return f"greenhouse:{m.group(1).lower()}:{m.group(2)}"
    m = host == "jobs.ashbyhq.com" and re.match(r"/([^/]+)/([0-9a-f-]{36})", path)
    if m:
        return f"ashby:{m.group(1).lower()}:{m.group(2)}"
    m = host == "jobs.lever.co" and re.match(r"/([^/]+)/([0-9a-f-]{36})", path)
    if m:
        return f"lever:{m.group(1).lower()}:{m.group(2)}"
    m = "linkedin.com" in host and re.search(r"/jobs/view/(?:[^/]*-)?(\d+)", path)
    if m:
        return f"linkedin:{m.group(1)}"
    m = "smartrecruiters.com" in host and re.match(r"/([^/]+)/(\d+)", path)
    if m:
        return f"smartrecruiters:{m.group(1).lower()}:{m.group(2)}"
    path = re.sub(r"/(apply|application)$", "", path)
    return f"url:{host}{path.lower()}"


def wildcard_match_keys(key: str) -> list[str]:
    """A gh_jid key has no board; match it against any greenhouse:<board>:<id> with the same id."""
    m = re.match(r"greenhouse:\*:(\d+)$", key)
    return [m.group(1)] if m else []


REQ_ID = re.compile(r"(?:req(?:uisition)?\.?\s*(?:id|#|no\.?|number)?\s*[:#]?\s*|job\s*(?:id|#)\s*[:#]?\s*)([A-Z]{0,4}[-_]?\d{3,}[-\d]*)",
                    re.I)


def requisition_id(jd_text: str) -> str | None:
    m = REQ_ID.search(jd_text or "")
    return m.group(1).upper() if m else None


def requisition_key(company: str, title: str, country_code: str | None, req_id: str | None, source_key: str = "") -> str:
    """Explicit requisition id when stated; otherwise the posting's own source identity (two same-title roles in
    different teams are different jobs; reposts of one job are caught by JD similarity instead)."""
    c = company_norm(company)
    if req_id:
        return f"{c}|req:{req_id}"
    return f"{c}|{title_norm(title)}|{country_code or '?'}|{hashlib.sha1(source_key.encode()).hexdigest()[:10]}"


def shingles(text: str, k: int = 5) -> set[int]:
    w = re.findall(r"[a-z0-9]+", (text or "").lower())
    w = [x for x in w if not re.fullmatch(r"\d{1,4}", x)]              # dates/counts change between reposts
    return {int(hashlib.md5(" ".join(w[i:i + k]).encode()).hexdigest()[:12], 16) for i in range(max(0, len(w) - k + 1))}


def jaccard(a: set, b: set) -> float:
    return len(a & b) / len(a | b) if a and b else 0.0


def content_sig(text: str) -> str:
    w = re.findall(r"[a-z]+", (text or "").lower())
    return hashlib.sha256(" ".join(w).encode()).hexdigest()[:24]


REPOST_THRESHOLD = 0.85

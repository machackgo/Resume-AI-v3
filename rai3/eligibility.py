"""Employment eligibility (Stage 2a): deterministic and separate from technical matching.

Inputs: the employer's JD text, the country config, and the candidate's SELF-REPORTED constraints
(KB 02_EMPLOYMENT/EMPLOYMENT_CONSTRAINTS.json, read locally, never sent to a model, never printed in documents;
see examples/ and CONFIGURATION.md for the fields: citizen_of, authorized_without_sponsorship, requires_sponsorship,
holds_security_clearance, languages, availability.coursework_completion / degree_conferral).
Nothing here infers immigration status from nationality, location or enrolment. Every check returns one of
  OK | CONFLICT | LIKELY_CONFLICT | UNKNOWN | NOT_STATED
with the quoted JD sentence that triggered it. Verdicts:
  INELIGIBLE        an explicit employer requirement conflicts with a self-reported fact       -> REJECTED
  REVIEW            a likely conflict needs the candidate's judgement                          -> NEEDS_CANDIDATE_INPUT
  UNCONFIRMED       nothing conflicts but authorization/sponsorship is not stated              -> proceeds, flagged
  ELIGIBLE_ON_TEXT  the employer offers sponsorship / states a compatible window              -> proceeds (still verify)
"""
from __future__ import annotations

import json
import re
from datetime import date

from . import config

RULES_VERSION = "elig-1.2"
MONTHS = {m: i for i, m in enumerate(["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"], 1)}
SEASON = {"spring": 4, "summer": 7, "fall": 10, "autumn": 10, "winter": 1}


def sentences(text: str) -> list[str]:
    # no split after initialisms such as "U.S." or "e.g." (otherwise "U.S. citizen" is cut in half)
    return [s.strip() for s in re.split(r"(?<![A-Za-z]\.[A-Za-z]\.)(?<=[.!?])\s+|\n+", text or "") if s.strip()]


def find(text: str, pats: list[str]) -> str | None:
    for s in sentences(text):
        for p in pats:
            if re.search(p, s, re.I):
                return s[:300]
    return None


def candidate_facts() -> dict:
    p = config.kb_data_dir() / "02_EMPLOYMENT" / "EMPLOYMENT_CONSTRAINTS.json"
    try:
        return json.loads(p.read_text())
    except (OSError, ValueError):
        return {}


def _iso(v):
    """ISO date ('2027-05-31') or 'May 2027' / 'Aug 2027' style; None if absent or unparseable."""
    if not v:
        return None
    m = re.match(r"(20\d\d)-(\d\d)-(\d\d)", str(v))
    if m:
        return date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
    return _date_in(str(v))


def timeline(facts: dict) -> tuple:
    """(coursework_end, conferral) from the candidate's facts; (None, None) when not reported."""
    av = facts.get("availability") or {}
    return _iso(av.get("coursework_completion")), _iso(av.get("degree_conferral"))


def _codes(facts: dict, key: str) -> set:
    return {str(x).upper() for x in facts.get(key) or []}


def status_satisfies(quote: str, country: str, facts: dict) -> str | None:
    """Reason text when the candidate's reported status meets a citizenship/clearance/language requirement, else None."""
    q = quote or ""
    if re.search(r"clearance|ts/sci|\bsecret\b|\bnv[12]\b|baseline|vetting|polygraph", q, re.I):
        return "candidate reports holding a security clearance" if facts.get("holds_security_clearance") else None
    if re.search(r"german|deutsch|arabic|french|spanish|mandarin|japanese", q, re.I):
        langs = {str(x).lower() for x in facts.get("languages") or []}
        return "candidate reports this language" if any(l and l in q.lower() for l in langs) else None
    if re.search(r"citizen|national|green card|permanent resident|u\.?s\.? person|itar", q, re.I):
        if country in _codes(facts, "citizen_of"):
            return f"candidate reports {country} citizenship"
        if re.search(r"green card|permanent resident|u\.?s\.? person|itar", q, re.I) and country in _codes(facts, "authorized_without_sponsorship"):
            return "candidate reports permanent work authorization (verify the exact status required)"
    return None


def requires_sponsorship(facts: dict, country: str) -> bool | None:
    """True/False only when the candidate reported it for this country; None = unknown (never guessed)."""
    if country in _codes(facts, "citizen_of") | _codes(facts, "authorized_without_sponsorship"):
        return False
    rs = facts.get("requires_sponsorship")
    explicit = rs if isinstance(rs, bool) else (rs or {}).get(country) if isinstance(rs, dict) else None
    if explicit is not None:
        return bool(explicit)
    if country == "US":
        v = ((facts.get("united_states") or {}).get("standing_form_answers") or {}).get("requires_sponsorship_now_or_future")
        return None if v is None else str(v).lower().startswith("yes")
    if country == "CA":
        s = (facts.get("canada") or {}).get("summary", "")
        return True if re.search(r"not authori[sz]ed", s, re.I) else None
    s = facts.get("other_countries", "") if isinstance(facts.get("other_countries", ""), str) else ""
    return True if re.search(r"no existing authori[sz]ation", s, re.I) else None


def _date_in(s: str):
    m = re.search(r"\b(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.?\s+(20\d\d)\b", s, re.I)
    if m:
        return date(int(m.group(2)), MONTHS[m.group(1).lower()[:3]], 1)
    m = re.search(r"\b(spring|summer|fall|autumn|winter)\s+(20\d\d)\b", s, re.I)
    if m:
        return date(int(m.group(2)), SEASON[m.group(1).lower()], 1)
    m = re.search(r"\b(20\d\d)\b", s)
    return date(int(m.group(1)), 12, 1) if m else None


def graduation_check(jd: str, facts: dict | None = None) -> dict:
    cw_end, conferral = timeline(facts or {})
    s = find(jd, [r"(graduat\w*|degree)[^.]{0,60}(by|before|between|no later than|prior to|in)\s[^.]{0,30}20\d\d",
                  r"(class of|cohort)\s20\d\d", r"(recent|new) grad\w*[^.]{0,60}20\d\d"])
    if not s:
        if re.search(r"\b(currently|already) (have|hold) (a|your) (bachelor|degree)|degree (is )?required", jd, re.I) and conferral:
            return {"check": "graduation", "status": "NOT_STATED", "quote": None,
                    "note": f"degree required, no date window stated; candidate's degree conferral is expected {conferral:%b %Y} (verify)"}
        return {"check": "graduation", "status": "NOT_STATED", "quote": None}
    if not conferral:
        return {"check": "graduation", "status": "UNKNOWN", "quote": s, "note": "graduation date not in your profile (availability.degree_conferral)"}
    cw_end = cw_end or conferral
    gy = conferral.year
    d = _date_in(s)
    years = [int(y) for y in re.findall(r"20\d\d", s)]
    if re.search(r"between", s, re.I) and len(years) >= 2:
        ok = min(years) <= gy <= max(years)
        return {"check": "graduation", "status": "OK" if ok else "CONFLICT", "quote": s,
                "note": f"window includes {gy}" if ok else f"window excludes the expected {gy} conferral"}
    if d and re.search(r"by|before|no later than|prior to", s, re.I) and d < conferral:
        return {"check": "graduation", "status": "LIKELY_CONFLICT" if d >= cw_end else "CONFLICT", "quote": s,
                "note": f"requires graduation by {d.isoformat()[:7]}; expected conferral {conferral:%b %Y}"}
    if gy in years or (d and d.year == gy):
        return {"check": "graduation", "status": "OK", "quote": s, "note": f"{gy} graduates in scope"}
    if years and max(years) < gy:
        return {"check": "graduation", "status": "CONFLICT", "quote": s, "note": "targets earlier graduation years"}
    return {"check": "graduation", "status": "UNKNOWN", "quote": s}


TERM_TITLE = re.compile(r"\b(fellowship|traineeship|residency|gap year)\b", re.I)
# the posting must state ITS OWN term (navigation and filter menus also contain 'Fixed-Term' for other jobs); a bare programme
# length ('Duration 12 Months' of a graduate programme) is NOT a fixed-term contract on its own
TERM_JD = re.compile(r"\b(?:this|the) (?:role|position|job|contract|placement|programme|program|opportunity|fellowship|traineeship) is "
                     r"(?:a |an )?[^.\n]{0,40}?(?:fixed[- ]term|\d{1,2}[- ]month)|\bthis is an? (?:\d{1,2}[- ]month|fixed[- ]term)|"
                     r"\b(?:contract type|employment type)\s*[:\-]?\s*fixed[- ]term|\bduration[^.\n]{0,15}\(fixed[- ]term|"
                     r"\bfull[- ]time,?\s*\d{1,2}\s*(?:[–-]|to)\s*\d{1,2}\s*months|"
                     r"\b\d{1,2}[- ]month (?:fixed[- ]term|contract|fellowship|programme|program|placement|traineeship)\b|"
                     r"\bduration:?\s*(?:approximately )?\d{1,2}\s*(?:weeks|months)[^.\n]{0,30}(?:full[- ]time|initially|contract)", re.I)
TITLE_DURATION = re.compile(r"\b\d{1,2}\s*(?:[–-]|to)?\s*\d{0,2}[- ]?(?:weeks?|months?)\b|\bfixed[- ]term\b", re.I)
PERMANENT = re.compile(r"\bjob types?:[^.\n]{0,30}\bpermanent\b|\bpermanent (?:role|position|contract)\b", re.I)


def term_check(jd: str, title: str = "") -> dict:
    """Owner 2026-12-17: a fixed-term fellowship / contract / programme is not permanent full-time employment -> REVIEW
    (owner decides; never an automatic reject). A title word counts only with a stated duration; contradictory statements
    ('2-month contract' and 'Job type: Permanent') are AMBIGUOUS (informational, no verdict change)."""
    jd = jd or ""
    s = None
    if TERM_TITLE.search(title or "") and TITLE_DURATION.search(jd):
        s = f"{title} — " + (find(jd, [TITLE_DURATION.pattern]) or "")[:200]
    if not s:
        for mm in TERM_JD.finditer(jd):
            near = jd[max(0, mm.start() - 70):mm.end() + 70]
            if len(re.findall(r"\b(permanent|full[- ]time|part[- ]time|internship|temporary|volunteer|apprentice\w*)\b", near, re.I)) >= 3:
                continue                         # job-board filter menu listing several employment types
            cand = find(jd, [re.escape(mm.group(0))]) or mm.group(0)
            if len(cand) <= 350:                 # long run-on 'sentences' are scraped navigation listing other jobs
                s = cand
                break
    if not s:
        return {"check": "employment_term", "status": "NOT_STATED", "quote": None}
    if PERMANENT.search(jd):                    # genuinely ambiguous -> owner review
        return {"check": "employment_term", "status": "LIKELY_CONFLICT", "quote": s[:300],
                "note": "ambiguous: the posting states both a fixed duration and a permanent role; verify with the employer"}
    # owner 2026-12-17: clearly temporary roles are excluded from the permanent full-time queue (owner override possible)
    return {"check": "employment_term", "status": "CONFLICT", "quote": s[:300],
            "note": "temporary role (fixed-term fellowship / contract / short programme): excluded from the permanent full-time queue"}


def start_check(jd: str, facts: dict | None = None) -> dict:
    cw_end, conferral = timeline(facts or {})
    s = find(jd, [r"\b(start|starting|start date|begin)\b[^.]{0,60}\b(20\d\d|asap|immediately|immediate)\b",
                  r"\bimmediate(ly)? (start|availability)\b"])
    if not s:
        return {"check": "start_date", "status": "NOT_STATED", "quote": None}
    if not (cw_end or conferral):
        return {"check": "start_date", "status": "OK", "quote": s, "note": "no study end date in your profile; verify your availability"}
    cw_end, conferral = cw_end or conferral, conferral or cw_end
    if re.search(r"asap|immediate", s, re.I):
        return {"check": "start_date", "status": "LIKELY_CONFLICT" if cw_end > date.today() else "OK", "quote": s,
                "note": f"immediate start; candidate studies until {cw_end:%b %Y} (expected)"}
    d = _date_in(s)
    if d and d < cw_end:
        return {"check": "start_date", "status": "CONFLICT", "quote": s, "note": "start precedes expected coursework completion"}
    if d and d < conferral:
        return {"check": "start_date", "status": "LIKELY_CONFLICT", "quote": s, "note": "start between coursework end and conferral; verify"}
    return {"check": "start_date", "status": "OK", "quote": s}


BENEFIT_TENURE = re.compile(r"\b(?:of service|sabbatical|anniversary|tenure|vesting|vests?)\b|\bafter\s+\d{1,2}\s+years?\b", re.I)
EARLY_CAREER_ALT = re.compile(r"\b(?:or|also open to|also consider\w*|we (?:also )?welcome|alternatively)\b[^.;]{0,60}?"
                              r"\b(?:new[- ]grad\w*|recent grad\w*|(?:university |recent )?graduates?|early[- ]career|"
                              r"entry[- ]level|students?)\b[^.;]{0,80}", re.I)


NUM_WORDS = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10,
             "twelve": 12, "fifteen": 15}
NUM_WORD_RE = re.compile(r"\b(" + "|".join(NUM_WORDS) + r")\b(?=[\s(+-]*(?:\(\d+\)\s*)?\+?\s*(?:or more\s+)?years?)", re.I)


def experience_check(req_text: str) -> dict:
    m = None
    for s in sentences(req_text):
        s = NUM_WORD_RE.sub(lambda w: str(NUM_WORDS[w.group(1).lower()]), s)            # "two years" -> "2 years"
        s = re.sub(r"\bat least (\d{1,2})\s+years?", r"\1+ years", s, flags=re.I)
        mm = re.search(r"\b(\d{1,2})\s*(?:\+|plus|or more|-\s*\d+)\s*years?\b|\b(\d{1,2})\s+years?\s+(?:of|in|as|building|"
                       r"developing|working|designing|operating|shipping)\b", s, re.I)
        if mm and re.search(r"\bago\b|founded|has been|we've been|for over|at (google|meta|amazon|microsoft)|backed by|"
                            r"\b(excellence|heritage|legacy|history|in business|track record of the company|serving (customers|clients))\b",
                            s, re.I) and not re.search(r"\b(you|your|candidate|applicant)\b", s, re.I):
            mm = None
        if mm and re.search(r"\b(no more than|at most|up to|maximum of|max\.? of|less than|fewer than|not more than)\s+\d{1,2}\s*\+?\s*years?",
                            s, re.I):
            mm = None                                   # a MAXIMUM ("no more than 2 years of full-time work") is not a floor
        if mm and BENEFIT_TENURE.search(s):            # benefits/tenure text ("sabbatical after 3 years of service")
            mm = None
        pref = False
        if mm:                                          # a preference qualifies the YEARS only before the number or in the
            pw = r"\b(?:prefer\w*|nice|bonus|ideally|preferably|desirable)\b"   # same clause after it ("3+ years preferred");
            pref = bool(re.search(pw + r"|\bplus\b(?!\s*\d)", s[:mm.start()], re.I)      # "3 years of X, ideally Y" stays a floor
                        or re.match(r"[^,;(]{0,60}?" + pw, s[mm.end():], re.I))
            mm = type("M", (), {"group": lambda self, k, _m=mm: (_m.group(1) or _m.group(2)) if k == 1 else _m.group(0)})()
        if mm and not pref and not re.search(r"\b0\s*-", s):
            m = (int(mm.group(1)), s[:300])
            break
    if not m:
        return {"check": "experience_years", "status": "NOT_STATED", "quote": None}
    yrs, s = m
    if yrs <= 2 and re.search(r"\bor (equivalent|comparable)\b[^.]{0,60}\b(internship|co-?op|project|research|practical|academic)", s, re.I):
        return {"check": "experience_years", "status": "OK", "quote": s,
                "note": f"{yrs} years OR equivalent internship/co-op/project experience — alternative path stated; owner judges"}
    deg = re.search(r"\bor (?:an? |with an? )?(?:advanced|master'?s|ms|m\.sc\.?|graduate|ph\.?d\.?)\b[^.;]{0,40}\bdegree\b|"
                    r"\bor (?:an? )?(?:advanced|master'?s|graduate) degree\b|\bincluding (?:graduate|academic|phd|doctoral) research\b",
                    s, re.I)
    if yrs >= 2 and deg:                               # "5+ years, or an advanced degree plus ...": alternative path, owner judges
        return {"check": "experience_years", "status": "UNKNOWN", "quote": s,
                "note": f"{yrs}+ years OR a degree-based alternative ('{deg.group(0)[:60]}'); verify the alternative's conditions"}
    alt = EARLY_CAREER_ALT.search(s)
    if yrs >= 2 and alt:                               # "N+ years ... OR new grads (with condition)": not a blocker by itself
        return {"check": "experience_years", "status": "UNKNOWN", "quote": s,
                "note": f"{yrs}+ years OR an early-career alternative ('{alt.group(0)[:80]}'); verify the alternative's own conditions"}
    if yrs >= 3:
        return {"check": "experience_years", "status": "CONFLICT", "quote": s, "note": f"{yrs}+ years required; no professional engineering employment on record"}
    if yrs == 2:
        return {"check": "experience_years", "status": "LIKELY_CONFLICT", "quote": s, "note": "2 years required (KB fit policy treats 2+ as a blocker)"}
    return {"check": "experience_years", "status": "OK", "quote": s}


# --- citizenship / security clearance (elig-1.2) -------------------------------------------------------------
# A clearance or citizenship requirement is classified by its own sentence and by the section it sits in:
#   mandatory   -> CONFLICT unless the candidate's reported status satisfies it (citizen_of / holds_security_clearance)
#   conditional -> LIKELY_CONFLICT ("may require", "some positions") -> owner judges
#   preferred   -> informational only (never a rejection by itself)
# Merely serving government / defence customers is not a requirement and is never matched.
CLEAR_RE = re.compile(r"\bclearances?\b|\bsecurity vetting\b|\bnational security vetting\b", re.I)
CLEAR_CTX = re.compile(r"\b(?:security|secret|top[- ]secret|ts/?sci|ts|sci|polygraph|public trust|government|federal|dod|"
                       r"dv|sc|nv[12]|baseline|active|current|obtain\w*|maintain\w*|hold|eligib\w*)\b", re.I)
CITIZEN_RE = re.compile(r"\b(?:u\.?s\.?|us|united states|american|australian|british|uk|canadian|uae|emirati|german|eu)\s+"
                        r"(?:citizens?(?:hip)?|nationals?(?!\s+(?:security|law|insurance|minimum))|nationality|persons?)\b|\bcitizenship\b|\bgreen card\b|"
                        r"\bnationals? only\b", re.I)
EXPORT_RE = re.compile(r"\bitar\b|\bexport[- ]control", re.I)          # counts only when it is about the PERSON
EXPORT_PERSON_RE = re.compile(r"\b(?:person|citizen\w*|national|status|green card|permanent resident|eligib\w*)\b", re.I)
US_SCOPE_RE = re.compile(r"\bu\.?s\.?\b|\bus\b|united states|american|\bdod\b|ts/?sci|top[- ]secret|\bsecret\b|polygraph|"
                         r"\bpoly\b|federal|public trust", re.I)
EEO_RE = re.compile(r"regard (?:to|for)|without regard|discriminat|protected (?:class|veteran|characteristic|status)|"
                    r"equal (?:employment )?opportunit|affirmative action|e-?verify|status as a|consideration for employment|"
                    r"inclusive|all backgrounds|national origin|regardless|irrespective|\bno answer\b|please select",
                    re.I)
NOT_REQUIRED_RE = re.compile(r"\bnot (?:a )?(?:required|requirement|necessary|mandatory)\b|\bno (?:\w+ ){0,3}(?:clearances?|"
                             r"citizenship) (?:is )?(?:required|needed|necessary)\b|\b(?:does|will) not require\b", re.I)
EXPORT_LICENSE_RE = re.compile(r"\blicen[cs]e\b|required authori[sz]ations|employer'?s discretion", re.I)
CONDITIONAL_RE = re.compile(r"\baffiliations? with countries\b|\b(?:may|might|could)\s+(?:be\s+)?(?:required|requires?|need\w*|subject)|"
                            r"\b(?:some|certain) (?:positions|roles|projects|programs|assignments)\b|"
                            r"\b(?:if|where|when) (?:required|needed|applicable)\b|\bdepending on\b", re.I)
MANDATORY_RE = re.compile(r"\b(?:must|required|requires?|requirement|mandatory|only|need to|necessary|condition of)\b", re.I)
PREFERRED_RE = re.compile(r"\b(?:prefer\w*|a plus|plus|nice[- ]to[- ]have|bonus|desir\w*|ideally|advantage\w*|helpful|"
                          r"beneficial)\b", re.I)
HEAD_PREF = re.compile(r"prefer|\bnice\b|nice[- ]to[- ]have|bonus|\bplus\b|desir|stand out|good to have|\bvalue\b|extra credit|ideal", re.I)
HEAD_REQ = re.compile(r"requir|minimum|basic|must|qualifications|what you(?:'ll)? (?:bring|need)|you (?:have|bring)|"
                      r"who you are|eligib", re.I)


def sectioned_sentences(text: str) -> list[tuple[str, str]]:
    """(sentence, section) with section in required|preferred|other, from short heading-like lines."""
    out, mode = [], "required"
    for line in (text or "").splitlines():
        t = line.strip().strip("•*-–# ").strip()
        if not t:
            continue
        if len(t) <= 70 and (t.endswith(":") or (len(t.split()) <= 8 and not re.search(r"[.!?]$", t))) \
                and not (_hit(t) and not t.endswith(":")):  # "US Citizen" / "Secret clearance eligible" are items, not headings
            if HEAD_PREF.search(t):
                mode = "preferred"
                if not t.endswith(":"):
                    continue
            elif HEAD_REQ.search(t):
                mode = "required"
                if not t.endswith(":"):
                    continue
            elif t.endswith(":") or (len(t.split()) <= 4 and t[:1].isupper() and not CLEAR_RE.search(t)
                                     and not CITIZEN_RE.search(t)):
                mode = "other"
                continue
        for s in sentences(t):
            out.append((s, mode))
    return out


def _bare(s: str) -> str:
    return s.strip().strip("•*-–# ").strip()[:300]


def classify_requirement(s: str, section: str) -> str:
    if EXPORT_LICENSE_RE.search(s) and not CLEAR_RE.search(s):
        return "licensable"                          # export control with an employer licence path: informational
    if NOT_REQUIRED_RE.search(s):
        return "preferred"
    if CONDITIONAL_RE.search(s):
        return "conditional"
    if MANDATORY_RE.search(s):
        return "mandatory"
    if PREFERRED_RE.search(s) or section == "preferred":
        return "preferred"
    return "mandatory"


def _hit(s: str):
    """The clearance/citizenship match in a sentence that is a requirement statement, else None."""
    if s.rstrip().endswith("?"):                     # an application-form question asks; it does not require
        return None
    m = CLEAR_RE.search(s)
    if m and CLEAR_CTX.search(s):
        return m
    m = CITIZEN_RE.search(s)
    if m:
        return m
    m = EXPORT_RE.search(s)
    return m if m and EXPORT_PERSON_RE.search(s) else None


def is_clearance_or_citizenship(s: str) -> bool:
    return not EEO_RE.search(s) and _hit(s) is not None


def _local(s: str, section: str) -> tuple[str, str]:
    """Run-on text (sentence splitting failed): judge the clause around the match and the inline heading before it."""
    m = _hit(s)
    if len(s) <= 300 or not m:
        return s, section
    i = m.start()
    pre = s[max(0, i - 250):i]
    lp = [x.end() for x in HEAD_PREF.finditer(pre)]
    lr = [x.start() for x in HEAD_REQ.finditer(pre)]
    if lp and (not lr or lp[-1] >= lr[-1] - 15):
        section = "preferred"
    elif lr:
        section = "required"
    clause = s[max(0, i - 120):i + 150]
    if EEO_RE.search(clause):
        return "", section
    return clause, section


def clearance_check(jd_text: str, title: str = "", country: str = "US", country_patterns: list[str] | None = None) -> dict:
    found = {"mandatory": [], "conditional": [], "preferred": [], "licensable": [], "foreign": []}
    rows = [(title, "required")] if title else []
    for s, sec in rows + sectioned_sentences(jd_text):
        if not is_clearance_or_citizenship(s):
            continue
        clause, sec = _local(s, sec)
        if not clause:
            continue
        kind = classify_requirement(clause, sec)
        if kind == "mandatory" and CLEAR_RE.search(clause) and not CITIZEN_RE.search(clause) and country != "US" \
                and not US_SCOPE_RE.search(clause) \
                and not any(re.search(p, s, re.I) for p in (country_patterns or [])):
            kind = "foreign"                          # e.g. UK SC eligibility: depends on residence history -> owner judges
        found[kind].append((s[:300], clause[:300]))
    skip = [s for k in ("preferred", "licensable", "conditional", "foreign") for s, _ in found[k]]
    found = {k: [c for _, c in v] for k, v in found.items()}
    pref = skip
    if found["mandatory"]:
        return {"check": "citizenship_or_clearance", "status": "CONFLICT", "quote": found["mandatory"][0],
                "note": "mandatory citizenship/security-clearance requirement; your self-reported status "
                        "(citizen_of / holds_security_clearance) does not meet it", "preferred_quotes": pref}
    if found["conditional"] or found["foreign"]:
        q = (found["foreign"] + found["conditional"])[0]
        return {"check": "citizenship_or_clearance", "status": "LIKELY_CONFLICT", "quote": q,
                "note": "non-US security clearance/vetting required, or conditional citizenship/export-control language; "
                        "eligibility depends on facts the owner must judge", "preferred_quotes": pref}
    if found["licensable"]:
        return {"check": "citizenship_or_clearance", "status": "UNKNOWN", "quote": found["licensable"][0],
                "note": "export-control language with an employer licence/authorization path; not a stated bar (verify)",
                "preferred_quotes": pref}
    if found["preferred"]:
        return {"check": "citizenship_or_clearance", "status": "UNKNOWN", "quote": found["preferred"][0],
                "note": "clearance/citizenship listed as preferred or optional only; not a blocker", "preferred_quotes": pref}
    return {"check": "citizenship_or_clearance", "status": "NOT_STATED", "quote": None, "preferred_quotes": []}


def evaluate(jd_text: str, required_text: str, country: str, facts: dict | None = None, title: str = "") -> dict:
    cc = config.country_config(country)
    facts = facts if facts is not None else candidate_facts()
    checks = []
    cl = clearance_check(jd_text, title, country, cc["eligibility"]["conflict_patterns"])
    skip = {_bare(q) for q in cl.pop("preferred_quotes")}   # non-mandatory clearance text never conflicts by pattern
    conflict = next((s for s in sentences(f"{title}\n{jd_text}" if title else jd_text)   # titles carry restrictions too
                     if _bare(s) not in skip and not EEO_RE.search(s) and not s.rstrip().endswith("?")
                     and not (EXPORT_RE.search(s) and not is_clearance_or_citizenship(s))
                     and any(re.search(p, s, re.I) for p in cc["eligibility"]["conflict_patterns"])), None)
    if conflict:                                     # judge and quote the matched clause, not a whole run-on paragraph
        cm = next(m for m in (re.search(p, conflict, re.I) for p in cc["eligibility"]["conflict_patterns"]) if m)
        conflict = conflict[max(0, cm.start() - 120):cm.end() + 120].strip() if len(conflict) > 300 else conflict
    support = find(jd_text, cc["eligibility"]["support_patterns"])
    need = requires_sponsorship(facts, country)
    ok_cl = status_satisfies(cl.get("quote") or "", country, facts) if cl["status"] == "CONFLICT" else None
    ok_cf = status_satisfies(conflict, country, facts) if conflict else None
    if cl["status"] == "CONFLICT" and not ok_cl:
        checks.append(cl)
    elif cl["status"] == "CONFLICT":
        checks.append({**cl, "status": "OK", "note": ok_cl})
    elif conflict and ok_cf:
        checks.append({"check": "citizenship_or_clearance", "status": "OK", "quote": conflict[:300], "note": ok_cf})
    elif conflict and re.search(r"citizen|clearance|itar|national|security|nv1|nv2|baseline|green card|u\.?s\.? person", conflict, re.I):
        checks.append({"check": "citizenship_or_clearance", "status": "CONFLICT", "quote": conflict[:300],
                       "note": "citizenship/clearance/national requirement; your reported status does not include it"})
    elif conflict and re.search(r"german|deutsch|arabic", conflict, re.I) and not re.search(r"clearance|citizen", conflict, re.I):
        lang = re.search(r"[^.]{0,120}\b(?:german|deutsch|arabic)\b[^.]{0,120}", conflict, re.I)
        checks.append({"check": "language", "status": "CONFLICT", "quote": (lang.group(0) if lang else conflict)[:300].strip(), "note": "language requirement not in your profile (languages)"})
    elif conflict:
        checks.append({"check": "work_authorization", "status": "CONFLICT" if need else "UNKNOWN", "quote": conflict[:300],
                       "note": "employer will not sponsor / requires existing right to work; you reported needing sponsorship"
                       if need else "employer requires existing authorization; candidate status for this country not recorded"})
    elif support:
        checks.append({"check": "work_authorization", "status": "OK", "quote": support, "note": "employer states sponsorship/relocation support (verify scope)"})
    else:
        checks.append({"check": "work_authorization", "status": "NOT_STATED", "quote": None,
                       "note": "sponsorship not stated; candidate " + ("requires sponsorship (self-reported)" if need else
                                                                       "needs no sponsorship (self-reported)" if need is False else "status unknown")})
    if cl["status"] in ("LIKELY_CONFLICT", "UNKNOWN"):
        checks.append(cl)                            # conditional/foreign -> owner judges; preferred -> informational
    checks.append(graduation_check(jd_text, facts))
    checks.append(start_check(jd_text, facts))
    checks.append(term_check(jd_text, title))
    checks.append(experience_check(required_text or jd_text))
    lic = find(jd_text, [r"\b(licen[cs]e|licensed|certification) (is )?(required|mandatory)", r"must hold [^.]{0,30}licen[cs]e"])
    checks.append({"check": "licence", "status": "UNKNOWN" if lic else "NOT_STATED", "quote": lic})
    reloc = find(jd_text, [r"\b(on-?site|in-office|in office)\b[^.]{0,40}\b(days?|required|5 days|full[- ]time)", r"relocat\w+"])
    checks.append({"check": "relocation_onsite", "status": "UNKNOWN" if reloc else "NOT_STATED", "quote": reloc,
                   "note": "candidate relocation preference not recorded; informational" if reloc else None})
    st = [c["status"] for c in checks]
    if "CONFLICT" in st:
        verdict = "INELIGIBLE"
    elif "LIKELY_CONFLICT" in st:
        verdict = "REVIEW"
    elif any(c["check"] == "work_authorization" and c["status"] == "OK" for c in checks):
        verdict = "ELIGIBLE_ON_TEXT"
    else:
        verdict = "UNCONFIRMED"
    return {"verdict": verdict, "checks": checks, "rules_version": RULES_VERSION,
            "facts_status": facts.get("status", "missing"),
            "summary": "; ".join(f"{c['check']}: {c['status']}" + (f" ({c['note']})" if c.get("note") else "")
                                 for c in checks if c["status"] not in ("NOT_STATED",)) or "no eligibility statements in the posting"}

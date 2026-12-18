"""Optional Gmail reconciliation of application confirmations (read-only, least privilege).

Status: interface + matcher implemented and tested on synthetic fixtures. A live connection is NOT configured: the
unattended workers have no Gmail credential, and none is created by this code. When the candidate authorizes a
read-only source (e.g. a gmail.readonly OAuth token, or an interactive session using a Gmail connector to export
search results as JSON), feed the message metadata to `reconcile()` through a Provider.

Only metadata is stored (message id, thread id, sender domain, a truncated subject, received time, category); bodies
are used transiently for classification and matching and never written. Nothing is sent, deleted, labelled or archived.
"""
from __future__ import annotations

import json
import re
from pathlib import Path

from . import applications, db, dedup

QUERY = ('newer_than:120d ("thank you for applying" OR "application received" OR "we received your application" OR '
         '"your application" OR "interview" OR "unfortunately" OR "next steps" OR "offer")')

CATEGORIES = [
    ("offer", re.compile(r"\boffer (letter|of employment)|pleased to offer|extend (you )?an offer", re.I)),
    ("interview", re.compile(r"\binterview|schedule (a|some) time|next steps? (in|of) (the|our) (process|interview)|phone screen|"
                             r"technical screen|availability for a (call|chat)", re.I)),
    ("rejection", re.compile(r"unfortunately|not (be )?moving forward|decided to (pursue|move forward with) other|regret to inform|"
                             r"not selected|position has been filled", re.I)),
    ("confirmation", re.compile(r"thank you for (applying|your application|your interest)|application (has been )?received|"
                                r"we('ve| have) received your application|successfully submitted", re.I)),
]
STATUS = {"confirmation": "Submitted", "interview": "Interview requested", "rejection": "Rejected", "offer": "Offer received"}
ATS_SENDERS = re.compile(r"greenhouse|ashbyhq|lever\.co|myworkday|smartrecruiters|icims|successfactors|taleo|workable|jobvite", re.I)


class FixtureProvider:
    """Reads message metadata dicts {id, thread_id, from, subject, date, snippet} from a JSON file."""

    def __init__(self, path):
        self.msgs = json.loads(Path(path).read_text())

    def search(self, query: str):
        return self.msgs


def classify(subject: str, body: str) -> str | None:
    text = f"{subject}\n{body}"
    for name, rx in CATEGORIES:
        if rx.search(text):
            return name
    return None


def sender_domain(frm: str) -> str:
    m = re.search(r"@([\w.-]+)", frm or "")
    return (m.group(1) if m else "").lower()


def score(app: dict, msg: dict, unique_at_company: bool = False) -> tuple[float, str]:
    """0..1 confidence that msg concerns this application, with the reasons."""
    cn = dedup.company_norm(app["company"])
    dom = sender_domain(msg.get("from", ""))
    text = f"{msg.get('from', '')} {msg.get('subject', '')} {msg.get('snippet', '')}".lower()
    s, why = 0.0, []
    tok = cn.split()[0] if cn else ""
    if tok and tok in dom.replace("-", ""):
        s += 0.45
        why.append("sender domain")
    elif tok and re.search(rf"\b{re.escape(tok)}\b", text):
        s += 0.35
        why.append("company named")
    tt = set(re.findall(r"[a-z]{3,}", app["title"].lower())) - {"engineer", "the", "and", "new", "grad"}
    mt = set(re.findall(r"[a-z]{3,}", text))
    if tt:
        j = len(tt & mt) / len(tt)
        s += 0.35 * j
        if j:
            why.append(f"title overlap {j:.2f}")
    if app.get("req_id") and app["req_id"].lower() in text:
        s += 0.3
        why.append("requisition id")
    if msg.get("date") and app.get("submitted_at") and msg["date"] < app["submitted_at"][:10]:
        s -= 0.5
        why.append("message predates submission")
    elif unique_at_company and s >= 0.35 and msg.get("date") and app.get("submitted_at"):
        from datetime import date
        d = (date.fromisoformat(msg["date"][:10]) - date.fromisoformat(app["submitted_at"][:10])).days
        if 0 <= d <= 2:
            s += 0.25
            why.append("only application at this company, received within 2 days of submission")
    return round(min(s, 1.0), 3), ", ".join(why)


def reconcile(con, provider, threshold: float = 0.6, margin: float = 0.15) -> dict:
    apps = [dict(r) for r in con.execute("SELECT a.*, p.req_id FROM applications a LEFT JOIN postings p USING(posting_id)")]
    out = {"seen": 0, "linked": 0, "ambiguous": 0, "unmatched": 0, "duplicates": 0}
    for m in provider.search(QUERY):
        out["seen"] += 1
        prior = con.execute("SELECT app_id FROM email_refs WHERE message_id=?", (m["id"],)).fetchone()
        if prior and prior["app_id"]:
            out["duplicates"] += 1
            continue
        cat = classify(m.get("subject", ""), m.get("snippet", ""))
        if not cat:
            continue                                         # unrelated mail is not stored at all
        per_co = {}
        for a in apps:
            per_co[dedup.company_norm(a["company"])] = per_co.get(dedup.company_norm(a["company"]), 0) + 1
        ranked = sorted(((score(a, m, per_co[dedup.company_norm(a["company"])] == 1), a) for a in apps), key=lambda x: -x[0][0])
        best = ranked[0] if ranked else None
        second = ranked[1][0][0] if len(ranked) > 1 else 0
        app_id, conf, reason = None, 0.0, "no application matched"
        if best and best[0][0] >= threshold and best[0][0] - second >= margin:
            app_id, conf, reason = best[1]["app_id"], best[0][0], best[0][1]
        elif best and best[0][0] >= threshold:
            out["ambiguous"] += 1
            conf, reason = best[0][0], f"ambiguous between applications (margin {best[0][0] - second:.2f}); not linked"
        with db.tx(con):
            if prior:
                con.execute("DELETE FROM email_refs WHERE message_id=? AND app_id IS NULL", (m["id"],))
            con.execute("INSERT INTO email_refs(message_id, thread_id, app_id, sender_domain, subject, received_at, category, confidence,"
                        " match_reason, created_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
                        (m["id"], m.get("thread_id"), app_id, sender_domain(m.get("from", "")), (m.get("subject") or "")[:140],
                         m.get("date"), cat, conf, reason, db.now()))
        if app_id:
            out["linked"] += 1
            applications.set_status(con, app_id, STATUS[cat], "gmail-reconciler", f"email:{m['id']}", (m.get("subject") or "")[:200])
        elif "ambiguous" not in reason:
            out["unmatched"] += 1
    return out

"""Candidate actions on prepared applications: record a submission the candidate made, update status, reject, regenerate.

A submission record requires actor == 'candidate' (dashboard click with typed confirmation, or CLI --confirm) and is
also enforced by the database trigger. One application per requisition key, ever.
"""
from __future__ import annotations

import json

from . import db, queue, states


class Refused(Exception):
    pass


def record_submission(con, pid: str, actor: str, source: str, notes: str = "") -> dict:
    if actor != "candidate":
        raise Refused("only the candidate can record a submission")
    with db.tx(con):
        p = con.execute("SELECT * FROM postings WHERE posting_id=?", (pid,)).fetchone()
        if not p:
            raise Refused(f"unknown posting {pid}")
        if con.execute("SELECT app_id FROM applications WHERE requisition_key=? OR posting_id=?", (p["requisition_key"], pid)).fetchone():
            raise Refused("an application for this requisition is already recorded")
        if p["state"] in ("AUTHENTICATION_REQUIRED", "NEEDS_CANDIDATE_INPUT") and p["quality_passed_at"]:
            db.transition(con, pid, "READY_FOR_REVIEW", "candidate", None, "candidate completed the remaining steps", in_tx=True)
        elif p["state"] != "READY_FOR_REVIEW":
            raise Refused(f"posting is {p['state']}; only prepared applications in the Ready section can be recorded as submitted")
        # outcome tracking (owner 2026-12-16): record the REVIEWED version actually offered for upload and its context, for
        # cautious descriptive comparison later (associations, never causal claims)
        from . import handoff
        rv = handoff.reviewed_version(dict(p))
        ver = rv if rv is not None else con.execute("SELECT MAX(version) FROM documents WHERE posting_id=? AND kind='resume'",
                                                     (pid,)).fetchone()[0]
        docs = [dict(r) for r in con.execute("SELECT doc_id, kind, version, sha256, generator FROM documents WHERE posting_id=?"
                                             " AND version=?", (pid, ver))]
        ta = con.execute("SELECT requirements_json FROM technical_assessments WHERE posting_id=? ORDER BY id DESC LIMIT 1", (pid,)).fetchone()
        el = con.execute("SELECT verdict FROM eligibility_assessments WHERE posting_id=? ORDER BY id DESC LIMIT 1", (pid,)).fetchone()
        context = {"resume_version": ver, "reviewed_version": rv,
                   "cv_policy": next((d["generator"].split("/")[0] for d in docs if d["kind"] == "resume" and d.get("generator")), None),
                   "template": (json.loads(ta["requirements_json"]).get("template") if ta else None),
                   "eligibility_verdict": el["verdict"] if el else None, "country": p["country_code"]}
        docs.append({"submission_context": context})
        app_id = f"APP-{pid}"
        con.execute("INSERT INTO applications(app_id, posting_id, requisition_key, company, title, country_code, submitted_at,"
                    " confirmed_by, documents_json, confirmation_source, status, notes, created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (app_id, pid, p["requisition_key"], p["company"], p["title"], p["country_code"], db.now(), "candidate",
                     json.dumps(docs), source, "Submission confirmation pending", notes, db.now()))
        con.execute("INSERT INTO application_events(app_id, status, source, detail, actor, at) VALUES (?,?,?,?,?,?)",
                    (app_id, "Submission confirmation pending", source, notes, "candidate", db.now()))
        db.transition(con, pid, "SUBMITTED", "candidate", None, f"candidate recorded submission ({source})", in_tx=True)
        con.execute("UPDATE tasks SET status='CANCELLED', updated_at=? WHERE posting_id=? AND status IN ('QUEUED','RETRY_PENDING','RATE_LIMITED')",
                    (db.now(), pid))
        db.audit(con, "candidate", "record_submission", pid, {"source": source})
    return {"app_id": app_id, "posting_id": pid, "status": "Submission confirmation pending"}


def set_status(con, app_id: str, status: str, actor: str, source: str, detail: str = "", follow_up_at: str | None = None):
    if status not in states.APPLICATION_STATUSES:
        raise Refused(f"unknown status {status}")
    with db.tx(con):
        a = con.execute("SELECT * FROM applications WHERE app_id=?", (app_id,)).fetchone()
        if not a:
            raise Refused("unknown application")
        con.execute("UPDATE applications SET status=?, follow_up_at=COALESCE(?, follow_up_at) WHERE app_id=?", (status, follow_up_at, app_id))
        con.execute("INSERT INTO application_events(app_id, status, source, detail, actor, at) VALUES (?,?,?,?,?,?)",
                    (app_id, status, source, detail[:1000], actor, db.now()))
        p = con.execute("SELECT state FROM postings WHERE posting_id=?", (a["posting_id"],)).fetchone()
        if status in ("Submitted", "Under review") and source.startswith("email") and p and p["state"] == "SUBMITTED":
            db.transition(con, a["posting_id"], "CONFIRMATION_RECEIVED", actor, None, f"confirmation: {detail[:200]}", in_tx=True)


def reject(con, pid: str, actor: str, reason: str):
    with db.tx(con):
        db.transition(con, pid, "REJECTED", actor, None, f"rejected by {actor}: {reason}", in_tx=True)
        con.execute("UPDATE postings SET decision='REJECT' WHERE posting_id=?", (pid,))
        con.execute("UPDATE tasks SET status='CANCELLED', updated_at=? WHERE posting_id=? AND status IN ('QUEUED','RETRY_PENDING')",
                    (db.now(), pid))


def request_regeneration(con, pid: str, actor: str, feedback: str):
    with db.tx(con):
        p = con.execute("SELECT state, country_code FROM postings WHERE posting_id=?", (pid,)).fetchone()
        db.transition(con, pid, "EVIDENCE_RETRIEVED", actor, None, f"engine correction: candidate requested regeneration: {feedback[:300]}"
                      if p["state"] == "QUALITY_FAILED" else f"regeneration requested: {feedback[:300]}", in_tx=True)
        ev = con.execute("SELECT MAX(id) FROM status_events WHERE posting_id=?", (pid,)).fetchone()[0]
        queue.enqueue(con, "documents", f"documents:{pid}:{ev}", p["country_code"], pid,
                      payload={"review_feedback": [{"document": "candidate", "problem": feedback}]}, priority=10, in_tx=True)


def continue_review(con, pid: str, actor: str, note: str):
    """Candidate decides a NEEDS_CANDIDATE_INPUT posting (stretch / eligibility review) should proceed."""
    with db.tx(con):
        p = con.execute("SELECT state, country_code, quality_passed_at FROM postings WHERE posting_id=?", (pid,)).fetchone()
        if p["state"] != "NEEDS_CANDIDATE_INPUT":
            raise Refused(f"posting is {p['state']}")
        if p["quality_passed_at"]:
            db.transition(con, pid, "READY_FOR_REVIEW", actor, None, note, in_tx=True)
            return
        # record the owner's decision as an eligibility override so the match stage does not re-block the same review item
        prev = con.execute("SELECT verdict, checks_json FROM eligibility_assessments WHERE posting_id=? ORDER BY id DESC LIMIT 1",
                           (pid,)).fetchone()
        if prev and prev["verdict"] in ("REVIEW", "INELIGIBLE"):
            import json as _j
            chk = _j.loads(prev["checks_json"])
            chk.update(verdict="OWNER_OVERRIDE", overridden=prev["verdict"], owner_note=note)
            con.execute("INSERT INTO eligibility_assessments(posting_id, verdict, checks_json, rules_version, worker_id, created_at)"
                        " VALUES (?,?,?,?,?,?)", (pid, "OWNER_OVERRIDE", _j.dumps(chk), chk.get("rules_version"), actor, db.now()))
        has_match = con.execute("SELECT 1 FROM technical_assessments WHERE posting_id=?", (pid,)).fetchone()
        dst = "TECHNICALLY_MATCHED" if has_match else "ELIGIBILITY_CHECKED"
        db.transition(con, pid, dst, actor, None, f"candidate chose to proceed: {note}", in_tx=True)
        ev = con.execute("SELECT MAX(id) FROM status_events WHERE posting_id=?", (pid,)).fetchone()[0]
        nk = states.NEXT_TASK[dst]
        queue.enqueue(con, nk, f"{nk}:{pid}:{ev}", p["country_code"], pid, priority=10, in_tx=True)

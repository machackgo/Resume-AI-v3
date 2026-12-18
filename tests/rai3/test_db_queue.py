"""State machine guards, append-only history, queue atomicity, leases, retries, rate-limit parking, slots."""
import multiprocessing as mp
import os
import sqlite3
import time

import pytest

from rai3 import db, queue, states


def mk_posting(con, pid="P1", state="DISCOVERED", rkey=None):
    con.execute("INSERT INTO postings(posting_id, requisition_key, company, company_norm, title, title_norm, discovered_at,"
                " canonical_url, state, state_at, country_code) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                (pid, rkey or f"rk-{pid}", "Acme", "acme", "ML Engineer", "machine learning engineer", db.now(), f"url:{pid}",
                 state, db.now(), "US"))


def walk(con, pid, path):
    for s in path:
        db.transition(con, pid, s, "worker", "w", "test")


def test_illegal_transition_rejected_by_code_and_trigger(con):
    mk_posting(con)
    with pytest.raises(db.TransitionError):
        db.transition(con, "P1", "READY_FOR_REVIEW", "worker", "w")
    with pytest.raises(sqlite3.IntegrityError, match="illegal state transition"):
        con.execute("UPDATE postings SET state='READY_FOR_REVIEW' WHERE posting_id='P1'")


def test_postings_must_start_discovered(con):
    with pytest.raises(sqlite3.IntegrityError):
        mk_posting(con, "P9", state="READY_FOR_REVIEW")


def test_quality_gate_trigger_requires_pass_audit(con):
    mk_posting(con)
    walk(con, "P1", ["SOURCE_VERIFIED", "ELIGIBILITY_CHECKED", "TECHNICALLY_MATCHED", "EVIDENCE_RETRIEVED",
                     "DOCUMENTS_GENERATED", "OUTREACH_PREPARED"])
    with pytest.raises(sqlite3.IntegrityError, match="quality gate"):
        db.transition(con, "P1", "QUALITY_VERIFIED", "worker", "w")
    con.execute("INSERT INTO quality_audits(posting_id, kind, verdict, created_at) VALUES ('P1','gate','FAIL',?)", (db.now(),))
    with pytest.raises(sqlite3.IntegrityError):
        db.transition(con, "P1", "QUALITY_VERIFIED", "worker", "w")
    con.execute("INSERT INTO quality_audits(posting_id, kind, verdict, created_at) VALUES ('P1','gate','PASS',?)", (db.now(),))
    db.transition(con, "P1", "QUALITY_VERIFIED", "worker", "w")


def ready(con, pid):
    mk_posting(con, pid)
    walk(con, pid, ["SOURCE_VERIFIED", "ELIGIBILITY_CHECKED", "TECHNICALLY_MATCHED", "EVIDENCE_RETRIEVED",
                    "DOCUMENTS_GENERATED", "OUTREACH_PREPARED"])
    con.execute("INSERT INTO quality_audits(posting_id, kind, verdict, created_at) VALUES (?,?,?,?)", (pid, "gate", "PASS", db.now()))
    walk(con, pid, ["QUALITY_VERIFIED", "MANUAL_ENTRY_READY", "READY_FOR_REVIEW"])
    con.execute("UPDATE postings SET quality_passed_at=? WHERE posting_id=?", (db.now(), pid))


def test_submitted_requires_candidate(con):
    from rai3 import applications
    ready(con, "P1")
    with pytest.raises(db.TransitionError, match="candidate-only"):
        db.transition(con, "P1", "SUBMITTED", "worker", "w")
    with pytest.raises(sqlite3.IntegrityError, match="candidate-confirmed"):
        con.execute("UPDATE postings SET state='SUBMITTED' WHERE posting_id='P1'")
    with pytest.raises(applications.Refused):
        applications.record_submission(con, "P1", "worker", "x")
    r = applications.record_submission(con, "P1", "candidate", "confirmation page")
    assert r["status"] == "Submission confirmation pending"
    with pytest.raises(applications.Refused, match="already recorded"):
        applications.record_submission(con, "P1", "candidate", "again")


def test_same_requisition_cannot_be_applied_twice(con):
    from rai3 import applications
    ready(con, "P1")
    mk_posting(con, "P2", rkey="rk-P1")          # repost / other URL sharing the requisition key
    applications.record_submission(con, "P1", "candidate", "x")
    con.execute("UPDATE postings SET quality_passed_at=? WHERE posting_id='P2'", (db.now(),))
    with pytest.raises(applications.Refused):
        applications.record_submission(con, "P2", "candidate", "x")


def test_append_only_tables(con):
    mk_posting(con)
    db.transition(con, "P1", "SOURCE_VERIFIED", "worker", "w")
    for sql in ("UPDATE status_events SET reason='x'", "DELETE FROM status_events", "DELETE FROM audit_log"):
        db.audit(con, "t", "a")
        with pytest.raises(sqlite3.IntegrityError, match="append-only"):
            con.execute(sql)


def test_every_state_reachable_and_documented():
    reach = {"DISCOVERED"}
    frontier = ["DISCOVERED"]
    while frontier:
        s = frontier.pop()
        for d in states.T.get(s, []):
            if d not in reach:
                reach.add(d)
                frontier.append(d)
    assert set(states.STATES) - reach == set()


def test_enqueue_idempotent_and_claim_lease(con):
    assert queue.enqueue(con, "verify", "k1", "US", None)
    assert queue.enqueue(con, "verify", "k1", "US", None) is None
    t = queue.claim(con, "w1", ("US",))
    assert t and t["status"] == "LEASED" and queue.claim(con, "w2", ("US",)) is None
    assert queue.complete(con, t["task_id"], "w1")
    assert not queue.complete(con, t["task_id"], "w2")


def test_country_isolation(con):
    queue.enqueue(con, "verify", "a", "UK", None)
    assert queue.claim(con, "w-us", ("US",)) is None
    assert queue.claim(con, "w-uk", ("UK",))


def test_retry_backoff_and_dead_letter(con):
    queue.enqueue(con, "verify", "k", "US", None, max_attempts=2)
    t = queue.claim(con, "w", ("US",))
    assert queue.fail(con, t["task_id"], "w", "boom", base=0.001) == "RETRY_PENDING"
    time.sleep(0.01)
    con.execute("UPDATE tasks SET run_after=?", (db.now(),))
    t = queue.claim(con, "w", ("US",))
    assert queue.fail(con, t["task_id"], "w", "boom") == "DEAD"
    assert queue.requeue_dead(con) == 1


def test_rate_limit_parks_and_refunds_attempt(con):
    queue.enqueue(con, "documents", "d", "US", None)
    t = queue.claim(con, "w", ("US",))
    until = db.iso(time.time() + 3600)
    queue.park_rate_limited(con, t["task_id"], "w", until, "usage limit")
    r = con.execute("SELECT status, attempts, run_after FROM tasks").fetchone()
    assert (r["status"], r["attempts"], r["run_after"]) == ("RATE_LIMITED", 0, until)
    assert queue.claim(con, "w", ("US",)) is None          # not before the provider allows it


def test_expired_lease_recovered(con):
    queue.enqueue(con, "verify", "k", "US", None)
    t = queue.claim(con, "dead-worker", ("US",), lease_s=0)
    time.sleep(1.1)
    assert queue.recover_expired(con) == 1
    t2 = queue.claim(con, "w2", ("US",))
    assert t2["task_id"] == t["task_id"] and t2["attempts"] == 2


def test_slots_bound_concurrency(con):
    a = queue.acquire_slot(con, "llm", 2, "a")
    b = queue.acquire_slot(con, "llm", 2, "b")
    assert {a, b} == {0, 1} and queue.acquire_slot(con, "llm", 2, "c") is None
    queue.release_slot(con, "llm", a, "a")
    assert queue.acquire_slot(con, "llm", 2, "c") == a


def _claimer(dbp, wid, out):
    os.environ["RAI3_DB"] = dbp
    c = db.connect()
    got = []
    while True:
        t = queue.claim(c, wid, ("US", "CA", "UK", "DE", "AE", "AU"))
        if not t:
            break
        got.append(t["task_id"])
        time.sleep(0.01)                     # simulated work so the six processes overlap
        queue.complete(c, t["task_id"], wid)
    out.put(got)


def test_atomic_claiming_across_six_processes(con):
    for i in range(300):
        queue.enqueue(con, "verify", f"k{i}", ["US", "CA", "UK", "DE", "AE", "AU"][i % 6], None)
    q = mp.get_context("spawn").Queue()
    ps = [mp.get_context("spawn").Process(target=_claimer, args=(os.environ["RAI3_DB"], f"w{i}", q)) for i in range(6)]
    [p.start() for p in ps]
    got = [q.get(timeout=120) for _ in ps]
    [p.join() for p in ps]
    flat = [x for g in got for x in g]
    assert len(flat) == 300 and len(set(flat)) == 300          # every task exactly once
    assert sum(1 for g in got if g) >= 2                        # genuinely concurrent


def _cfg(home, **kw):
    import json as _j
    p = home / "config.json"
    old = p.read_text()
    cur = _j.loads(old)
    cur.update(kw)
    p.write_text(_j.dumps(cur))
    return lambda: p.write_text(old)


def test_owner_held_postings_are_never_claimed_whatever_run_after(con, home):
    queue.enqueue(con, "documents", "k-held", country="US", posting_id="PH", priority=10)
    queue.enqueue(con, "documents", "k-free", country="US", posting_id="PF", priority=20)
    restore = _cfg(home, owner_holds={"PH": "eligibility review: owner decides"})
    try:
        t = queue.claim(con, "w", ("US",))
        assert t["posting_id"] == "PF"
        queue.complete(con, t["task_id"], "w")
        assert queue.claim(con, "w", ("US",)) is None              # held task stays queued, never leased
    finally:
        restore()
    assert queue.claim(con, "w", ("US",))["posting_id"] == "PH"    # released only by removing the config entry


def test_starving_rematch_gets_a_minimum_share(con, home):
    old = db.iso(db.ts(db.now()) - 3 * 3600)
    queue.enqueue(con, "match", "k-m", country="US", posting_id="PM", priority=30)
    con.execute("UPDATE tasks SET run_after=? WHERE idempotency_key='k-m'", (old,))
    for i in range(3):
        queue.enqueue(con, "documents", f"k-d{i}", country="US", posting_id=f"PD{i}", priority=20)
    restore = _cfg(home, queue_fairness={"match_min_share": 0.25, "starve_after_min": 90})
    try:
        t = queue.claim(con, "w", ("US",))
        assert t["kind"] == "match"                                 # no match done in the last hour: it goes first
        queue.complete(con, t["task_id"], "w")
        t = queue.claim(con, "w", ("US",))
        assert t["kind"] == "documents"                             # share met: normal priority order resumes
    finally:
        restore()


def test_fresh_rematch_waits_behind_documents(con, home):
    queue.enqueue(con, "match", "k-m2", country="US", posting_id="PM2", priority=30)
    queue.enqueue(con, "documents", "k-d9", country="US", posting_id="PD9", priority=20)
    assert queue.claim(con, "w", ("US",))["kind"] == "documents"   # not yet starving (< 90 min)

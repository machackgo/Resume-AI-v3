"""End-to-end with the MOCK model on the simulated ATS: lifecycle, quality-failure regeneration, provider limits,
duplicate prevention, candidate-only submission, Gmail reconciliation and privacy controls."""
import json
import os
import re

import pytest

from rai3 import applications, db, fakellm, gmail, queue, worker


def run_worker(cc, runner=fakellm.runner, **kw):
    w = worker.Worker(cc, runner=runner, idle_exit=True, **kw)
    w.run()
    return w


def states_of(con):
    return {r["posting_id"]: r["state"] for r in con.execute("SELECT posting_id, state FROM postings")}


def test_full_lifecycle_to_ready_and_candidate_submission(kb, con, sim):
    run_worker("US")
    st = states_of(con)
    ready = [p for p, s in st.items() if s == "READY_FOR_REVIEW"]
    rejected = [p for p, s in st.items() if s == "REJECTED"]
    assert len(ready) == 1 and len(rejected) == 1, st
    pid = ready[0]
    docs = {r["kind"] for r in con.execute("SELECT kind FROM documents WHERE posting_id=?", (pid,))}
    assert docs == {"resume", "cover_letter", "answers"}
    for r in con.execute("SELECT path_pdf, path_docx FROM documents WHERE posting_id=? AND path_pdf IS NOT NULL", (pid,)):
        assert os.path.getsize(r["path_pdf"]) > 1000 and os.path.getsize(r["path_docx"]) > 1000
    q = con.execute("SELECT verdict FROM quality_audits WHERE posting_id=? ORDER BY id DESC", (pid,)).fetchone()
    assert q["verdict"] == "PASS"
    assert con.execute("SELECT COUNT(*) FROM browser_states WHERE posting_id=?", (pid,)).fetchone()[0] == 1
    assert sim.submissions == []
    # the worker can never mark it submitted; the candidate can, once
    with pytest.raises(applications.Refused):
        applications.record_submission(con, pid, "worker-us", "x")
    applications.record_submission(con, pid, "candidate", "confirmation page")
    assert states_of(con)[pid] == "SUBMITTED"
    # a second worker cycle on the same board never re-prepares it
    con.execute("UPDATE tasks SET run_after=? WHERE kind='discover'", (db.now(),))
    run_worker("US")
    assert states_of(con)[pid] == "SUBMITTED"
    assert con.execute("SELECT COUNT(*) FROM postings").fetchone()[0] == 2


def test_quality_failure_stops_when_the_same_blocking_finding_persists(kb, con, sim, monkeypatch):
    monkeypatch.setenv("RAI3_FAKE_REVIEW", "FAIL")             # the fake reviewer repeats the identical finding
    run_worker("CA")
    st = states_of(con)
    assert list(st.values()) == ["QUALITY_FAILED"], st
    pid = list(st)[0]
    assert con.execute("SELECT COUNT(*) FROM quality_audits WHERE posting_id=? AND verdict='FAIL'", (pid,)).fetchone()[0] == 2
    assert con.execute("SELECT MAX(version) FROM documents WHERE posting_id=?", (pid,)).fetchone()[0] == 2
    held = con.execute("SELECT detail FROM audit_log WHERE action='repair_stalled' AND target=?", (pid,)).fetchone()
    assert held and "persistent" in held[0]


def test_repair_rounds_are_capped_at_three_even_after_a_maintenance_requeue(kb, con, sim, monkeypatch):
    from rai3 import stages, cli
    n = {"i": 0}

    def changing_fail(*a, **k):                                 # a different finding every round -> only the cap stops it
        n["i"] += 1
        return {"verdict": "FAIL", "issues": [{"document": "cover_letter", "category": "generic", "quote": f"q{n['i']}",
                                               "problem": "p", "fix": "f"}], "strengths": []}
    monkeypatch.setattr(stages.quality, "independent_review", changing_fail)
    run_worker("CA")
    pid = next(iter(states_of(con)))
    fails = lambda: con.execute("SELECT COUNT(*) FROM quality_audits WHERE posting_id=? AND verdict='FAIL'", (pid,)).fetchone()[0]
    assert fails() == 4 and states_of(con)[pid] == "QUALITY_FAILED"      # first review + 3 repair rounds
    cli.regenerate(type("A", (), {"posting_id": pid, "reason": "kb fix", "include_ready": False, "resume_only": False})())
    run_worker("CA")                                            # maintenance re-queue does NOT reset the cap
    assert fails() == 5 and states_of(con)[pid] == "QUALITY_FAILED"


def test_resume_only_correction_carries_reviewed_letter_and_answers(kb, con, sim):
    from rai3 import cli, stages
    run_worker("US")
    pid = next(p for p, s in states_of(con).items() if s == "READY_FOR_REVIEW")
    p = stages.posting(con, pid)
    before = con.execute("SELECT COUNT(*) FROM provider_usage WHERE task_kind IN ('cover_letter','application_answers','repair')").fetchone()[0]
    l1 = json.loads((stages.pkg_dir(p, 1) / "cover_letter" / "AUDIT.json").read_text())["paragraphs"]
    cli.regenerate(type("A", (), {"posting_id": pid, "reason": "kb bullet fix", "include_ready": True, "resume_only": True})())
    run_worker("US")
    assert states_of(con)[pid] == "READY_FOR_REVIEW"
    l2 = json.loads((stages.pkg_dir(p, 2) / "cover_letter" / "AUDIT.json").read_text())
    assert l2["paragraphs"] == l1 and l2["reused_from"] == "v1" and str(stages.pkg_dir(p, 2)) in l2["files"]["pdf"]
    assert (stages.pkg_dir(p, 2) / "resume" / "ATS_VALIDATION.json").exists()
    after = con.execute("SELECT COUNT(*) FROM provider_usage WHERE task_kind IN ('cover_letter','application_answers','repair')").fetchone()[0]
    assert after == before                                      # no letter/answer model calls
    assert con.execute("SELECT COUNT(*) FROM quality_audits WHERE posting_id=? AND verdict='PASS'", (pid,)).fetchone()[0] == 2


def test_provider_limit_parks_llm_work_and_keeps_other_work(kb, con, sim, monkeypatch):
    monkeypatch.setenv("RAI3_FAKE_LIMIT", "1")
    w = worker.Worker("UK", runner=fakellm.runner, idle_exit=True, max_tasks=12)
    w.run()
    lim = con.execute("SELECT * FROM rate_limits").fetchone()
    assert lim and lim["limited_until"] > db.now()
    parked = con.execute("SELECT kind, attempts FROM tasks WHERE status='RATE_LIMITED'").fetchall()
    assert parked and all(r["attempts"] == 0 for r in parked)          # model work parked, attempt refunded
    assert con.execute("SELECT status FROM tasks WHERE kind='match'").fetchone()["status"] in ("QUEUED", "RATE_LIMITED")
    assert states_of(con) and list(states_of(con).values()) == ["ELIGIBILITY_CHECKED"]   # verify+eligibility still ran
    w2 = worker.Worker("UK", runner=fakellm.runner, idle_exit=True, max_tasks=3)
    w2.run()
    assert con.execute("SELECT status FROM tasks WHERE kind='match'").fetchone()["status"] in ("QUEUED", "RATE_LIMITED")
    calls = con.execute("SELECT COUNT(*) FROM provider_usage").fetchone()[0]
    assert calls == 1                                    # no retry loop against the provider while limited


def test_estop_and_pause_preserve_work(kb, con, sim):
    db.set_control(con, "estop", "1")
    w = worker.Worker("AU", runner=fakellm.runner, idle_exit=True)
    import threading
    t = threading.Thread(target=w.run)
    t.start()
    import time
    time.sleep(4)
    assert con.execute("SELECT status FROM workers WHERE worker_id='worker-au'").fetchone()["status"] == "PAUSED"
    assert con.execute("SELECT COUNT(*) FROM tasks WHERE status='LEASED'").fetchone()[0] == 0
    db.set_control(con, "estop", "0")
    t.join(timeout=300)
    assert "READY_FOR_REVIEW" in states_of(con).values()


# ------------------------------------------------------------------------------------------------ Gmail
def seed_apps(con):
    for pid, co, ti, rid in [("A1", "Acme AI", "Machine Learning Engineer", None), ("A2", "Acme AI", "Backend Software Engineer", None),
                             ("A3", "Globex", "AI Engineer", "R-555")]:
        con.execute("INSERT INTO postings(posting_id, requisition_key, company, company_norm, title, title_norm, discovered_at,"
                    " canonical_url, state, state_at, req_id) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                    (pid, pid, co, co.lower(), ti, ti.lower(), db.now(), pid, "DUPLICATE", db.now(), rid))
        con.execute("INSERT INTO applications(app_id, posting_id, requisition_key, company, title, submitted_at, confirmed_by,"
                    " status, created_at) VALUES (?,?,?,?,?,?,?,?,?)",
                    (f"APP-{pid}", pid, pid, co, ti, "2026-12-01T00:00:00Z", "legacy_candidate_record", "Submitted", db.now()))


def test_gmail_reconciliation(con, tmp_path):
    seed_apps(con)
    msgs = [
        {"id": "m1", "from": "Acme AI Recruiting <no-reply@acme.ai>", "subject": "Thank you for applying to Machine Learning Engineer",
         "snippet": "We have received your application", "date": "2026-12-02"},
        {"id": "m2", "from": "Acme AI <talent@acme.ai>", "subject": "Your application to Acme AI", "snippet": "Thank you for your interest",
         "date": "2026-12-03"},                                     # same company, title absent -> ambiguous, not linked
        {"id": "m3", "from": "Globex Careers <jobs@greenhouse-mail.io>", "subject": "Interview for AI Engineer (R-555)",
         "snippet": "We'd like to schedule some time", "date": "2026-12-04"},
        {"id": "m1", "from": "dup", "subject": "Thank you for applying", "snippet": "", "date": "2026-12-02"},
        {"id": "m4", "from": "friend@example.com", "subject": "Dinner on Friday?", "snippet": "see you", "date": "2026-12-05"},
        {"id": "m5", "from": "Acme AI <no-reply@acme.ai>", "subject": "Thank you for applying to Machine Learning Engineer",
         "snippet": "received your application", "date": "2026-11-01"},   # predates submission
    ]
    f = tmp_path / "m.json"
    f.write_text(json.dumps(msgs))
    out = gmail.reconcile(con, gmail.FixtureProvider(f))
    refs = {r["message_id"]: dict(r) for r in con.execute("SELECT * FROM email_refs")}
    assert refs["m1"]["app_id"] == "APP-A1" and refs["m1"]["category"] == "confirmation"
    assert refs["m2"]["app_id"] is None
    assert refs["m3"]["app_id"] == "APP-A3" and refs["m3"]["category"] == "interview"
    assert "m4" not in refs and out["duplicates"] == 1
    assert refs["m5"]["app_id"] is None
    st = {r["app_id"]: r["status"] for r in con.execute("SELECT app_id, status FROM applications")}
    assert st["APP-A3"] == "Interview requested" and st["APP-A2"] == "Submitted"
    cols = [r[1] for r in con.execute("PRAGMA table_info(email_refs)")]
    assert "body" not in cols and "snippet" not in cols                 # no message bodies stored


# ------------------------------------------------------------------------------------------------ privacy / security
ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
SECRET = re.compile(r"(sk-ant-[A-Za-z0-9_-]{20,}|ghp_[A-Za-z0-9]{30,}|hf_[A-Za-z0-9]{30,}|AKIA[0-9A-Z]{16}|xox[bap]-[A-Za-z0-9-]{20,}|"
                    r"-----BEGIN (RSA |EC )?PRIVATE KEY-----|eyJ[A-Za-z0-9_-]{20,}\.[A-Za-z0-9_-]{20,}\.)")


def test_no_secrets_in_v3_code():
    hits = []
    for d in ("rai3", "tests/rai3", "docs/v3"):
        for dp, _, fs in os.walk(os.path.join(ROOT, d)):
            for f in fs:
                p = os.path.join(dp, f)
                if f.endswith((".py", ".js", ".md", ".json", ".html", ".css")):
                    if SECRET.search(open(p, errors="ignore").read()):
                        hits.append(p)
    assert hits == []


def test_private_constraints_never_reach_model_prompts():
    import inspect
    from rai3 import generate, matching, quality
    for mod in (generate, matching, quality):
        src = inspect.getsource(mod)
        assert "EMPLOYMENT_CONSTRAINTS" not in src and "candidate_facts" not in src
    from rai3 import llm
    assert "ANTHROPIC_API_KEY" in inspect.getsource(llm)       # stripped from the subprocess env (subscription only)


def test_private_data_outside_repo(home):
    """Code (including the bundled career_kb runtime) lives in the repo; every piece of personal data lives outside it."""
    from rai3 import config
    for d in (config.home(), config.kb_data_dir(), config.artifacts(), config.logs(), config.db_path()):
        assert not str(d).startswith(ROOT), d


def test_dashboard_refuses_cross_origin_and_outside_files(con, home):
    import threading
    import urllib.request
    from http.server import ThreadingHTTPServer
    from rai3 import server
    srv = ThreadingHTTPServer(("127.0.0.1", 0), server.H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{srv.server_address[1]}"
    req = urllib.request.Request(base + "/api/action", data=b'{"action":"estop"}', method="POST",
                                 headers={"Content-Type": "application/json"})
    with pytest.raises(urllib.error.HTTPError) as e:
        urllib.request.urlopen(req)
    assert e.value.code == 403
    with pytest.raises(urllib.error.HTTPError) as e:
        urllib.request.urlopen(base + "/file?p=/etc/hosts")
    assert e.value.code == 403
    req = urllib.request.Request(base + "/api/action", data=b'{"action":"mark_submitted","posting_id":"X","confirm":"yes"}',
                                 method="POST", headers={"Content-Type": "application/json", "X-RAI3-Token": server.TOKEN})
    with pytest.raises(urllib.error.HTTPError) as e:
        urllib.request.urlopen(req)
    assert e.value.code == 409                                          # typed confirmation required
    srv.shutdown()


def test_fixture_postings_never_reach_the_real_model(con):
    from rai3 import llm
    con.execute("INSERT INTO postings(posting_id, requisition_key, company, company_norm, title, title_norm, discovered_at,"
                " canonical_url, state, state_at, fixture) VALUES ('FX','fx','F','f','t','t',?, 'fx','DISCOVERED',?,1)", (db.now(), db.now()))
    with pytest.raises(llm.LLMError, match="test fixture"):
        llm.run(con, "x", {"type": "object"}, worker_id="w", country="US", task_kind="t", posting_id="FX")
    assert con.execute("SELECT COUNT(*) FROM provider_usage").fetchone()[0] == 0


def test_daily_budget_ignores_mock_calls(con):
    from rai3 import llm
    for _ in range(5):
        con.execute("INSERT INTO provider_usage(provider, model, started_at, outcome) VALUES ('claude-subscription','MOCK',?, 'ok')", (db.now(),))
    con.execute("INSERT INTO provider_usage(provider, model, started_at, outcome) VALUES ('claude-subscription','claude-opus-5-5',?, 'ok')", (db.now(),))
    assert llm.budget_used_today(con) == 1


def test_supervised_cap_stops_new_packages_but_not_screening(kb, con, sim, home):
    cfgp = home / "config.json"
    orig = cfgp.read_text()
    cfgp.write_text(json.dumps({**json.loads(orig), "max_packages_per_country_per_day": 0}))
    try:
        run_worker("DE")
        st = states_of(con)
        assert st and all(s in ("EVIDENCE_RETRIEVED", "REJECTED", "NEEDS_CANDIDATE_INPUT") for s in st.values()), st
        assert con.execute("SELECT COUNT(*) FROM documents").fetchone()[0] == 0
    finally:
        cfgp.write_text(orig)


def test_unlimited_policy_has_no_internal_budget(con, home):
    from rai3 import llm, config
    assert config.DEFAULTS["daily_llm_task_budget"] == -1 and config.DEFAULTS["max_packages_per_country_per_day"] == -1
    for _ in range(500):
        con.execute("INSERT INTO provider_usage(provider, model, started_at, outcome) VALUES ('claude-subscription','claude-opus-5-5',?,'ok')", (db.now(),))
    out = llm.run(con, "x", {"type": "object", "required": ["verdict", "issues"], "properties": {}}, worker_id="w", country="US",
                  task_kind="t", runner=fakellm.runner)
    assert out["verdict"] == "PASS"                     # 500 calls today, still not blocked internally


def test_fair_turn_prefers_the_least_served_waiting_country(con):
    from rai3 import llm
    for _ in range(5):
        con.execute("INSERT INTO provider_usage(provider, model, country, started_at, outcome) VALUES ('claude-subscription','o','US',?,'ok')", (db.now(),))
    assert llm.fair_turn(con, "worker-us", "US")         # nobody else waiting -> go
    assert llm.fair_turn(con, "worker-ca", "CA")         # CA has fewer calls -> go
    assert not llm.fair_turn(con, "worker-us", "US")     # CA waiting with fewer calls -> US yields


def test_genuine_limit_parks_then_resumes_automatically_after_reset(kb, con, sim, monkeypatch):
    monkeypatch.setenv("RAI3_FAKE_LIMIT", "1")
    worker.Worker("AU", runner=fakellm.runner, idle_exit=True, max_tasks=12).run()
    assert con.execute("SELECT COUNT(*) FROM tasks WHERE status='RATE_LIMITED'").fetchone()[0] >= 1
    assert con.execute("SELECT limited_until FROM rate_limits").fetchone()[0] > db.now()
    # provider reset passes (simulated by moving the recorded reset time into the past); limit lifted
    monkeypatch.delenv("RAI3_FAKE_LIMIT")
    con.execute("UPDATE rate_limits SET limited_until=?", (db.iso(db.ts(db.now()) - 1),))
    con.execute("UPDATE tasks SET run_after=? WHERE status='RATE_LIMITED'", (db.iso(db.ts(db.now()) - 1),))
    worker.Worker("AU", runner=fakellm.runner, idle_exit=True).run()        # no manual release step
    assert "READY_FOR_REVIEW" in states_of(con).values()


def test_served_model_must_match_requested_model(con):
    """Owner 2026-12-16 routing: Opus default + reviewer, Sonnet for routine extraction/research/drafting, no Fable by
    default; a reply served by any other model than the one requested is refused, never silently accepted."""
    from rai3 import llm, config
    assert config.DEFAULTS["model"] == "claude-opus-5-5" and config.DEFAULTS["reviewer_model"] == "claude-opus-5-5"
    r = config.DEFAULTS["model_routing"]
    assert r["extract_requirements"] == "claude-sonnet-5-5" and "fable" not in json.dumps(r)
    assert not {"qualification_gate", "qualification_gate_pass2", "repair", "cover_letter", "quality_review"} & set(r)

    def served_by(m, want="claude-opus-5-5"):
        def r(cmd, prompt, env, timeout):
            assert cmd[cmd.index("--model") + 1] == want
            return 0, json.dumps({"is_error": False, "structured_output": {"ok": 1}, "modelUsage": {m: {}}}), ""
        r.verify_served = True
        return r
    assert llm.run(con, "x", {"type": "object"}, worker_id="w", country="US", task_kind="t", runner=served_by("claude-opus-5-5")) == {"ok": 1}
    assert llm.run(con, "x", {"type": "object"}, worker_id="w", country="US", task_kind="extract_requirements",
                   runner=served_by("claude-sonnet-5-5", "claude-sonnet-5-5")) == {"ok": 1}
    with pytest.raises(llm.LLMError, match="no silent fallback"):
        llm.run(con, "x", {"type": "object"}, worker_id="w", country="US", task_kind="t", runner=served_by("claude-fable-5-2"))
    assert con.execute("SELECT outcome FROM provider_usage ORDER BY id DESC LIMIT 1").fetchone()[0] == "model_mismatch"


def test_repair_round_without_resume_feedback_carries_the_resume(home, tmp_path, monkeypatch):
    import json as _j
    from rai3 import stages, cv
    p = {"posting_id": "PX1", "country_code": "US"}
    monkeypatch.setattr(stages, "pkg_dir", lambda p, v: tmp_path / f"v{v}")
    src = tmp_path / "v1" / "resume"
    src.mkdir(parents=True)
    for ext in ("pdf", "docx", "txt"):
        (src / f"PX1_T.{ext}").write_text("x")
    (src / "AUDIT.json").write_text(_j.dumps({"cv_policy": cv.POLICY, "template": "T", "validation": {"issues": []}}))
    out = tmp_path / "v2"
    letter_only = [{"document": "cover_letter", "problem": "generic"}]
    assert stages._carry_resume(p, 2, out, "T", letter_only)
    assert (out / "resume" / "PX1_T.pdf").read_text() == "x"
    assert "carried unchanged" in _j.loads((out / "resume" / "AUDIT.json").read_text())["validation"]["warnings"][0]
    assert not stages._carry_resume(p, 2, tmp_path / "v2b", "T", letter_only + [{"document": "resume", "problem": "p"}])
    assert not stages._carry_resume(p, 2, tmp_path / "v2c", "T", None)            # first build / KB rebuild: never carried
    assert not stages._carry_resume(p, 2, tmp_path / "v2d", "OTHER", letter_only)  # template changed


def test_reviewer_fix_with_policy_banned_wording_is_annotated_for_the_writer():
    from rai3 import cv
    hits = cv.boilerplate_hits("noise <=5% on calibration sequences (self-specified v3 criteria)", False)
    assert hits and "self-specified" in hits[0]

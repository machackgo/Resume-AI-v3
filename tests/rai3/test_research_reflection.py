"""Deep Job Research (beyond configured boards) and Reflection, with the MOCK model and the local simulated employer site."""
import json

from rai3 import db, deep_research, discovery, fakellm, reflection, stages, worker


def test_deep_research_verifies_official_pages_and_feeds_the_pipeline(kb, con, sim, home, monkeypatch):
    (home / "boards_extra.json").unlink(missing_ok=True)          # the sim board is NOT configured: research must find it
    found = {"postings": [
        {"company": "Fixture Labs (TEST)", "title": "Machine Learning Engineer, New Grad", "location": "Boston, MA, United States",
         "official_url": f"{sim.base}/apply/9100", "employment_type": "Full-time", "why_relevant": "ML", "sponsorship_evidence": ""},
        {"company": "Gone Inc", "title": "AI Engineer", "location": "Boston, MA", "official_url": f"{sim.base}/apply/424242",
         "employment_type": "Full-time", "why_relevant": "x", "sponsorship_evidence": ""},
        {"company": "Big Co", "title": "Software Engineering Intern", "location": "Boston, MA", "official_url": "https://example.test/x",
         "employment_type": "Internship", "why_relevant": "x", "sponsorship_evidence": ""},
        {"company": "LI", "title": "AI Engineer", "location": "Boston, MA", "official_url": "https://www.linkedin.com/jobs/view/1",
         "employment_type": "Full-time", "why_relevant": "x", "sponsorship_evidence": ""}],
        "boards": [{"ats": "greenhouse", "board": "fixture", "company": "Fixture Labs (TEST)"}], "sources_searched": ["web"]}
    monkeypatch.setenv("RAI3_FAKE_RESEARCH", json.dumps(found))
    # the research-found board must be validated through its API -> point the adapter at the sim
    real = deep_research.validate_board
    monkeypatch.setattr(deep_research, "validate_board", lambda b, audit=None: real({**b, "api_base": sim.base}, audit))
    r = deep_research.run(con, "US", "worker-us", runner=fakellm.runner)
    assert r["verified"] == 1 and len(r["ingested"]) == 1
    assert r["boards_added"] == ["greenhouse:fixture"]
    assert any("closed" in k or "HTTP 404" in k for k in r["rejected"]) and any("not full-time" in k for k in r["rejected"])
    assert any("aggregator" in k for k in r["rejected"])
    pid = r["ingested"][0]
    p = con.execute("SELECT ats, state FROM postings WHERE posting_id=?", (pid,)).fetchone()
    assert p["ats"] == "web" and p["state"] == "DISCOVERED"
    assert con.execute("SELECT COUNT(*) FROM tasks WHERE posting_id=? AND kind='verify'", (pid,)).fetchone()[0] == 1
    assert json.loads((home / "boards_extra_research_US.json").read_text())["boards"][0]["board"] == "fixture"
    # the web posting then passes verification at the official page and enters eligibility
    c = stages.Ctx(con, "worker-us", "US")
    t = queue_claim(con)
    stages.HANDLERS["verify"](c, t)
    assert con.execute("SELECT state FROM postings WHERE posting_id=?", (pid,)).fetchone()[0] == "SOURCE_VERIFIED"
    assert con.execute("SELECT COUNT(*) FROM deep_research_runs").fetchone()[0] == 1


def queue_claim(con):
    from rai3 import queue
    return queue.claim(con, "worker-us", ("US",), ("verify",))


def test_research_and_reflection_are_scheduled_by_every_worker(kb, con, sim):
    w = worker.Worker("CA", runner=fakellm.runner, idle_exit=True, max_tasks=1)
    w.run()
    kinds = {r[0] for r in con.execute("SELECT kind FROM tasks WHERE country='CA'")}
    assert {"discover", "research", "reflect"} <= kinds


def test_reflection_learns_applies_and_rolls_back(con):
    reflection.ensure(con)
    # two blocking reviewer findings of the same kind in the window -> generation rule is validated and activated
    con.execute("INSERT INTO postings(posting_id, requisition_key, company, company_norm, title, title_norm, discovered_at, canonical_url,"
                " state, state_at, country_code) VALUES ('X','x','c','c','t','t',?, 'x','DISCOVERED',?,'UK')", (db.now(), db.now()))
    for _ in range(2):
        con.execute("INSERT INTO quality_audits(posting_id, kind, verdict, issues_json, created_at) VALUES ('X','gate','FAIL',?,?)",
                    (json.dumps({"issues": [{"document": "answers", "category": "attribution", "problem": "team work as solo"}]}), db.now()))
    r = reflection.run(con, "UK", "worker-uk", runner=fakellm.runner)
    assert r["applied"] and reflection.active_generation_rules(con, "DE") == ["State team contributions as team work."]
    # lessons are shared with every country and injected into generation prompts
    from rai3 import generate
    generate.LESSONS[:] = reflection.active_generation_rules(con, "AU")
    assert "State team contributions as team work." in generate.writing_rules()
    generate.LESSONS[:] = []
    # evaluation: the metric got worse over enough gates -> rolled back
    con.execute("UPDATE lessons SET baseline=0.9")
    for _ in range(4):
        con.execute("INSERT INTO quality_audits(posting_id, kind, verdict, issues_json, created_at) VALUES ('X','gate','FAIL','{}',?)", (db.now(),))
    con.execute("UPDATE reflection_cycles SET at='2026-01-01T00:00:00Z'")
    reflection.run(con, "UK", "worker-uk", runner=fakellm.runner)
    # owner 2026-12-18: generation rules are no longer rolled back on a country-wide rate over 4 reviews; the new rule is an
    # experimental trial judged per rule once enough reviews exist (test_per_rule_evaluation_is_conservative...)
    assert con.execute("SELECT status, priority FROM lessons ORDER BY id LIMIT 1").fetchone()[:] == ("active", "experimental")


def test_generic_graduate_title_accepted_by_technical_description():
    jd = "Join our 2027 graduate programme. You will use Python, SQL and machine learning on cloud platforms."
    assert discovery.relevant_by_description("Technology Graduate Programme 2027", jd)
    assert not discovery.relevant_by_description("Graduate Programme 2027", "Sales and marketing rotation.")
    assert not discovery.employment_ok(discovery.Raw("x", "b", "c", "1", "PreMaster Program AI", ["Berlin"], "u"))[0] or \
        not discovery.title_ok("PreMaster Program AI")[0]


def _rule(con, action, priority=None, country=None, status="active"):
    reflection.ensure(con)
    cur = con.execute("INSERT INTO lessons(country, scope, category, lesson, action_type, action, status, priority, created_at)"
                      " VALUES (?,?,?,?,?,?,?,?,?)", (country, "global", "generation", "l", "generation_rule", action, status, priority, db.now()))
    return cur.lastrowid


def test_old_mandatory_rules_never_disappear_behind_newer_rules(con):
    old = _rule(con, "When a claim's ownership record says AI systems implemented the work, use only the verbs it gives.")
    pinned = _rule(con, "Prefer plain section headings.", priority="mandatory_owner")      # owner pin, whatever its wording
    for i in range(40):                                                                   # many newer, non-critical rules
        _rule(con, f"Style rule {i}: prefer short sentences in paragraph {i} about topic{i} and variant{i}x.")
    for task in ("resume", "documents", "outreach"):
        ids = [r["id"] for r in reflection.select_rules(con, "US", "any posting", task)]
        assert old in ids and pinned in ids, task
    sel = reflection.select_rules(con, "US", "any posting", "documents", extra_max=8)
    assert len([r for r in sel if r["priority"] == "normal"]) <= 8                         # supplements are bounded
    assert len(reflection.active_generation_rules(con, "US", "x", "documents")) == len(sel)


def test_mandatory_rules_are_not_truncated_by_the_budget_and_duplicates_collapse(con):
    m = [_rule(con, f"Every number {i} must keep its denominator and evaluation condition number{i} from claim{i}.") for i in range(6)]
    a = _rule(con, "Never use curly braces in any document text or sets.")
    b = _rule(con, "Never use curly braces in any document text or sets!")                     # near-duplicate of a -> newest kept
    sel = reflection.select_rules(con, None, "", "documents", budget_chars=10)
    ids = [r["id"] for r in sel]
    assert all(x in ids for x in m)                                                        # tiny budget never drops mandatory
    assert not (a in ids and b in ids)


def test_rules_follow_the_task_they_concern(con):
    o = _rule(con, "When an outreach message mentions a contact, quote their verified evidence only.")
    r = _rule(con, "Order resume bullets by relevance to the posting.")
    assert o not in [x["id"] for x in reflection.select_rules(con, None, "", "resume")]
    assert o in [x["id"] for x in reflection.select_rules(con, None, "", "outreach")]
    assert r in [x["id"] for x in reflection.select_rules(con, None, "resume bullets relevance", "resume")]


def test_inactive_rules_are_never_selected(con):
    x = _rule(con, "Every number must match the claim exactly.", status="rolled_back")
    assert x not in [r["id"] for r in reflection.select_rules(con, None, "", "documents")]


def test_owner_pinned_rules_are_never_merged_away(con):
    pinned = _rule(con, "Never use curly braces in any document text or sets.", priority="mandatory_owner")
    _rule(con, "Never use curly braces in any document text or sets!", priority="mandatory")      # newer near-duplicate
    assert pinned in [r["id"] for r in reflection.select_rules(con, None, "", "documents")]


def test_rule_prescribing_banned_wording_is_rejected_before_activation(con):
    v = reflection.vet_rule(con, "When the ownership record says so, write 'commissioned the sandbox' for that work.")
    assert not v["ok"] and v["status"] == "rejected" and "policy" in v["reason"]
    assert reflection.vet_rule(con, "Never write 'commissioned' for AI-implemented work.")["ok"]          # forbidding it is fine


def test_rule_contradicting_an_owner_rule_is_rejected(con):
    owner = _rule(con, "Write 'set the requirements for X' for AI-implemented work; never write 'designed and led the build of' for it.",
                  priority="mandatory_owner")
    v = reflection.vet_rule(con, "For AI-implemented work, always write 'designed and led the build of' to show ownership.")
    assert not v["ok"] and v["related"] == owner and "contradicts" in v["reason"]


def test_near_duplicates_are_not_activated_and_tried_rules_not_retried(con):
    a = _rule(con, "Every number in any document must appear character-for-character in a cited claim or company fact.")
    v = reflection.vet_rule(con, "Every number in any document must appear character for character in a cited claim or a company fact!")
    assert v["status"] == "superseded" and v["related"] == a
    rb = _rule(con, "Open each cover letter paragraph with the posting's own words about the team.", status="rolled_back")
    v = reflection.vet_rule(con, "Open every cover letter paragraph with the posting's own words about the team.")
    assert v["status"] == "rejected" and v["related"] == rb


def test_superseded_rules_keep_history_and_are_never_selected(con):
    s_ = _rule(con, "Every metric keeps its denominator and evaluation condition.", status="superseded")
    assert s_ not in [r["id"] for r in reflection.select_rules(con, None, "", "documents")]
    assert con.execute("SELECT status FROM lessons WHERE id=?", (s_,)).fetchone()[0] == "superseded"


def _review(con, pid, cats, at):
    from rai3 import db as _db
    con.execute("INSERT OR IGNORE INTO postings(posting_id, requisition_key, company, company_norm, title, title_norm, discovered_at,"
                " canonical_url, state, state_at, country_code) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                (pid, "rk" + pid, "A", "a", "ML", "ml", at, "u" + pid, "DISCOVERED", at, "US"))
    con.execute("INSERT INTO quality_audits(posting_id, kind, verdict, issues_json, doc_ids_json, reviewer, created_at) VALUES (?,?,?,?,?,?,?)",
                (pid, "gate", "FAIL" if cats else "PASS", json.dumps({"issues": [{"category": c, "document": "resume"} for c in cats]}), "[]", "t", at))


def test_per_rule_evaluation_is_conservative_and_never_touches_owner_rules(con):
    from rai3 import db as _db
    exp = _rule(con, "Every number keeps its unit.", priority="experimental")
    own = _rule(con, "Every metric keeps its denominator.", priority="mandatory_owner")
    con.execute("UPDATE lessons SET created_at='2026-01-01T00:00:00Z' WHERE id IN (?,?)", (exp, own))
    for i in range(5):                                   # small sample: harmful-looking but must not be judged
        t = f"2026-01-02T00:{i:02d}:00Z"
        _review(con, f"PS{i}", ["wrong_number", "wrong_number"], t)
        con.execute("INSERT INTO audit_log(actor, action, target, detail, at) VALUES ('s','rules_applied',?,?,?)",
                    (f"PS{i}", json.dumps({"rules": [exp, own]}), t))
    for i in range(5):
        _review(con, f"PB{i}", [], f"2026-01-01T12:{i:02d}:00Z")
    reflection.evaluate_rules(con)
    assert con.execute("SELECT status FROM lessons WHERE id=?", (exp,)).fetchone()[0] == "active"
    for i in range(25):                                  # enough data, clearly worse on its own target
        t = f"2026-01-03T{i // 60:02d}:{i % 60:02d}:00Z"
        _review(con, f"PE{i}", ["wrong_number", "wrong_number"], t)
        con.execute("INSERT INTO audit_log(actor, action, target, detail, at) VALUES ('s','rules_applied',?,?,?)",
                    (f"PE{i}", json.dumps({"rules": [exp, own]}), t))
        _review(con, f"PN{i}", [], f"2026-01-01T13:{i:02d}:00Z")
    res = {e["rule"]: e for e in reflection.evaluate_rules(con)}
    assert res[exp]["verdict"] == "harmful"
    assert con.execute("SELECT status FROM lessons WHERE id=?", (exp,)).fetchone()[0] == "rolled_back"     # history kept, not deleted
    assert con.execute("SELECT status, priority FROM lessons WHERE id=?", (own,)).fetchone()[:] == ("active", "mandatory_owner")


def test_vetting_catches_the_real_contradictory_rules_without_false_alarms(con):
    r10 = ("When a claim's ownership or contribution_type says AI agents or others implemented the work, the candidate's sentence must use "
           "only the verb the ownership field gives the candidate (e.g. commissioned, directed, reviewed, set scope, held the gate).")
    r182 = ("When a claim's restrictions prescribe disclosure wording for how the work was implemented (for example, 'AI-assisted "
            "implementation that the candidate directed and reviewed'), use that wording once, in the same sentence that first describes the work.")
    r242 = ("When a posting's mandatory requirements include building with AI tools (AI-native, AI-assisted development), use the claim "
            "whose ownership field records AI-assisted implementation as the mapped evidence in the cover letter.")
    r262 = "Describe a claim's setting (course or coursework, institution name, team size, or the candidate's team role) only with words that appear in that claim's text."
    _rule(con, 'Write "set the requirements for X"; never write "designed and led the build of", "I found" or "commissioned".', priority="mandatory_owner")
    assert not reflection.vet_rule(con, r10)["ok"] and not reflection.vet_rule(con, r182)["ok"]
    assert reflection.vet_rule(con, r242)["ok"] and reflection.vet_rule(con, r262)["ok"]   # AI-asking context / apostrophes


def test_negation_inside_a_condition_does_not_flip_the_instruction(con):
    _rule(con, "Describe a claim's setting only with its own words. If the claim gives no team size, write 'our team' or 'as team lead' with no number.",
          priority="mandatory")
    r352 = ("When a claim's restrictions say the work was a team project, any first-person ownership phrase ('my project', 'sole committer', "
            "'I built') must be in a sentence that also says it was a team project. If the sentence can't fit that, write 'our team'.")
    assert reflection.vet_rule(con, r352)["ok"]                              # both rules prescribe 'our team': no contradiction

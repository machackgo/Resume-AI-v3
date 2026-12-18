"""Owner 2026-12-16: deterministic pre-match ranking; weak/ambiguous postings are deferred, never rejected."""
import json
import re
import sqlite3

from rai3 import priority


def _con(jd, verdict="UNCONFIRMED", checks=()):
    c = sqlite3.connect(":memory:")
    c.row_factory = sqlite3.Row
    c.execute("CREATE TABLE jd_versions(id INTEGER PRIMARY KEY, posting_id TEXT, text TEXT)")
    c.execute("CREATE TABLE eligibility_assessments(id INTEGER PRIMARY KEY, posting_id TEXT, verdict TEXT, checks_json TEXT)")
    c.execute("INSERT INTO jd_versions(posting_id, text) VALUES ('P1', ?)", (jd,))
    c.execute("INSERT INTO eligibility_assessments(posting_id, verdict, checks_json) VALUES ('P1', ?, ?)",
              (verdict, json.dumps({"checks": list(checks)})))
    return c


def test_strong_early_career_ai_role_outranks_senior_and_weak(monkeypatch):
    monkeypatch.setattr(priority, "kb_skills", lambda: [(n, re.compile(n, re.I)) for n in
                                                       ("Python", "PyTorch", "RAG", "LLM", "FastAPI", "Docker", "SQL")])
    p = lambda t, d="2026-12-15": {"posting_id": "P1", "title": t, "date_posted": d, "discovered_at": d, "sponsorship_text": ""}
    strong = priority.score(_con("New grad role. Python, PyTorch, RAG, LLM, FastAPI, Docker, SQL. 0-1 years."), p("Applied AI Engineer (New Grad)"))[0]
    senior = priority.score(_con("Python, PyTorch. 7+ years of experience."), p("Senior Staff ML Engineer"))[0]
    nosp = priority.score(_con("Python. We do not provide visa sponsorship."), p("Software Engineer", "2026-06-01"))[0]
    assert priority.tier(strong) == "A" and priority.tier(senior) == "C" and nosp < strong
    mts = priority.score(_con("Python, PyTorch, RAG, LLM."), p("Member of Technical Staff, AI"))[1]
    assert "senior title" not in mts                          # MTS is a generic title at AI labs, not seniority
    assert priority.priority_offset(strong) < priority.priority_offset(senior)


def test_held_tiers_follow_config_and_deadlines_are_captured(monkeypatch):
    monkeypatch.setattr(priority.config, "load", lambda: {"match_hold_tiers": ["B", "C"]})
    assert priority.held_tiers() == {"B", "C"}
    c = _con("Great role. Closing date: 9 January 2027.")
    assert priority.deadline(c, {"posting_id": "P1", "deadline": None}) == "9 January 2027"
    assert priority.deadline(c, {"posting_id": "P1", "deadline": "2027-02-01"}) == "2027-02-01"

"""Professional CV policy V2: deterministic binding of synthesised resume text back to evidence."""
import json
from rai3 import cv, kb_client


def K():
    claims = {
        "CLM-A-1": {"claim_id": "CLM-A-1", "project_id": "PRJ-A", "resume_eligible": True, "publication_status": "public",
                    "claim_text": "Hybrid retrieval restored 12/12 components on a synthetic benchmark.", "evidence_ids": ["EV-1"]},
        "CLM-B-1": {"claim_id": "CLM-B-1", "project_id": "PRJ-B", "resume_eligible": True, "publication_status": "public",
                    "claim_text": "Team model reached 0.87 F1.", "evidence_ids": ["EV-2"]},
        "CLM-C-1": {"claim_id": "CLM-C-1", "project_id": "PRJ-C", "resume_eligible": True, "publication_status": "public",
                    "claim_text": "c", "evidence_ids": []},
        "CLM-A-X": {"claim_id": "CLM-A-X", "project_id": "PRJ-A", "resume_eligible": False, "publication_status": "public",
                    "claim_text": "not eligible", "evidence_ids": []},
    }
    return {"root": __import__("pathlib").Path("/nonexistent"), "claims": claims,
            "projects": {"PRJ-A": {"name": "Resume AI", "tech_stack": ["Python", "SQLite"]},
                         "PRJ-B": {"name": "Yelp", "tech_stack": ["PyTorch"]},
                         "PRJ-C": {"name": "Other", "tech_stack": []}},
            "skills": [{"name": "Python", "aliases": [], "resume_eligible": True, "category": "language"},
                       {"name": "Go", "aliases": [], "resume_eligible": True, "category": "language", "skill_id": "SKL-go"},
                       {"name": "Claude Code", "aliases": [], "resume_eligible": True, "category": "tool"},
                       {"name": "Kubernetes", "aliases": [], "resume_eligible": False, "category": "cloud"}],
            "contributions": [], "restrictions": [],
            "display": {"PRJ-A": {"context": "Independent project · code written by AI coding agents"},
                        "PRJ-B": {"context": "Example University course · team of 5"}, "PRJ-C": {"context": ""}}}


def out(bullet_a="Designed a hybrid BM25 and MiniLM retrieval pipeline that restored 12/12 evidence components on a synthetic benchmark.",
        ctx_b="Graduate NLP team project · team of 5", skills=("Python",)):
    return {"positioning": "x", "skills": [{"label": "Languages", "items": list(skills)}],
            "projects": [{"project_id": "PRJ-A", "heading": "Resume AI", "context": "Independent project", "stack": ["Python"],
                          "bullets": [{"text": bullet_a, "claim_ids": ["CLM-A-1"]}, {"text": "Built x.", "claim_ids": ["CLM-A-1"]}]},
                         {"project_id": "PRJ-B", "heading": "Yelp", "context": ctx_b, "stack": [],
                          "bullets": [{"text": "Our team reached 0.87 F1.", "claim_ids": ["CLM-B-1"]},
                                      {"text": "Evaluated y.", "claim_ids": ["CLM-B-1"]}]},
                         {"project_id": "PRJ-C", "heading": "Other", "context": "Independent", "stack": [],
                          "bullets": [{"text": "Led z.", "claim_ids": ["CLM-C-1"]}, {"text": "Led w.", "claim_ids": ["CLM-C-1"]}]}]}


def run(o, monkeypatch, required=()):
    monkeypatch.setattr(cv, "record_text", lambda K, pid, limit=0: "team of 5")
    monkeypatch.setattr(kb_client, "validate_text", lambda *a, **k: {"issues": []})
    return cv.verify(K(), o, ["PRJ-A", "PRJ-B", "PRJ-C"], list(required))


def test_boilerplate_and_internal_ids_are_caught():
    for t in ["code written by AI coding agents", "Directed AI agents to build a RAG pipeline", "Commissioned a sandbox",
              "Agent-implemented fix", "AI-session review", "scope, approvals and gate decisions mine", "see CLM-RAI-0004",
              "commit 6be71b7a", "with substantial AI coding-agent assistance", "built with Claude Code",
              "supervised AI agents that implemented the fix"]:
        assert cv.boilerplate_hits(t), t
    for t in ["Designed a multi-agent research supervisor with tool calling and reflection memory",
              "linkedin.com/in/alex-rivera-a1b2c3", "Architected agent orchestration with leases",
              "Fine-tuned Qwen2.5-1.5B with LoRA (0.4384 macro F1)", "Built a launchd-supervised agent runner",
              "executing 5 task types through a tool-restricted Claude Code CLI child"]:
        assert not cv.boilerplate_hits(t), t


def test_clean_output_verifies(monkeypatch):
    assert run(out(), monkeypatch) == []


def test_hand_coding_claims_and_wrong_project_claims_fail(monkeypatch):
    issues = run(out(bullet_a="Wrote from scratch a hybrid retrieval pipeline (12/12 components, synthetic benchmark)."), monkeypatch)
    assert any("hand-written" in i for i in issues)
    o = out()
    o["projects"][2]["bullets"][0]["claim_ids"] = ["CLM-B-1"]  # a PRJ-C bullet citing a PRJ-B claim
    assert any("belongs to PRJ-B" in i for i in run(o, monkeypatch))
    o = out()
    o["projects"][0]["bullets"][0]["claim_ids"] = ["CLM-A-X"]
    assert any("not resume-eligible" in i for i in run(o, monkeypatch))


def test_team_project_must_say_team_and_skills_must_be_verified(monkeypatch):
    assert any("team project" in i for i in run(out(ctx_b="Graduate NLP project"), monkeypatch))
    issues = run(out(skills=("Python", "Kubernetes", "Claude Code")), monkeypatch)
    assert any("Kubernetes" in i and "catalogue" in i for i in issues)
    assert any("Claude Code" in i for i in issues)
    assert any("required verified skill" in i for i in run(out(), monkeypatch, required=["SQLite-x"]))


def test_skills_must_be_demonstrated_by_a_printed_project(monkeypatch):
    issues = run(out(skills=("Python", "Go")), monkeypatch)
    assert any("'Go' is not demonstrated" in i for i in issues)
    assert not any("'Python' is not demonstrated" in i for i in issues)


def test_ai_tool_wording_allowed_only_when_the_employer_asks():
    t = "Built the platform with AI coding agents (Claude Code) while owning architecture, review and testing"
    assert cv.boilerplate_hits(t) and not cv.boilerplate_hits(t, allow_ai_tools=True)
    assert cv.employer_asks_ai_tools("AI-native: you know how to build with AI tools")
    assert not cv.employer_asks_ai_tools("Design scalable backend services in Go")
    assert cv.boilerplate_hits("scope, approvals and gate decisions mine", allow_ai_tools=True)   # ownership boilerplate always banned


def test_gate_blocks_only_material_professional_criteria_and_skips_adjudicated(monkeypatch, tmp_path):
    from rai3 import config, quality
    crit = {k: "adequate" for k in quality.PRO_CRITERIA}
    crit["project_selection"] = "weak"                       # advisory -> no block
    rev = {"issues": [{"document": "resume", "category": "professional_quality", "quote": "x", "problem": "style", "fix": ""}],
           "professional": {"verdict": "NOT_READY", "criteria": crit}}
    assert quality.gate([], rev)[0] == "PASS"
    crit["attribution_accuracy"] = "weak"                    # material -> block
    assert quality.gate([], rev)[0] == "FAIL"
    issue = {"document": "resume", "category": "unsupported_claim", "quote": "Removed one look-ahead leakage path", "problem": "p", "fix": ""}
    monkeypatch.setattr(config, "home", lambda: tmp_path)
    (tmp_path / "adjudications.jsonl").write_text(json.dumps({"posting_id": "P1", "signature": quality.signature(issue), "class": "E"}) + "\n")
    rev2 = {"issues": [issue], "professional": {"verdict": "READY", "criteria": {k: "adequate" for k in quality.PRO_CRITERIA}}}
    assert quality.gate([], rev2, "P1")[0] == "PASS"
    assert quality.gate([], rev2, "P2")[0] == "FAIL"


def test_rounding_preserving_the_result_is_traceable_but_new_numbers_are_not():
    assert cv.rounded_from("0.44", {"0.4384"}) and cv.rounded_from("19", {"19.02"})
    assert not cv.rounded_from("0.45", {"0.4384"}) and not cv.rounded_from("3", {"2.6"})


def test_combined_stack_entry_is_checked_name_by_name(monkeypatch):
    o = out()
    o["projects"][0]["stack"] = ["Python / SQLite"]                 # both in PRJ-A's stack: no finding
    assert not any("stack:" in i for i in run(o, monkeypatch))
    o["projects"][0]["stack"] = ["Python / Kubernetes"]             # one unsupported part still fails the entry
    assert any("stack: 'Python / Kubernetes'" in i for i in run(o, monkeypatch))


def test_retry_skipped_only_when_the_deterministic_clean_up_resolves_everything(monkeypatch):
    monkeypatch.setattr(cv, "record_text", lambda K, pid, limit=0: "team of 5")
    monkeypatch.setattr(kb_client, "validate_text", lambda *a, **k: {"issues": []})
    pids = ["PRJ-A", "PRJ-B", "PRJ-C"]
    o = out(skills=("Python", "Go"))                                 # only an undemonstrated skill
    probs = cv.verify(K(), o, pids, [])
    assert probs and cv.substantive(K(), o, probs, pids, [], False) == []
    assert o["skills"][0]["items"] == ["Python", "Go"]               # the real draft is untouched
    o = out(bullet_a="Wrote from scratch a hybrid retrieval pipeline (12/12 components, synthetic benchmark).", skills=("Python", "Go"))
    probs = cv.verify(K(), o, pids, [])
    assert any("hand-written" in x for x in cv.substantive(K(), o, probs, pids, [], False))


def _hk():
    k = K()
    k["claims"]["CLM-A-2"] = {"claim_id": "CLM-A-2", "project_id": "PRJ-A", "resume_eligible": True, "publication_status": "public",
                              "claim_text": "Adapted Qwen2.5-1.5B with QLoRA (4-bit) on 18 tool-call examples.", "evidence_ids": ["EV-3"]}
    k["claims"]["CLM-A-3"] = {"claim_id": "CLM-A-3", "project_id": "PRJ-A", "resume_eligible": True, "publication_status": "public",
                              "claim_text": "Knowledge distillation from a 27B teacher into a 4B student.", "evidence_ids": ["EV-4"]}
    return k


def test_headline_accepts_verified_equivalents_and_needs_genuine_claims():
    o = out()
    o["projects"][0]["bullets"][1] = {"text": "Adapted Qwen2.5-1.5B with QLoRA (4-bit) on 18 tool-call examples.", "claim_ids": ["CLM-A-2"]}
    hs = {h["phrase"]: h for h in cv.headline_support(_hk(), o, ["PRJ-A", "PRJ-B", "PRJ-C"], "LLM fine-tuning, distillation, retrieval and evaluation")}
    assert hs["LLM fine-tuning"]["status"] == "printed"                     # QLoRA counts as fine-tuning
    assert hs["retrieval"]["status"] == "printed" and hs["evaluation"]["status"] == "printed"
    assert hs["distillation"]["status"] == "kb_only" and hs["distillation"]["claims"] == ["CLM-A-3"]   # in the KB, not printed
    o2 = out()
    o2["projects"][0]["bullets"][1] = {"text": "Fine-tuned an LLM.", "claim_ids": ["CLM-A-1"]}             # keyword stuffing: claim says nothing
    h2 = {h["phrase"]: h for h in cv.headline_support(K(), o2, ["PRJ-A", "PRJ-B", "PRJ-C"], "LLM fine-tuning")}
    assert h2["LLM fine-tuning"]["status"] == "none"


def test_headline_issues_never_remove_skills_and_retry_at_most_once(monkeypatch):
    monkeypatch.setattr(cv, "record_text", lambda K, pid, limit=0: "team of 5")
    monkeypatch.setattr(kb_client, "validate_text", lambda *a, **k: {"issues": []})
    pids, o = ["PRJ-A", "PRJ-B", "PRJ-C"], out()
    probs = cv.verify(_hk(), o, pids, [], False, "LLM fine-tuning, distillation and retrieval")
    hp = [x for x in probs if x.startswith("headline:")]
    assert any("'distillation'" in x and "CLM-A-3" in x for x in hp)       # actionable: names the supporting claim
    assert not any(x.startswith("skills") for x in probs)                    # headline logic never touches skills
    assert cv.substantive(_hk(), o, probs, pids, [], False, 1, "LLM fine-tuning, distillation and retrieval")      # one retry
    assert not cv.substantive(_hk(), o, probs, pids, [], False, 2, "LLM fine-tuning, distillation and retrieval")  # then code drops it


def test_headline_joins_read_naturally_and_fallback_uses_only_supported_capabilities():
    assert cv.join_phrases(["GPU-constrained training", "Production verification", "incident diagnosis"]) == \
        "GPU-constrained training, production verification and incident diagnosis"
    assert cv.join_phrases(["feature engineering", "model evaluation"]) == "Feature engineering and model evaluation"
    o = out()          # PRJ-A retrieval + PRJ-B F1 evaluation are printed and backed by their claims
    fb = cv.fallback_phrases(K(), o, ["PRJ-A", "PRJ-B", "PRJ-C"], "retrieval evaluation role", [])
    assert "retrieval" in fb and all(cv.headline_support(K(), o, ["PRJ-A", "PRJ-B", "PRJ-C"], x)[0]["status"] == "printed" for x in fb)

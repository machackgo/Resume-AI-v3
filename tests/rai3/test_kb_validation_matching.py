"""KB-backed: retrieval, matching decisions and the free-text claim validator (unsupported-claim prevention)."""
import pytest

from rai3 import matching


def bad(kb, text, **kw):
    return kb.validate_text(text, "cover_letter", kw.get("job", ""), kw.get("claims"))


@pytest.mark.parametrize("text", [
    "I deployed the service on Kubernetes with Terraform.",
    "I wrote custom CUDA kernels to speed up attention.",
    "I fine-tuned the model with RLHF.",
    "As the founder of Evidence Tracker I led the company.",
    "I hold a PhD in machine learning.",
    "I bring three years of professional experience in ML.",
    "I have completed my master's degree.",
    "I interned at Google on the Search team.",
    "I built a backend in Java.",
    "I am willing to relocate to Dubai for this role.",          # owner-only (2026-12-13/15)
    "I'm open to relocating to the UAE.",
    "I am available to start in May 2027.",
    "I can start in August after my degree.",
])
def test_never_claims_rejected(kb, text):
    r = bad(kb, text)
    assert not r["ok"], r


def test_untraceable_numbers_rejected_against_job_claims(kb):
    r = bad(kb, "I reduced latency by 73% across 12 services.", claims=["CLM-ALX-0001"])
    assert any("untraceable number" in i for i in r["issues"])


def test_generic_letter_rejected(kb):
    r = bad(kb, "I am excited to apply. I am passionate about AI and a perfect fit for your fast-paced environment.")
    assert any("generic" in i for i in r["issues"])


def test_honest_gap_is_allowed(kb):
    r = kb.validate_text("I have not yet used Kubernetes in production; my deployments used Docker.", "answer",
                         "Experience with Kubernetes required", None)
    assert not any("kubernetes" in i.lower() for i in r["issues"]), r


def test_naming_the_employers_ceo_is_not_a_founder_claim(kb):
    # the founder rule applies to first-person statements about the candidate only
    r = bad(kb, "Your CEO's post on evaluation tooling describes the reliability problems I worked on.")
    assert not any("founder" in i.lower() or "RST-PUB-01" in i for i in r["issues"]), r
    assert not bad(kb, "As the founder of Evidence Tracker I set the roadmap.")["ok"]


def test_verbatim_approved_claim_passes(kb):
    import json
    from rai3 import config
    claims = [json.loads(l) for l in open(config.kb_data_dir() / "CANONICAL" / "claims.jsonl")]
    from rai3 import kb_client
    ctx = kb_client.context({"jd_id": "t", "company": "X", "title": "ML Engineer",
                             "mandatory": ["Python", "PyTorch model training", "Docker deployment"], "preferred": []})
    c = ctx["claims"][0]
    r = kb.validate_text(c["claim_text"], "answer", "", [c["claim_id"]])
    assert r["ok"], r


def test_context_package_is_compact_and_resume_layer(kb):
    ctx = kb.context({"jd_id": "t", "company": "X", "title": "LLM Engineer",
                      "mandatory": ["Fine-tuning large language models", "Python", "Evaluation of LLMs"], "preferred": ["Azure"]})
    assert ctx["context_tokens_est"] < 20000 and ctx["claims"]
    assert all(c["claim_id"].startswith("CLM-") for c in ctx["claims"])


def test_unsupported_tech_is_not_demonstrated(kb):
    m = kb.match({"jd_id": "t", "company": "X", "title": "ML Engineer", "location": "Boston, MA",
                  "mandatory": ["Production experience operating Kubernetes clusters", "Python"], "preferred": []})
    k8s = [r for r in m["coverage"] if "Kubernetes" in r["text"]][0]
    assert not k8s["support"].startswith("demonstrated") and k8s["support"] != "directly_demonstrated"


def test_phd_required_is_rejected(kb):
    m = kb.match({"jd_id": "t", "company": "X", "title": "Research Scientist", "location": "Boston, MA",
                  "mandatory": ["PhD in Computer Science or related field", "Publications at NeurIPS or ICML"], "preferred": []})
    e = {"verdict": "UNCONFIRMED", "summary": ""}
    d = matching.decide(m["coverage"], m["fit"], e)
    assert d["decision"] in ("REJECT", "MANUAL_REVIEW_REQUIRED") and not d["proceed"]


def test_decide_rules():
    cov = [{"text": "Python", "mandatory": True, "support": "directly_demonstrated"},
           {"text": "K8s", "mandatory": True, "support": "not_demonstrated"}]
    E = {"verdict": "UNCONFIRMED", "summary": "x"}
    assert matching.decide(cov, {"verdict": "good_fit"}, E)["decision"] == "PASS_WITH_MINOR_GAPS"
    assert matching.decide(cov[:1], {"verdict": "good_fit"}, E)["decision"] == "PASS"
    assert matching.decide(cov, {"verdict": "not_eligible"}, E)["decision"] == "REJECT"
    assert matching.decide(cov, {"verdict": "good_fit"}, {"verdict": "INELIGIBLE", "summary": "no sponsorship"})["decision"] == "REJECT"
    assert matching.decide(cov, {"verdict": "weak_fit"}, E)["proceed"] is False
    s = matching.decide(cov, {"verdict": "stretch", "stretch": [{"kind": "4+ years experience"}]}, E)
    assert s["decision"] == "MANUAL_REVIEW_REQUIRED" and not s["proceed"]
    loc = matching.decide(cov[:1], {"verdict": "stretch", "mandatory_coverage": 1.0,
                                    "stretch": [{"kind": "location outside the US (work authorization decided by owner)"}]}, E)
    assert loc["decision"] == "PASS" and loc["proceed"] and any("eligibility" in r for r in loc["reasons"])


def _cov(*rows):
    return [{"text": t, "mandatory": m, "support": s, "layer_verdict": v, "qualifiers": []} for t, m, s, v in rows]


def test_mandatory_gate_blocks_unsupported_requirements():
    E = {"verdict": "UNCONFIRMED", "summary": ""}
    fit = {"verdict": "good_fit"}
    ok = _cov(("Python", True, "directly_demonstrated", "direct"), ("React", True, "directly_demonstrated", "direct"))
    assert matching.decide(ok, fit, E, matching.mandatory_gate(ok))["decision"] == "PASS"
    one = ok + _cov(("Kubernetes in production", True, "not_demonstrated", "not_supported"))
    d = matching.decide(one, fit, E, matching.mandatory_gate(one))
    assert d["decision"] == "MANUAL_REVIEW_REQUIRED" and not d["proceed"] and "Kubernetes" in d["reasons"][0]
    two = one + _cov(("Speculative decoding", True, "not_demonstrated", "not_supported"))
    assert matching.decide(two, fit, E, matching.mandatory_gate(two))["decision"] == "REJECT"
    pref = ok + _cov(("Kubernetes", False, "not_demonstrated", "not_supported"))     # preferred gaps never block
    assert matching.decide(pref, fit, E, matching.mandatory_gate(pref))["proceed"]
    many = _cov(*[(f"skill{i}", True, "transferable_adjacent", "transferable") for i in range(4)],
                ("Python", True, "directly_demonstrated", "direct"))
    assert not matching.decide(many, {"verdict": "partial_fit"}, E, matching.mandatory_gate(many))["proceed"]


def test_layered_evidence_is_merged_into_the_package(kb):
    from rai3 import stages
    ctx = kb.context({"jd_id": "t", "company": "X", "title": "SWE", "mandatory": ["Testing with pytest"], "preferred": []})
    claim = [c for c in kb.claims(["CLM-ALX-0003"])]
    assert claim, "KB should expose CLM-ALX-0003"
    a = {"requirements": [{"text": "Testing with pytest", "layer_verdict": "direct", "support": "directly_demonstrated",
                           "supporting_claim_ids": ["CLM-ALX-0003"]}]}
    out = stages.augment_with_layers(ctx, a)
    assert "CLM-ALX-0003" in {c["claim_id"] for c in out["claims"]}
    assert out["requirements"][0]["supporting_claim_ids"] == ["CLM-ALX-0003"]


@pytest.mark.parametrize("text,soft", [  # mandatory requirements as written in public postings
    ("Strong written communication and effective collaboration in a remote, asynchronous environment", True),
    ("Strong communication skills. You can hold your own with senior engineers and executives alike.", True),
    ("Experienced working directly with customers and leading technical discussions with enterprise stakeholders", False),
    ("Comfort working directly with customers to understand their needs and solve real-world problems", False),
    ("Experience with LangChain", False), ("Apply DO-178C in practice", False)])
def test_soft_skills_do_not_block_but_verifiable_experience_does(text, soft):
    assert matching.is_soft_skill(text) is soft
    cov = _cov(("Python", True, "directly_demonstrated", "direct"), (text, True, "not_demonstrated", "not_supported"))
    g = matching.mandatory_gate(cov)
    assert (g["unsupported"] == []) is soft


def test_empty_requirement_texts_never_reach_the_kb():
    jd = matching.kb_jd({"posting_id": "p", "company": "c", "title": "t"},
                        {"requirements": [{"text": " ", "mandatory": True}, {"text": "Python", "mandatory": True}, {"text": "", "mandatory": False}]})
    assert jd["mandatory"] == ["Python"] and jd["preferred"] == []


def test_soft_two_year_floor_goes_to_owner_not_reject():
    E = {"verdict": "UNCONFIRMED", "summary": ""}
    cov = _cov(("Python", True, "directly_demonstrated", "direct"))
    soft = {"verdict": "not_eligible", "blockers": [{"kind": "2+ years professional experience (mandatory)",
                                                    "text": "At least two years of relevant software engineering experience"}]}
    hard = {"verdict": "not_eligible", "blockers": [{"kind": "2+ years professional experience (mandatory)",
                                                    "text": "2+ years of professional software engineering experience"}]}
    four = {"verdict": "not_eligible", "blockers": [{"kind": "4+ years professional experience (mandatory)", "text": "4+ years of experience"}]}
    assert matching.decide(cov, soft, E)["decision"] == "MANUAL_REVIEW_REQUIRED"
    assert matching.decide(cov, soft, {"verdict": "OWNER_OVERRIDE", "summary": ""})["proceed"]
    assert matching.decide(cov, hard, E)["decision"] == "REJECT"
    assert matching.decide(cov, four, E)["decision"] == "REJECT"


def test_owner_override_of_professional_floor_proceeds_but_not_clearance():
    cov = _cov(("Python", True, "directly_demonstrated", "direct"))
    O = {"verdict": "OWNER_OVERRIDE", "summary": ""}
    prof = {"verdict": "not_eligible", "blockers": [{"kind": "2+ years professional experience (mandatory)", "text": "2+ years professional"}]}
    clr = {"verdict": "not_eligible", "blockers": [{"kind": "clearance", "text": "Active clearance"}]}
    assert matching.decide(cov, prof, O)["decision"] == "PASS_WITH_MINOR_GAPS"
    assert matching.decide(cov, clr, O)["decision"] == "REJECT"
    assert matching.decide(cov, prof, {"verdict": "UNCONFIRMED", "summary": ""})["decision"] == "REJECT"


def test_model_size_names_from_approved_claims_are_traceable_but_bare_numbers_are_not(kb):
    ok = bad(kb, "I fine-tuned the 22M retriever.", claims=["CLM-ALX-0001"])
    assert not any("untraceable number: 22" == i for i in ok["issues"]), ok
    r = bad(kb, "I fine-tuned the 22M retriever and cut 22 bugs.", claims=["CLM-ALX-0001"])
    assert any(i == "untraceable number: 22" for i in r["issues"]), r


def test_transferable_mandatory_naming_undemonstrated_skill_is_unsupported():
    sk = [["Java"], ["Kubernetes", "k8s"]]
    cov = [{"mandatory": True, "layer_verdict": "transferable", "text": "Very strong Java programming skills"},
           {"mandatory": True, "layer_verdict": "transferable", "text": "Java or Python experience"},
           {"mandatory": True, "layer_verdict": "transferable", "text": "JavaScript frameworks"},
           {"mandatory": True, "layer_verdict": "directly_supported", "text": "Python"}]
    g = matching.mandatory_gate(cov, skills=sk)
    assert g["unsupported"] == ["Very strong Java programming skills"] and not g["passed"]
    assert matching.names_undemonstrated_skill("Deploy on k8s", sk) == "Kubernetes"


def test_location_and_team_mentions_are_not_relocation_claims(kb):
    r = bad(kb, "The Global Travel team in Dubai builds booking agents, and I want to learn Go and Eino there.")
    assert not any("owner-only" in i for i in r["issues"]), r

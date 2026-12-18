"""Regression tests for the career KB integration (synthetic fixture; hashing embeddings; no network)."""
import json
import shutil
from pathlib import Path

import pytest

from career_kb import build as kb_build
from career_kb.adapter import CareerCorpus, cards
from career_kb.check import check
from career_kb.index import open_index
from career_kb.lexicon import find_terms
from career_kb.retrieve import CareerRetriever, assemble_context
from career_kb.schema import validate

FIXTURE = Path(__file__).parent / "fixture_kb"


@pytest.fixture()
def kb(tmp_path):
    root = tmp_path / "kb"
    shutil.copytree(FIXTURE, root)
    for d in ("20_AUDIT_REPORTS", "18_RAG_INGESTION"):
        (root / d).mkdir(exist_ok=True)
    m = kb_build.build(root, ["SYN"])
    assert m["check_errors"] == 0, (root / "20_AUDIT_REPORTS" / "build_check.txt").read_text()
    return root


def test_schema_rejects_unknown_enum_and_extra_field():
    rec = {"schema_version": 1, "restriction_id": "RST-X-01", "kind": "bogus", "rule": "r", "reason": "x", "extra": 1}
    errs = validate("restriction", rec)
    assert any("bogus" in e for e in errs) and any("extra" in e.lower() or "additional" in e.lower() for e in errs)


def test_checker_blocks_ineligible_resume_claims(tmp_path):
    d = tmp_path / "s"
    shutil.copytree(FIXTURE / "_staging" / "SYN", d)
    rows = [json.loads(l) for l in (d / "claims.jsonl").read_text().splitlines()]
    rows[5]["resume_eligible"] = True           # planned claim flipped to eligible
    rows[4]["resume_eligible"] = True           # teammate-owned claim flipped to eligible
    (d / "claims.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))
    errs, _, _ = check([d])
    assert any("CLM-SYN-0006" in e and "planned" in e for e in errs)
    assert any("CLM-SYN-0005" in e and "teammate_owned" in e for e in errs)


def test_metric_requires_conditions(tmp_path):
    d = tmp_path / "s"
    shutil.copytree(FIXTURE / "_staging" / "SYN", d)
    rows = [json.loads(l) for l in (d / "claims.jsonl").read_text().splitlines()]
    rows[2]["evaluation_conditions"] = None
    (d / "claims.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))
    errs, _, _ = check([d])
    assert any("metric without evaluation_conditions" in e for e in errs)


def test_layers_separate_private_and_resume(kb):
    corpus = CareerCorpus.load(kb)
    resume = {a.card_id for a, _ in cards(corpus, "resume")}
    private = {a.card_id for a, _ in cards(corpus, "private")}
    assert "CLM-SYN-0005" not in resume and "CLM-SYN-0006" not in resume
    assert {"CLM-SYN-0005", "CLM-SYN-0006"} <= private
    assert resume < private


def test_card_carries_identity_ownership_conditions_and_limits(kb):
    corpus = CareerCorpus.load(kb)
    a = next(a for a, _ in cards(corpus, "resume") if a.card_id == "CLM-SYN-0003")
    text = a.read().normalized
    assert text.startswith("Project: Synthetic Evidence API")
    assert "conditions: CI run 1 on main" in text and "Ownership: individual_implementation" in text
    assert "Limitations:" in text and a.metadata["evidence_ids"] == ["EV-SYN-0002"]


def test_skills_derived_only_from_evidence(kb):
    skills = {json.loads(l)["skill_id"]: json.loads(l) for l in (kb / "CANONICAL" / "skills.jsonl").read_text().splitlines()}
    assert skills["SKL-fastapi"]["resume_eligible"]
    assert not skills["SKL-reinforcement-learning"]["resume_eligible"]   # planned only
    assert not skills["SKL-kubernetes"]["resume_eligible"]               # taxonomy entry, no evidence


def test_index_is_idempotent_and_incremental(kb):
    a = open_index(kb, "resume", "hashing")
    ids = sorted(a.embedding_ids)
    misses = a.manifest["cache_misses"]
    a.close()
    b = open_index(kb, "resume", "hashing")
    assert sorted(b.embedding_ids) == ids
    assert misses > 0 and b.manifest["cache_misses"] == 0
    b.close()


def test_retrieval_filters_and_skill_channel(kb):
    idx = open_index(kb, "private", "hashing")
    r = CareerRetriever(idx)
    hits = r.search("Experience with GitHub Actions CI and pytest", top_k=3)
    assert hits[0].card_id == "CLM-SYN-0003"
    ids = [h.card_id for h in r.search("trained the 4B baseline model", top_k=6)]
    assert "CLM-SYN-0005" not in ids                                     # teammate work filtered by default
    idx.close()


def test_coverage_never_upgrades_missing_technology(kb):
    idx = open_index(kb, "resume", "hashing")
    r = CareerRetriever(idx)
    cov = r.coverage([{"id": "R1", "text": "Deploy services on Kubernetes with Helm"},
                      {"id": "R2", "text": "Containerize services with Docker"}])
    assert cov[0]["support"] in ("not_demonstrated", "transferable_adjacent")
    assert "kubernetes" in cov[0]["terms_missing"] and not cov[0]["supporting_claim_ids"]
    assert cov[1]["support"] == "demonstrated_independent" and "CLM-SYN-0002" in cov[1]["supporting_claim_ids"]
    idx.close()


def test_context_package_is_compact_and_eligible_only(kb):
    idx = open_index(kb, "resume", "hashing")
    pkg = assemble_context(CareerRetriever(idx), {"jd_id": "T", "mandatory": ["FastAPI and PostgreSQL", "Kubernetes"],
                                                  "preferred": ["QLoRA fine-tuning"]})
    got = {c["claim_id"] for c in pkg["claims"]}
    assert "CLM-SYN-0001" in got and not got & {"CLM-SYN-0005", "CLM-SYN-0006"}
    assert "Kubernetes" in pkg["unsupported_requirements"]
    assert pkg["approved_bullets"] == [] or all(b["bullet_id"].startswith("BUL-") for b in pkg["approved_bullets"])
    idx.close()


def test_lexicon_ambiguity():
    assert find_terms("ability to go beyond expectations") == []
    assert "go" in find_terms("Backend services in Go and Rust")


def test_qualifiers_never_satisfied_by_projects(kb):
    idx = open_index(kb, "resume", "hashing")
    r = CareerRetriever(idx)
    for text in ("5+ years of industry experience building FastAPI services",
                 "PhD with first-author NeurIPS publications",
                 "Ran a profitable trading strategy with real capital"):
        c = r.classify(text, r.search(text, top_k=5))
        assert c["support"] == "not_demonstrated" and not c["supporting_claim_ids"], (text, c)
    # soft qualifier (v2): never demonstrated, may be adjacent
    text = "Experience working directly with enterprise customers"
    c = r.classify(text, r.search(text, top_k=5))
    assert c["support"] in ("not_demonstrated", "transferable_adjacent") and not c["supporting_claim_ids"], c
    idx.close()


def test_skill_hierarchy_preserves_distinctions():
    from career_kb.taxonomy import IMPLIES, NON_IMPLICATIONS, T, ancestors
    for child, parents in IMPLIES.items():
        assert child in T and all(p in T for p in parents)
    for a, b, _ in NON_IMPLICATIONS:
        assert b not in ancestors(a), (a, b)
    assert "SKL-fine-tuning" in ancestors("SKL-qlora") and "SKL-cuda" not in ancestors("SKL-multi-gpu")


def test_v2_named_missing_tech_is_not_demonstrated_even_with_similar_text(kb):
    idx = open_index(kb, "resume", "hashing")
    r = CareerRetriever(idx)
    for text in ("Hand-optimised CUDA kernels", "Trained policies with reinforcement learning (PPO)",
                 "Serve models on Azure ML endpoints", "Built distributed systems at scale with Kafka"):
        c = r.classify(text, r.search(text, top_k=5))
        assert c["support"] in ("not_demonstrated", "transferable_adjacent", "theoretical_exposure"), (text, c)
        assert not c["supporting_claim_ids"], (text, c)
    idx.close()


def test_v2_behavioural_requirement_is_adjacent_not_claimed(kb):
    idx = open_index(kb, "resume", "hashing")
    r = CareerRetriever(idx)
    t = "Thrive in ambiguity and communicate proactively with your team"
    c = r.classify(t, r.search(t, top_k=5))
    assert c["support"] in ("transferable_adjacent", "not_demonstrated") and "behavioural" in c["reason"]
    v1 = CareerRetriever(idx, rules="v1").classify(t, r.search(t, top_k=5))
    assert "rules" not in v1
    idx.close()


def test_skill_tag_override_requires_verbatim_quote(tmp_path):
    import shutil
    from career_kb.build import apply_skill_tags
    tables = {"claims.jsonl": {"CLM-SYN-0001": {"claim_id": "CLM-SYN-0001", "claim_text": "Built a FastAPI service", "skill_ids": ["SKL-fastapi"]}}}
    (tmp_path / "CANONICAL_OVERRIDES").mkdir()
    f = tmp_path / "CANONICAL_OVERRIDES" / "skill_tags.jsonl"
    f.write_text('{"claim_id": "CLM-SYN-0001", "add_skill_ids": ["SKL-rest-api"], "quote": "FastAPI service"}\n')
    apply_skill_tags(tmp_path, tables)
    assert "SKL-rest-api" in tables["claims.jsonl"]["CLM-SYN-0001"]["skill_ids"]
    f.write_text('{"claim_id": "CLM-SYN-0001", "add_skill_ids": ["SKL-kubernetes"], "quote": "Kubernetes cluster"}\n')
    with pytest.raises(ValueError):
        apply_skill_tags(tmp_path, tables)


def test_missing_named_term_blocks_unless_disjunction(kb):
    idx = open_index(kb, "resume", "hashing")
    r = CareerRetriever(idx)
    both = r.classify("Docker and Kubernetes in production", r.search("Docker and Kubernetes in production"))
    assert both["support"] in ("transferable_adjacent", "not_demonstrated") and "kubernetes" in both["terms_missing"]
    either = r.classify("Python or Go for backend services", r.search("Python or Go for backend services"))
    assert either["terms_present"] == ["python"]
    idx.close()


def test_degree_requirement_routed_to_profile(kb):
    idx = open_index(kb, "resume", "hashing")
    r = CareerRetriever(idx)
    c = r.classify("Bachelor's degree in Computer Science or related field", [])
    assert c["support"] == "unknown" and "degree" in c["reason"]
    idx.close()


def test_condition_required_metric_blocks_unreviewed_bullet(kb):
    from career_kb.resume import validate_resume
    corpus = CareerCorpus.load(kb)
    corpus.records["restrictions"]["RST-SYN-02"] = {"restriction_id": "RST-SYN-02", "kind": "metric_condition_required",
                                                    "pattern": "120 pytest", "rule": "say which CI run", "applies_to": ["PRJ-SYNAPI"]}
    b = dict(corpus.records["bullets"]["BUL-SYN-001"])
    claims = [corpus.records["claims"][c] for c in b["claim_ids"]]
    sel = {"template": "D_SOFTWARE_ENGINEER", "projects": ["PRJ-SYNAPI"],
           "bullets": [{"bullet": b, "claims": claims, "project_id": "PRJ-SYNAPI", "skills": set()}]}
    prof = {"header": {"name": "A", "email": "a@example.com"}, "education": []}
    v = validate_resume(b["short"], sel, corpus, prof, [], {})
    assert any("RST-SYN-02" in i and "not reviewed" in i for i in v["issues"])
    b["notes"] = "reviewed [conditions-in-text]"
    v = validate_resume(b["short"], sel, corpus, prof, [], {})
    assert not v["issues"] and any("RST-SYN-02" in w for w in v["warnings"])


def test_fit_gate_rejects_senior_and_phd_only_but_not_mts_or_degree_lists():
    from career_kb.resume import fit_assessment
    prof = {"education": [{"degree": "MS", "school": "X", "status": "verified_context_dependent"}]}
    cov = lambda texts: [{"requirement_id": f"R{i}", "text": t, "mandatory": True, "support": "not_demonstrated",
                          "qualifiers": __import__("career_kb.lexicon", fromlist=["qualifiers"]).qualifiers(t)} for i, t in enumerate(texts)]
    assert fit_assessment(cov(["Python"]), {"title": "Senior Software Engineer"}, prof)["verdict"] == "not_eligible"
    assert fit_assessment(cov(["Ph.D. in Computer Science or a related field"]), {"title": "Research Scientist"}, prof)["verdict"] == "not_eligible"
    assert fit_assessment(cov(["5+ years of industry experience"]), {"title": "ML Engineer"}, prof)["verdict"] == "not_eligible"
    ok = fit_assessment(cov(["B.S., M.S., or Ph.D. in Computer Science"]), {"title": "Member of Technical Staff, AI Products"}, prof)
    assert ok["verdict"] != "not_eligible", ok
    assert fit_assessment(cov(["Active security clearance"]), {"title": "ML Engineer"}, prof)["verdict"] == "stretch"


def test_experience_caps_and_logistics():
    from career_kb.lexicon import qualifiers
    assert qualifiers("New grad candidates should have no more than 18 months of professional experience") == []
    assert "years_of_experience" in qualifiers("Extensive years of hands-on industry experience")
    assert "logistics" in qualifiers("Willingness to work in person at our office 5 days a week")
    assert "industry_employment" not in qualifiers("Research or internship experience in LLM training")
    assert "oss_contribution" in qualifiers("Contributions to OSS projects such as vLLM or PyTorch")
    assert "oss_contribution" not in qualifiers("Contributions to OSS projects such as vLLM or PyTorch", "v2")


def test_experience_requirement_classification():
    from career_kb.lexicon import experience_requirement as x
    assert x("3+ years of professional software engineering experience")["kind"] == "mandatory_professional"
    assert x("2+ years of experience with academic or industry research")["kind"] == "mandatory_with_equivalent"
    assert x("Typically 2+ years building production systems")["kind"] == "flexible"
    assert x("2+ years of experience with Python")["kind"] == "mandatory_skill_years"
    assert x("2+ years experience", mandatory=False)["kind"] == "preferred_only"
    assert x("0-2 years of experience")["kind"] == "cap_met"
    assert x("Strong Python skills") is None


def test_fit_gate_review_vs_reject_for_experience():
    from career_kb.lexicon import qualifiers
    from career_kb.resume import fit_assessment
    prof = {"education": []}
    cov = lambda t: [{"requirement_id": "R1", "text": t, "mandatory": True, "support": "not_demonstrated", "qualifiers": qualifiers(t)}]
    assert fit_assessment(cov("2+ years of professional software engineering experience"), {"title": "SWE"}, prof)["verdict"] == "not_eligible"
    for t in ("2+ years of industry or academic research experience", "Ideally 2+ years of experience shipping ML",
              "1+ years of professional experience", "2+ years of experience with Python"):
        assert fit_assessment(cov(t), {"title": "SWE"}, prof)["verdict"] == "review", t


def test_layers_verification_can_only_lower(kb):
    from career_kb.layers import broad_evidence, validate_reasoning, verify_support, match
    idx = open_index(kb, "resume", "hashing")
    r = CareerRetriever(idx)
    corpus = idx.corpus
    l1 = broad_evidence(r, "Build FastAPI services")
    assert l1["evidence"] and all(e["contribution_type"] not in ("teammate_owned", "course_provided") for e in l1["evidence"])
    # reasoner cites an unknown claim -> downgraded
    v = validate_reasoning({"verdict": "direct", "claim_ids": ["CLM-NOPE-0001"]}, l1)
    assert v["verdict"] == "transferable"
    # a direct verdict on a hard-qualifier requirement is lowered to needs_owner
    l1b = broad_evidence(r, "5+ years of professional experience building FastAPI services")
    v2 = verify_support(l1b["requirement"], validate_reasoning({"verdict": "direct", "claim_ids": [l1b["evidence"][0]["claim_id"]]}, l1b), corpus)
    assert v2["verdict"] == "needs_owner"
    # named technology absent from evidence cannot be direct
    l1c = broad_evidence(r, "Operate Kubernetes clusters")
    v3 = verify_support(l1c["requirement"], validate_reasoning({"verdict": "direct", "claim_ids": [e["claim_id"] for e in l1c["evidence"][:2]]}, l1c),
                        corpus, skills=corpus.records["skills"])
    assert v3["verdict"] != "direct"
    out = match(r, "Build FastAPI services")
    assert out["layer3"]["verdict"] in ("direct", "transferable", "not_supported", "needs_owner")
    idx.close()


def test_withheld_facts_render_only_when_claim_eligible():
    from career_kb.resume import edu_details, verified_experience

    class C:
        records = {"claims": {"CLM-SYN-0901": {"resume_eligible": False}, "CLM-SYN-0902": {"resume_eligible": True}}}
    e = {"resume_details": ["Coursework: X"], "conditional_details": [{"text": "GPA: 4.0", "claim_id": "CLM-SYN-0901"},
                                                                       {"text": "Award", "claim_id": "CLM-SYN-0902"}]}
    assert edu_details(e, C) == ["Coursework: X", "Award"]
    prof = {"experience": [{"title": "Intern", "claim_ids": ["CLM-SYN-0901"]}, {"title": "Doc", "claim_ids": ["CLM-SYN-0902"]},
                           {"title": "No claims", "claim_ids": []}]}
    assert [x["title"] for x in verified_experience(prof, C)] == ["Doc"]


def test_layer3_respects_alternatives_but_not_hard_requirements(kb):
    from career_kb.layers import broad_evidence, validate_reasoning, verify_support
    idx = open_index(kb, "resume", "hashing")
    r = CareerRetriever(idx)
    for t, expect_direct in (("Publications, open-source work, or writing that shows how you think", True),
                             ("Depth in at least one of: SFT, DPO, or FastAPI services", True),
                             ("5+ years of professional experience or a PhD in FastAPI services", False)):
        l1 = broad_evidence(r, t)
        v = verify_support(t, validate_reasoning({"verdict": "direct", "claim_ids": [l1["evidence"][0]["claim_id"]]}, l1),
                           idx.corpus, skills=idx.corpus.records["skills"])
        assert (v["verdict"] == "direct") is expect_direct or not v["verified_claim_ids"], (t, v)
    idx.close()


def test_every_number_bearing_variant_carries_required_context():
    import re
    from career_kb.check import BULLET_VARIANTS, CONTEXT_RULES
    b = {"required_limitations": "Synthetic benchmark; single run.", "notes": "",
         "short": "Reached 218/230 on a frozen synthetic benchmark (single run).", "ai": "Reached 218/230 steps."}
    missing = [(k, f) for k, (trig, mark) in CONTEXT_RULES.items() if re.search(trig, b["required_limitations"], re.I)
               for f in BULLET_VARIANTS if re.search(r"\d", b.get(f) or "") and not re.search(mark, b.get(f) or "", re.I)]
    assert ("synthetic", "ai") in missing and ("single-run", "ai") in missing
    assert not [m for m in missing if m[1] == "short"]


# --- ATS wording (owner requirement 2026-12-13): standard headings, JD-named verified skills, intact hyphenated terms
def _skills_corpus(extra=()):
    from types import SimpleNamespace
    sk = [{"skill_id": "SKL-rag", "name": "RAG", "aliases": ["retrieval-augmented generation"], "category": "genai-systems",
           "resume_eligible": True, "best_evidence_strength": "strong"},
          {"skill_id": "SKL-python", "name": "Python", "aliases": [], "category": "language", "resume_eligible": True,
           "best_evidence_strength": "strong"},
          {"skill_id": "SKL-postgresql", "name": "PostgreSQL", "aliases": ["postgres"], "category": "data", "resume_eligible": True,
           "best_evidence_strength": "moderate"},
          {"skill_id": "SKL-debugging", "name": "Debugging", "aliases": [], "category": "cs-fundamentals", "resume_eligible": True,
           "best_evidence_strength": "moderate"},
          {"skill_id": "SKL-security", "name": "Application security", "aliases": ["security"], "category": "testing-security",
           "resume_eligible": True, "best_evidence_strength": "moderate"},
          {"skill_id": "SKL-java", "name": "Java", "aliases": [], "category": "language", "resume_eligible": False,
           "best_evidence_strength": "none"}, *extra]
    return SimpleNamespace(records={"skills": {s["skill_id"]: s for s in sk}})


def test_skill_lines_print_every_jd_named_verified_skill_and_nothing_unverified():
    from career_kb.resume import SKILL_CANON, choose_skills
    jd = "experience with retrieval-augmented generation, postgres, java and strong debugging; job security is good"
    lines = dict(choose_skills(_skills_corpus(), "C_AI_RESEARCH_ENGINEER", jd, []))       # template C lists no 'data' category
    flat = [n for names in lines.values() for n in names]
    assert "Retrieval-Augmented Generation (RAG)" in flat and SKILL_CANON["Retrieval-Augmented Generation (RAG)"] == "RAG"
    assert "PostgreSQL" in lines["Additional"] and "Debugging" in lines["Additional"]     # hidden / out-of-template, JD-named
    assert "Java" not in flat                                                              # never without verified evidence
    assert "Application security" not in flat                                              # 'security' alone is ordinary English
    assert "Debugging" not in [n for names in dict(choose_skills(_skills_corpus(), "C_AI_RESEARCH_ENGINEER", "python", [])).values()
                               for n in names]                                             # hidden unless the JD names it


def test_abbreviation_and_full_term_forms():
    from career_kb.resume import skill_display
    t = lambda n, al, jd: skill_display({"name": n, "aliases": al}, jd)
    assert t("NLP", ["natural language processing"], "nlp") == "Natural Language Processing (NLP)"
    assert t("Google Cloud", ["gcp", "google cloud platform"], "gcp experience") == "Google Cloud (GCP)"
    assert t("Docker", ["containers"], "containers") == "Docker" and t("CI/CD", ["continuous integration"], "ci/cd") == "CI/CD"


def test_standard_headings_and_unbroken_hyphenated_terms():
    import inspect
    from career_kb import resume
    src = inspect.getsource(resume.render_html) + inspect.getsource(resume.render_docx)
    assert "Selected Projects" not in src and '"Research Projects"' in src and "Professional Experience" in src
    out = resume.nw_hyphens(resume.esc("self-training and fine-tuning on Qwen3.8-27B (10-task check) a - b"))
    assert out.count("<span class='nw'>") == 4 and "<span class='nw'>self-training</span>" in out and "a - b" in out

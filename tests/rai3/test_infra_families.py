"""Owner 2026-12-16: MLOps / DevOps / Cloud / ML-infrastructure / reliability roles are permanent target families."""
from rai3 import discovery, matching, priority


def test_infra_titles_pass_discovery_and_rank_as_targets():
    for t in ["DevOps Engineer", "Junior Site Reliability Engineer", "Graduate Cloud Engineer", "Platform Engineer",
              "ML Platform Engineer", "HPC Software Engineer", "Build and Release Engineer", "Test Automation Engineer",
              "Junior DevOps Engineer (m/w/d)", "AI Infrastructure Engineer"]:
        assert discovery.title_ok(t)[0], t
        assert priority.TARGET.search(t), t
    for t in ["Senior DevOps Engineer", "Business Development, AI Platform", "Cloud Sales Specialist", "Mechanical Systems Engineer",
              "Land Surveyor – Infrastructure & Bridges", "Infrastructure Inspector – Dry Utilities", "Technicien(ne) Cloud",
              "CTO - Security and Infrastructure", "Systems Engineer, Land C5ISR - Tactical Communications",
              "Développeur·euse logiciel sénior, DevOps et infrastructure", "Gestionnaire, Ingénierie de la fiabilité des sites (SRE)"]:
        assert not discovery.title_ok(t)[0], t


def test_infra_titles_get_the_mlops_template_but_research_and_agentic_keep_theirs():
    assert matching.template_for("Junior DevOps Engineer", "D_SOFTWARE_ENGINEER") == "E_MLOPS_AI_INFRA"
    assert matching.template_for("LLM Infrastructure Engineer", "B_LLM_GENAI_ENGINEER") == "E_MLOPS_AI_INFRA"
    assert matching.template_for("Software Engineer, Query Engines", "D_SOFTWARE_ENGINEER") == "D_SOFTWARE_ENGINEER"
    assert matching.template_for("Research Engineer, AI Infrastructure", "C_AI_RESEARCH_ENGINEER") == "C_AI_RESEARCH_ENGINEER"


def test_unverified_infra_tooling_lowers_rank():
    assert priority.UNVERIFIED_INFRA.search("Required: 2+ years of production Kubernetes and Terraform")


def test_fixed_term_fellowships_are_distinguished_from_permanent_roles():
    from rai3 import eligibility as E
    assert E.term_check("Full-time, 3–6 months · Spring 2027 start", "AI for Biology Fellowship Program")["status"] == "CONFLICT"
    assert E.term_check("This is a 12-month fixed-term maternity cover.", "Software Engineer")["status"] == "CONFLICT"
    assert E.term_check("What success looks like in 3–6 months: own a service.", "Software Engineer")["status"] == "NOT_STATED"
    assert E.term_check("You typically become an Engineer within 18–24 months.", "Graduate Engineer")["status"] == "NOT_STATED"


def test_ambiguous_duration_language_never_marks_a_permanent_role_fixed_term():
    from rai3 import eligibility as E
    assert E.term_check("An early-career research-engineering track for recent graduates.", "Cogent AI Fellowship")["status"] == "NOT_STATED"
    assert E.term_check("Start date September 2027 Duration 12 Months Location India", "Engineering Graduate Programme 2027")["status"] == "NOT_STATED"
    assert E.term_check("This is a 2-month contract to modernise X. Job Types: Full-time, Permanent", "Software Safety Engineer")["status"] == "LIKELY_CONFLICT"
    assert E.term_check("The role is a four-month fixed-term contract (1 February – 31 May 2027).", "AI Engineer Traineeship")["status"] == "CONFLICT"


def test_language_guard_never_credits_unverified_programming_languages():
    from rai3.matching import guard_languages as g
    s = lambda t: g([{"text": t, "support": "directly_demonstrated"}])[0]["support"]
    assert s("Proficiency in one or more of Golang / Java / Python — Golang") == "not_demonstrated"
    assert s("Proficiency in one or more of Golang / Java / Python — Python") == "directly_demonstrated"
    assert s("Proficiency in one or more of Golang / Java / Python") == "directly_demonstrated"
    assert s("Strong Java skills") == "not_demonstrated" and s("JavaScript and React") == "directly_demonstrated"
    assert s("Go to market strategy") == "directly_demonstrated"

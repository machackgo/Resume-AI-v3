"""Discovery filters, country classification, global dedup, verification, and the eligibility engine."""
import pytest

from rai3 import dedup, discovery, eligibility


@pytest.mark.parametrize("a,b", [
    ("https://boards.greenhouse.io/anthropic/jobs/4012345", "https://job-boards.greenhouse.io/anthropic/jobs/4012345?gh_src=x"),
    ("https://jobs.ashbyhq.com/openai/55150071-fce8-48f5-aea4-14ed78b83511", "https://jobs.ashbyhq.com/openai/55150071-fce8-48f5-aea4-14ed78b83511/application"),
    ("https://www.linkedin.com/jobs/view/ml-engineer-at-acme-3812345678/", "https://linkedin.com/jobs/view/3812345678"),
])
def test_same_job_different_urls_same_key(a, b):
    assert dedup.canonical_key(a) == dedup.canonical_key(b)


def test_company_site_gh_jid_maps_to_greenhouse_id():
    assert dedup.canonical_key("https://stripe.com/jobs/listing/ml-eng/7345678?gh_jid=7345678") == "greenhouse:*:7345678"
    assert dedup.wildcard_match_keys("greenhouse:*:7345678") == ["7345678"]


def test_title_and_company_normalisation():
    assert dedup.title_norm("Sr. ML Eng (Remote, London)") == dedup.title_norm("Senior Machine Learning Engineer")
    assert dedup.company_norm("Anthropic, PBC") != "" and dedup.company_norm("Acme Labs Inc.") == "acme"


def test_requisition_id_and_repost_similarity():
    assert dedup.requisition_id("Requisition ID: R-12345 · Apply now") == "R-12345"
    a = "We build LLM evaluation infrastructure. You will design pipelines in Python. Posted 2026-11-01. " * 6
    b = a.replace("2026-11-01", "2026-12-09")
    assert dedup.jaccard(dedup.shingles(a), dedup.shingles(b)) >= dedup.REPOST_THRESHOLD
    assert dedup.jaccard(dedup.shingles(a), dedup.shingles("Completely different sales role in finance. " * 6)) < 0.2


@pytest.mark.parametrize("loc,cc", [("San Francisco, CA", "US"), ("Remote - US", "US"), ("Toronto, ON", "CA"), ("London, UK", "UK"),
                                    ("Berlin, Germany", "DE"), ("München", "DE"), ("Dubai, United Arab Emirates", "AE"),
                                    ("Abu Dhabi", "AE"), ("Sydney, NSW, Australia", "AU"), ("Cambridge, MA", "US"),
                                    ("Cambridge, England", "UK")])
def test_country_classification(home, loc, cc):
    assert discovery.classify_countries([loc], discovery.country_patterns())[:1] == [cc]


@pytest.mark.parametrize("loc", ["Dublin, Ireland", "Paris, France", "Bangalore, India", ""])
def test_other_countries_not_guessed(home, loc):
    assert discovery.classify_countries([loc], discovery.country_patterns()) == []


@pytest.mark.parametrize("title,ok", [("Machine Learning Engineer", True), ("Software Engineer, New Grad 2027", True),
                                      ("AI Research Engineer", True), ("Senior ML Engineer", False), ("Staff Software Engineer", False),
                                      ("ML Engineering Intern", False), ("Part-time Data Engineer", False),
                                      ("Account Executive, AI", False), ("Solutions Engineer", False), ("Product Designer", False),
                                      ("Engineering Manager, ML", False), ("Forward Deployed Engineer", True),
                                      ("Technical Recruiter, AI", False), ("Specialist Seller, Enterprise Core (AI Products)", False),
                                      ("Software Engineer 3, Agentic Integrations", False), ("Intermediate Backend Engineer", False),
                                      ("Applied AI Architect", False), ("Developer Relations Engineer", False),
                                      ("Software Engineer II", True), ("Software Engineer, AI Platform", True)])
def test_title_filter(title, ok):
    assert discovery.title_ok(title)[0] is ok


def test_employment_type_filter():
    r = discovery.Raw("ashby", "b", "c", "1", "ML Engineer", ["London"], "u", employment_type="Contract")
    assert not discovery.employment_ok(r)[0]
    r = discovery.Raw("ashby", "b", "c", "1", "ML Engineer", ["London"], "u", employment_type="FullTime")
    assert discovery.employment_ok(r)[0]


def test_discovery_dedup_across_workers_and_expiry(con, sim):
    b = sim.board()
    us = discovery.discover_board(con, b, "US", "worker-us", 10)
    again = discovery.discover_board(con, b, "US", "worker-us-2", 10)
    uk = discovery.discover_board(con, b, "UK", "worker-uk", 10)
    assert len(us) == 2 and again == [] and len(uk) == 1         # senior role filtered; repeat cycle adds nothing
    assert con.execute("SELECT COUNT(*) FROM postings").fetchone()[0] == 3
    pid = us[0]
    assert discovery.verify(con, pid)[0] == "ACTIVE"
    ext = con.execute("SELECT external_id FROM postings WHERE posting_id=?", (pid,)).fetchone()[0]
    sim.expired.add(int(ext))
    assert discovery.verify(con, pid)[0] == "EXPIRED"


FACTS = {"united_states": {"standing_form_answers": {"requires_sponsorship_now_or_future": "Yes"}},
         "canada": {"summary": "Not authorized; would need employer-supported immigration route."},
         "other_countries": "No existing authorization; assessed per employer/country.", "status": "owner_reported",
         "availability": {"coursework_completion": "2027-05-31", "degree_conferral": "2027-08-31"}}


def ev(text, cc="US", req=""):
    return eligibility.evaluate(text, req or text, cc, FACTS)


def test_sponsorship_denied_is_ineligible():
    assert ev("We do not sponsor visas for this role.")["verdict"] == "INELIGIBLE"
    assert ev("Candidates must be authorized to work in the US without sponsorship.")["verdict"] == "INELIGIBLE"


def test_silent_posting_is_unconfirmed_not_eligible():
    assert ev("Build LLM features in Python.")["verdict"] == "UNCONFIRMED"


def test_sponsorship_offered():
    assert ev("We provide visa sponsorship and relocation support.", "UK")["verdict"] == "ELIGIBLE_ON_TEXT"


def test_unknown_facts_never_produce_conflict_on_authorization():
    r = eligibility.evaluate("You must have the right to work in the UK.", "", "UK", {})
    assert r["verdict"] != "INELIGIBLE"


@pytest.mark.parametrize("text,cc", [("Active TS/SCI clearance is required.", "US"), ("Must be a U.S. citizen.", "US"),
                                     ("Fluent German (C1) is required.", "DE"), ("UAE nationals only.", "AE"),
                                     ("Australian citizenship is required for this role.", "AU"),
                                     # verbatim from real postings, 2026-12-13
                                     ("• Excellent communication skills and business fluency in German and English (must)", "DE"),
                                     ("• Active Security Clearance", "AU"), ("Active Secret clearance", "US")])
def test_hard_eligibility_blockers(text, cc):
    assert ev(text, cc)["verdict"] == "INELIGIBLE"


@pytest.mark.parametrize("text,verdict", [
    ("Open to students graduating between December 2026 and August 2027.", "UNCONFIRMED"),
    ("You must have graduated by December 2026.", "INELIGIBLE"),
    ("Class of 2027 new graduates.", "UNCONFIRMED"),
    ("Immediate start required.", "REVIEW"),
    ("Start date: January 2027.", "INELIGIBLE"),
    ("5+ years of professional software engineering experience.", "INELIGIBLE"),
    ("2+ years of industry experience.", "REVIEW"),
    ("0-2 years of experience.", "UNCONFIRMED"),
])
def test_timing_and_experience(text, verdict):
    assert ev(text)["verdict"] == verdict


def test_preferred_years_not_a_blocker():
    assert ev("Nice to have: 3+ years of experience with Go.")["verdict"] == "UNCONFIRMED"


def test_same_jd_in_two_countries_is_two_postings_but_repost_in_one_country_is_one(con):
    jd = "Build LLM evaluation pipelines in Python and PyTorch for enterprise customers. " * 8
    mk = lambda i, loc: discovery.Raw("greenhouse", "acme", "Acme", str(i), "ML Engineer", [loc], f"https://x/{i}", jd_text=jd)
    a, oa = discovery.ingest(con, mk(1, "London, UK"), "UK", ["UK"], "w")
    b, ob = discovery.ingest(con, mk(2, "Berlin, Germany"), "DE", ["DE"], "w")
    c, oc = discovery.ingest(con, mk(3, "London, UK"), "UK", ["UK"], "w")
    assert (oa, ob, oc) == ("new", "new", "repost") and c == a and a != b


@pytest.mark.parametrize("text,cc", [("German is a plus.", "DE"), ("Fluency in German is nice to have.", "DE"),
                                     ("Arabic language skills are an advantage.", "AE")])
def test_language_as_a_plus_is_not_a_blocker(text, cc):
    assert ev(text, cc)["verdict"] != "INELIGIBLE"


# US work-authorization wording seen on US postings (F-1 OPT/CPT, permanent authorization, citizenship-bound clearance).
@pytest.mark.parametrize("text", [
    "Candidates on F-1 OPT or CPT are not eligible for this role.",
    "This position is not open to candidates requiring OPT, CPT or H-1B.",
    "Applicants must be authorized to work in the U.S. on a permanent basis.",
    "Must have permanent work authorization in the United States.",
    "Applicants must be currently authorized to work in the United States on a full-time basis without employer sponsorship.",
    "Requires the ability to obtain a public trust clearance.",
    "Due to export control regulations, candidates must be a U.S. citizen or lawful permanent resident.",
])
def test_us_opt_and_permanent_authorization_blockers(text):
    assert ev(text)["verdict"] == "INELIGIBLE"


@pytest.mark.parametrize("text", ["We welcome candidates on STEM OPT.", "We do sponsor visas for this role."])
def test_us_opt_and_sponsorship_support(text):
    assert ev(text)["verdict"] == "ELIGIBLE_ON_TEXT"


@pytest.mark.parametrize("text", ["Users can opt-in to analytics; build the opt out flow.", "Optimize model serving latency."])
def test_us_opt_word_is_not_a_visa_signal(text):
    assert ev(text)["verdict"] == "UNCONFIRMED"


@pytest.mark.parametrize("text", ["We help humanitarian organizations get value from AI.",
                                  "We hire regardless of race, religion, military or veteran status."])
def test_itar_does_not_match_inside_words(text):
    assert ev(text)["verdict"] == "UNCONFIRMED"


def test_itar_still_blocks():
    assert ev("This role is subject to ITAR and requires U.S. person status.")["verdict"] == "INELIGIBLE"


@pytest.mark.parametrize("text,verdict", [("At least two years of professional software engineering experience.", "REVIEW"),
                                          ("Three or more years of industry experience building APIs.", "INELIGIBLE"),
                                          ("We offer relocation assistance to Sydney.", "UNCONFIRMED")])
def test_number_words_and_relocation_is_not_sponsorship(text, verdict):
    assert ev(text, "AU" if "Sydney" in text else "US")["verdict"] == verdict


def test_discovery_rotates_boards_across_cycles(con, home, monkeypatch):
    from rai3 import stages, discovery, db as _db
    seen = []
    boards = [{"ats": "greenhouse", "board": f"b{i}", "company": "x", "fixture": True} for i in range(5)]
    monkeypatch.setattr(discovery, "boards_for", lambda cc: boards)
    monkeypatch.setattr(discovery, "discover_board", lambda con_, b, cc, w, n, **k: (seen.append(b["board"]) or ["p"]))
    c = stages.Ctx(con, "worker-us", "US")
    monkeypatch.setitem(stages.config.load(), "live_discovery", False)
    for _ in range(3):
        stages.h_discover(c, {"payload": {"once": True, "max_new": 2}})
    assert seen == ["b0", "b1", "b2", "b3", "b4", "b0"]          # each cycle continues where the last one stopped


@pytest.mark.parametrize("title,ok", [
    ("NLP Engineer", True), ("Natural Language Processing Engineer", True), ("Computer Vision Engineer", True),
    ("Member of Technical Staff, Pretraining", True), ("Senior Member of Technical Staff", False),
    ("Speech Recognition Engineer", True), ("Inference Engineer", True), ("Staff NLP Engineer", False),
    ("Lead Member of Technical Staff", False),
])
def test_title_filter_ai_specialisations(title, ok):
    assert discovery.title_ok(title)[0] is ok


def test_company_age_is_not_an_experience_floor():
    assert ev("Backed by over 25 years of technological excellence, SQC is a leader in quantum hardware.")["verdict"] == "UNCONFIRMED"
    assert ev("You have 4+ years of professional software engineering experience.")["verdict"] == "INELIGIBLE"


@pytest.mark.parametrize("text", [
    # verbatim from real US postings, 2026-12-13 (Databricks federal FDE; Anthropic Fellows)
    "Due to federal contract requirements and client site access obligations, U.S. citizenship and eligibility for a U.S. government secret clearance are required to access classified information.",
    "Visa Sponsorship: We are not currently able to sponsor visas for fellows.",
])
def test_us_real_citizenship_and_no_sponsorship_wording(text):
    assert ev(text)["verdict"] == "INELIGIBLE"


def test_anthropic_standard_visa_boilerplate_is_support_not_conflict():
    text = ("Visa sponsorship: We do sponsor visas! However, we aren't able to successfully sponsor visas for every role "
            "and every candidate. But if we make you an offer, we will make every reasonable effort to get you a visa.")
    assert ev(text)["verdict"] == "ELIGIBLE_ON_TEXT"


@pytest.mark.parametrize("text,verdict", [
    ("At least 2 previous Software Engineering internships or equivalent work experience with no more than 2 years of full-time work experience.", "UNCONFIRMED"),
    ("2+ years of industry experience or equivalent internship/co-op experience with strong projects.", "UNCONFIRMED"),
    ("2+ years of professional software engineering experience.", "REVIEW")])
def test_maximums_and_equivalent_paths(text, verdict):
    assert ev(text)["verdict"] == verdict


def test_sr_iso_country_codes_and_grad_programs():
    assert discovery.classify_countries([", ".join(["Montreal", "QC", discovery.ISO_COUNTRY["ca"]])], discovery.country_patterns())[:1] == ["CA"]
    assert discovery.title_ok("Graduate Program 2027 - Technology")[0] and discovery.title_ok("Graduate Technologist")[0]
    assert not discovery.title_ok("Graduate Sales Associate")[0]


@pytest.mark.parametrize("title", ["Data Warehouse Engineer", "Junior Data Scientist", "Low Latency C++ Engineer"])
def test_more_target_titles(title):
    assert discovery.title_ok(title)[0]


@pytest.mark.parametrize("text,verdict", [("Sehr gutes Deutsch in Wort und Schrift", "INELIGIBLE"),
                                          ("very good spoken and written German", "INELIGIBLE"),
                                          ("Deutschkenntnisse von Vorteil", "UNCONFIRMED"),
                                          ("Our customers need models that understand German.", "UNCONFIRMED")])
def test_german_language_requirements(text, verdict):
    assert ev(text, "DE")["verdict"] == verdict


def test_nationality_restriction_in_title_is_a_conflict():
    from rai3 import eligibility
    e = eligibility.evaluate("Join our Builders Program as a data scientist.", "Python, SQL", "AE",
                             facts={"requires_sponsorship": True}, title="Associate Data Scientist - Builders Program - (Emirati National)")
    assert any(c["check"] == "citizenship_or_clearance" and c["status"] == "CONFLICT" for c in e["checks"]), e
    ok = eligibility.evaluate("We hire globally and support relocation.", "Python", "AE", facts={"requires_sponsorship": True},
                              title="Machine Learning Engineer")
    assert not any(c["check"] == "citizenship_or_clearance" for c in ok["checks"])


# --- elig-1.2: citizenship / security clearance, mandatory vs preferred (regression) -------------------------
SPONSOR = {"united_states": {"standing_form_answers": {"requires_sponsorship_now_or_future": "Yes"}}}


def _cl(jd, country="US", title=""):
    from rai3 import eligibility
    r = eligibility.evaluate(jd, jd, country, facts=SPONSOR, title=title)
    return r["verdict"], [c for c in r["checks"] if c["check"] == "citizenship_or_clearance"]


def test_p01064_us_clearance_with_country_word_between_is_mandatory_conflict():
    jd = ("What We Require:\n• Strong proficiency in React and Typescript\n"
          "• Active US Security clearance or eligibility and willingness to obtain a US Security clearance\nSalary\n")
    v, cl = _cl(jd, title="Software Engineer - Applied AI, Defense Applications")
    assert v == "INELIGIBLE" and cl[0]["status"] == "CONFLICT"


def test_mandatory_us_clearance_and_citizenship_wordings_conflict():
    for line in ["Eligible to obtain and maintain an active U.S. Secret security clearance",
                 "• Active TS/SCI with Poly security clearance is required", "US Citizen",
                 "Must be a U.S. Person due to required access to U.S. export controlled information",
                 "Position Restriction: This position is restricted to US citizens or lawful permanent residents",
                 "Ability to obtain and maintain a U.S. Top Secret SCI security clearance"]:
        v, cl = _cl("Requirements:\n" + line + "\n")
        assert v == "INELIGIBLE", line


def test_preferred_clearance_is_informational_only():
    for jd in ["What We Value:\n• Active US Security clearance, or eligibility and willingness to obtain a US Security clearance.\n",
               "Preferred Qualifications\n• Eligible to obtain and maintain a U.S. Secret security clearance.\n",
               "Requirements:\n• Python\nSecurity Clearance: Active U.S. Secret clearance is a plus.\n",
               "Requirements:\n• Python\n• No security clearance required\n"]:
        v, cl = _cl(jd)
        assert v != "INELIGIBLE" and all(c["status"] in ("UNKNOWN", "NOT_STATED") for c in cl), jd


def test_required_section_overrides_later_preferred_section():
    jd = ("REQUIRED QUALIFICATIONS\n• US security clearance eligible\n"
          "PREFERRED QUALIFICATIONS\n• An active U.S. Security clearance.\n")
    assert _cl(jd)[0] == "INELIGIBLE"


def test_government_customers_alone_do_not_reject():
    jd = ("Our platform serves government, defense and intelligence customers worldwide.\n"
          "Requirements:\n• Python and TypeScript\n"
          "You'll navigate enterprise-grade security, compliance (ITAR/EAR/export controls), and data privacy.\n")
    v, cl = _cl(jd)
    assert v != "INELIGIBLE" and not [c for c in cl if c["status"] in ("CONFLICT", "LIKELY_CONFLICT")]


def test_conditional_and_licence_path_language_is_not_a_rejection():
    v, cl = _cl("To comply with U.S. export control laws and regulations, candidates for this role may need to meet "
                "certain legal status requirements.\n")
    assert v == "REVIEW" and cl[0]["status"] == "LIKELY_CONFLICT"
    v, cl = _cl("If access to export-controlled technology or source code is required for performance of job duties, it is "
                "within Employer's discretion whether to apply for a U.S. government license for such applicant.\n")
    assert v != "INELIGIBLE"


def test_eeo_and_form_questions_are_not_requirements():
    for jd in ["All qualified applicants will receive consideration without regard to race, national origin or citizenship status.\n",
               "Cover Letter What's your citizenship / employment eligibility?\n",
               "* No answer I am a U.S. Citizen/Permanent Resident Non-citizen allowed to work for any employer\n"]:
        assert _cl(jd)[0] != "INELIGIBLE", jd


def test_non_us_clearance_goes_to_owner_review_not_rejection():
    v, cl = _cl("Due to the clients we work with, you must be eligible for UK security clearance.\n", country="UK")
    assert v == "REVIEW" and cl[0]["status"] == "LIKELY_CONFLICT"
    v, _ = _cl("Requirements:\nSole British National\n", country="UK")
    assert v == "INELIGIBLE"


def test_au_current_working_rights_required_is_a_conflict():
    from rai3 import eligibility
    jd = "Please note that you will require current Australian working rights to be considered for the role.\n"
    r = eligibility.evaluate(jd, jd, "AU", facts={"other_countries": "no existing authorization"})
    assert r["verdict"] == "INELIGIBLE"


def test_years_floor_kept_when_preference_qualifies_something_else():
    from rai3 import eligibility
    for t in ["At least 3 years of experience building and shipping software, ideally in Python or TypeScript",
              "At least 3 years of experience building and running cloud infrastructure (ideally AWS)"]:
        assert eligibility.experience_check(t)["status"] == "CONFLICT", t
    for t in ["Ideally 3+ years of experience with Kubernetes", "3+ years of experience preferred",
              "Preferred: 3 years of backend experience"]:
        assert eligibility.experience_check(t)["status"] == "NOT_STATED", t


def test_uk_permanent_right_to_work_and_de_mandatory_german():
    from rai3 import eligibility
    f = {"other_countries": "no existing authorization"}
    for jd in ["Candidates must have the permanent right to work in the UK and the ability to gain clearance.",
               "Have the permanent right to work in the UK.",
               "This role does not qualify for Skilled Worker Sponsorship."]:
        assert eligibility.evaluate(jd, jd, "UK", facts=f)["verdict"] == "INELIGIBLE", jd
    assert eligibility.evaluate("Contract Type: Permanent\n", "", "UK", facts=f)["verdict"] != "INELIGIBLE"
    for jd in ["Professional working German and fluent English", "Mandatory: Fluent German and English, written and spoken"]:
        assert eligibility.evaluate(jd, jd, "DE", facts=f)["verdict"] == "INELIGIBLE", jd
    assert eligibility.evaluate("We offer free German language classes.", "", "DE", facts=f)["verdict"] != "INELIGIBLE"


def test_years_with_degree_alternative_is_not_a_conflict():
    from rai3 import eligibility
    t = "5+ years of relevant industry experience, or an advanced degree plus equivalent research experience"
    assert eligibility.experience_check(t)["status"] == "UNKNOWN"


def test_greenhouse_board_key_after_career_site_gh_jid_is_the_same_posting(con):
    """Regression: one requisition seen via the career site (gh_jid) and via the board API must be one posting."""
    jd = "Graduate software engineer, 2027 start. Python, C++, testing. " * 5
    site = discovery.Raw("research", "", "Example Labs", "", "Graduate Software Engineer (2027 start)", ["Cambridge, UK"],
                         "https://www.examplelabs.com/careers/job?gh_jid=1234567001", jd_text=jd)
    board = discovery.Raw("greenhouse", "examplelabs", "Example Labs", "1234567001",
                          "Graduate Software Engineer (2027 start)", ["United Kingdom"],
                          "https://job-boards.greenhouse.io/examplelabs/jobs/1234567001", jd_text=jd)
    a, oa = discovery.ingest(con, site, "UK", ["UK"], "w")
    b, ob = discovery.ingest(con, board, "UK", ["UK"], "w")
    assert oa == "new" and (b, ob) == (a, "known_source")
    other = discovery.Raw("greenhouse", "examplelabs", "Example Labs", "1234567002",
                          "Graduate Hardware Engineer", ["United Kingdom"], "https://x/2", jd_text="different role " * 30)
    assert discovery.ingest(con, other, "UK", ["UK"], "w")[0] != a



def test_no_reported_dates_never_create_a_timing_conflict():
    facts = {k: v for k, v in FACTS.items() if k != "availability"}
    for t in ("You must have graduated by December 2026.", "Start date: January 2027.", "Immediate start required."):
        e = eligibility.evaluate(t, t, "US", facts)
        assert not any(c["check"] in ("graduation", "start_date") and c["status"] in ("CONFLICT", "LIKELY_CONFLICT")
                       for c in e["checks"]), (t, e["checks"])


def test_reported_citizenship_and_clearance_satisfy_matching_requirements():
    t = "Applicants must be U.S. citizens. An active Secret clearance is required."
    citizen = {**FACTS, "citizen_of": ["US"], "holds_security_clearance": True}
    assert eligibility.evaluate(t, t, "US", citizen)["verdict"] != "INELIGIBLE"
    assert eligibility.evaluate(t, t, "US", FACTS)["verdict"] == "INELIGIBLE"
    assert eligibility.requires_sponsorship({"citizen_of": ["CA"]}, "CA") is False
    assert eligibility.requires_sponsorship({"requires_sponsorship": {"UK": True}}, "UK") is True

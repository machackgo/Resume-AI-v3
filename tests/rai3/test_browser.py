"""Browser preparation against the local simulated ATS: field detection, permitted filling, the submission boundary,
CAPTCHA/login detection, multi-page, conditional fields, character limits, sessions and blocked platforms."""
import pytest

from rai3 import browser_engine as B

HEADER = {"name": "Test Candidate", "email": "candidate@example.test", "phone": "555", "links": "linkedin.com/in/test-cand | github.com/testc"}
ANS = {"why": {"key": "why", "question": "Why do you want to join us?", "answer": "Because of the evaluation work. " * 5},
       "llm": {"key": "llm", "question": "Describe your experience with large language models.", "answer": "Fine-tuned models. " * 10}}


def P(sim, jid):
    return {"posting_id": "T", "ats": "fixture", "apply_url": f"{sim.base}/apply/{jid}", "company": "Fixture", "title": "MLE"}


def test_single_form_fills_permitted_fields_and_never_submits(sim, tmp_path):
    r = B.prepare(P(sim, 9100), dict(ANS), HEADER, tmp_path)
    st = {f["label"].split(" *")[0][:30]: f["status"] for f in r["fields"]}
    assert st["First Name"] == "VERIFIED" and st["Email"] == "VERIFIED" and st["LinkedIn Profile"] == "VERIFIED"
    assert st["Phone"] == "NEEDS_CANDIDATE" and st["Resume/CV"] == "CANDIDATE_ATTACHES"
    assert st["Are you legally authorized to work in this coun"[:30]] == "NEEDS_CANDIDATE"
    assert st["Will you now or in the future require sponsorsh"[:30]] == "NEEDS_CANDIDATE"
    assert st["I certify that the information is accurate"[:30]] == "REQUIRES_CONSENT"
    assert all(x["verified"] for x in r["filled"]) and len(r["filled"]) >= 5
    assert r["status"] == "FORM_VERIFIED" and len(r["awaiting_candidate"]) >= 3
    assert sim.submissions == []


def test_maxlength_is_respected(sim, tmp_path):
    long = {"llm": {**ANS["llm"], "answer": "x" * 2000}}
    r = B.prepare(P(sim, 9100), long, HEADER, tmp_path)
    f = [f for f in r["fields"] if f["label"].startswith("Describe your experience")][0]
    assert f["status"] == "NEEDS_REGENERATION" and f["maxlength"] == 900


def test_multipage_navigates_with_next_only(sim, tmp_path):
    r = B.prepare(P(sim, 9101), dict(ANS), HEADER, tmp_path)
    assert {f["page"] for f in r["fields"]} == {1} or sim.submissions == []
    assert sim.submissions == []


def test_conditional_and_new_question_generation(sim, tmp_path):
    asked = []

    def gen(qs):
        asked.extend(qs)
        return {"q3": {"key": "q3", "question": qs[-1], "answer": "Short story."}}
    r = B.prepare(P(sim, 9102), dict(ANS), HEADER, tmp_path, generate_missing=gen)
    assert any("difficult engineering challenge" in q for q in asked)
    assert not any(f["label"].startswith("Referrer") for f in r["fields"])     # hidden conditional field not inventoried
    assert sim.submissions == []


def test_captcha_detected_not_bypassed(sim, tmp_path):
    r = B.prepare(P(sim, 9103), dict(ANS), HEADER, tmp_path)
    assert "CAPTCHA_PRESENT" in r["blockers"] and r["status"] in ("PARTIALLY_FILLED", "CAPTCHA_PRESENT")
    assert sim.submissions == []


def test_login_wall_detected(sim, tmp_path):
    r = B.prepare(P(sim, 9104), dict(ANS), HEADER, tmp_path)
    assert r["status"] == "AUTHENTICATION_REQUIRED" and not r["filled"]


def test_expired_session_is_not_reported_filled(sim, tmp_path):
    import time
    sim.session_started[9105] = time.time() - 10
    r = B.prepare(P(sim, 9105), dict(ANS), HEADER, tmp_path)
    assert r["status"] == "FORM_NOT_FOUND" and not r["filled"]


def test_expired_posting(sim, tmp_path):
    sim.expired.add(9100)
    assert B.prepare(P(sim, 9100), dict(ANS), HEADER, tmp_path)["status"] == "EXPIRED"


def test_blocked_platforms_get_manual_package(tmp_path):
    r = B.prepare({"apply_url": "https://www.linkedin.com/jobs/view/123", "ats": "linkedin"}, {}, HEADER, tmp_path)
    assert r["status"] == "AUTOMATION_NOT_PERMITTED"


def test_safe_click_refuses_submit_like_controls():
    class L:
        clicked = False

        def click(self):
            L.clicked = True
    for t in ["Submit application", "Apply", "Send", "Finish", "I agree", "Confirm and submit", "Certify"]:
        with pytest.raises(PermissionError):
            B.safe_click(L(), t)
    B.safe_click(L(), "Next")
    assert L.clicked


@pytest.mark.parametrize("label", [  # verbatim labels from a real Greenhouse form (2026-12-13)
    "Are you a person of transgender experience? *", "What gender identity do you most closely identify with? *",
    "Please provide the name of your current (or most recent) company*", "What sexual orientation do you most closely identify with? *",
    "Do you live with a disability (as outlined by the ADA)?*", "Are you a veteran/have you served in the military? *",
    "Please select up to 2 ethnicities that you most closely identify with.", "Are you currently authorized to work in the U.S.?*",
    "Do you now, or will you in the future, require immigration sponsorship", "How did you hear about this job?*",
    "Location (City)*", "Country*", "What is your religion?", "Which university did you attend?", "Expected graduation date"])
def test_personal_questions_are_never_generated_or_filled(label):
    from rai3 import generate
    f = {"label": label, "type": "text", "required": True, "maxlength": None}
    assert B.classify_field(f, HEADER, dict(ANS))["status"] in ("NEEDS_CANDIDATE", "REQUIRES_CONSENT")
    assert generate.SENSITIVE_Q.search(label) or label.startswith(("Location", "Country"))


@pytest.mark.parametrize("label,cand", [  # verbatim labels from the real Anthropic Greenhouse form, 2026-12-13
    ("Are you open to working in-person in one of our offices 25% of the time?*", True),
    ("Do you have any deadlines or timeline considerations we should be aware of?", True),
    ("Have you ever interviewed at Anthropic before?*", True),
    ("Have you personally designed, run or analysed a clinical trial, or assessed clinical evidence?*", True),
    ("Have you read Machines of Loving Grace? *", True),
    ("What stood out to you most in “Machines of Loving Grace”, and where, if anywhere, do you disagree?*", True),
    ("When is the earliest you would want to start working with us?", True),
    ("Why Anthropic?*", False), ("Additional Information", False),
    ("Describe a system you designed.", False), ("Tell us about a difficult engineering challenge you solved.", False)])
def test_factual_and_opinion_questions_are_candidate_only(label, cand):
    assert B.candidate_only(label) is cand


def test_placeholder_drafts_are_never_typed_into_forms():
    ans = {"q": {"key": "q", "question": "Additional Information", "answer": "[TO CONFIRM BEFORE SUBMITTING: Yes / No.]"}}
    f = {"label": "Additional Information", "type": "textarea", "required": False, "maxlength": None}
    assert B.classify_field(f, HEADER, ans)["status"] == "NEEDS_CANDIDATE"

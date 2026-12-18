"""Experience-years gate: benefits/tenure text is not a requirement; 'N+ years OR new grads' is not a blocker by itself.
Sentences are taken verbatim from public German job postings."""
import pytest

from rai3.eligibility import experience_check


@pytest.mark.parametrize("text", [
    "• 🌴 Break4me: 1-month sabbatical after 3 years of service",
    "Equity that vests over 4 years.",
    "Anniversary bonus after 5 years.",
])
def test_benefit_and_tenure_lines_are_not_requirements(text):
    assert experience_check(text)["status"] == "NOT_STATED"


@pytest.mark.parametrize("text", [
    "- 2+ years of relevant experience, also open to high-performing new grads with <2.0 GPA (on German scale)",
    "3+ years of backend experience, or recent graduates with strong internship experience.",
    "2+ years of industry experience; alternatively, early-career engineers with relevant projects.",
])
def test_early_career_alternative_is_not_a_blocker(text):
    r = experience_check(text)
    assert r["status"] == "UNKNOWN"
    assert "alternative" in r["note"]


@pytest.mark.parametrize("text,status", [
    ("5+ years of professional software engineering experience.", "CONFLICT"),
    ("2+ years of industry experience.", "LIKELY_CONFLICT"),
    ("3+ years of experience; a degree or equivalent experience.", "CONFLICT"),
])
def test_plain_requirements_unchanged(text, status):
    assert experience_check(text)["status"] == status


@pytest.mark.parametrize("text", [
    "A genuine learning mindset: pick up new tools and frameworks quickly",
    "A pragmatic, product-minded approach: start from the problem, ship the smallest valuable version fast, iterate",
    "Comfortable working asynchronously (writing PRs and RFCs, having discussions by email)",
    "Strive to improve yourself, your peers, and the culture you work in over time",
])
def test_behavioural_traits_are_soft(text):
    from rai3.matching import is_soft_skill
    assert is_soft_skill(text)


@pytest.mark.parametrize("text", [
    "Comfort working directly with customers to understand their needs",
    "Experience operating Kubernetes in production across cloud and on-premises environments",
    "Deep understanding of the core localization concepts",
])
def test_verifiable_experience_is_not_soft(text):
    from rai3.matching import is_soft_skill
    assert not is_soft_skill(text)

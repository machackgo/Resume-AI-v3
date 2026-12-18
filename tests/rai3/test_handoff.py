from rai3 import handoff

PROF = {"first_name": "A", "last_name": "B", "full_name": "A B", "email": "a@b.c", "phone": "1", "linkedin": "https://linkedin.com/in/x",
        "github": None, "portfolio": None, "country_of_residence": "United States", "country_aliases": ["United States", "USA"],
        "education": [{"school": "Example University", "school_aliases": ["EU"], "degree": "MS", "degree_aliases": ["Master's Degree"], "discipline": "AI"}]}


def F(label, type="text", role=None, req=False, maxlength=None):
    return {"label": label, "type": type, "role": role, "required": req, "maxlength": maxlength, "selector": "#x", "key": label}


def test_profile_fields_by_exact_identity_only():
    got = {f["label"]: (f["action"], f.get("source")) for f in handoff.plan([
        F("First Name*"), F("Email*"), F("LinkedIn Profile"), F("What is your current country of residence?*", role="combobox"),
        F("Will you now or in the future require sponsorship for a visa to remain in your current location?*", role="combobox"),
        F("Have you previously worked at or consulted for GitLab?*"), F("What's the name you'd prefer us to use?"),
        F("GitHub"), F("Gender", role="combobox"), F("Attach", type="file"), F("Email me about future roles")], PROF, {})}
    assert got["First Name*"] == ("fill", "owner profile: first_name")
    assert got["LinkedIn Profile"][0] == "fill" and got["What is your current country of residence?*"][0] == "fill"
    for owner in ("Will you now or in the future require sponsorship for a visa to remain in your current location?*",
                  "Have you previously worked at or consulted for GitLab?*", "What's the name you'd prefer us to use?",
                  "GitHub", "Gender", "Attach", "Email me about future roles"):
        assert got[owner][0] == "owner", owner              # GitHub: no approved value -> left empty, never guessed


def test_answers_only_for_exact_form_questions_within_limits():
    ans = {handoff.norm_label("Why do you want to join GitLab?"): {"key": "why", "answer": "x" * 50}}
    p = {f["label"]: f for f in handoff.plan([F("Why do you want to join GitLab?", "textarea"), F("Why GitLab", "textarea"),
                                              F("Why do you want to join GitLab?*", "textarea", maxlength=10)], PROF, ans)}
    assert p["Why do you want to join GitLab?"]["action"] == "fill"
    assert p["Why GitLab"]["action"] == "owner"                         # no loose semantic matching
    assert p["Why do you want to join GitLab?*"]["action"] == "owner"   # over the field's character limit


def test_personal_questions_never_get_generated_answers_even_if_a_draft_exists():
    q = "It is important to us to create an accessible and inclusive interview experience. Please let us know if there are any adjustments"
    ans = {handoff.norm_label(q): {"key": "form_q2", "answer": "None needed."}}
    assert handoff.plan([F(q)], PROF, ans)[0]["action"] == "owner"


def test_lever_style_required_markers_are_ignored_in_labels():
    assert handoff.profile_key("Full name ✱") == "full_name" and handoff.profile_key("Email ✱") == "email"
    assert handoff.profile_key("Current location ✱") == "current_location"

"""AU location routing: Washington state ('Seattle, WA') must never be classified as Australia."""
from rai3 import discovery as D


def _cls(loc):
    return D.classify_countries([loc], D.country_patterns())


def test_washington_state_is_not_australia():
    for loc in ["Seattle, WA", "Bellevue, WA", "Seattle, WA, United States of America", "Seattle, Washington, United States"]:
        assert "AU" not in _cls(loc), loc


def test_australian_locations_still_match():
    for loc in ["Sydney, NSW", "Perth, WA", "Adelaide, SA", "Canberra, ACT", "AU - Melbourne", "Remote Australia",
                "Sydney, AUS (SYD-01)", "AU - NSW - Remote", "Brisbane, QLD", "Hobart"]:
        assert "AU" in _cls(loc), loc


def test_au_defence_and_citizenship_wording_conflicts():
    import re
    from rai3 import config
    pats = config.country_config("AU")["eligibility"]["conflict_patterns"]
    hit = lambda s: any(re.search(p, s.lower()) for p in pats)
    for s in ["• Ability to obtain and maintain an Australian Government Security Clearance",   # Anduril AU, real text
              "Eligible to obtain and maintain an Australian Government Negative Vetting 2 security clearance (NV2)",
              "This role is open to Australian citizens or permanent residents only.",
              "You must be an Australian citizen to be considered.",
              "Candidates must hold a current AGSVA Baseline clearance."]:
        assert hit(s), s
    for s in ["Partner with engineers to deliver security outcomes, including patching automation.",
              "We don't regard citizenship when making our hiring decisions."]:
        assert not hit(s), s

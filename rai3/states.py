"""Application lifecycle state machine (documented in docs/v3/APPLICATION_STATE_MACHINE.md).

Posting states describe how far ONE requisition has been prepared. Task-level conditions (RATE_LIMITED,
RETRY_PENDING) live on tasks and workers, not on postings, so a rate limit never erases how far a posting got.
The database enforces this table with a trigger (see db.py); code paths go through db.transition().
"""

PIPELINE = ["DISCOVERED", "SOURCE_VERIFIED", "ELIGIBILITY_CHECKED", "TECHNICALLY_MATCHED", "EVIDENCE_RETRIEVED",
            "DOCUMENTS_GENERATED", "OUTREACH_PREPARED", "QUALITY_VERIFIED", "BROWSER_PREPARING", "FORM_VERIFIED",
            "READY_FOR_REVIEW", "SUBMITTED", "CONFIRMATION_RECEIVED"]
ALTERNATIVE = ["REJECTED", "NEEDS_CANDIDATE_INPUT", "MANUAL_ENTRY_READY", "AUTHENTICATION_REQUIRED", "EXPIRED",
               "QUALITY_FAILED", "FAILED", "DUPLICATE"]
TASK_LEVEL = ["RATE_LIMITED", "RETRY_PENDING"]          # tasks.status / workers.status, never postings.state
STATES = PIPELINE + ALTERNATIVE

T = {
    "DISCOVERED": ["SOURCE_VERIFIED", "EXPIRED", "DUPLICATE", "REJECTED", "FAILED"],
    "SOURCE_VERIFIED": ["ELIGIBILITY_CHECKED", "REJECTED", "EXPIRED", "FAILED"],
    "ELIGIBILITY_CHECKED": ["TECHNICALLY_MATCHED", "REJECTED", "NEEDS_CANDIDATE_INPUT", "EXPIRED", "FAILED"],
    "TECHNICALLY_MATCHED": ["EVIDENCE_RETRIEVED", "REJECTED", "EXPIRED", "FAILED"],
    "EVIDENCE_RETRIEVED": ["DOCUMENTS_GENERATED", "QUALITY_FAILED", "REJECTED", "NEEDS_CANDIDATE_INPUT", "EXPIRED", "FAILED"],
    "DOCUMENTS_GENERATED": ["OUTREACH_PREPARED", "QUALITY_FAILED", "EXPIRED", "FAILED"],
    "OUTREACH_PREPARED": ["QUALITY_VERIFIED", "QUALITY_FAILED", "EXPIRED", "FAILED"],
    "QUALITY_FAILED": ["EVIDENCE_RETRIEVED", "OUTREACH_PREPARED", "REJECTED", "FAILED"],
    "QUALITY_VERIFIED": ["BROWSER_PREPARING", "MANUAL_ENTRY_READY", "EXPIRED"],
    "BROWSER_PREPARING": ["FORM_VERIFIED", "MANUAL_ENTRY_READY", "AUTHENTICATION_REQUIRED", "NEEDS_CANDIDATE_INPUT",
                          "EXPIRED", "FAILED"],
    "FORM_VERIFIED": ["READY_FOR_REVIEW", "BROWSER_PREPARING", "EXPIRED"],
    "MANUAL_ENTRY_READY": ["READY_FOR_REVIEW", "BROWSER_PREPARING", "EXPIRED"],
    "AUTHENTICATION_REQUIRED": ["BROWSER_PREPARING", "MANUAL_ENTRY_READY", "READY_FOR_REVIEW", "REJECTED", "EXPIRED"],
    "NEEDS_CANDIDATE_INPUT": ["ELIGIBILITY_CHECKED", "TECHNICALLY_MATCHED", "BROWSER_PREPARING", "READY_FOR_REVIEW",
                              "REJECTED", "EXPIRED"],
    "READY_FOR_REVIEW": ["SUBMITTED", "REJECTED", "EVIDENCE_RETRIEVED", "BROWSER_PREPARING", "EXPIRED"],
    "SUBMITTED": ["CONFIRMATION_RECEIVED"],
    "CONFIRMATION_RECEIVED": [],
    "REJECTED": ["ELIGIBILITY_CHECKED"],          # candidate override only (code checks actor)
    "EXPIRED": ["SOURCE_VERIFIED"],               # re-verified as reopened
    "FAILED": ["DISCOVERED"],                     # recovery re-queue
    "DUPLICATE": [],
}

# transitions only the candidate (dashboard click / CLI with --confirm) may make
CANDIDATE_ONLY = {("READY_FOR_REVIEW", "SUBMITTED"), ("REJECTED", "ELIGIBILITY_CHECKED")}
# ...except that an audited maintenance correction (`rai3 reassess`, actor 'system-maintenance') may re-open a posting that
# an engine bug rejected. It can never create a submission.
MAINTENANCE_OK = {("REJECTED", "ELIGIBILITY_CHECKED")}
# QUALITY_FAILED -> OUTREACH_PREPARED is used only by `rai3 rereview` (same documents, corrected review evidence)

# the stage task a worker runs for a posting in each state
NEXT_TASK = {
    "DISCOVERED": "verify",
    "SOURCE_VERIFIED": "eligibility",
    "ELIGIBILITY_CHECKED": "match",
    "TECHNICALLY_MATCHED": "evidence",
    "EVIDENCE_RETRIEVED": "documents",
    "DOCUMENTS_GENERATED": "outreach",
    "OUTREACH_PREPARED": "quality",
    "QUALITY_VERIFIED": "browser",
    "FORM_VERIFIED": "register",
    "MANUAL_ENTRY_READY": "register",
}

# Section 1 "Applications ready": passed the document + quality gates (QUALITY_VERIFIED) and is now in one of these
READY_SECTION = ("READY_FOR_REVIEW", "NEEDS_CANDIDATE_INPUT", "AUTHENTICATION_REQUIRED")
SUBMITTED_SECTION = ("SUBMITTED", "CONFIRMATION_RECEIVED")

APPLICATION_STATUSES = ["Submitted", "Submission confirmation pending", "Under review", "Recruiter contacted",
                        "Screening invited", "Technical interview invited",
                        "Interview requested", "Interview scheduled", "Rejected", "Offer received", "Withdrawn", "Closed"]


def allowed(src: str, dst: str) -> bool:
    return dst in T.get(src, [])


def transition_rows():
    return [(s, d) for s, ds in T.items() for d in ds]

"""Layered requirement matching for downstream orchestrators (e.g. Resume AI V3).

The rule-based matcher is a *screening signal*, not the final decision-maker:

  Layer 1  broad_evidence()     recall-oriented retrieval of direct and adjacent claim evidence, with the technical fields an
                                LLM needs (architecture/algorithm/implementation/results/conditions/hardware/ownership).
  Layer 2  reasoning_request()  a self-contained package + rubric for an LLM reasoner (Opus) to judge direct vs transferable
                                experience; validate_reasoning() normalises its JSON answer.
  Layer 3  verify_support()     strict, deterministic verification: only resume-eligible, publication-cleared, owned claims
                                can support a "direct" verdict; hard qualifiers (years, PhD, clearance, logistics) and
                                all-missing named technologies can never be overridden by the reasoner.
  Layer 4  REVIEW_CHECKLIST     what an independent reviewer must check on the final documents (resume/letter/answers);
                                document-level enforcement stays in resume.validate_resume.

Strict-mode rejection is deliberately NOT applied at Layer 1 (its measured recall was 0.61); strictness lives in Layer 3,
which governs what may reach a document.
"""
from __future__ import annotations

import json

from .adapter import RESUME_PUBLICATION_OK
from .lexicon import DISJUNCTION, HARD_QUALIFIERS, find_terms, qualifiers

# Qualifiers that a listed alternative can satisfy ("publications, open-source work, or writing"); years, degrees,
# clearance and logistics are never relaxed.
ALTERNATIVE_OK = {"publications", "oss_contribution", "industry_employment"}
from .retrieve import CareerRetriever, Filters

VERDICTS = ("direct", "transferable", "not_supported", "needs_owner")
BUCKET = {"direct": "demonstrated", "transferable": "partial", "not_supported": "none", "needs_owner": "none"}
EXCLUDED_CONTRIBUTIONS = {"teammate_owned", "course_provided", "third_party", "planned"}
STRENGTH = {"none": 0, "weak": 1, "moderate": 2, "strong": 3}
FIELDS = ("claim_text", "algorithm", "implementation_details", "technical_context", "result", "metric_name", "metric_value",
          "metric_unit", "evaluation_conditions", "hardware", "baseline", "limitations")

RUBRIC = """You judge whether ONE job requirement is met by the candidate, using ONLY the evidence claims provided.
- direct: at least one provided claim shows the candidate did the required thing (same technology/skill/level). Cite claim_ids.
- transferable: related work exists, but the specific technology, scale, setting or level differs. Cite the related claim_ids.
- not_supported: nothing provided supports it.
- needs_owner: the requirement is a non-skill condition (degree, graduation date, location, work authorization, years of
  professional experience, citizenship, clearance) or depends on facts not in evidence.
Rules: never infer from general knowledge; GPU training via PyTorch is not CUDA kernel programming; two GPUs on one node are not
distributed systems or multi-node training; app deployment on a cloud is not that cloud's ML platform; imitation learning is
not reinforcement learning; coursework exposure is not implementation; team results are not the candidate's own work;
project or course duration is never professional years. Be strict about named technologies: if a named technology is
absent from the evidence it is at most transferable.
Answer JSON only: {"verdict": "...", "claim_ids": [...], "missing": ["..."], "rationale": "<= 40 words"}"""

REVIEW_CHECKLIST = [
    "Every resume/letter/answer statement maps to a resume-eligible claim (validate_resume: 0 issues).",
    "Every number appears in a linked claim and carries its conditions (dataset/split/n/hardware) where restrictions require.",
    "Ownership: team results credited as team; AI-assisted work disclosed once per project in proportionate wording.",
    "No unsupported qualification: years of professional experience, degrees, GPA, internships, clearance, publications.",
    "No founder/employment framing for independent projects; no restricted or teammate-owned material.",
    "Job fit verdict is not not_eligible; stretch/review items were decided by the owner.",
    "Format: one page (two for research CV), text extractable, links valid, DOCX/PDF parity.",
]


def _meta(index, cid):
    return index.meta_of_card.get(cid, {})


def broad_evidence(retriever: CareerRetriever, requirement: str, k: int = 12, corpus=None) -> dict:
    """Layer 1: recall-oriented evidence for one requirement. Eligibility filters still apply (resume layer only, no
    teammate/course/third-party claims) but there is no similarity threshold and no strict rejection."""
    hits = retriever.search(requirement, top_k=k, filters=Filters(min_strength="weak"))
    claims = (corpus or retriever.index.corpus).records["claims"]
    ev = []
    for h in hits:
        c = claims.get(h.card_id)
        if not c:
            continue
        ev.append({"claim_id": c["claim_id"], "project_id": c["project_id"], "similarity": round(h.score, 3),
                   "via_skill_channel": bool(h.channels.get("skill_rank")),
                   **{f: c.get(f) for f in FIELDS if c.get(f) not in (None, "", [])},
                   "contribution_type": c.get("contribution_type"), "ownership": (c.get("ownership") or "")[:300],
                   "evidence_strength": c.get("evidence_strength"), "skill_ids": c.get("skill_ids", [])})
    screening = retriever.classify(requirement, hits[:5])
    return {"requirement": requirement, "evidence": ev,
            "screening": {k2: screening.get(k2) for k2 in ("support", "reason", "terms_missing", "terms_present", "qualifiers")}}


def reasoning_request(requirement: str, l1: dict, max_evidence: int = 10) -> dict:
    """Layer 2: self-contained package for an LLM reasoner (no access to anything else is needed)."""
    return {"rubric": RUBRIC, "requirement": requirement, "evidence": l1["evidence"][:max_evidence],
            "rule_based_screening": l1["screening"]}


def validate_reasoning(response, l1: dict) -> dict:
    """Normalise a reasoner answer (dict or JSON string). Unknown verdicts or uncited claims are downgraded, never upgraded."""
    if isinstance(response, str):
        try:
            response = json.loads(response[response.find("{"): response.rfind("}") + 1])
        except ValueError:
            response = {}
    v = response.get("verdict") if isinstance(response, dict) else None
    allowed = {e["claim_id"] for e in l1["evidence"]}
    cited = [c for c in (response.get("claim_ids") or []) if c in allowed] if isinstance(response, dict) else []
    if v not in VERDICTS:
        v = "needs_owner"
    if v in ("direct", "transferable") and not cited:
        v = "not_supported" if v == "transferable" else "transferable"
    return {"verdict": v, "claim_ids": cited, "missing": (response or {}).get("missing", []) if isinstance(response, dict) else [],
            "rationale": ((response or {}).get("rationale") or "")[:400] if isinstance(response, dict) else ""}


def verify_support(requirement: str, reasoned: dict, corpus, satisfied_qualifiers=frozenset(), skills=None) -> dict:
    """Layer 3: deterministic verification. Can only lower a verdict."""
    claims = corpus.records["claims"]
    notes = []
    ok_ids = []
    for cid in reasoned["claim_ids"]:
        c = claims.get(cid) or {}
        why = []
        if not c.get("resume_eligible"):
            why.append("not resume-eligible")
        if c.get("publication_status") not in RESUME_PUBLICATION_OK:
            why.append("publication restricted")
        if c.get("contribution_type") in EXCLUDED_CONTRIBUTIONS:
            why.append(f"contribution {c.get('contribution_type')}")
        if STRENGTH.get(c.get("evidence_strength"), 0) < STRENGTH["moderate"]:
            why.append("weak evidence")
        (notes.append(f"{cid}: " + ", ".join(why)) if why else ok_ids.append(cid))
    v = reasoned["verdict"]
    if v == "direct" and not ok_ids:
        v, _ = "transferable", notes.append("no verified claim supports a direct verdict")
    disj = bool(DISJUNCTION.search(requirement)) or "at least one" in requirement.lower()
    hard = [q for q in qualifiers(requirement) if q in HARD_QUALIFIERS and q not in satisfied_qualifiers
            and not (disj and q in ALTERNATIVE_OK)]
    if hard and v in ("direct", "transferable"):
        v, _ = "needs_owner", notes.append("hard qualifier: " + ", ".join(hard))
    if skills is not None and v == "direct":
        named = find_terms(requirement)
        if named:
            demonstrated = {a.lower() for s in skills.values() if s.get("resume_eligible") for a in [s["name"], *s.get("aliases", [])]}
            from .lexicon import TECH_TERMS
            present = [t for t in named if any(a in demonstrated for a in TECH_TERMS[t])]
            if not present and not disj:
                v, _ = "transferable", notes.append("named technologies not evidenced: " + ", ".join(named))
    return {"verdict": v, "bucket": BUCKET[v], "verified_claim_ids": ok_ids if v == "direct" else [],
            "related_claim_ids": reasoned["claim_ids"], "verification_notes": notes, "rationale": reasoned.get("rationale", "")}


def match(retriever: CareerRetriever, requirement: str, reasoner=None, corpus=None) -> dict:
    """Run Layers 1-3. `reasoner(request: dict) -> dict|str` is supplied by the caller (e.g. an Opus call in V3).
    Without a reasoner, the Layer-1 screening verdict is used as the Layer-2 answer (conservative mapping)."""
    corpus = corpus or retriever.index.corpus
    l1 = broad_evidence(retriever, requirement, corpus=corpus)
    if reasoner is None:
        s = l1["screening"]["support"]
        v = "direct" if s.startswith("demonstrated") or s == "directly_demonstrated" else \
            "transferable" if s in ("transferable_adjacent", "theoretical_exposure") else "not_supported"
        resp = {"verdict": v, "claim_ids": [e["claim_id"] for e in l1["evidence"][:5]], "rationale": "rule-based screening"}
    else:
        resp = reasoner(reasoning_request(requirement, l1))
    reasoned = validate_reasoning(resp, l1)
    return {"layer1": {"n_evidence": len(l1["evidence"]), "screening": l1["screening"]}, "layer2": reasoned,
            "layer3": verify_support(requirement, reasoned, corpus, skills=corpus.records["skills"])}

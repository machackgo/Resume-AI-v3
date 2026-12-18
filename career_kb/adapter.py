"""Career KB -> Resume AI ingestion adapter.

Each retrievable unit is a *card*: one atomic claim (or one project overview) rendered as short,
self-describing text whose first line names the project and component, so a retrieved chunk never
loses project identity, ownership, metric conditions, evidence links or restrictions. The full
structured record stays available by id for context assembly (`CareerCorpus.record`).

Cards enter the unchanged Resume AI pipeline:
    CareerCardAdapter (SourceAdapter) -> CandidateLedger.ingest (+ CareerClaimExtractor, exact span)
    -> CandidateChunks (policy 640/96, Stage 3B) -> ChunkEmbedder (title-section-v1, Stage 3C)
    -> SQLiteVectorStore -> CandidateEvidenceRetriever / ComponentRetriever.

Layers: `resume` holds only resume-eligible, publication-permitted claims (the default for any
external generation call); `private` holds everything, including restricted and non-eligible
records, for owner review and interview preparation.
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from pathlib import Path

from resume_ai.rag.adapters import CanonicalDocument, normalize
from resume_ai.rag.domain import ClaimDraft, ClaimKind, Locator, Origin, Relation, canonical

ADAPTER_VERSION = "career-kb-card-v1"
RESUME_PUBLICATION_OK = {"public", "public_with_conditions", "private_ok_for_resume"}
LAYERS = ("resume", "private")


def _short(text: str | None, n: int) -> str:
    text = " ".join((text or "").split())
    return text if len(text) <= n else text[: n - 1].rsplit(" ", 1)[0] + "…"


@dataclass
class CareerCorpus:
    """Canonical KB records loaded from <KB>/CANONICAL/*.jsonl."""
    root: Path
    records: dict[str, dict[str, dict]]

    @classmethod
    def load(cls, kb_root: str | Path) -> "CareerCorpus":
        root = Path(kb_root)
        canon = root / "CANONICAL"
        recs: dict[str, dict[str, dict]] = {}
        id_field = {"claims": "claim_id", "projects": "project_id", "components": "component_id",
                    "skills": "skill_id", "evidence": "evidence_id", "bullets": "bullet_id",
                    "experiments": "experiment_id", "restrictions": "restriction_id",
                    "models": "model_artifact_id", "decisions": "decision_id",
                    "challenges": "challenge_id", "interview": "interview_id",
                    "contributions": "contribution_id", "conflicts": "conflict_id"}
        for name, f in id_field.items():
            p = canon / f"{name}.jsonl"
            recs[name] = {}
            if p.exists():
                for line in p.read_text(encoding="utf-8").splitlines():
                    if line.strip():
                        r = json.loads(line)
                        recs[name][r[f]] = r
        return cls(root, recs)

    def record(self, rid: str) -> dict | None:
        for table in self.records.values():
            if rid in table:
                return table[rid]
        return None

    def version(self) -> str:
        h = hashlib.sha256()
        for name in sorted(self.records):
            for rid in sorted(self.records[name]):
                h.update(canonical(self.records[name][rid]).encode())
        return h.hexdigest()[:16]

    # ------------------------------------------------------------------ layers
    def in_layer(self, claim: dict, layer: str) -> bool:
        if layer == "private":
            return True
        if layer != "resume":
            raise ValueError("unknown layer")
        return bool(claim.get("resume_eligible")) and claim.get("publication_status") in RESUME_PUBLICATION_OK

    def claims(self, layer: str = "resume") -> list[dict]:
        return [c for _, c in sorted(self.records["claims"].items()) if self.in_layer(c, layer)]


# ---------------------------------------------------------------------- cards
def skill_names(corpus: CareerCorpus, ids) -> list[str]:
    out = []
    for s in ids or []:
        rec = corpus.records["skills"].get(s)
        out.append(rec["name"] if rec else s.removeprefix("SKL-").replace("-", " "))
    return out


def claim_card(corpus: CareerCorpus, c: dict) -> tuple[str, str, str, dict]:
    """Return (title, section, text, metadata). The claim sentence is line 2, exactly once."""
    p = corpus.records["projects"].get(c["project_id"], {})
    comp = corpus.records["components"].get(c.get("component_id") or "", {})
    title = p.get("name", c["project_id"])
    section = comp.get("name") or "project"
    lines = [f"Project: {title} ({p.get('classification', 'unknown')})" + (f" — {section}" if comp else ""),
             "Claim: " + " ".join(c["claim_text"].split())]
    if c.get("candidate_action"):
        lines.append("Action: " + _short(c["candidate_action"], 220))
    if c.get("implementation_details"):
        lines.append("How: " + _short(c["implementation_details"], 260))
    if c.get("metric_name") and c.get("metric_value") not in (None, "", "unknown"):
        lines.append(f"Metric: {c['metric_name']} = {c['metric_value']}{' ' + c['metric_unit'] if c.get('metric_unit') else ''}"
                     + (f" (of {c['denominator']})" if c.get("denominator") not in (None, "") else "")
                     + f"; conditions: {_short(c.get('evaluation_conditions'), 160)}")
    sk = skill_names(corpus, c.get("skill_ids"))
    if sk:
        lines.append("Skills: " + ", ".join(sk))
    lines.append(f"Ownership: {c['contribution_type']} — {_short(c.get('ownership'), 140)}")
    lines.append("Limitations: " + _short(c.get("limitations"), 200))
    meta = {"kb_record_type": "claim", "claim_id": c["claim_id"], "project_id": c["project_id"],
            "component_id": c.get("component_id"), "skill_ids": sorted(c.get("skill_ids") or []),
            "role_tags": sorted(c.get("role_tags") or []), "contribution_type": c["contribution_type"],
            "claim_category": c["claim_category"], "verification_status": c["verification_status"],
            "evidence_strength": c["evidence_strength"], "publication_status": c["publication_status"],
            "resume_eligible": bool(c.get("resume_eligible")), "evidence_ids": sorted(c.get("evidence_ids") or []),
            "classification": p.get("classification"), "date": c.get("date"),
            "has_metric": c.get("metric_value") not in (None, "", "unknown")}
    return title, section, "\n".join(lines) + "\n", meta


def project_card(corpus: CareerCorpus, p: dict) -> tuple[str, str, str, dict]:
    lines = [f"Project: {p['name']} ({p['classification']}; {p.get('start_date') or '?'} – {p.get('end_date') or '?'}; "
             f"status {p['development_status']})",
             "Summary: " + _short(p.get("summary"), 420)]
    if p.get("problem"):
        lines.append("Problem: " + _short(p["problem"], 200))
    if p.get("tech_stack"):
        lines.append("Stack: " + ", ".join(p["tech_stack"][:20]))
    if p.get("candidate_role"):
        lines.append("Role: " + _short(p["candidate_role"], 160))
    meta = {"kb_record_type": "project", "project_id": p["project_id"], "classification": p["classification"],
            "publication_status": p.get("publication_status"), "importance": p.get("importance"),
            "skill_ids": sorted(p.get("skill_ids") or []), "evidence_ids": sorted(p.get("evidence_ids") or [])}
    return p["name"], "overview", "\n".join(lines) + "\n", meta


@dataclass(frozen=True)
class CareerCardAdapter:
    """SourceAdapter for one card. Origin is candidate_supplied: the KB is the candidate's own
    curated record; its evidence links are provenance, not an external observation."""
    card_id: str
    title: str
    section: str
    text: str
    metadata: dict
    corpus_version: str

    def read(self) -> CanonicalDocument:
        raw = self.text.encode("utf-8")
        meta = dict(self.metadata, corpus_version=self.corpus_version, adapter_version=ADAPTER_VERSION)
        return CanonicalDocument(
            "career_kb_card", self.card_id, None, self.title, raw, normalize(raw),
            Origin.CANDIDATE_SUPPLIED, "candidate_kb", ADAPTER_VERSION,
            Locator("document.v1", canonical({"document_id": self.card_id, "section": self.section})),
            None, canonical(meta))


@dataclass(frozen=True)
class CareerClaimExtractor:
    """Emits exactly one ClaimDraft: the claim sentence on the card's 'Claim:' line (exact span)."""
    claim_text: str
    concepts: tuple[str, ...]
    version: str = "career-kb-claim-extractor-v1"

    def extract(self, document: CanonicalDocument):
        sentence = " ".join(self.claim_text.split())
        start = document.normalized.find("Claim: " + sentence)
        if start < 0:
            raise ValueError("claim sentence missing from card")
        start += len("Claim: ")
        return (ClaimDraft(sentence, start, start + len(sentence), sentence, ClaimKind.ASSERTION,
                           Relation.ASSERTS, None, self.concepts,
                           rationale="Curated career KB claim; evidence ids in card metadata"),)


def cards(corpus: CareerCorpus, layer: str):
    """Yield (adapter, extractor|None) for every card in a layer, deterministic order."""
    ver = corpus.version()
    for c in corpus.claims(layer):
        title, section, text, meta = claim_card(corpus, c)
        yield (CareerCardAdapter(c["claim_id"], title, section, text, meta, ver),
               CareerClaimExtractor(c["claim_text"], tuple(sorted(c.get("skill_ids") or []))))
    for pid, p in sorted(corpus.records["projects"].items()):
        if layer == "resume" and p.get("publication_status") not in RESUME_PUBLICATION_OK:
            continue
        title, section, text, meta = project_card(corpus, p)
        yield CareerCardAdapter("CARD-" + pid, title, section, text, meta, ver), None

"""Derived human-readable views (generated; never hand-edit): master profile, master technical resume,
source inventory, unresolved claims, role mapping, Resume AI Profile v2 export.

    python -m career_kb.views --kb KB
"""
from __future__ import annotations

import argparse
import json
from collections import Counter, defaultdict
from pathlib import Path

from .adapter import RESUME_PUBLICATION_OK, CareerCorpus
from .build import GEN, md_table

ORDER = ["flagship", "major", "supporting", "minor"]


def master_profile(kb: Path, c: CareerCorpus) -> None:
    prof = json.loads((kb / "00_PROFILE" / "MASTER_CAREER_PROFILE.json").read_text())
    P = c.records["projects"]
    skills = [s for s in c.records["skills"].values() if s.get("resume_eligible")]
    by_cat = defaultdict(list)
    for s in sorted(skills, key=lambda s: s["name"].lower()):
        by_cat[s["category"]].append(f"{s['name']} ({s['proficiency'].replace('_', ' ')})")
    out = dict(prof)
    out.pop("_display", None)
    out["generated_from_corpus"] = c.version()
    out["projects"] = [{"project_id": p["project_id"], "name": p["name"], "classification": p["classification"],
                        "importance": p.get("importance"), "dates": [p.get("start_date"), p.get("end_date")],
                        "status": p["development_status"], "publication_status": p.get("publication_status"),
                        "candidate_role": p.get("candidate_role")}
                       for p in sorted(P.values(), key=lambda p: (ORDER.index(p.get("importance") or "minor"), p["project_id"]))]
    out["verified_skills_by_category"] = by_cat
    out["target_roles"] = ["AI Engineer", "Machine Learning Engineer", "LLM Engineer", "Generative AI Engineer", "Applied AI Engineer",
                           "AI Research Engineer", "AI Infrastructure Engineer", "Agentic AI Engineer", "Software Engineer",
                           "Full-Stack AI Engineer", "MLOps Engineer", "Data Engineer", "Cloud Engineer (where qualified)"]
    (kb / "00_PROFILE" / "MASTER_CAREER_PROFILE_DERIVED.json").write_text(json.dumps(out, indent=2, ensure_ascii=False) + "\n")
    L = [GEN, "# Master career profile (PRIVATE)\n", f"**{prof['header']['name']}** — {prof['header']['location']}\n",
         "## Education\n"]
    for e in prof["education"]:
        L.append(f"- **{e['degree']}**, {e['school']} ({e['dates']}) — status: `{e['status']}`. {e.get('withheld', '')}")
    L.append("\n## Employment\n")
    L.append("- No verified employment or internship on file. " + "; ".join(x["reason"] for x in prof.get("experience_withheld", [])))
    L.append("- Projects (independent or academic) are never presented as employment.\n")
    L.append("## Projects (by importance)\n")
    rows = []
    for p in out["projects"]:
        n = sum(1 for x in c.records["claims"].values() if x["project_id"] == p["project_id"] and x["resume_eligible"])
        rows.append({**p, "dates": " – ".join(str(x) for x in p["dates"] if x)[:40], "eligible_claims": n})
    L.append(md_table(rows, ["project_id", "name", "classification", "importance", "dates", "status", "eligible_claims"]))
    L.append("\n## Verified skills (resume-eligible) by category\n")
    for cat, names in sorted(by_cat.items()):
        L.append(f"- **{cat}**: " + ", ".join(names))
    L.append("\n## Not claimable (no resume-eligible evidence)\n")
    L.append(", ".join(sorted(s["name"] for s in c.records["skills"].values() if not s.get("resume_eligible"))))
    L.append("\nWork authorization and availability: see 02_EMPLOYMENT/EMPLOYMENT_CONSTRAINTS.json (private; never printed).")
    (kb / "00_PROFILE" / "MASTER_CAREER_PROFILE.md").write_text("\n".join(L) + "\n")


def master_resume(kb: Path, c: CareerCorpus) -> None:
    disp = json.loads((kb / "17_RESUME_TEMPLATES" / "project_display.json").read_text())
    prof = json.loads((kb / "00_PROFILE" / "MASTER_CAREER_PROFILE.json").read_text())
    P, C, B = c.records["projects"], c.records["claims"], c.records["bullets"]
    L = [GEN, f"# {prof['header']['name']} — Master Technical Resume (PRIVATE, no page limit)\n",
         "Derived view of the career KB: every approved bullet and every resume-eligible claim, grouped by project. "
         "Not an employer-facing document. Bullet ids and limitations are shown so any line can be traced.\n",
         "## Education\n"]
    for e in prof["education"]:
        L.append(f"- {e['degree']}, {e['school']}, {e['place']} — {e['dates']}")
    for pid, p in sorted(P.items(), key=lambda x: (ORDER.index(x[1].get("importance") or "minor"), x[0])):
        bl = [b for b in B.values() if (b.get("project_id") or "") == pid and b.get("status", "").startswith("approved")]
        cl = [x for x in C.values() if x["project_id"] == pid and x["resume_eligible"]]
        if not bl and not cl:
            continue
        d = disp.get(pid, {})
        L.append(f"\n## {d.get('title') or p['name']}  \n*{d.get('dates') or ''} · {d.get('context') or p['classification']}*"
                 + (f" · {d['url']}" if d.get("url") else "") + "\n")
        if bl:
            L.append("**Approved bullets**\n")
            for b in sorted(bl, key=lambda b: b["bullet_id"]):
                L.append(f"- {b['medium']}  \n  <sub>{b['bullet_id']} · limits: {b['required_limitations']}</sub>")
        L.append("\n**All resume-eligible claims**\n")
        for x in sorted(cl, key=lambda x: x["claim_id"]):
            pub = "" if x["publication_status"] in RESUME_PUBLICATION_OK else " ⚠ restricted from public use"
            L.append(f"- {x['claim_text']} <sub>({x['claim_id']}; {x['contribution_type']}; {x['evidence_strength']}{pub})</sub>")
    (kb / "MASTER_TECHNICAL_RESUME.md").write_text("\n".join(L) + "\n")


def unresolved(kb: Path, c: CareerCorpus) -> None:
    L = [GEN, "# Unresolved claims and owner decisions\n",
         "Conflicts still open (status owner_input_needed / unresolved), then non-eligible claims that an owner document could unlock.\n",
         "## Open conflicts\n"]
    for x in sorted(c.records["conflicts"].values(), key=lambda x: x["conflict_id"]):
        if x.get("status") != "resolved":
            L.append(f"### {x['conflict_id']} — {x['topic']} (`{x.get('status')}`)\n")
            for r in x.get("records", [])[:6]:
                L.append(f"- {json.dumps(r, ensure_ascii=False)[:300]}")
            L.append(f"- **Current handling:** {x['resolution']}\n")
    L.append("## Owner-reported or unverified claims (not resume-eligible until evidenced)\n")
    rows = [x for x in c.records["claims"].values() if x["verification_status"] in ("owner_reported", "unverified", "conflicting")]
    for x in sorted(rows, key=lambda x: x["claim_id"]):
        L.append(f"- `{x['claim_id']}` ({x['verification_status']}): {x['claim_text'][:220]}")
    (kb / "UNRESOLVED_CLAIMS.md").write_text("\n".join(L) + "\n")


def source_inventory(kb: Path, c: CareerCorpus) -> None:
    E = c.records["evidence"]
    by_cat = Counter(e["category"] for e in E.values())
    by_status = Counter(e["status"] for e in E.values())
    by_access = Counter(e["access"] for e in E.values())
    by_shard = Counter(e["evidence_id"].split("-")[1] for e in E.values())
    L = [GEN, "# Source inventory\n",
         f"{len(E)} evidence records across {len(by_shard)} extraction shards. Machine-readable registry: "
         "14_EVIDENCE_REGISTRY/SOURCE_REGISTRY.jsonl. Large originals stay in place and are referenced by path/URL/commit.\n",
         "## By category\n", md_table([{"category": k, "records": v} for k, v in by_cat.most_common()], ["category", "records"]),
         "\n## By inspection status\n", md_table([{"status": k, "records": v} for k, v in by_status.most_common()], ["status", "records"]),
         "\n## By access\n", md_table([{"access": k, "records": v} for k, v in by_access.most_common()], ["access", "records"]),
         "\n## By shard\n", md_table([{"shard": k, "records": v} for k, v in sorted(by_shard.items())], ["shard", "records"]),
         "\n## Audit gaps (inaccessible or partially inspected)\n"]
    for e in sorted(E.values(), key=lambda e: e["evidence_id"]):
        if e["status"] in ("inaccessible", "referenced_not_inspected", "inspected_partial"):
            L.append(f"- `{e['evidence_id']}` ({e['status']}): {e['location'][:110]} — {e['description'][:160]}")
    pub = kb / "_staging" / "PUB" / "SOURCE_INVENTORY_PUB.md"
    if pub.exists():
        L.append("\n## External-profile source inventory (from shard PUB)\n")
        L.append(pub.read_text())
    (kb / "14_EVIDENCE_REGISTRY" / "SOURCE_INVENTORY.md").write_text("\n".join(L) + "\n")


def role_mapping(kb: Path, c: CareerCorpus, provider: str = "minilm") -> None:
    """Role family -> dimension -> expectation + keywords (public JDs) -> retrieved KB evidence + support level."""
    from .index import open_index
    from .retrieve import CareerRetriever
    src = next(iter(sorted((kb / "_staging").glob("*/ROLE_EXPECTATIONS.json"))), None)
    if src is None:                     # optional analysis view: needs a ROLE_EXPECTATIONS.json in a staging shard
        print("skip role_mapping (no _staging/*/ROLE_EXPECTATIONS.json)")
        return
    exp = json.loads(src.read_text())
    idx = open_index(kb, "resume", provider, c)
    r = CareerRetriever(idx)
    out = {"generated": True, "corpus_version": c.version(),
           "note": "Each expectation/keyword is run through the career retriever (resume layer) and coverage classifier. "
                   "Support never upgrades a missing named technology. Source: _staging/<shard>/ROLE_EXPECTATIONS.json.",
           "roles": {}}
    for fam, spec in exp["role_families"].items():
        dims = {}
        for dim, d in spec.get("dimensions", {}).items():
            rows = []
            for q in [d.get("expectation", "")] + d.get("keywords", []):
                if not q:
                    continue
                hits = r.search(q, top_k=5)
                cls = r.classify(q, hits)
                rows.append({"query": q, "support": cls["support"], "terms_missing": cls["terms_missing"],
                             "claims": cls["supporting_claim_ids"][:4] or cls["adjacent_claim_ids"][:2]})
            dims[dim] = {"weight": d.get("weight"), "expectation": d.get("expectation"), "evidence": rows}
        sup = [x["support"] for v in dims.values() for x in v["evidence"]]
        out["roles"][fam] = {"jd_ids": spec.get("jd_ids"), "dimensions": dims,
                             "summary": dict(Counter(sup))}
    idx.close()
    (kb / "16_ROLE_MAPPINGS" / "ROLE_REQUIREMENT_MAPPING.json").write_text(json.dumps(out, indent=2, ensure_ascii=False) + "\n")


def profile_v2_export(kb: Path, c: CareerCorpus) -> None:
    """Export the resume layer in the existing Resume AI grounding Profile schema v2 (resume_ai/grounding/profile.py),
    so the existing matching engine, spec agent and claim validator run on KB data unchanged."""
    prof = json.loads((kb / "00_PROFILE" / "MASTER_CAREER_PROFILE.json").read_text())
    status_map = {"verified": "VERIFIED", "verified_context_dependent": "VERIFIED", "owner_reported": "ATTESTED"}
    roles, items, skills = {}, {}, {}
    for b in c.records["bullets"].values():
        if not b.get("status", "").startswith("approved"):
            continue
        cl = [c.records["claims"][x] for x in b["claim_ids"]]
        if not all(x["resume_eligible"] and x["publication_status"] in RESUME_PUBLICATION_OK for x in cl):
            continue
        pid = b.get("project_id") or cl[0]["project_id"]
        p = c.records["projects"][pid]
        roles.setdefault(pid, {"title": p["name"], "org": p.get("course") or p["classification"], "dates": f"{p.get('start_date') or ''} – {p.get('end_date') or ''}",
                               "status": "VERIFIED", "source": "career KB " + c.version()})
        items[b["bullet_id"]] = {"role": pid, "status": "VERIFIED", "source": ",".join(sorted({e for x in cl for e in x["evidence_ids"]})),
                                 "tags": sorted(set(b.get("role_tags") or [])), "text": b["medium"]}
    for s in c.records["skills"].values():
        ids = [bid for bid, it in items.items() if set(c.records["bullets"][bid]["claim_ids"]) & set(s["evidence_claim_ids"])]
        if s.get("resume_eligible") and ids:
            skills[s["name"].lower()] = ["VERIFIED", ids]
    banned = [r["pattern"] for r in c.records["restrictions"].values()
              if r["kind"] == "never_claim" and r.get("pattern") and (not r.get("applies_to") or set(r["applies_to"]) &
                                                                    {"PRJ-PUBLICPROFILE", "PRJ-EMPLOYMENT", "PRJ-EDUCATION", "PRJ-COURSEWORK"})]
    gaps = sorted(s["name"].lower() for s in c.records["skills"].values() if not s.get("resume_eligible"))
    out = {"schema_version": 2, "header": {k: v for k, v in prof["header"].items() if k != "links"} | {"links": " | ".join(x["label"] for x in prof["header"]["links"])},
           "education": [{k: e[k] for k in ("school", "place", "degree", "dates")} for e in prof["education"]],
           "roles": roles, "items": items, "skills": skills, "banned_patterns": banned, "allowed_numbers": [],
           "writing_rules": ["Use only listed items; keep each item's limits; never fill a gap."], "gaps": gaps, "hard_gaps": []}
    (kb / "18_RAG_INGESTION" / "resume_ai_profile_v2.json").write_text(json.dumps(out, indent=2, ensure_ascii=False) + "\n")


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--kb", required=True)
    kb = Path(ap.parse_args(argv).kb)
    c = CareerCorpus.load(kb)
    for f in (master_profile, master_resume, unresolved, source_inventory, role_mapping, profile_v2_export):
        f(kb, c)
        print("ok", f.__name__)


if __name__ == "__main__":
    main()

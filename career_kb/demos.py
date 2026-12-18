"""Generate the demonstration resumes + per-resume evidence audits.

    python -m career_kb.demos --kb KB [--strategy semantic|hybrid]

Each demo pairs a real public job description (16_ROLE_MAPPINGS/JOB_DESCRIPTIONS) with a role template.
Nothing is submitted anywhere. Candidate-facing files (PDF/DOCX) carry no ids; *_AUDIT.json/.md carry them.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

from .adapter import CareerCorpus
from .index import open_index
from .resume import build_resume
from .retrieve import CareerRetriever

DEMOS = [
    ("LLM_ENGINEER", "JD_03_llm_engineer.json", "B_LLM_GENAI_ENGINEER"),
    ("AI_RESEARCH_ENGINEER", "JD_05_ai_research_engineer.json", "C_AI_RESEARCH_ENGINEER"),
    ("MACHINE_LEARNING_ENGINEER", "JD_02_machine_learning_engineer.json", "A_AI_ML_ENGINEER"),
    ("SOFTWARE_ENGINEER", "JD_06_software_engineer_new_grad.json", "D_SOFTWARE_ENGINEER"),
    ("MLOPS_ENGINEER", "JD_07_mlops_engineer.json", "E_MLOPS_AI_INFRA"),
]


# Phase 2: realistic early-career postings (16_ROLE_MAPPINGS/JOB_DESCRIPTIONS_V2) and negative eligibility tests.
DEMOS_V2 = [
    ("AI_ENGINEER", "JDV2_07", "A_AI_ML_ENGINEER"),
    ("ML_ENGINEER", "JDV2_04", "A_AI_ML_ENGINEER"),
    ("LLM_ENGINEER", "JDV2_08", "B_LLM_GENAI_ENGINEER"),
    ("SOFTWARE_ENGINEER", "JDV2_16", "D_SOFTWARE_ENGINEER"),
    ("MLOPS_ENGINEER", "JDV2_20", "E_MLOPS_AI_INFRA"),
    ("APPLIED_AI_ENGINEER", "JDV2_11", "B_LLM_GENAI_ENGINEER"),
    ("AI_RESEARCH_ENGINEER", "JDV2_13", "C_AI_RESEARCH_ENGINEER"),
]
NEGATIVE_V2 = [("NEG_PRINCIPAL_LLM", "JDV2_09", "B_LLM_GENAI_ENGINEER"), ("NEG_PHD_RESEARCH", "JDV2_15", "C_AI_RESEARCH_ENGINEER"),
               ("NEG_SENIOR_INFERENCE", "JDV2_24", "E_MLOPS_AI_INFRA")] + [
              (f"PHASE1_{n}", f"P1:{f}", t) for n, f, t in DEMOS]


def fit_md(name: str, a: dict) -> str:
    f = a["fit"]
    L = [f"# Job-fit decision — {name}\n", f"Job: **{a['jd']['title']}** at {a['jd']['company']} ({a['jd'].get('url')}) — not applied to.",
         f"Verdict: **{f['verdict']}** · mandatory requirements demonstrated {f['mandatory_demonstrated']}/{f['mandatory_assessed']}"
         f" ({f['mandatory_coverage']:.0%}) · resume generated: {a.get('generated')}\n", "## Hard blockers\n"]
    L += [f"- {b['kind']}: {b.get('text', '')}" for b in f["blockers"]] or ["- none"]
    L += ["\n## Stretch items (owner decides)\n"] + ([f"- {b['kind']}: {b.get('text', '')}" for b in f["stretch"]] or ["- none"])
    L += ["\n## Documents pending\n"] + ([f"- {p}" for p in f["pending_documents"]] or ["- none"])
    return "\n".join(L) + "\n"


def audit_md(name: str, a: dict) -> str:
    L = [f"# Evidence audit — {name}\n",
         f"Job: **{a['jd']['title']}** at {a['jd']['company']} ({a['jd']['url']}) — representative public posting; not applied to.",
         f"Template: `{a['template']}` · pages: {a['ats']['pages']} (budget {a['max_pages']}) · dropped for fit: {a['dropped_for_fit'] or 'none'}\n",
         "## Validation\n", f"- Issues: {a['validation']['issues'] or 'none'}",
         f"- Warnings: {a['validation'].get('warnings') or 'none'}",
         f"- Unsupported claims: {a['validation']['unsupported_claims']} · untraceable numbers: {a['validation']['untraceable_numbers']}\n",
         "## ATS / rendering checks\n"] + [f"- {k}: {v}" for k, v in a["ats"].items() if k != "fonts"] + [
         f"- embedded fonts: {', '.join(sorted({f.split('+')[-1] for f in a['ats']['fonts']}))}\n",
         "## Projects selected and why\n"] + [f"- **{p['name']}** (`{p['project_id']}`): {p['why']}" for p in a["projects"]] + [
         "\n## Bullets (text → claims → evidence)\n"]
    for b in a["bullets"]:
        L.append(f"- {b['text']}\n  - bullet `{b['bullet_id']}` · claims {', '.join(b['claim_ids'])} · evidence {', '.join(b['evidence_ids'])}"
                 f"\n  - score {b['score']} {b['features']}\n  - limitations to keep in mind: {b['required_limitations']}")
    L.append("\n## Requirement coverage\n")
    L.append("| id | requirement | mandatory | support | missing | supporting claims |\n|---|---|---|---|---|---|")
    for r in a["requirements"]:
        L.append(f"| {r['id']} | {r['text'][:110].replace('|', '/')} | {r['mandatory']} | {r['support']} | "
                 f"{', '.join(r['terms_missing'])} | {', '.join(r['claims'][:3])} |")
    uns = [r for r in a["requirements"] if r["support"] in ("not_demonstrated", "unknown", "transferable_adjacent")]
    L.append(f"\n**Not directly supported ({len(uns)}):** these were left unfilled on purpose; the resume does not claim them.\n")
    for r in uns:
        L.append(f"- [{r['support']}] {r['text'][:160]}")
    return "\n".join(L) + "\n"


def main_v2(kb: Path, strategy="semantic", out_name="DEMONSTRATION_RESUMES_V2"):
    out = kb / out_name
    corpus = CareerCorpus.load(kb)
    idx = open_index(kb, "resume", "minilm", corpus)
    r = CareerRetriever(idx, strategy=strategy, skill_channel=True)
    summary = []
    for name, ref, tpl in DEMOS_V2 + NEGATIVE_V2:
        src = (kb / "16_ROLE_MAPPINGS" / "JOB_DESCRIPTIONS" / ref[3:]) if ref.startswith("P1:") else (kb / "16_ROLE_MAPPINGS" / "JOB_DESCRIPTIONS_V2" / f"{ref}.json")
        jd = json.loads(src.read_text())
        d = out / name
        a = build_resume(kb, jd, tpl, d, retriever=r, corpus=corpus)
        stem = f"{jd['jd_id']}_{tpl}"
        (d / f"{stem}_FIT.md").write_text(fit_md(name, a))
        if a.get("generated"):
            (d / f"{stem}_AUDIT.md").write_text(fit_md(name, a) + "\n" + audit_md(name, a))
        summary.append({"demo": name, "jd": f"{jd['company']} — {jd['title']}", "verdict": a["fit"]["verdict"], "generated": a.get("generated"),
                        "blockers": [b["kind"] for b in a["fit"]["blockers"]], "mandatory_coverage": a["fit"]["mandatory_coverage"],
                        **({"pages": a["ats"]["pages"], "bullets": len(a["bullets"]), "issues": len(a["validation"]["issues"]),
                            "unsupported_claims": a["validation"]["unsupported_claims"], "untraceable_numbers": a["validation"]["untraceable_numbers"]}
                           if a.get("generated") else {})})
    idx.close()
    (out / "SUMMARY.json").write_text(json.dumps(summary, indent=2))
    print(json.dumps(summary, indent=1))


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--kb", required=True)
    ap.add_argument("--strategy", default="semantic")
    ap.add_argument("--v2", action="store_true", help="Phase 2 early-career demos + negative tests")
    ap.add_argument("--out-name", default="DEMONSTRATION_RESUMES_V2", help="output folder under the KB (new version folders keep old ones intact)")
    a = ap.parse_args(argv)
    kb = Path(a.kb)
    if a.v2:
        return main_v2(kb, a.strategy, a.out_name)
    out = kb / "DEMONSTRATION_RESUMES"
    corpus = CareerCorpus.load(kb)
    idx = open_index(kb, "resume", "minilm", corpus)
    r = CareerRetriever(idx, strategy=a.strategy, skill_channel=True)
    summary = []
    for name, jd_file, tpl in DEMOS:
        jd = json.loads((kb / "16_ROLE_MAPPINGS" / "JOB_DESCRIPTIONS" / jd_file).read_text())
        d = out / name
        audit = build_resume(kb, jd, tpl, d, retriever=r, corpus=corpus)
        (d / f"{jd['jd_id']}_{tpl}_AUDIT.md").write_text(audit_md(name, audit))
        summary.append({"demo": name, "jd": f"{jd['company']} — {jd['title']}", "pages": audit["ats"]["pages"],
                        "bullets": len(audit["bullets"]), "issues": len(audit["validation"]["issues"]),
                        "unsupported_claims": audit["validation"]["unsupported_claims"],
                        "untraceable_numbers": audit["validation"]["untraceable_numbers"],
                        "requirements": len(audit["requirements"]),
                        "supported": sum(1 for x in audit["requirements"] if x["support"].startswith("demonstrated") or x["support"] == "directly_demonstrated")})
    idx.close()
    (out / "SUMMARY.json").write_text(json.dumps(summary, indent=2))
    print(json.dumps(summary, indent=2))


if __name__ == "__main__":
    main()

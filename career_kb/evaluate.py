"""Retrieval + coverage evaluation against independently labelled requirements.

    python -m career_kb.evaluate --kb KB [--provider minilm] [--out KB/19_EVALUATION]

Graded relevance of a retrieved claim card for a requirement (labels come from labels.jsonl, written
by an independent labeler from project narratives/original sources, without access to claims):
    grade = max over labelled entries with the same project_id of
            entry.grade        if the claim's skill_ids intersect entry.skill_ids (or entry lists none)
            min(entry.grade,1) otherwise (right project, different aspect)
The relevant set for recall/nDCG is every claim in the evaluated layer with grade > 0.

Support classification is collapsed to three buckets for accuracy:
    demonstrated (directly_/demonstrated_*), partial (transferable_adjacent, theoretical_exposure), none.
"Manufactured match" = system says demonstrated while the label says none. Target: 0.
"""
from __future__ import annotations

import argparse
import json
import math
import statistics
import time
from collections import Counter
from pathlib import Path

from .adapter import CareerCorpus
from .index import open_index
from .retrieve import CareerRetriever, assemble_context

BUCKET = {"directly_demonstrated": "demonstrated", "demonstrated_academic": "demonstrated",
          "demonstrated_independent": "demonstrated", "demonstrated_professional": "demonstrated",
          "transferable_adjacent": "partial", "theoretical_exposure": "partial", "not_demonstrated": "none",
          "unknown": "none"}
CONFIGS = {"v1:semantic+skill": ("semantic", True, "v1"), "v2:semantic": ("semantic", False, "v2"),
           "v2:semantic+skill": ("semantic", True, "v2"), "v2:hybrid+skill": ("hybrid", True, "v2")}


def grade(meta: dict, label: dict) -> int:
    g = 0
    for e in label.get("relevant") or []:
        if e.get("project_id") != meta.get("project_id"):
            continue
        sk = set(e.get("skill_ids") or [])
        g = max(g, e["grade"] if (not sk or sk & set(meta.get("skill_ids") or [])) else min(e["grade"], 1))
    return g


def dcg(gains):
    return sum((2 ** g - 1) / math.log2(i + 2) for i, g in enumerate(gains))


def evaluate(kb: Path, provider="minilm", layer="resume", k_list=(1, 3, 5, 10), labels_path=None, configs=CONFIGS) -> dict:
    labels = [json.loads(l) for l in (labels_path or kb / "19_EVALUATION" / "RAG_EVALUATION_DATASET" / "labels.jsonl").read_text().splitlines() if l.strip()]
    corpus = CareerCorpus.load(kb)
    idx = open_index(kb, layer, provider, corpus)
    claim_cards = {cid: m for cid, m in idx.meta_of_card.items() if m.get("kb_record_type") == "claim"}
    report = {"layer": layer, "provider": provider, "n_labels": len(labels), "index": idx.manifest, "configs": {}}
    for name, (strategy, skill, rules) in configs.items():
        r = CareerRetriever(idx, strategy=strategy, skill_channel=skill, rules=rules)
        per, lat, conf, manufactured = [], [], Counter(), []
        for lab in labels:
            t0 = time.perf_counter()
            hits = r.search(lab["text"], top_k=max(k_list))
            lat.append(1000 * (time.perf_counter() - t0))
            gains = [grade(h.meta, lab) for h in hits]
            rel_all = sorted((grade(m, lab) for m in claim_cards.values()), reverse=True)
            n_rel = sum(1 for g in rel_all if g > 0)
            row = {"req_id": lab["req_id"], "n_relevant": n_rel}
            if n_rel:
                for k in k_list:
                    row[f"P@{k}"] = sum(1 for g in gains[:k] if g > 0) / k
                    row[f"R@{k}"] = sum(1 for g in gains[:k] if g > 0) / n_rel
                    ideal = dcg(rel_all[:k])
                    row[f"nDCG@{k}"] = dcg(gains[:k]) / ideal if ideal else 0.0
                first = next((i for i, g in enumerate(gains, 1) if g > 0), None)
                row["RR"] = 1 / first if first else 0.0
            cls = r.classify(lab["text"], hits[:5])
            sys_b, gold_b = BUCKET[cls["support"]], BUCKET.get(lab["support"], "none")
            conf[(gold_b, sys_b)] += 1
            row.update(system_support=cls["support"], gold_support=lab["support"], terms_missing=cls["terms_missing"])
            if gold_b == "none" and sys_b == "demonstrated":
                manufactured.append({"req_id": lab["req_id"], "text": lab["text"], "hits": [h.card_id for h in hits[:3]]})
            # ownership/eligibility audit of top-5 (filters should guarantee these)
            row["top5_ineligible"] = sum(1 for h in hits[:5] if not h.meta.get("resume_eligible"))
            row["top5_teammate_or_course"] = sum(1 for h in hits[:5] if h.meta.get("contribution_type") in ("teammate_owned", "course_provided", "third_party"))
            per.append(row)
        for p in per:
            p["split"] = split_of(p["req_id"])
        split_metrics = {}
        for sp in ("calib", "test"):
            rr = [p for p in per if p["n_relevant"] and p["split"] == sp]
            split_metrics[sp] = {m: round(statistics.mean(p[m] for p in rr), 4) for m in ("P@5", "nDCG@5", "nDCG@10", "RR")}
        rel_rows = [p for p in per if p["n_relevant"]]
        agg = {m: round(statistics.mean(p[m] for p in rel_rows), 4) for m in
               [f"{x}@{k}" for x in ("P", "R", "nDCG") for k in k_list] + ["RR"]} if rel_rows else {}
        total = sum(conf.values())
        acc = sum(v for (g, s), v in conf.items() if g == s) / total
        none_total = sum(v for (g, _), v in conf.items() if g == "none")
        report["configs"][name] = {
            "retrieval": {**agg, "MRR": agg.get("RR"), "n_with_relevant": len(rel_rows)},
            "retrieval_by_split": split_metrics,
            "support_accuracy_3way": round(acc, 4),
            "confusion": {f"{g}->{s}": v for (g, s), v in sorted(conf.items())},
            "manufactured_match_count": len(manufactured), "manufactured_match_rate_on_unsupported": round(len(manufactured) / none_total, 4) if none_total else None,
            "manufactured_examples": manufactured[:15],
            "top5_ineligible_total": sum(p["top5_ineligible"] for p in per),
            "top5_teammate_or_course_total": sum(p["top5_teammate_or_course"] for p in per),
            "latency_ms": {"median": round(statistics.median(lat), 1), "p95": round(sorted(lat)[int(0.95 * len(lat)) - 1], 1)},
            "per_requirement": per}
    # context packages per JD with the default configuration
    r = CareerRetriever(idx, strategy="semantic", skill_channel=True)
    jds = sorted((kb / "_staging" / "RES" / "JOB_DESCRIPTIONS").glob("JD_*.json"))
    ctx = []
    for f in jds:
        jd = json.loads(f.read_text())
        t0 = time.perf_counter()
        pkg = assemble_context(r, jd)
        ctx.append({"jd_id": jd["jd_id"], "claims": len(pkg["claims"]), "context_tokens_est": pkg["context_tokens_est"],
                    "unsupported_requirements": len(pkg["unsupported_requirements"]),
                    "requirements": len(pkg["requirements"]), "seconds": round(time.perf_counter() - t0, 2)})
    full_tokens = sum(len(json.dumps(c, ensure_ascii=False)) for c in corpus.records["claims"].values()) // 4
    report["context_packages"] = {"per_jd": ctx, "full_claim_corpus_tokens_est": full_tokens,
                                  "median_package_tokens_est": statistics.median(c["context_tokens_est"] for c in ctx) if ctx else None}
    report["dedup"] = {"chunks": idx.manifest["chunks"], "cards": idx.manifest["cards"]}
    idx.close()
    return report


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--kb", required=True)
    ap.add_argument("--provider", default="minilm")
    ap.add_argument("--layer", default="resume")
    a = ap.parse_args(argv)
    kb = Path(a.kb)
    rep = evaluate(kb, a.provider, a.layer)
    out = kb / "19_EVALUATION" / f"retrieval_eval_{a.layer}_{a.provider}.json"
    out.write_text(json.dumps(rep, indent=2, ensure_ascii=False))
    for n, c in rep["configs"].items():
        print(n, json.dumps({k: c[k] for k in ("retrieval", "support_accuracy_3way", "manufactured_match_count",
                                               "manufactured_match_rate_on_unsupported", "latency_ms", "top5_ineligible_total")}))
    print(json.dumps(rep["context_packages"]["per_jd"][:3]), rep["context_packages"]["median_package_tokens_est"])



def split_of(req_id: str) -> str:
    """Calibration: JD_01-06, ADV-1..15, POS-1..5. Test: everything else (never used for tuning)."""
    if req_id.startswith("JD_"):
        return "calib" if int(req_id[3:5]) <= 6 else "test"
    kind, n = req_id.split("-")[:2]
    return "calib" if int(n) <= (15 if kind == "ADV" else 5) else "test"


def calibrate(kb: Path, provider="minilm", grid=(0.25, 0.30, 0.35, 0.40, 0.45, 0.50, 0.55, 0.60)) -> dict:
    labels = [json.loads(l) for l in (kb / "19_EVALUATION" / "RAG_EVALUATION_DATASET" / "labels.jsonl").read_text().splitlines() if l.strip()]
    corpus = CareerCorpus.load(kb)
    idx = open_index(kb, "resume", provider, corpus)
    res = {}
    for name, (strategy, skill, rules) in CONFIGS.items():
        r = CareerRetriever(idx, strategy=strategy, skill_channel=skill, rules=rules)
        cached = [(lab, r.search(lab["text"], top_k=10)) for lab in labels]
        res[name] = {}
        for tau in grid:
            out = {}
            for sp in ("calib", "test"):
                conf, man = Counter(), 0
                for lab, hits in cached:
                    if split_of(lab["req_id"]) != sp:
                        continue
                    s = BUCKET[r.classify(lab["text"], hits[:5], tau)["support"]]
                    g = BUCKET.get(lab["support"], "none")
                    conf[(g, s)] += 1
                    man += g == "none" and s == "demonstrated"
                n = sum(conf.values())
                out[sp] = {"acc": round(sum(v for (g, s), v in conf.items() if g == s) / n, 4), "manufactured": man, "n": n,
                           "over_claim_partial_to_demonstrated": conf[("partial", "demonstrated")],
                           "under_claim_demonstrated_to_none": conf[("demonstrated", "none")]}
            res[name][tau] = out
    idx.close()
    best = max(((n, t) for n in res for t in res[n] if res[n][t]["calib"]["manufactured"] == 0),
               key=lambda x: (res[x[0]][x[1]]["calib"]["acc"], -x[1]))
    return {"grid": res, "selected": {"config": best[0], "min_score": best[1], "calib": res[best[0]][best[1]]["calib"],
                                      "test": res[best[0]][best[1]]["test"]}}


if __name__ == "__main__":
    main()

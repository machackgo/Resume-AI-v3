"""Phase 2 evaluation: held-out labels, two-rater agreement, binary + 3-way metrics, JD fit gate.

    python -m career_kb.eval_v2 --kb KB --labels FILE [--labels-b FILE] [--verdicts FILE ...] --out FILE [--rules v1|v2]

Binary task: supported (any demonstrated_* / directly_demonstrated) vs not. "Manufactured" = system demonstrated, gold none.
With two raters the primary gold is the consensus subset (raters agree on the 3-way bucket); both single-rater scores
are also reported. Nothing here tunes anything.
"""
from __future__ import annotations

import argparse
import json
import statistics
import time
from collections import Counter
from pathlib import Path

from .adapter import CareerCorpus
from .evaluate import BUCKET, dcg, grade
from .index import open_index
from .retrieve import CareerRetriever

B3 = ("demonstrated", "partial", "none")


def kappa(pairs, cats):
    n = len(pairs)
    if not n:
        return None
    po = sum(a == b for a, b in pairs) / n
    pa, pb = Counter(a for a, _ in pairs), Counter(b for _, b in pairs)
    pe = sum(pa[c] * pb[c] for c in cats) / (n * n)
    return round((po - pe) / (1 - pe), 4) if pe < 1 else None


def metrics(rows, gold_key):
    conf = Counter((r[gold_key], r["sys"]) for r in rows)
    n = sum(conf.values())
    out = {"n": n, "acc_3way": round(sum(v for (g, s), v in conf.items() if g == s) / n, 4) if n else None,
           "confusion": {f"{g}->{s}": v for (g, s), v in sorted(conf.items())}}
    tp = sum(v for (g, s), v in conf.items() if g == "demonstrated" and s == "demonstrated")
    fp = sum(v for (g, s), v in conf.items() if g != "demonstrated" and s == "demonstrated")
    fn = sum(v for (g, s), v in conf.items() if g == "demonstrated" and s != "demonstrated")
    tn = n - tp - fp - fn
    p, r = (tp / (tp + fp) if tp + fp else 0.0), (tp / (tp + fn) if tp + fn else 0.0)
    out["binary"] = {"accuracy": round((tp + tn) / n, 4) if n else None, "precision": round(p, 4), "recall": round(r, 4),
                     "f1": round(2 * p * r / (p + r), 4) if p + r else 0.0, "fpr": round(fp / (fp + tn), 4) if fp + tn else None,
                     "fnr": round(fn / (fn + tp), 4) if fn + tp else None, "tp": tp, "fp": fp, "fn": fn, "tn": tn}
    per = {}
    for c in B3:
        tpc = conf[(c, c)]
        pc = sum(v for (g, s), v in conf.items() if s == c)
        gc = sum(v for (g, s), v in conf.items() if g == c)
        pr, rc = (tpc / pc if pc else 0.0), (tpc / gc if gc else 0.0)
        per[c] = {"precision": round(pr, 4), "recall": round(rc, 4), "f1": round(2 * pr * rc / (pr + rc), 4) if pr + rc else 0.0, "support": gc}
    out["per_class"] = per
    out["manufactured"] = conf[("none", "demonstrated")]
    out["overclaim_partial_to_demonstrated"] = conf[("partial", "demonstrated")]
    return out


def run(kb: Path, labels_a: Path, labels_b: Path | None, rules: str = "v2", strategy: str = "semantic") -> dict:
    A = [json.loads(l) for l in labels_a.read_text().splitlines() if l.strip()]
    Bm = {json.loads(l)["req_id"]: json.loads(l) for l in labels_b.read_text().splitlines() if l.strip()} if labels_b else {}
    corpus = CareerCorpus.load(kb)
    idx = open_index(kb, "resume", "minilm", corpus)
    r = CareerRetriever(idx, strategy=strategy, skill_channel=True, rules=rules)
    claim_cards = {cid: m for cid, m in idx.meta_of_card.items() if m.get("kb_record_type") == "claim"}
    rows, lat, ret = [], [], []
    for lab in A:
        t0 = time.perf_counter()
        hits = r.search(lab["text"], top_k=10)
        c = r.classify(lab["text"], hits[:5])
        lat.append(1000 * (time.perf_counter() - t0))
        row = {"req_id": lab["req_id"], "mandatory": lab.get("mandatory", True), "sys": BUCKET[c["support"]], "sys_support": c["support"],
               "reason": c["reason"], "a": BUCKET.get(lab["support"], "none"),
               "supporting": c["supporting_claim_ids"],
               "supporting_ineligible_or_teammate": sum(1 for h in hits if h.card_id in c["supporting_claim_ids"] and (
                   not h.meta.get("resume_eligible") or h.meta.get("contribution_type") in ("teammate_owned", "course_provided", "third_party")))}
        if lab["req_id"] in Bm:
            row["b"] = BUCKET.get(Bm[lab["req_id"]]["support"], "none")
            row["consensus"] = row["a"] if row["a"] == row["b"] else None
        gains = [grade(h.meta, lab) for h in hits]
        rel_all = sorted((grade(m, lab) for m in claim_cards.values()), reverse=True)
        n_rel = sum(1 for g in rel_all if g > 0)
        if n_rel:
            ideal = dcg(rel_all[:5])
            first = next((i for i, g in enumerate(gains, 1) if g > 0), None)
            ret.append({"P@5": sum(1 for g in gains[:5] if g > 0) / 5, "R@5": sum(1 for g in gains[:5] if g > 0) / n_rel,
                        "nDCG@5": dcg(gains[:5]) / ideal if ideal else 0.0, "RR": 1 / first if first else 0.0})
            if row["sys"] == "demonstrated":
                row["supporting_relevant_rate"] = round(sum(1 for h in hits if h.card_id in c["supporting_claim_ids"] and grade(h.meta, lab) > 0)
                                                        / max(1, len([h for h in hits if h.card_id in c["supporting_claim_ids"]])), 3)
        rows.append(row)
    idx.close()
    rep = {"rules": rules, "strategy": strategy, "n": len(rows), "vs_rater_a": metrics(rows, "a")}
    if Bm:
        rb = [x for x in rows if "b" in x]
        rep["vs_rater_b"] = metrics(rb, "b")
        cons = [x for x in rb if x["consensus"]]
        rep["vs_consensus"] = metrics(cons, "consensus")
        rep["inter_rater"] = {"n": len(rb), "agreement_3way": round(sum(x["a"] == x["b"] for x in rb) / len(rb), 4),
                              "kappa_3way": kappa([(x["a"], x["b"]) for x in rb], B3),
                              "agreement_binary": round(sum((x["a"] == "demonstrated") == (x["b"] == "demonstrated") for x in rb) / len(rb), 4),
                              "kappa_binary": kappa([(x["a"] == "demonstrated", x["b"] == "demonstrated") for x in rb], (True, False))}
        rep["vs_consensus_mandatory_only"] = metrics([x for x in cons if x["mandatory"]], "consensus")
    rep["retrieval"] = {k: round(statistics.mean(x[k] for x in ret), 4) for k in ("P@5", "R@5", "nDCG@5", "RR")} if ret else {}
    sr = [x["supporting_relevant_rate"] for x in rows if "supporting_relevant_rate" in x]
    rep["evidence_retrieval_accuracy"] = {"mean_share_of_supporting_claims_graded_relevant": round(statistics.mean(sr), 4) if sr else None,
                                          "n": len(sr)}
    rep["ownership"] = {"supporting_claims_ineligible_or_teammate_or_course": sum(x["supporting_ineligible_or_teammate"] for x in rows)}
    rep["latency_ms"] = {"median": round(statistics.median(lat), 1), "p95": round(sorted(lat)[int(0.95 * len(lat)) - 1], 1)}
    rep["rows"] = rows
    return rep


def fit_eval(kb: Path, jd_dir: Path, verdict_files: list[Path], jd_ids: list[str], rules="v2") -> dict:
    from .resume import fit_assessment, load_profile
    corpus = CareerCorpus.load(kb)
    idx = open_index(kb, "resume", "minilm", corpus)
    r = CareerRetriever(idx, rules=rules)
    profile = load_profile(kb)
    V = [json.loads(f.read_text()) for f in verdict_files]
    out = []
    for j in jd_ids:
        jd = json.loads((jd_dir / f"{j}.json").read_text())
        reqs = [{"id": f"{j}-M{i}", "text": t, "mandatory": True} for i, t in enumerate(jd["mandatory"], 1)] + \
               [{"id": f"{j}-P{i}", "text": t, "mandatory": False} for i, t in enumerate(jd.get("preferred") or [], 1)]
        fit = fit_assessment(r.coverage(reqs, per_req=6), jd, profile)
        gold = [v.get(j, {}).get("verdict") for v in V]
        out.append({"jd_id": j, "title": jd["title"], "company": jd["company"], "seniority": jd["seniority"], "system": fit["verdict"],
                    "raters": gold, "blockers": [b["kind"] for b in fit["blockers"]], "mandatory_coverage": fit["mandatory_coverage"]})
    idx.close()
    sys_rej = lambda x: x["system"] == "not_eligible"
    gold_rej = lambda x: all(g == "not_eligible" for g in x["raters"] if g)
    return {"per_jd": out,
            "rejected_correctly": sum(1 for x in out if sys_rej(x) and gold_rej(x)),
            "missed_rejections": [x["jd_id"] for x in out if not sys_rej(x) and gold_rej(x)],
            "false_rejections": [x["jd_id"] for x in out if sys_rej(x) and not any(g == "not_eligible" for g in x["raters"])]}


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--kb", required=True)
    ap.add_argument("--labels", required=True)
    ap.add_argument("--labels-b")
    ap.add_argument("--rules", default="v2")
    ap.add_argument("--strategy", default="semantic")
    ap.add_argument("--out", required=True)
    a = ap.parse_args(argv)
    rep = run(Path(a.kb), Path(a.labels), Path(a.labels_b) if a.labels_b else None, a.rules, a.strategy)
    Path(a.out).write_text(json.dumps(rep, indent=1))
    print(json.dumps({k: v for k, v in rep.items() if k != "rows"}, indent=1)[:6000])


if __name__ == "__main__":
    main()

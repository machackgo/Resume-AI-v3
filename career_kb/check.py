"""Validate a directory of KB JSONL files: schema, unique ids, referential integrity, safety rules.

    python -m career_kb.check DIR [DIR ...]      # exit 1 on any error

Several directories are validated as one corpus (used for staging shards + canonical KB).
"""
from __future__ import annotations

import json
import re
import sys
from collections import Counter, defaultdict
from pathlib import Path

from .schema import ID_PATTERNS, validate

FILES = {
    "evidence.jsonl": "evidence", "projects.jsonl": "project", "components.jsonl": "component",
    "claims.jsonl": "claim", "experiments.jsonl": "experiment", "challenges.jsonl": "challenge",
    "decisions.jsonl": "decision", "models.jsonl": "model_artifact", "contributions.jsonl": "contribution",
    "bullets.jsonl": "bullet", "interview.jsonl": "interview", "restrictions.jsonl": "restriction",
    "conflicts.jsonl": "conflict", "skills.jsonl": "skill",
}
ID_FIELD = {k: ("evidence_id" if k == "evidence" else f"{k}_id") for k in set(FILES.values())}
NUM_RE = re.compile(r"(?<![\w.])\d[\d,]*(?:\.\d+)?%?")


def load(dirs: list[Path]) -> tuple[dict[str, list[tuple[Path, int, dict]]], list[str]]:
    recs: dict[str, list] = defaultdict(list)
    errs = []
    for d in dirs:
        for path in sorted(d.rglob("*.jsonl")):
            kind = FILES.get(path.name)
            if kind is None:
                continue
            for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
                if not line.strip():
                    continue
                try:
                    rec = json.loads(line)
                except json.JSONDecodeError as e:
                    errs.append(f"{path}:{n}: invalid JSON: {e}")
                    continue
                recs[kind].append((path, n, rec))
    return recs, errs


BULLET_VARIANTS = ("short", "medium", "ai", "swe", "mlops", "research", "detailed")
# required_limitations trigger -> text that must appear in any number-bearing variant
CONTEXT_RULES = {
    "synthetic": (r"\bsynthetic\b", r"synthetic"),
    "course-curated": (r"course[- ]curated", r"course[- ]curated"),
    "exploratory": (r"\bexploratory\b", r"exploratory"),
    "paper-trading": (r"paper[- ]trading|PAPER account|paper account", r"paper"),
    "single-run": (r"single (model and )?run|\bone run\b|\bsingle run\b", r"\bone run\b|single run|single-run"),
    "simulation": (r"simulation only", r"simulat"),
    "no-llm-inside": (r"no LLM inside", r"no LLM"),
}


def check(dirs: list[Path]) -> tuple[list[str], list[str], Counter]:
    recs, errs = load(dirs)
    warns: list[str] = []
    ids: dict[str, set] = defaultdict(set)
    counts: Counter = Counter()
    for kind, rows in recs.items():
        for path, n, rec in rows:
            counts[kind] += 1
            for e in validate(kind, rec):
                errs.append(f"{path}:{n}: {kind}: {e}")
            rid = rec.get(ID_FIELD[kind])
            if rid in ids[kind]:
                errs.append(f"{path}:{n}: duplicate {kind} id {rid}")
            ids[kind].add(rid)
    # referential integrity
    ref_fields = {"evidence_ids": "evidence", "date_evidence_ids": "evidence", "claim_ids": "claim",
                  "related_claim_ids": "claim", "evidence_claim_ids": "claim", "component_ids": "component",
                  "project_ids": "project", "skill_ids": "skill"}
    for kind, rows in recs.items():
        for path, n, rec in rows:
            for f, target in ref_fields.items():
                for x in rec.get(f) or []:
                    if target in ("skill",):
                        if "skill" in ids and x not in ids["skill"]:
                            warns.append(f"{path}:{n}: unknown skill {x}")
                    elif x not in ids[target]:
                        errs.append(f"{path}:{n}: {f} -> unknown {target} {x}")
            pid = rec.get("project_id")
            if pid and kind != "project" and pid not in ids["project"]:
                errs.append(f"{path}:{n}: unknown project {pid}")
    # safety rules on claims
    for path, n, c in recs.get("claim", []):
        cid = c.get("claim_id")
        if c.get("resume_eligible"):
            if not c.get("evidence_ids"):
                errs.append(f"{cid}: resume_eligible without evidence")
            if c.get("verification_status") in ("unverified", "inferred", "conflicting", "superseded"):
                errs.append(f"{cid}: resume_eligible but verification_status={c['verification_status']}")
            if c.get("claim_category") in ("planned", "superseded", "restricted", "unverified"):
                errs.append(f"{cid}: resume_eligible but category={c['claim_category']}")
            if c.get("publication_status") == "restricted_no_use":
                errs.append(f"{cid}: resume_eligible but restricted_no_use")
            if c.get("contribution_type") in ("teammate_owned", "course_provided", "third_party", "planned"):
                errs.append(f"{cid}: resume_eligible but contribution_type={c['contribution_type']}")
        if c.get("metric_value") not in (None, "", "unknown") and not c.get("evaluation_conditions"):
            errs.append(f"{cid}: metric without evaluation_conditions")
    # bullets: numbers must be traceable to linked claims
    claims = {c["claim_id"]: c for _, _, c in recs.get("claim", []) if "claim_id" in c}
    for path, n, b in recs.get("bullet", []):
        linked = [claims[x] for x in b.get("claim_ids", []) if x in claims]
        hay = " ".join(json.dumps(c, ensure_ascii=False) for c in linked)
        for field in BULLET_VARIANTS:
            for num in NUM_RE.findall(b.get(field) or ""):
                core = num.rstrip("%").replace(",", "")
                if core not in hay.replace(",", "") and len(core) > 1:
                    warns.append(f"{b.get('bullet_id')}: number {num} in {field} not found in linked claims")
        if b.get("status") in ("approved", "approved_with_context"):
            # Every variant that prints a number must carry the conditions its required_limitations name
            # (a template may print any variant; V3 pilot finding 2026-12-13). Exempt with "[context-exempt:<key>]" in notes.
            lim, notes = b.get("required_limitations") or "", b.get("notes") or ""
            for key, (trigger, marker) in CONTEXT_RULES.items():
                if not re.search(trigger, lim, re.I) or f"[context-exempt:{key}]" in notes:
                    continue
                for field in BULLET_VARIANTS:
                    t = b.get(field) or ""
                    if re.search(r"\d", t) and not re.search(marker, t, re.I):
                        errs.append(f"{b.get('bullet_id')}: variant '{field}' prints numbers without required context '{key}'")
            for c in linked:
                if not c.get("resume_eligible"):
                    errs.append(f"{b.get('bullet_id')}: approved bullet links non-eligible claim {c['claim_id']}")
    return errs, warns, counts


def main(argv: list[str]) -> int:
    dirs = [Path(a) for a in argv]
    errs, warns, counts = check(dirs)
    for w in warns[:200]:
        print("WARN", w)
    for e in errs[:400]:
        print("ERROR", e)
    print("counts", dict(sorted(counts.items())))
    print(f"{len(errs)} errors, {len(warns)} warnings")
    return 1 if errs else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

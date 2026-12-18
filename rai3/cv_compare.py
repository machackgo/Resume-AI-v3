"""Blind old-versus-new resume comparison (owner 2026-12-16, policy V2 validation).

The reviewer gets two resumes labelled A and B in a random order (the order and seed are recorded) plus the job posting,
and is NOT told which is new or which is expected to be better. It rates each on the same criteria and names a preference
per criterion. Results are AI-reviewer judgements only, never evidence of employer acceptance.
"""
from __future__ import annotations

import json
import random
from pathlib import Path

from . import config, db, llm, stages

CRITERIA = ["technical_depth", "job_relevance", "contribution_clarity", "information_hierarchy", "achievement_quality",
            "readability", "formatting_consistency", "attribution_accuracy", "unnecessary_wording", "project_selection"]
RATING = {"type": "string", "enum": ["strong", "adequate", "weak"]}
SCHEMA = {"type": "object", "additionalProperties": False, "required": ["ratings_A", "ratings_B", "preference", "notes"],
          "properties": {
              "ratings_A": {"type": "object", "additionalProperties": False, "required": CRITERIA, "properties": {k: RATING for k in CRITERIA}},
              "ratings_B": {"type": "object", "additionalProperties": False, "required": CRITERIA, "properties": {k: RATING for k in CRITERIA}},
              "preference": {"type": "object", "additionalProperties": False, "required": CRITERIA + ["overall"],
                             "properties": {k: {"type": "string", "enum": ["A", "B", "tie"]} for k in CRITERIA + ["overall"]}},
              "notes": {"type": "object", "additionalProperties": False, "required": ["A_weaknesses", "B_weaknesses", "factual_concerns"],
                        "properties": {"A_weaknesses": {"type": "array", "items": {"type": "string"}},
                                       "B_weaknesses": {"type": "array", "items": {"type": "string"}},
                                       "factual_concerns": {"type": "array", "items": {"type": "string"}}}}}}


def prompt(posting: dict, jd_text: str, a: str, b: str) -> str:
    return f"""You are a technical hiring manager and an experienced technical recruiter reviewing two candidate resumes,
labelled A and B, written for the same person and the same job: {posting['company']} — {posting['title']}.
{llm.GUARD}
Rate each resume independently on every criterion (strong / adequate / weak), then state which one you prefer per
criterion and overall (or tie). Criteria: technical_depth (algorithms, architecture, pipelines, engineering decisions
explained), job_relevance, contribution_clarity (what the candidate personally did), information_hierarchy, achievement_quality,
readability, formatting_consistency, attribution_accuracy (team work as team work, no overstated authorship),
unnecessary_wording (internal/audit/disclaimer text; weak = a lot of it), project_selection (strongest relevant work for
THIS role). List concrete weaknesses of each, and any statement you find factually doubtful or internally inconsistent.
Judge only what is on the page; do not guess which one is newer. Do not give ATS scores or hiring probabilities.
{llm.untrusted('job_posting', jd_text, 6000)}
<resume_A>{a[:9000]}</resume_A>
<resume_B>{b[:9000]}</resume_B>"""


def resume_text(p: dict, v: int) -> str:
    d = stages.pkg_dir(p, v) / "resume"
    t = sorted(d.glob(f"{p['posting_id']}_*.txt"))
    return t[0].read_text() if t else ""


def compare(con, pid: str, old_v: int, new_v: int, worker_id="system-cv-compare", runner=None) -> dict:
    p = stages.posting(con, pid)
    old, new = resume_text(p, old_v), resume_text(p, new_v)
    if not old or not new:
        raise ValueError(f"{pid}: resume text missing (v{old_v}: {bool(old)}, v{new_v}: {bool(new)})")
    seed = random.SystemRandom().randrange(1 << 30)
    new_is_a = random.Random(seed).random() < 0.5
    a, b = (new, old) if new_is_a else (old, new)
    out = llm.run(con, prompt(p, stages.jd_text(con, pid), a, b), SCHEMA, worker_id=worker_id, country=p["country_code"],
                  task_kind="cv_compare", posting_id=pid, runner=runner)
    lab = {"A": "new" if new_is_a else "old", "B": "old" if new_is_a else "new", "tie": "tie"}
    res = {"posting_id": pid, "company": p["company"], "title": p["title"], "old_version": old_v, "new_version": new_v,
           "seed": seed, "new_was": "A" if new_is_a else "B", "raw": out,
           "preference_unblinded": {k: lab[v] for k, v in out["preference"].items()},
           "ratings_new": out["ratings_A"] if new_is_a else out["ratings_B"],
           "ratings_old": out["ratings_B"] if new_is_a else out["ratings_A"],
           "weaknesses_new": out["notes"]["A_weaknesses" if new_is_a else "B_weaknesses"],
           "weaknesses_old": out["notes"]["B_weaknesses" if new_is_a else "A_weaknesses"],
           "factual_concerns": out["notes"]["factual_concerns"], "at": db.now(),
           "caveat": "AI-reviewer judgement under blinding; not evidence of employer acceptance"}
    (stages.pkg_dir(p, new_v) / "BLIND_COMPARISON.json").write_text(json.dumps(res, indent=1, ensure_ascii=False))
    return res

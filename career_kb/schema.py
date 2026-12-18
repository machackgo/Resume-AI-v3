"""Career Intelligence KB record schemas (schema version 1).

The schemas are JSON Schema (draft 2020-12) documents built from Python so that the
controlled vocabularies live in one place. `python -m career_kb.schema --write DIR`
emits one <record_type>.schema.json per record type. Validation uses `jsonschema`
when it is installed and otherwise falls back to the small stdlib checker below
(required fields, enum membership, id patterns, types), so the curated Resume AI
package keeps no hard dependency.

Design rules (see docs/CAREER_KB.md):
* every record has a stable, human-readable id with a type prefix;
* exact numbers live in typed fields (metric_value, denominator), never only in prose;
* unknown information is the literal string "unknown" or null, never invented;
* conflicting records are kept and linked (supersedes / conflicts_with), never overwritten.
"""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path

SCHEMA_VERSION = 1
UNKNOWN = "unknown"

# ---------------------------------------------------------------- vocabularies
ENUMS: dict[str, list[str]] = {
    "evidence_category": [
        "direct_implementation", "raw_experimental_result", "ci_test_execution",
        "official_academic_record", "deployment_verification", "model_artifact_metadata",
        "git_history", "research_documentation", "self_reported", "inferred_unresolved"],
    "source_type": [
        "git_repository", "source_file", "notebook", "config", "result_file", "log",
        "report_markdown", "pdf", "docx", "pptx", "web_page", "github_api", "huggingface_api",
        "ci_run", "deployment_check", "email_record", "owner_statement", "prior_kb", "other"],
    "evidence_status": ["inspected", "inspected_partial", "referenced_not_inspected", "inaccessible"],
    "access": ["public", "private_local", "private_remote", "restricted"],
    "verification_status": [
        "verified", "verified_context_dependent", "owner_reported", "unverified",
        "inferred", "conflicting", "superseded"],
    "claim_category": [
        "verified_resume_eligible", "verified_context_dependent", "team_achievement",
        "coursework_exposure", "ai_assisted_contribution", "owner_reported", "unverified",
        "experimental", "planned", "superseded", "restricted"],
    "contribution_type": [
        "individual_implementation", "led_or_supervised", "ai_assisted_under_direction",
        "team_implementation", "teammate_owned", "course_provided", "third_party",
        "planned", "unfinished", "unknown"],
    "evidence_strength": ["strong", "moderate", "weak", "none"],
    "publication_status": [
        "public", "public_with_conditions", "private_ok_for_resume",
        "restricted_no_public", "restricted_no_use"],
    "project_classification": [
        "academic_course", "academic_research", "independent", "professional_employment",
        "internship", "hackathon", "undergraduate"],
    "development_status": [
        "completed", "deployed_live", "archived", "paused", "in_progress", "planned", "abandoned", "unknown"],
    "proficiency": [
        "production_or_deployed", "project_implementation", "academic_implementation",
        "coursework_exposure", "theoretical_only", "not_demonstrated"],
    "requirement_support": [
        "directly_demonstrated", "demonstrated_academic", "demonstrated_independent",
        "demonstrated_professional", "transferable_adjacent", "theoretical_exposure",
        "not_demonstrated", "unknown"],
    "restriction_kind": [
        "never_claim", "context_required", "metric_condition_required", "team_attribution_required",
        "publication_restricted", "owner_approval_required", "wording_rule"],
    "evaluation_kind": [
        "held_out", "dev_only", "exploratory", "synthetic", "smoke", "production_check",
        "ci", "simulation", "bench_test", "real_world", "backtest", "paper_trading", "unknown"],
}

ID_PATTERNS = {
    "evidence": r"^EV-[A-Z0-9]+-\d{3,4}$",
    "project": r"^PRJ-[A-Z0-9]+$",
    "component": r"^CMP-[A-Z0-9]+-\d{2,3}$",
    "claim": r"^CLM-[A-Z0-9]+-\d{3,4}$",
    "experiment": r"^EXP-[A-Z0-9]+-\d{3}$",
    "challenge": r"^CHL-[A-Z0-9]+-\d{2,3}$",
    "decision": r"^ADR-[A-Z0-9]+-\d{2,3}$",
    "model_artifact": r"^MOD-[A-Z0-9]+-\d{2,3}$",
    "contribution": r"^CON-[A-Z0-9]+-\d{2,3}$",
    "bullet": r"^BUL-[A-Z0-9]+-\d{3}$",
    "interview": r"^INT-[A-Z0-9]+-\d{2,3}$",
    "restriction": r"^RST-[A-Z0-9]+-\d{2,3}$",
    "conflict": r"^CNF-[A-Z0-9]+-\d{2,3}$",
    "skill": r"^SKL-[a-z0-9][a-z0-9-]*$",
    "education": r"^EDU-[A-Z0-9]+$",
    "employment": r"^EMP-[A-Z0-9]+$",
    "role": r"^ROLE-[A-Z0-9-]+$",
    "requirement": r"^REQ-[A-Z0-9-]+$",
}

S = {"type": "string"}
SN = {"type": ["string", "null"]}
NUM = {"type": ["number", "null"]}
SLIST = {"type": "array", "items": {"type": "string"}}


def ref_list(kind: str) -> dict:
    return {"type": "array", "items": {"type": "string", "pattern": ID_PATTERNS[kind]}}


def enum(name: str, nullable: bool = False) -> dict:
    return {"enum": ENUMS[name] + ([None] if nullable else [])}


def obj(kind: str, required: list[str], props: dict, title: str) -> dict:
    props = {f"{kind}_id" if kind not in ("evidence",) else "evidence_id":
             {"type": "string", "pattern": ID_PATTERNS[kind]}, **props,
             "schema_version": {"const": SCHEMA_VERSION}, "notes": SN}
    return {"$schema": "https://json-schema.org/draft/2020-12/schema", "title": title,
            "type": "object", "required": ["schema_version", *required], "properties": props,
            "additionalProperties": False}


METRIC = {"type": "object", "required": ["metric_name", "metric_value", "evaluation_conditions"],
          "properties": {"metric_name": S, "metric_value": {"type": ["number", "string"]}, "metric_unit": SN,
                         "denominator": {"type": ["number", "string", "null"]}, "baseline": SN,
                         "split": SN, "evaluation_kind": enum("evaluation_kind", True),
                         "evaluation_conditions": S, "evidence_ids": ref_list("evidence")},
          "additionalProperties": False}

SCHEMAS: dict[str, dict] = {
    "evidence": obj("evidence", ["evidence_id", "category", "source_type", "location", "status",
                                 "access", "retrieved_at", "description"], {
        "category": enum("evidence_category"), "source_type": enum("source_type"),
        "location": S, "url": SN, "commit_sha": SN, "file_path": SN, "line_range": SN, "page": SN,
        "experiment_id": SN, "log_location": SN, "source_version": SN, "sha256": SN,
        "status": enum("evidence_status"), "access": enum("access"), "retrieved_at": S,
        "description": S, "project_ids": ref_list("project")}, "Evidence source record"),
    "project": obj("project", ["project_id", "name", "classification", "development_status",
                               "summary", "evidence_ids"], {
        "name": S, "aliases": SLIST, "project_type": SN, "classification": enum("project_classification"),
        "course": SN, "start_date": SN, "end_date": SN, "date_evidence_ids": ref_list("evidence"),
        "development_status": enum("development_status"), "repository_urls": SLIST, "model_urls": SLIST,
        "live_urls": SLIST, "team_members": SLIST, "candidate_role": SN, "summary": S,
        "problem": SN, "motivation": SN, "baseline_deficiency": SN, "hypotheses": SLIST,
        "constraints": SLIST, "approach_rationale": SN, "architecture": SN, "data_flow": SN,
        "tech_stack": SLIST, "component_ids": ref_list("component"), "skill_ids": ref_list("skill"),
        "publication_status": enum("publication_status"), "importance": {"enum": ["flagship", "major", "supporting", "minor"]},
        "evidence_ids": ref_list("evidence"), "narrative_path": SN}, "Project record"),
    "component": obj("component", ["component_id", "project_id", "name", "description"], {
        "project_id": {"type": "string", "pattern": ID_PATTERNS["project"]}, "name": S, "description": S,
        "interfaces": SLIST, "source_files": SLIST, "key_functions": SLIST, "dependencies": SLIST,
        "algorithms": SLIST, "skill_ids": ref_list("skill"), "contribution_type": enum("contribution_type"),
        "evidence_ids": ref_list("evidence")}, "Project component"),
    "claim": obj("claim", ["claim_id", "project_id", "claim_text", "contribution_type", "ownership",
                           "evidence_ids", "verification_status", "evidence_strength", "claim_category",
                           "publication_status", "resume_eligible", "interview_eligible", "limitations"], {
        "project_id": {"type": "string", "pattern": ID_PATTERNS["project"]},
        "component_id": {"type": ["string", "null"]}, "skill_ids": ref_list("skill"),
        "claim_text": S, "technical_context": SN, "candidate_action": SN, "implementation_details": SN,
        "algorithm": SN, "motivation": SN, "baseline": SN, "result": SN,
        "metric_name": SN, "metric_value": {"type": ["number", "string", "null"]}, "metric_unit": SN,
        "denominator": {"type": ["number", "string", "null"]}, "evaluation_conditions": SN,
        "evaluation_kind": enum("evaluation_kind", True),
        "dataset": SN, "model": SN, "hardware": SN, "date": SN,
        "contribution_type": enum("contribution_type"), "ownership": S,
        "evidence_ids": ref_list("evidence"), "source_locations": SLIST,
        "verification_status": enum("verification_status"), "evidence_strength": enum("evidence_strength"),
        "claim_category": enum("claim_category"), "publication_status": enum("publication_status"),
        "resume_eligible": {"type": "boolean"}, "interview_eligible": {"type": "boolean"},
        "limitations": S, "related_claim_ids": ref_list("claim"),
        "supersedes_claim_id": {"type": ["string", "null"]}, "role_tags": SLIST}, "Atomic career claim"),
    "experiment": obj("experiment", ["experiment_id", "project_id", "name", "evaluation_kind", "results",
                                     "evidence_ids", "ownership"], {
        "project_id": {"type": "string", "pattern": ID_PATTERNS["project"]}, "name": S, "native_id": SN,
        "date": SN, "hypothesis": SN, "baseline": SN, "variants": SLIST, "dataset": SN,
        "splits": SN, "dataset_size": SN, "model": SN, "hardware": SN, "config": SN,
        "evaluation_kind": enum("evaluation_kind"), "results": {"type": "array", "items": METRIC},
        "statistical_test": SN, "ablations": SLIST, "error_analysis": SN, "negative_result": {"type": ["boolean", "null"]},
        "conclusion": SN, "reproducibility": SN, "ownership": S, "contribution_type": enum("contribution_type", True),
        "evidence_ids": ref_list("evidence"), "claim_ids": ref_list("claim")}, "Experiment record"),
    "challenge": obj("challenge", ["challenge_id", "project_id", "title", "problem", "solution",
                                   "evidence_ids"], {
        "project_id": {"type": "string", "pattern": ID_PATTERNS["project"]}, "title": S, "problem": S,
        "root_cause": SN, "investigation": SN, "alternatives": SLIST, "solution": S, "validation": SN,
        "result": SN, "remaining_limitations": SN, "contribution_type": enum("contribution_type", True),
        "evidence_ids": ref_list("evidence"), "claim_ids": ref_list("claim")}, "Engineering challenge"),
    "decision": obj("decision", ["decision_id", "project_id", "title", "decision", "rationale",
                                 "evidence_ids"], {
        "project_id": {"type": "string", "pattern": ID_PATTERNS["project"]}, "title": S, "context": SN,
        "decision": S, "rationale": S, "alternatives": SLIST, "tradeoffs": SN, "complexity": SN,
        "failure_modes": SN, "outcome": SN, "what_worked": SN, "what_did_not": SN, "next_improvement": SN,
        "evidence_ids": ref_list("evidence")}, "Architecture / technical decision"),
    "model_artifact": obj("model_artifact", ["model_artifact_id", "project_id", "name", "kind",
                                             "publication_status", "evidence_ids"], {
        "project_id": {"type": "string", "pattern": ID_PATTERNS["project"]}, "name": S, "url": SN,
        "kind": {"enum": ["lora_adapter", "qlora_adapter", "full_model", "checkpoint", "dataset", "space", "collection", "other"]},
        "visibility": {"enum": ["public", "private", "gated", "local_only", "unknown"]}, "base_model": SN,
        "license": SN, "parameters": SN, "trainable_parameters": SN, "training_config": SN,
        "evaluation": SN, "owner": SN, "publication_status": enum("publication_status"),
        "restrictions": SN, "evidence_ids": ref_list("evidence")}, "Model / dataset artifact"),
    "contribution": obj("contribution", ["contribution_id", "project_id", "person", "contribution_type",
                                         "description", "evidence_ids"], {
        "project_id": {"type": "string", "pattern": ID_PATTERNS["project"]}, "person": S,
        "is_candidate": {"type": "boolean"}, "contribution_type": enum("contribution_type"),
        "description": S, "commit_count": {"type": ["integer", "null"]}, "pr_numbers": SLIST,
        "evidence_ids": ref_list("evidence"), "claim_ids": ref_list("claim")}, "Contribution record"),
    "bullet": obj("bullet", ["bullet_id", "claim_ids", "short", "medium", "role_tags", "evidence_ids",
                             "required_limitations", "status"], {
        "claim_ids": ref_list("claim"), "project_id": {"type": "string", "pattern": ID_PATTERNS["project"]},
        "short": S, "medium": S, "detailed": SN, "swe": SN, "ai": SN, "research": SN, "mlops": SN,
        "interview_explanation": SN, "role_tags": SLIST, "evidence_ids": ref_list("evidence"),
        "required_limitations": S, "numbers_used": SLIST,
        "status": {"enum": ["approved", "approved_with_context", "candidate", "rejected"]},
        "priority": {"type": ["integer", "null"]}}, "Resume bullet candidate"),
    "interview": obj("interview", ["interview_id", "project_id", "question", "answer", "evidence_ids"], {
        "project_id": {"type": "string", "pattern": ID_PATTERNS["project"]}, "topic": SN, "question": S,
        "answer": S, "followups": SLIST, "pitfalls": SN, "evidence_ids": ref_list("evidence")},
        "Interview knowledge"),
    "restriction": obj("restriction", ["restriction_id", "kind", "rule", "reason"], {
        "kind": enum("restriction_kind"), "scope": SN, "rule": S, "pattern": SN, "reason": S,
        "applies_to": SLIST, "evidence_ids": ref_list("evidence")}, "Claim / publication restriction"),
    "conflict": obj("conflict", ["conflict_id", "topic", "records", "resolution"], {
        "topic": S, "records": {"type": "array", "items": {"type": "object"}}, "investigation": SN,
        "resolution": S, "canonical_claim_id": SN, "status": {"enum": ["resolved", "unresolved", "owner_input_needed"]},
        "evidence_ids": ref_list("evidence")}, "Conflicting-source reconciliation"),
    "skill": obj("skill", ["skill_id", "name", "category", "proficiency", "evidence_claim_ids"], {
        "name": S, "aliases": SLIST, "category": S, "related_skill_ids": ref_list("skill"),
        "proficiency": enum("proficiency"), "best_evidence_strength": enum("evidence_strength"),
        "contexts": SLIST, "evidence_claim_ids": ref_list("claim"), "project_ids": ref_list("project"),
        "resume_eligible": {"type": "boolean"}, "limitations": SN}, "Normalized technical skill"),
}


def write(directory: Path) -> list[Path]:
    directory.mkdir(parents=True, exist_ok=True)
    out = []
    for name, schema in SCHEMAS.items():
        p = directory / f"{name}.schema.json"
        p.write_text(json.dumps(schema, indent=2, sort_keys=False) + "\n", encoding="utf-8")
        out.append(p)
    (directory / "enums.json").write_text(json.dumps(ENUMS, indent=2) + "\n", encoding="utf-8")
    return out


# ---------------------------------------------------------------- validation
def _stdlib_errors(schema: dict, rec: dict) -> list[str]:
    errs = []
    props = schema["properties"]
    for k in schema["required"]:
        if k not in rec:
            errs.append(f"missing {k}")
    for k, v in rec.items():
        if k not in props:
            errs.append(f"unexpected field {k}")
            continue
        p = props[k]
        if "enum" in p and v not in p["enum"]:
            errs.append(f"{k}={v!r} not in enum")
        if "const" in p and v != p["const"]:
            errs.append(f"{k} must be {p['const']}")
        if "pattern" in p and isinstance(v, str) and not re.match(p["pattern"], v):
            errs.append(f"{k}={v!r} bad id")
        if p.get("type") == "array" and not isinstance(v, list):
            errs.append(f"{k} must be a list")
        if p.get("type") == "boolean" and not isinstance(v, bool):
            errs.append(f"{k} must be boolean")
        if p.get("type") == "array" and isinstance(v, list) and "pattern" in p.get("items", {}):
            for x in v:
                if not isinstance(x, str) or not re.match(p["items"]["pattern"], x):
                    errs.append(f"{k} item {x!r} bad id")
    return errs


def validate(kind: str, rec: dict) -> list[str]:
    schema = SCHEMAS[kind]
    try:
        import jsonschema  # optional
        v = jsonschema.Draft202012Validator(schema)
        return [f"{'/'.join(map(str, e.path)) or '<root>'}: {e.message[:200]}" for e in v.iter_errors(rec)]
    except ImportError:
        return _stdlib_errors(schema, rec)


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] == "--write":
        for p in write(Path(sys.argv[2])):
            print(p)
    else:
        print("usage: python -m career_kb.schema --write DIR")

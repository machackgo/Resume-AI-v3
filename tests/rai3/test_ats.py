"""ATS gate (owner requirement 2026-12-13): the rendered PDF and DOCX are read back before a package can be Ready."""
import json
import shutil
from pathlib import Path

from rai3 import ats, config, db, generate, matching, stages


SKILLS = [{"name": "RAG", "aliases": ["retrieval-augmented generation"], "resume_eligible": True},
          {"name": "PostgreSQL", "aliases": ["postgres"], "resume_eligible": True},
          {"name": "Application security", "aliases": ["security"], "resume_eligible": True},
          {"name": "Java", "aliases": [], "resume_eligible": False},
          {"name": "CUDA", "aliases": [], "resume_eligible": False},
          {"name": "GPU training (PyTorch on CUDA devices)", "aliases": ["gpu training"], "resume_eligible": True}]


def test_keyword_coverage_uses_verified_evidence_only():
    jd = {"mandatory": ["Experience with retrieval-augmented generation and Java"], "preferred": ["Postgres; job security"],
          "responsibilities": []}
    section = "LLM systems: Retrieval-Augmented Generation (RAG)\nHPC & GPU: GPU training (PyTorch on CUDA devices)\n"
    k = ats.keyword_report(SKILLS, jd, "Built a RAG pipeline.\nTECHNICAL SKILLS\n" + section, section)
    assert k["mandatory_verified"] == ["RAG"] and k["printed"] == ["RAG"]
    assert k["missing_verified"] == ["PostgreSQL"]                 # verified + named by the JD, but not printed -> defect
    assert k["jd_not_verified"] == ["Java"]                        # reported, never added
    assert k["possible"] == ["Application security"]              # 'security' alone is ordinary English: not enforced
    assert k["ineligible_printed"] == []                           # 'CUDA' inside a verified skill name is not a CUDA claim
    k2 = ats.keyword_report(SKILLS, jd, "x", "Languages: Python, Java\n")
    assert k2["ineligible_printed"] == ["Java"]                    # an unverified skill on the skills line is caught


def test_ready_package_carries_a_passing_ats_report_and_tampering_fails(kb, con, sim, tmp_path):
    from tests.rai3.test_pipeline import run_worker, states_of
    run_worker("US")
    pid = next(p for p, s in states_of(con).items() if s == "READY_FOR_REVIEW")
    p = stages.posting(con, pid)
    rd = stages.latest_doc(con, pid, "resume")
    rep = json.loads((stages.pkg_dir(p, rd["version"]) / "resume" / "ATS_VALIDATION.json").read_text())
    assert rep["ok"] and rep["version"] == ats.VERSION and "score" not in json.dumps(rep["keywords"]).lower().replace("not an ats score", "")
    assert rep["sections"]["pdf"] == rep["sections"]["docx"] and "EDUCATION" in rep["sections"]["pdf"]
    assert not [h for h in rep["sections"]["pdf"] if h in ats.LEGACY]          # standard headings only
    ra = json.loads(Path(rd["path_json"]).read_text())
    jd = matching.kb_jd(p, stages.latest_extraction(con, pid))
    hdr = generate.candidate_header()
    # a DOCX with a table, header text, hidden text and a missing bullet must fail
    import docx
    from docx.shared import RGBColor
    bad = tmp_path / "bad.docx"
    shutil.copy(rd["path_docx"], bad)
    d = docx.Document(str(bad))
    d.add_table(rows=1, cols=2)
    d.sections[0].header.paragraphs[0].text = "Jane Doe | jane@example.com"
    d.add_paragraph().add_run("python java kubernetes").font.color.rgb = RGBColor(0xFF, 0xFF, 0xFF)
    victim = next(x for x in d.paragraphs if x.text.startswith("• ") and ra["bullets"][0]["text"][:30] in x.text)
    victim.clear()
    d.save(str(bad))
    out = ats.validate(ra, rd["path_pdf"], bad, jd, config.kb_data_dir(), hdr)
    probs = " | ".join(i["problem"] for i in out["issues"])
    assert not out["ok"]
    for needle in ("tables 1", "header/footer", "hidden", "bullet text missing"):
        assert needle in probs, (needle, probs)
    # a different candidate name / missing contact line is caught on the real files
    out2 = ats.validate(ra, rd["path_pdf"], rd["path_docx"], jd, config.kb_data_dir(), {**hdr, "name": "Someone Else"})
    assert any("first extracted line is not the candidate name" in i["problem"] for i in out2["issues"])


def test_validator_crash_blocks_instead_of_passing(tmp_path):
    from rai3 import quality
    rep = quality.ats_validation({}, {"path_pdf": str(tmp_path / "missing.pdf"), "path_docx": str(tmp_path / "missing.docx")}, {}, {})
    assert not rep["ok"] and rep["issues"][0]["category"] == "other" and "could not run" in rep["issues"][0]["problem"]
    verdict, _ = quality.gate(rep["issues"], {"issues": []})
    assert verdict == "FAIL"


def test_reflection_sees_ats_failures_first(con):
    from rai3 import reflection, db
    con.execute("INSERT INTO postings(posting_id, requisition_key, company, company_norm, title, title_norm, discovered_at,"
                " canonical_url, state, state_at, country_code) VALUES ('PA','pa','C','c','t','t',?, 'pa','DISCOVERED',?,'US')",
                (db.now(), db.now()))
    iss = [{"document": "cover_letter", "category": "generic", "problem": f"x{i}"} for i in range(8)]
    iss.append({"document": "resume", "category": "other", "problem": "ATS: PDF: bullet text missing or truncated: ['B1']"})
    con.execute("INSERT INTO quality_audits(posting_id, kind, verdict, issues_json, doc_ids_json, reviewer, created_at)"
                " VALUES ('PA','gate','FAIL',?, '[]','gate-3.1',?)", (json.dumps({"issues": iss}), db.now()))
    m = reflection.metrics(con, "US", "2000-01-01")
    assert m["ats_gate_failures"] == {"PDF": 1}
    assert reflection.recent_findings(con, "US", "2000-01-01")[0]["problem"].startswith("ATS:")

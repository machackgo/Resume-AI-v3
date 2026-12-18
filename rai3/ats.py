"""ATS validation of the resume that was actually rendered (owner requirement 2026-12-13, all six countries).

Everything here is deterministic and reads the FILES back: the text a parser would get from the PDF (pdftotext, reading
order) and from the DOCX (python-docx, document order). Nothing is inferred from the generator's own report.

  format      single column, no tables / text boxes / images / multi-column sections, nothing in headers or footers,
              embedded readable fonts, no hidden (white / tiny / vanished) text, page budget
  extraction  selectable text, no corrupted glyphs, name on the first line and contact details at the top of the body
  sections    standard headings recognised as stand-alone lines, same order in PDF and DOCX
  complete    every approved bullet, education line and skill line present in BOTH files; PDF and DOCX agree
  dates       date ranges identical in both files; education dates and degrees equal the KB profile
  keywords    job-description skills the KB can VERIFY must be printed; skills the KB cannot verify are reported as not
              covered and are never added; a skill that is not resume-eligible must not appear in the skills section

It reports counts and the terms themselves. It does not produce an "ATS score" and does not predict any employer's parser.
"""
from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path

VERSION = "ats-1.0"
STANDARD = ["EDUCATION", "TECHNICAL SKILLS", "PROJECTS", "RESEARCH PROJECTS", "PROFESSIONAL EXPERIENCE", "CERTIFICATIONS"]
LEGACY = {"SELECTED PROJECTS": "PROJECTS", "RESEARCH": "RESEARCH PROJECTS", "EXPERIENCE": "PROFESSIONAL EXPERIENCE"}
READABLE_FONTS = re.compile(r"arial|helvetica|calibri|cambria|georgia|times|garamond|verdana|tahoma|liberation|dejavu", re.I)
DATE_RANGE = re.compile(r"\b((?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\.? 20\d\d)\s*[–—-]\s*"
                        r"((?:(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\.? )?20\d\d|Present)")
STUFFING_MAX = 10          # the same skill term printed more often than this is treated as keyword stuffing
# One-word aliases that are ordinary English in a job description ("security", "evaluation"): a match on these alone is
# reported as a possible keyword but never enforced. Product names and multi-word terms are enforced.
GENERIC_ALIASES = {"security", "evaluation", "evals", "statistics", "containers", "containerization", "rest", "sandbox",
                   "grounding", "transformers", "distillation", "ablation", "bootstrap", "interpretability", "observability",
                   "agentic", "github", "torch", "seatbelt", "ts", "js", "mil"}


def squash(t: str) -> str:
    """Comparison form that ignores line wraps (a PDF may wrap 'Qwen3.8-27B' after the hyphen)."""
    return re.sub(r"\s+", "", norm(t))


def norm(t: str) -> str:
    t = (t or "").replace("­", "").replace(" ", " ").replace("ﬁ", "fi").replace("ﬂ", "fl")
    t = re.sub(r"[‐‑‒–—]", "-", t).replace("’", "'").replace("“", '"').replace("”", '"')
    return re.sub(r"\s+", " ", t.replace("•", " ")).strip().lower()


def _run(*cmd) -> str:
    return subprocess.run(list(cmd), capture_output=True, text=True, timeout=60).stdout


def pdf_extract(pdf: Path) -> dict:
    info = _run("pdfinfo", str(pdf))
    xml = _run("pdftohtml", "-xml", "-i", "-stdout", str(pdf))
    fonts = [l.split() for l in _run("pdffonts", str(pdf)).splitlines()[2:] if l.strip()]
    return {"text": _run("pdftotext", str(pdf), "-"),
            "pages": int((re.search(r"Pages:\s+(\d+)", info) or [0, 0])[1]),
            "images": max(0, len(_run("pdfimages", "-list", str(pdf)).splitlines()) - 2),
            "fonts": [f[0] for f in fonts], "fonts_not_embedded": [f[0] for f in fonts if "yes" not in f[-5:-2]],
            "fontspecs": [(float(s), c.lower()) for s, c in re.findall(r'<fontspec[^>]*size="([\d.]+)"[^>]*color="(#[0-9a-fA-F]{6})"', xml)]}


def docx_extract(path: Path) -> dict:
    import docx
    d = docx.Document(str(path))
    body = d.element.body.xml
    hf = []
    for s in d.sections:
        for part in (s.header, s.footer, s.first_page_header, s.first_page_footer, s.even_page_header, s.even_page_footer):
            hf += [p.text.strip() for p in part.paragraphs if p.text.strip()]
    sizes = [r.font.size.pt for p in d.paragraphs for r in p.runs if r.font.size is not None and r.text.strip()]
    return {"text": "\n".join(p.text for p in d.paragraphs), "tables": len(d.tables),
            "text_boxes": len(re.findall(r"<w:txbxContent|<mc:AlternateContent|<w:pict\b", body)),
            "images": len(d.inline_shapes) + len(re.findall(r"<w:drawing\b", body)),
            "columns": max([int(n) for n in re.findall(r'<w:cols[^>]*w:num="(\d+)"', body)] or [1]),
            "header_footer_text": hf, "hidden_runs": len(re.findall(r"<w:vanish\b|<w:color w:val=\"FFFFFF\"", body, re.I)),
            "min_font_pt": min(sizes) if sizes else None,
            "fonts": sorted({r.font.name for p in d.paragraphs for r in p.runs if r.font.name})}


def headings(text: str) -> list:
    known = set(STANDARD) | set(LEGACY)
    return [l.strip().upper() for l in text.splitlines() if l.strip().upper() in known]


def _skill_rx(term: str):
    return re.compile(r"(?<![\w+#])" + re.escape(term.lower()) + r"(?![\w+#])")


def keyword_report(skills: list, jd: dict, resume_text: str, skills_section: str) -> dict:
    """Which JD-named skills are verified by the KB, which of those are printed, and which JD skills have no verified
    evidence (reported, never added)."""
    man = " ".join(jd.get("mandatory", [])).lower()
    pref = " ".join(jd.get("preferred", []) + jd.get("responsibilities", [])).lower()
    rt, st = norm(resume_text), norm(skills_section)
    out = {"mandatory_verified": [], "preferred_verified": [], "printed": [], "missing_verified": [], "possible": [],
           "jd_not_verified": [], "ineligible_printed": [], "max_repetition": {}}
    items = {re.sub(r"\s*\([^)]*\)$", "", x.strip()) for line in skills_section.splitlines()
             for x in re.split(r",", line.split(":", 1)[-1])} | {x.strip() for x in re.findall(r"\(([^)]*)\)", skills_section)}
    items = {norm(x) for x in items if x.strip()}
    st_joined = norm(skills_section)
    for s in skills:
        forms = [a for a in [s["name"], *s.get("aliases", [])] if len(a) > 1]
        strong = [a for a in forms if a == s["name"] or " " in a or "-" in a or a.lower() not in GENERIC_ALIASES]
        weak_only = not any(_skill_rx(a).search(man + " " + pref) for a in strong) and any(_skill_rx(a).search(man + " " + pref) for a in forms)
        in_man = any(_skill_rx(a).search(man) for a in strong)
        in_pref = any(_skill_rx(a).search(pref) for a in strong)
        printed = [a for a in forms if _skill_rx(a).search(rt)]
        if not s.get("resume_eligible"):
            if in_man or in_pref:
                out["jd_not_verified"].append(s["name"])
            if norm(s["name"]) in items and norm(s["name"]) in st_joined:
                out["ineligible_printed"].append(s["name"])
            continue
        if weak_only and not printed:
            out["possible"].append(s["name"])
        if in_man or in_pref:
            out["mandatory_verified" if in_man else "preferred_verified"].append(s["name"])
            (out["printed"] if printed else out["missing_verified"]).append(s["name"])
            n = max(len(_skill_rx(a).findall(rt)) for a in forms)
            if n > 4:
                out["max_repetition"][s["name"]] = n
    return out


def validate(resume_audit: dict, pdf, docx_path, jd: dict, kb_dir, header: dict, strict_headings: bool = True) -> dict:
    issues, notes = [], []
    bad = lambda problem, category="other": issues.append({"document": "resume", "category": category, "problem": "ATS: " + problem})
    P, D = pdf_extract(Path(pdf)), docx_extract(Path(docx_path))
    pt, dt = P["text"], D["text"]
    np_, nd = norm(pt), norm(dt)
    # ---- format
    if P["pages"] > resume_audit.get("max_pages", 1):
        bad(f"{P['pages']} pages, budget {resume_audit.get('max_pages', 1)}", "readability")
    if P["images"] or D["images"]:
        bad(f"images/graphics present (pdf {P['images']}, docx {D['images']})")
    if D["tables"] or D["text_boxes"] or D["columns"] > 1:
        bad(f"DOCX layout not single-column plain text (tables {D['tables']}, text boxes {D['text_boxes']}, columns {D['columns']})")
    if D["header_footer_text"]:
        bad(f"text in DOCX header/footer: {D['header_footer_text'][:2]}")
    if P["fonts_not_embedded"]:
        bad(f"PDF fonts not embedded: {P['fonts_not_embedded'][:3]}")
    odd = [f for f in P["fonts"] + D["fonts"] if not READABLE_FONTS.search(f)]
    if odd:
        bad(f"non-standard font: {sorted(set(odd))[:3]}", "readability")
    tiny = [s for s, _ in P["fontspecs"] if s < 7] + ([D["min_font_pt"]] if (D["min_font_pt"] or 99) < 8 else [])
    light = [c for _, c in P["fontspecs"] if all(int(c[i:i + 2], 16) > 200 for i in (1, 3, 5))]
    if tiny or light or D["hidden_runs"]:
        bad(f"hidden or unreadable text (tiny sizes {tiny[:3]}, light colours {light[:3]}, hidden DOCX runs {D['hidden_runs']})")
    # ---- extraction
    if len(pt) < 1500:
        bad(f"only {len(pt)} characters of selectable PDF text")
    if "�" in pt or "(cid:" in pt or "�" in dt:
        bad("corrupted glyphs in extracted text")
    name = header.get("name") or ""

    def linked(label):
        """A short 'LinkedIn' label is accepted when the file carries the real profile URL as a link annotation."""
        try:
            if label == "PDF":
                return b"linkedin.com/in/" in Path(pdf).read_bytes()
            import zipfile
            with zipfile.ZipFile(docx_path) as z:
                return "linkedin.com/in/" in z.read("word/_rels/document.xml.rels").decode("utf-8", "ignore")
        except Exception:                                  # noqa: BLE001
            return False
    for label, text in (("PDF", pt), ("DOCX", dt)):
        lines = [l.strip() for l in text.splitlines() if l.strip()]
        if not lines or norm(lines[0]) != norm(name):
            bad(f"{label}: the first extracted line is not the candidate name ({(lines or [''])[0][:40]!r})")
        top = norm(" ".join(lines[:6]))
        for k in ("email", "phone"):
            if header.get(k) and norm(header[k]) not in top:
                bad(f"{label}: {k} not found at the top of the document body")
        if "linkedin.com/in/" not in top and not ("linkedin" in top and linked(label)):
            bad(f"{label}: LinkedIn URL not found at the top of the document body")
    # ---- sections and reading order
    hp, hd = headings(pt), headings(dt)
    if hp != hd:
        bad(f"section order differs between PDF {hp} and DOCX {hd}")
    canon = [LEGACY.get(h, h) for h in hp]
    for need in ("EDUCATION", "TECHNICAL SKILLS"):
        if need not in canon:
            bad(f"section heading not recognised as its own line: {need}")
    if not {"PROJECTS", "RESEARCH PROJECTS", "PROFESSIONAL EXPERIENCE"} & set(canon):
        bad("no Projects / Professional Experience section recognised")
    legacy = [h for h in hp if h in LEGACY]
    if legacy:
        (bad if strict_headings else notes.append)(f"non-standard section heading {legacy} (standard: {[LEGACY[h] for h in legacy]})")
    if len(hp) != len(set(hp)):
        bad(f"a section heading is repeated: {hp}")
    # ---- completeness: every bullet and skill in both files, same order in both
    # pdftotext (like many parsers) joins a word hyphenated at a line end: "self-\ntraining" is read as "selftraining".
    # Completeness therefore compares without hyphens; a term whose hyphen was lost is reported separately.
    dh = lambda t: squash(t).replace("-", "")
    order, broken = {}, []
    for label, raw in (("PDF", pt), ("DOCX", dt)):
        n, nh = dh(raw), squash(raw)
        missing, seq = [], []
        for b in resume_audit.get("bullets", []):
            i = n.find(dh(b["text"]))
            if i < 0:
                missing.append(b["bullet_id"])
            else:
                seq.append((i, b["bullet_id"]))
                if squash(b["text"]) not in nh:
                    broken += [w for w in re.findall(r"[A-Za-z0-9.]+(?:-[A-Za-z0-9.]+)+", b["text"]) if squash(w) not in nh]
        order[label] = [x for _, x in sorted(seq)]
        if missing:
            bad(f"{label}: bullet text missing or truncated: {missing[:5]}")
        for lbl, names in resume_audit.get("skills") or []:
            lost = [x for x in [lbl, *names] if dh(x) not in n]
            if lost:
                bad(f"{label}: skill text missing: {lost[:5]}")
    if order["PDF"] != order["DOCX"]:
        bad("bullets are read in a different order in the PDF and the DOCX")
    if broken:
        msg = f"hyphenated terms split across a PDF line are extracted without the hyphen: {sorted(set(broken))[:6]}"
        (bad if strict_headings else notes.append)(msg)
    wp, wd = set(re.findall(r"[a-z0-9][a-z0-9+#./%-]*", np_)), set(re.findall(r"[a-z0-9][a-z0-9+#./%-]*", nd))
    only = sorted(w for w in (wp ^ wd) if len(w) > 3 and not re.search(r"\.(com|co|ai|io|org)\b|^https?:|^www\.", w))
    if len(only) > 8:
        bad(f"PDF and DOCX text differ ({len(only)} words in one file only, e.g. {only[:6]})")
    # ---- dates, degrees
    dp, dd = sorted(set(DATE_RANGE.findall(pt.replace("\n", " ")))), sorted(set(DATE_RANGE.findall(dt.replace("\n", " "))))
    if dp != dd:
        bad(f"date ranges differ between PDF {dp} and DOCX {dd}")
    try:
        prof = json.loads((Path(kb_dir) / "00_PROFILE" / "MASTER_CAREER_PROFILE.json").read_text())
    except (OSError, ValueError):
        prof = {}
    for e in prof.get("education", []):
        for k in ("school", "degree", "dates"):
            if norm(e[k]) not in np_ or norm(e[k]) not in nd:
                bad(f"education {k} missing or different from the knowledge base: {e[k]!r}", "wrong_number" if k == "dates" else "other")
    # ---- keywords against verified evidence
    try:
        skills = [json.loads(l) for l in (Path(kb_dir) / "CANONICAL" / "skills.jsonl").read_text().splitlines() if l.strip()]
    except OSError:
        skills = []
    m = re.search(r"(?ms)^\s*TECHNICAL SKILLS\s*$(.*?)(?=^\s*(?:" + "|".join(set(STANDARD) | set(LEGACY)) + r")\s*$|\Z)", pt)
    kw = keyword_report(skills, jd, pt, m.group(1) if m else "")
    if kw["missing_verified"]:
        bad(f"job-description skills with verified evidence are not printed: {kw['missing_verified'][:8]}")
    if kw["ineligible_printed"]:
        bad(f"skills section lists skills without verified evidence: {kw['ineligible_printed'][:5]}", "unsupported_claim")
    stuffed = {k: v for k, v in kw["max_repetition"].items() if v > STUFFING_MAX}
    if stuffed:
        bad(f"keyword repeated excessively: {stuffed}", "readability")
    return {"version": VERSION, "ok": not issues, "issues": issues, "notes": notes,
            "format": {"pages": P["pages"], "pdf_fonts": P["fonts"], "docx_fonts": D["fonts"], "images": P["images"] + D["images"],
                       "docx_tables": D["tables"], "docx_text_boxes": D["text_boxes"], "docx_columns": D["columns"]},
            "extraction": {"pdf_chars": len(pt), "docx_chars": len(dt), "words_in_one_file_only": only[:20]},
            "sections": {"pdf": hp, "docx": hd}, "date_ranges": [" – ".join(x) for x in dp],
            "keywords": {"verified_in_job_description": len(kw["mandatory_verified"]) + len(kw["preferred_verified"]),
                         "printed": len(kw["printed"]), "mandatory_verified": kw["mandatory_verified"],
                         "preferred_verified": kw["preferred_verified"], "missing_verified": kw["missing_verified"],
                         "job_description_skills_without_verified_evidence": kw["jd_not_verified"],
                         "possible_generic_matches_not_enforced": kw["possible"],
                         "note": "counts of verified job-description skills printed; not an ATS score and not a prediction"}}

"""Render a Professional CV V2 spec with the pinned KB runtime's own renderer (same HTML/PDF/DOCX layout the ATS gate
accepts). Run as a subprocess so the KB runtime's packages never load into a worker:

    python -I rai3/cv_render.py SPEC.json RESULT.json

SPEC: {kb_runtime, kb_dir, template, out_dir, stem, max_pages, min_bullets,
       projects: [{project_id, title, dates, context, stack, url, section, bullets: [{bullet_id, text}]}],
       skills: [[label, [items]]]}
Fit: while the PDF is over the page budget, drop the last bullet of the project with the most bullets (never below
min_bullets), then the last project (never below 3 projects). Every drop is reported.
"""
import json
import re
import sys
from pathlib import Path


def main(spec_path, result_path):
    spec = json.loads(Path(spec_path).read_text())
    sys.path.insert(0, spec["kb_runtime"])
    from career_kb.adapter import CareerCorpus
    from career_kb import resume as R

    kb = Path(spec["kb_dir"])
    corpus = CareerCorpus.load(kb)
    profile = R.load_profile(kb)
    profile["disclosure_line"] = None
    if spec.get("links"):                         # short clickable labels; the URLs stay in the link annotations
        profile["header"]["links"] = spec["links"]
    if spec.get("coursework") is not None and profile.get("education"):
        e0 = profile["education"][0]
        orig = [x.strip() for d in e0.get("resume_details") or [] if d.startswith("Coursework:") for x in d.split(":", 1)[1].split(",")]
        keep = [c for c in spec["coursework"] if c in orig]          # a subset of the recorded coursework only
        e0["resume_details"] = ([f"Coursework: {', '.join(keep)}"] if keep else []) + list(spec.get("education_extra") or [])
    profile["_display"] = {p["project_id"]: {"title": p["title"], "dates": p["dates"], "context": p["context"],
                                             "stack": p["stack"], "url": p.get("url"), "section": p["section"]}
                           for p in spec["projects"]}
    template, variant = spec["template"], R.TEMPLATES[spec["template"]]["variant"]
    if spec.get("sections"):
        R.TEMPLATES[template] = dict(R.TEMPLATES[template], sections=list(spec["sections"]))
    projects = [dict(p, bullets=list(p["bullets"])) for p in spec["projects"]]
    skill_lines = [(l, list(n)) for l, n in spec["skills"]]
    out = Path(spec["out_dir"])
    out.mkdir(parents=True, exist_ok=True)
    stem = spec["stem"]
    dropped = []

    def sel():
        bl = [{"project_id": p["project_id"], "bullet": {"bullet_id": b["bullet_id"], variant: b["text"], "short": b["text"],
                                                          "medium": b["text"]}}
              for p in projects for b in p["bullets"]]
        return {"template": template, "projects": [p["project_id"] for p in projects], "bullets": bl}

    import html as _html
    headline = spec.get("headline")

    def with_headline(page):
        if not headline:
            return page
        return page.replace("</h1>", "</h1><div style='text-align:center;font-size:10pt;margin:0 0 2pt 0'>"
                            + _html.escape(headline) + "</div>", 1)

    for _ in range(30):
        page = with_headline(R.render_html(profile, sel(), corpus, template, False, skill_lines))
        hp, pp = out / f"{stem}.html", out / f"{stem}.pdf"
        hp.write_text(page, encoding="utf-8")
        R.html_to_pdf(hp, pp)
        info = R.pdf_info(pp)
        if info["pages"] <= spec["max_pages"]:
            break
        big = max(projects, key=lambda p: (len(p["bullets"]), projects.index(p)))
        if len(big["bullets"]) > spec.get("min_bullets", 2):
            dropped.append(big["bullets"].pop()["bullet_id"])
        elif len(projects) > 3:
            dropped.append(projects.pop()["project_id"])
        else:
            break
    R.render_docx(profile, sel(), corpus, template, False, skill_lines, out / f"{stem}.docx")
    if headline:
        from docx import Document
        from docx.enum.text import WD_ALIGN_PARAGRAPH
        from docx.shared import Pt
        d = Document(out / f"{stem}.docx")
        p = d.paragraphs[1].insert_paragraph_before()
        p.alignment = WD_ALIGN_PARAGRAPH.CENTER
        p.paragraph_format.space_after = p.paragraph_format.space_before = Pt(0)
        run = p.add_run(headline); run.font.size = Pt(10); run.font.name = "Arial"
        d.save(out / f"{stem}.docx")
    up = info["text"].upper()
    headings_ok = all(re.search(r"(?m)^\s*" + h.upper() + r"\s*$", up) for h in ("Education", "Technical Skills")) and \
        bool(re.search(r"(?m)^\s*(RESEARCH PROJECTS|PROJECTS)\s*$", up))
    ats = {"pages": info["pages"], "page_size": info["page_size"], "selectable_text_chars": len(info["text"]),
           "uri_annotations": info["uri_annotations"], "standard_headings_extracted": headings_ok,
           "name_extracted": profile["header"]["name"] in info["text"], "email_extracted": profile["header"]["email"] in info["text"],
           "fonts": [l.split()[0] for l in info["fonts"].splitlines()[2:] if l.strip()]}
    (out / f"{stem}.txt").write_text(info["text_layout"])
    Path(result_path).write_text(json.dumps({"ats": ats, "dropped": dropped, "projects": projects, "text": info["text"],
                                             "pages": info["pages"]}, ensure_ascii=False))


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2])

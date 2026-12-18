"""Per-candidate presentation facts, read from YOUR knowledge base (never hard-coded):

  KB/00_PROFILE/MASTER_CAREER_PROFILE.json   header + education (also used by the resume renderer)
  KB/00_PROFILE/RESUME_PRESENTATION.json      optional; every field has a neutral default:
    degree_line            headline prefix, e.g. "M.S. Computer Science, Example University (expected May 2027)"
                           (default: built from the first education entry)
    graduation_note        printed only where a posting asks for availability, e.g. "May 2027"
    coursework             {template letter A-G: [course, ...]} shown under education (default: none)
    global_projects        extra project ids that are profile records, not selectable projects (e.g. a coursework record)
    no_developed_projects  {project_id: display name}: work the candidate must never describe as "developed"
    bachelor_degree_note   text that confirms a bachelor-level CS/engineering degree requirement is met (empty = the
                           degree gate never auto-satisfies such a requirement)
See examples/kb_source/ for a complete example and CONFIGURATION.md for details.
"""
from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path

from . import config

BASE_GLOBAL = {"PRJ-PUBLICPROFILE", "PRJ-EMPLOYMENT", "PRJ-EDUCATION", "PRJ-COURSEWORK"}


@lru_cache(maxsize=4)
def _load(kb_dir: str) -> dict:
    kb = Path(kb_dir)
    try:
        prof = json.loads((kb / "00_PROFILE" / "MASTER_CAREER_PROFILE.json").read_text())
    except (OSError, ValueError):
        prof = {}
    try:
        pres = json.loads((kb / "00_PROFILE" / "RESUME_PRESENTATION.json").read_text())
    except (OSError, ValueError):
        pres = {}
    ed = (prof.get("education") or [{}])[0]
    default_line = ", ".join(x for x in (ed.get("degree"), ed.get("school")) if x)
    if default_line and ed.get("dates"):
        default_line += f" ({ed['dates'].split('–')[-1].strip()})"
    return {"degree_line": pres.get("degree_line") or default_line,
            "graduation_note": pres.get("graduation_note", ""),
            "coursework": pres.get("coursework") or {},
            "global_projects": BASE_GLOBAL | set(pres.get("global_projects") or []),
            "no_developed_projects": dict(pres.get("no_developed_projects") or {}),
            "bachelor_degree_note": pres.get("bachelor_degree_note", "")}


def get(kb_dir: str | None = None) -> dict:
    return _load(str(kb_dir or config.kb_data_dir()))

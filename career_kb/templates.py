"""Role-specific resume templates: configurable *views* over the same KB (no per-template data).

Each template sets section order, the bullet variant preferred, skill-category priority, role tags that
boost relevance, project priors, and page budget. The selector (career_kb.select) does the ranking.
Project priors are per candidate: KB/16_ROLE_MAPPINGS/project_priors.json = {template id: {project id: weight 0-1}}
(missing projects get 0.3). See examples/kb_source.
"""

TEMPLATES = {
    "A_AI_ML_ENGINEER": {
        "label": "AI / Machine Learning Engineer",
        "sections": ["education", "skills", "research", "projects", "experience"],
        "variant": "ai", "role_tags": ["AI", "ML", "LLM", "NLP", "GENAI", "AGENTIC", "RESEARCH"],
        "skill_categories": ["language", "ml-framework", "ml-technique", "genai-systems", "cloud-devops", "data", "backend-web"],
        "project_prior": {},
    },
    "B_LLM_GENAI_ENGINEER": {
        "label": "LLM / Generative AI Engineer",
        "sections": ["education", "skills", "research", "projects", "experience"],
        "variant": "ai", "role_tags": ["LLM", "GENAI", "AI", "AGENTIC", "RESEARCH", "HPC"],
        "skill_categories": ["ml-technique", "genai-systems", "ml-framework", "language", "hpc", "cloud-devops"],
        "project_prior": {},
    },
    "C_AI_RESEARCH_ENGINEER": {
        "label": "AI Research Engineer",
        "sections": ["education", "research", "skills", "projects", "experience"],
        "variant": "research", "role_tags": ["RESEARCH", "LLM", "HPC", "AI", "ML"],
        "skill_categories": ["ml-technique", "ml-framework", "hpc", "genai-systems", "language"],
        "project_prior": {},
        "allow_two_pages": True,
    },
    "D_SOFTWARE_ENGINEER": {
        "label": "Software Engineer",
        "sections": ["education", "skills", "projects", "experience", "research"],
        "variant": "swe", "role_tags": ["SWE", "FULLSTACK", "BACKEND", "TESTING", "SECURITY", "CLOUD"],
        "skill_categories": ["language", "backend-web", "data", "cloud-devops", "testing-security", "cs-fundamentals"],
        "project_prior": {},
    },
    "E_MLOPS_AI_INFRA": {
        "label": "MLOps / AI Infrastructure Engineer",
        "sections": ["education", "skills", "projects", "research", "experience"],
        "variant": "mlops", "role_tags": ["MLOPS", "INFRA", "CLOUD", "HPC", "TESTING"],
        "skill_categories": ["cloud-devops", "hpc", "language", "ml-framework", "data", "testing-security"],
        "project_prior": {},
    },
    "F_DATA_ENGINEER": {
        "label": "Data Engineer",
        "sections": ["education", "skills", "projects", "experience", "research"],
        "variant": "swe", "role_tags": ["DATA", "BACKEND", "CLOUD"],
        "skill_categories": ["data", "language", "cloud-devops", "backend-web", "ml-framework"],
        "project_prior": {},
    },
    "G_AGENTIC_AI_ENGINEER": {
        "label": "Agentic AI Engineer",
        "sections": ["education", "skills", "projects", "research", "experience"],
        "variant": "ai", "role_tags": ["AGENTIC", "LLM", "GENAI", "AI", "SWE"],
        "skill_categories": ["genai-systems", "ml-technique", "language", "backend-web", "ml-framework", "cloud-devops"],
        "project_prior": {},
    },
}

# Layout presets shared by every template (single column, ATS-safe, US Letter).
LAYOUT = {
    "page": "Letter", "margins_in": {"top": 0.5, "bottom": 0.5, "left": 0.55, "right": 0.55},
    "font_family": "Arial, Helvetica, sans-serif", "body_pt": 10.5, "name_pt": 17, "heading_pt": 11,
    "max_pages_default": 1, "bullet_char": "•",
}

# Selection weights (documented in RESUME_AI_INTEGRATION_GUIDE.md §Selection).
WEIGHTS = {"relevance": 0.40, "project_prior": 0.15, "strength": 0.10, "ownership": 0.10, "result": 0.10,
           "depth": 0.08, "recency": 0.07, "redundancy_penalty": 0.25}
OWNERSHIP_SCORE = {"individual_implementation": 1.0, "led_or_supervised": 0.9, "ai_assisted_under_direction": 0.8,
                   "team_implementation": 0.5}


def project_priors(kb, template: str) -> dict:
    """Per-candidate project priors for one template (KB/16_ROLE_MAPPINGS/project_priors.json), merged over the template."""
    import json
    from pathlib import Path
    try:
        data = json.loads((Path(kb) / "16_ROLE_MAPPINGS" / "project_priors.json").read_text())
    except (OSError, ValueError):
        data = {}
    return {**TEMPLATES[template].get("project_prior", {}), **(data.get(template) or {})}

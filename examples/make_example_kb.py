"""Generates examples/kb_source/: a complete, entirely FICTIONAL career knowledge base (candidate "Alex Rivera").
Every person, school, project, number and URL here is invented for demonstration. Use it as a template for your own KB.
Run: python examples/make_example_kb.py   (rewrites examples/kb_source)"""
import json
import shutil
from pathlib import Path

OUT = Path(__file__).parent / "kb_source"
SH = "ALEX"   # staging shard name
J = lambda o: json.dumps(o, ensure_ascii=False)


def ev(i, cat, desc, pid, kind="source_file"):
    return {"schema_version": 1, "evidence_id": f"EV-ALX-{i:04d}", "category": cat, "source_type": kind, "location": f"example/{i}",
            "status": "inspected", "access": "public", "retrieved_at": "2026-11-01", "description": desc, "project_ids": [pid]}


def claim(i, pid, text, skills, evs, contrib="individual_implementation", own="The candidate designed and implemented this.",
          lim="Example data.", tags=("SWE",), **kw):
    c = {"schema_version": 1, "claim_id": f"CLM-ALX-{i:04d}", "project_id": pid, "claim_text": text, "contribution_type": contrib,
         "ownership": own, "evidence_ids": [f"EV-ALX-{e:04d}" for e in evs], "verification_status": "verified",
         "evidence_strength": "strong", "claim_category": "verified_resume_eligible", "publication_status": "public",
         "resume_eligible": True, "interview_eligible": True, "limitations": lim, "skill_ids": list(skills), "role_tags": list(tags)}
    c.update(kw)
    return c


def bullet(i, pid, cids, short, medium, evs, lim, tags=("SWE",), nums=()):
    return {"schema_version": 1, "bullet_id": f"BUL-ALX-{i:03d}", "claim_ids": [f"CLM-ALX-{c:04d}" for c in cids], "project_id": pid,
            "short": short, "medium": medium, "role_tags": list(tags), "evidence_ids": [f"EV-ALX-{e:04d}" for e in evs],
            "required_limitations": lim, "numbers_used": list(nums), "status": "approved"}


projects = [
    {"schema_version": 1, "project_id": "PRJ-EXAPI", "name": "Evidence Tracker API", "classification": "independent",
     "development_status": "deployed_live", "summary": "A FastAPI service with PostgreSQL row-level security, containerised and deployed with CI.",
     "evidence_ids": ["EV-ALX-0001"], "publication_status": "public", "importance": "flagship", "start_date": "2026-01", "end_date": "2026-05",
     "tech_stack": ["Python", "FastAPI", "PostgreSQL", "Docker", "GitHub Actions", "Azure Container Apps"]},
    {"schema_version": 1, "project_id": "PRJ-EXRAG", "name": "Course Q&A Retrieval Assistant", "classification": "academic_course",
     "development_status": "completed", "summary": "A team course project: hybrid BM25 + embedding retrieval with cited LLM answers.",
     "evidence_ids": ["EV-ALX-0005"], "publication_status": "public", "importance": "major", "start_date": "2025-09", "end_date": "2025-12",
     "course": "Natural Language Processing (Example University)", "tech_stack": ["Python", "Sentence Transformers", "BM25", "PyTorch"]},
    {"schema_version": 1, "project_id": "PRJ-EXCHURN", "name": "Churn Prediction Model", "classification": "academic_course",
     "development_status": "completed", "summary": "Tabular churn classification with feature engineering and model evaluation.",
     "evidence_ids": ["EV-ALX-0008"], "publication_status": "public", "importance": "supporting", "start_date": "2025-02", "end_date": "2025-04",
     "course": "Machine Learning (Example University)", "tech_stack": ["Python", "pandas", "LightGBM", "scikit-learn"]},
    {"schema_version": 1, "project_id": "PRJ-EXAGENT", "name": "Study Planner Agent", "classification": "independent",
     "development_status": "completed", "summary": "A tool-calling LLM agent with schema-validated outputs and guardrails; implementation AI-assisted.",
     "evidence_ids": ["EV-ALX-0010"], "publication_status": "public", "importance": "major", "start_date": "2026-06", "end_date": "2026-08",
     "tech_stack": ["Python", "Claude API", "Pydantic", "pytest"]},
]
evidence = [ev(1, "direct_implementation", "api/main.py", "PRJ-EXAPI"), ev(2, "ci_test_execution", "CI run #42", "PRJ-EXAPI"),
            ev(3, "deployment_verification", "deployment log", "PRJ-EXAPI"), ev(4, "direct_implementation", "migrations/003_rls.sql", "PRJ-EXAPI"),
            ev(5, "direct_implementation", "retrieval/hybrid.py", "PRJ-EXRAG"), ev(6, "raw_experimental_result", "eval/results.json", "PRJ-EXRAG"),
            ev(7, "research_documentation", "final report", "PRJ-EXRAG"), ev(8, "direct_implementation", "churn.ipynb", "PRJ-EXCHURN"),
            ev(9, "raw_experimental_result", "metrics.csv", "PRJ-EXCHURN"), ev(10, "direct_implementation", "agent/loop.py", "PRJ-EXAGENT"),
            ev(11, "raw_experimental_result", "eval/agent_eval.json", "PRJ-EXAGENT")]
AI = ("AI-assisted implementation: the candidate wrote the specification and acceptance tests, directed an AI coding assistant, "
      "and reviewed and validated every change.")
TEAM = "Team of 3; the candidate built the retrieval pipeline and its evaluation; teammates built the UI and the report."
claims = [
    claim(1, "PRJ-EXAPI", "Built a FastAPI backend with 24 REST endpoints for evidence records.", ["SKL-fastapi", "SKL-python", "SKL-rest-api"], [1],
          metric_name="REST endpoints", metric_value=24, metric_unit="endpoints", evaluation_conditions="count of routes in the source tree", lim="Endpoint count from the source tree.", tags=("SWE", "BACKEND")),
    claim(2, "PRJ-EXAPI", "Enforced per-user access with PostgreSQL row-level security policies on 6 tables.", ["SKL-postgresql", "SKL-row-level-security", "SKL-security"], [4],
          metric_name="tables with RLS", metric_value=6, metric_unit="tables", evaluation_conditions="count of tables with RLS enabled in migrations", tags=("SWE", "BACKEND")),
    claim(3, "PRJ-EXAPI", "Automated 120 pytest tests in GitHub Actions on every pull request.", ["SKL-pytest", "SKL-github-actions", "SKL-ci-cd"], [2],
          metric_name="automated tests", metric_value=120, metric_unit="tests", evaluation_conditions="CI run #42 on the main branch", lim="Count from CI run #42.", evaluation_kind="ci", tags=("SWE", "MLOPS")),
    claim(4, "PRJ-EXAPI", "Containerised the API with Docker and deployed it to Azure Container Apps with scale-to-zero.", ["SKL-docker", "SKL-azure-container-apps", "SKL-model-deployment"], [3],
          technical_context="production deployment", evaluation_kind="production_check", tags=("MLOPS", "CLOUD")),
    claim(5, "PRJ-EXAPI", "Cut p95 API latency from 420 ms to 180 ms by adding database indexes found through query profiling.", ["SKL-postgresql", "SKL-debugging"], [3],
          metric_name="p95 latency", metric_value=180, metric_unit="ms", baseline="420 ms", evaluation_conditions="load test of 200 requests on the staging deployment",
          lim="Synthetic load test, not production traffic.", tags=("SWE", "BACKEND")),
    claim(6, "PRJ-EXRAG", "Built a hybrid BM25 + MiniLM retriever over 2,400 course documents.", ["SKL-bm25", "SKL-sentence-transformers", "SKL-hybrid-retrieval", "SKL-embeddings"], [5],
          contrib="team_implementation", own=TEAM, metric_name="indexed documents", metric_value=2400, metric_unit="documents", evaluation_conditions="course document corpus", tags=("AI", "LLM", "NLP")),
    claim(7, "PRJ-EXRAG", "Raised Recall@5 from 0.61 (BM25 only) to 0.78 with hybrid retrieval on a 150-question evaluation set.", ["SKL-hybrid-retrieval", "SKL-model-evaluation", "SKL-rag"], [6],
          contrib="team_implementation", own=TEAM, metric_name="Recall@5", metric_value=0.78, baseline="0.61 (BM25 only)", denominator="150 questions",
          evaluation_conditions="held-out 150-question set written by the course staff", lim="Course evaluation set; single run.", tags=("AI", "LLM", "NLP")),
    claim(8, "PRJ-EXRAG", "Generated answers with inline source citations from the top-5 retrieved passages using an LLM.", ["SKL-llm", "SKL-grounded-generation", "SKL-rag"], [5, 7],
          contrib="team_implementation", own=TEAM, tags=("AI", "LLM")),
    claim(14, "PRJ-EXRAG", "Fine-tuned the 22M-parameter MiniLM retriever in PyTorch with a contrastive loss on 3,000 in-domain question-passage pairs.",
          ["SKL-pytorch", "SKL-fine-tuning", "SKL-sentence-transformers", "SKL-deep-learning"], [5, 6], contrib="team_implementation", own=TEAM,
          metric_name="training pairs", metric_value=3000, metric_unit="pairs", evaluation_conditions="in-domain pairs built from course Q&A logs",
          lim="Course data; single run.", tags=("AI", "ML", "NLP")),
    claim(15, "PRJ-EXAGENT", "Packaged the agent as a Docker container and deployed it on Google Cloud Run behind an authenticated endpoint.",
          ["SKL-docker", "SKL-cloud-run", "SKL-gcp", "SKL-model-deployment"], [10], contrib="ai_assisted_under_direction", own=AI,
          technical_context="personal deployment", evaluation_kind="production_check", lim="Personal deployment; low traffic.", tags=("MLOPS", "CLOUD", "AI")),
    claim(9, "PRJ-EXCHURN", "Engineered 35 behavioural features from 50,000 customer records.", ["SKL-feature-engineering", "SKL-pandas", "SKL-data-cleaning"], [8],
          metric_name="features", metric_value=35, metric_unit="features", denominator="50,000 records", evaluation_conditions="public course dataset", lim="Public course dataset.", tags=("ML", "DATA")),
    claim(10, "PRJ-EXCHURN", "Trained a LightGBM classifier reaching 0.86 ROC-AUC on a held-out test split.", ["SKL-lightgbm", "SKL-classification", "SKL-model-evaluation"], [9],
          metric_name="ROC-AUC", metric_value=0.86, evaluation_conditions="20% stratified held-out split", lim="Single split; course dataset.", tags=("ML", "DATA")),
    claim(11, "PRJ-EXAGENT", "Designed a tool-calling study-planner agent with 5 tools and schema-validated JSON outputs.", ["SKL-tool-calling", "SKL-agents", "SKL-structured-outputs", "SKL-pydantic"], [10],
          contrib="ai_assisted_under_direction", own=AI, metric_name="tools", metric_value=5, metric_unit="tools", evaluation_conditions="tools registered in the agent", tags=("AI", "AGENTIC", "LLM")),
    claim(12, "PRJ-EXAGENT", "Added guardrails that rejected 47 of 50 adversarial prompt-injection test cases.", ["SKL-security", "SKL-llm-evaluation"], [11],
          contrib="ai_assisted_under_direction", own=AI, metric_name="injection cases rejected", metric_value=47, denominator="50 synthetic cases",
          evaluation_conditions="synthetic adversarial test set written by the candidate", lim="Synthetic test cases, not a security audit.", tags=("AI", "AGENTIC")),
    claim(13, "PRJ-EXAGENT", "Evaluated plan quality on 40 scripted student scenarios with an automated rubric.", ["SKL-llm-evaluation", "SKL-pytest"], [11],
          contrib="ai_assisted_under_direction", own=AI, metric_name="scenarios", metric_value=40, evaluation_conditions="scripted scenarios with an automated rubric", lim="Scripted scenarios; rubric-based, not user study.", tags=("AI", "LLM")),
]
bullets = [
    bullet(1, "PRJ-EXAPI", [1, 2], "Built a FastAPI backend (24 endpoints) with PostgreSQL row-level security on 6 tables.",
           "Built a FastAPI backend with 24 REST endpoints and per-user PostgreSQL row-level security on 6 tables.", [1, 4], "", nums=("24", "6")),
    bullet(2, "PRJ-EXAPI", [3, 4], "Automated 120 pytest tests in GitHub Actions; deployed with Docker to Azure Container Apps.",
           "Automated 120 pytest tests in GitHub Actions on every pull request and deployed the API with Docker to Azure Container Apps.", [2, 3],
           "Count from CI run #42.", tags=("SWE", "MLOPS"), nums=("120",)),
    bullet(3, "PRJ-EXAPI", [5], "Cut p95 latency from 420 ms to 180 ms in a synthetic staging load test by adding profiled indexes.",
           "Cut p95 API latency from 420 ms to 180 ms in a synthetic staging load test by adding indexes identified through query profiling.", [3],
           "Synthetic load test, not production traffic.", nums=("420", "180")),
    bullet(4, "PRJ-EXRAG", [6, 7], "Built hybrid BM25 + MiniLM retrieval in a team of 3, raising Recall@5 from 0.61 to 0.78 (150 questions, single-run).",
           "In a team of 3, built hybrid BM25 + MiniLM retrieval over 2,400 course documents, raising Recall@5 from 0.61 to 0.78 on a 150-question set (single-run).",
           [5, 6], "Course evaluation set; single run.", tags=("AI", "LLM", "NLP"), nums=("3", "0.61", "0.78", "150", "2,400")),
    bullet(5, "PRJ-EXRAG", [8], "Generated cited LLM answers from the top-5 retrieved passages.",
           "Generated LLM answers with inline source citations from the top-5 retrieved passages.", [5, 7], "", tags=("AI", "LLM"), nums=("5",)),
    bullet(9, "PRJ-EXRAG", [14], "Fine-tuned the MiniLM retriever in PyTorch on 3,000 question-passage pairs (contrastive loss, single-run).",
           "Fine-tuned the MiniLM retriever in PyTorch with a contrastive loss on 3,000 in-domain question-passage pairs (single-run).",
           [5, 6], "Course data; single run.", tags=("AI", "ML", "NLP"), nums=("3,000",)),
    bullet(10, "PRJ-EXAGENT", [15], "Deployed the agent with Docker on Google Cloud Run behind an authenticated endpoint.",
           "Packaged the agent as a Docker container and deployed it on Google Cloud Run behind an authenticated endpoint.", [10],
           "Personal deployment; low traffic.", tags=("MLOPS", "CLOUD", "AI")),
    bullet(6, "PRJ-EXCHURN", [9, 10], "Engineered 35 features from 50,000 records; LightGBM reached 0.86 ROC-AUC on a held-out split.",
           "Engineered 35 behavioural features from 50,000 customer records and trained a LightGBM classifier reaching 0.86 ROC-AUC on a 20% held-out split.",
           [8, 9], "Single split; course dataset.", tags=("ML", "DATA"), nums=("35", "50,000", "0.86", "20")),
    bullet(7, "PRJ-EXAGENT", [11], "Designed a 5-tool study-planner agent with schema-validated JSON outputs.",
           "Designed a tool-calling study-planner agent with 5 tools and schema-validated JSON outputs (Pydantic).", [10], "", tags=("AI", "AGENTIC"), nums=("5",)),
    bullet(8, "PRJ-EXAGENT", [12, 13], "Specified guardrails that rejected 47 of 50 synthetic prompt-injection cases; evaluated 40 scenarios.",
           "Specified guardrails that rejected 47 of 50 synthetic prompt-injection cases and evaluated plan quality on 40 scripted scenarios.",
           [11], "Synthetic test cases, not a security audit.", tags=("AI", "AGENTIC"), nums=("47", "50", "40")),
]
restrictions = [
    {"schema_version": 1, "restriction_id": "RST-ALX-01", "kind": "never_claim", "rule": "Never claim Kubernetes experience.", "pattern": "\\bkubernetes\\b",
     "reason": "No evidence in this KB.", "applies_to": []},
    {"schema_version": 1, "restriction_id": "RST-ALX-02", "kind": "never_claim", "rule": "Never present a course project as employment.",
     "pattern": "\\bintern(ship)? at example university\\b", "reason": "Projects are not employment.", "applies_to": []},
]
display = {"_doc": "How each project is printed (title, dates, context line, stack, link, section).",
           "PRJ-EXAPI": {"title": "Evidence Tracker API", "dates": "Jan – May 2026", "context": "Independent project", "stack": ["FastAPI", "PostgreSQL", "Docker"], "url": "https://example.com/evidence-tracker", "section": "projects"},
           "PRJ-EXRAG": {"title": "Course Q&A Retrieval Assistant", "dates": "Sep – Dec 2025", "context": "NLP course project · team of 3", "stack": ["Sentence Transformers", "BM25"], "url": None, "section": "projects"},
           "PRJ-EXCHURN": {"title": "Churn Prediction Model", "dates": "Feb – Apr 2025", "context": "Machine learning course project", "stack": ["LightGBM", "pandas"], "url": None, "section": "projects"},
           "PRJ-EXAGENT": {"title": "Study Planner Agent", "dates": "Jun – Aug 2026", "context": "Independent project", "stack": ["Claude API", "Pydantic"], "url": None, "section": "projects"}}
profile = {"header": {"name": "Alex Rivera", "location": "Springfield, USA", "phone": "(555) 010-0000", "email": "alex@example.com",
                      "links": [{"label": "github.com/example", "url": "https://github.com/example"},
                                {"label": "linkedin.com/in/example", "url": "https://www.linkedin.com/in/example"}]},
           "education": [{"school": "Example University", "place": "Springfield, USA", "degree": "M.S. Computer Science", "dates": "Aug 2025 – May 2027 (expected)", "status": "in_progress"},
                         {"school": "Example Institute of Technology", "place": "Springfield, USA", "degree": "B.S. Computer Science", "dates": "2021 – 2025", "status": "completed"}],
           "experience": []}
presentation = {"_doc": "Per-candidate presentation facts used by rai3/profile.py. All fields optional.",
                "degree_line": "M.S. Computer Science, Example University (expected May 2027)",
                "graduation_note": "May 2027",
                "coursework": {"default": ["Machine Learning", "Natural Language Processing", "Distributed Systems"]},
                "global_projects": [], "no_developed_projects": {},
                "bachelor_degree_note": "B.S. Computer Science, Example Institute of Technology (2025)"}
constraints = {"_privacy": "Self-reported; read locally, never sent to a model, never printed in documents.",
               "status": "self_reported", "citizen_of": [], "authorized_without_sponsorship": [],
               "requires_sponsorship": {"US": True, "CA": True, "UK": True, "DE": True, "AE": True, "AU": True},
               "holds_security_clearance": False, "languages": ["English"],
               "availability": {"employment_type": "full-time", "coursework_completion": "2027-05-31", "degree_conferral": "2027-05-31",
                                "note": "Available from June 2027"},
               "united_states": {"standing_form_answers": {"authorized_to_work": "Yes (student work authorization; verify per role)",
                                                           "requires_sponsorship_now_or_future": "Yes"}}}
priors = {"_doc": "Optional: per resume template, how strongly to prefer each project (0-1; default 0.3).",
          "A_AI_ML_ENGINEER": {"PRJ-EXRAG": 1.0, "PRJ-EXAGENT": 0.9, "PRJ-EXCHURN": 0.7, "PRJ-EXAPI": 0.6},
          "D_SOFTWARE_ENGINEER": {"PRJ-EXAPI": 1.0, "PRJ-EXAGENT": 0.7, "PRJ-EXRAG": 0.6}}

if OUT.exists():
    shutil.rmtree(OUT)
st = OUT / "_staging" / SH
st.mkdir(parents=True)
for name, rows in (("projects", projects), ("claims", claims), ("bullets", bullets), ("evidence", evidence), ("restrictions", restrictions)):
    (st / f"{name}.jsonl").write_text("".join(J(r) + "\n" for r in rows))
for rel, obj in (("00_PROFILE/MASTER_CAREER_PROFILE.json", profile), ("00_PROFILE/RESUME_PRESENTATION.json", presentation),
                 ("02_EMPLOYMENT/EMPLOYMENT_CONSTRAINTS.json", constraints), ("16_ROLE_MAPPINGS/project_priors.json", priors),
                 ("17_RESUME_TEMPLATES/project_display.json", display)):
    (OUT / rel).parent.mkdir(parents=True, exist_ok=True)
    (OUT / rel).write_text(json.dumps(obj, indent=2, ensure_ascii=False) + "\n")
(st / "PROJECT_PRJ-EXAPI.md").write_text("# Evidence Tracker API (example)\n\nProblem: track evidence records per user securely.\n"
                                          "Architecture: FastAPI + PostgreSQL (row-level security) in Docker on Azure Container Apps; CI on GitHub Actions.\n"
                                          "Results: 24 endpoints, 120 tests, RLS on 6 tables, p95 420 ms -> 180 ms in a staging load test.\n")
print("wrote", OUT)

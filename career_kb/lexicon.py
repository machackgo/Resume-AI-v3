"""Technology-term lexicon for requirement parsing (term -> aliases).

Used to detect named technologies in a job requirement so coverage can report each named technology
as present / theoretical / missing. Covers both technologies the candidate has and common ones the
candidate may lack; membership here says nothing about the candidate.
"""
import re

TECH_TERMS: dict[str, list[str]] = {
    "python": ["python"], "java": ["java"], "c++": ["c++", "cpp"], "c": ["c language", "ansi c"], "go": ["golang", "go"],
    "rust": ["rust"], "scala": ["scala"], "typescript": ["typescript", "ts"], "javascript": ["javascript", "js"],
    "sql": ["sql"], "bash": ["bash", "shell scripting"], "cuda": ["cuda"], "triton": ["triton"],
    "pytorch": ["pytorch", "torch"], "tensorflow": ["tensorflow"], "jax": ["jax"], "keras": ["keras"],
    "scikit-learn": ["scikit-learn", "sklearn"], "xgboost": ["xgboost"], "lightgbm": ["lightgbm"],
    "hugging face": ["hugging face", "huggingface", "transformers library"], "peft": ["peft"],
    "lora": ["lora"], "qlora": ["qlora"], "deepspeed": ["deepspeed"], "fsdp": ["fsdp"], "megatron": ["megatron"],
    "vllm": ["vllm"], "tensorrt": ["tensorrt", "tensorrt-llm"], "onnx": ["onnx"],
    "langchain": ["langchain"], "llamaindex": ["llamaindex", "llama index"], "langgraph": ["langgraph"],
    "rag": ["rag", "retrieval-augmented generation", "retrieval augmented generation"],
    "vector database": ["vector database", "vector db", "vector store"], "pgvector": ["pgvector"],
    "pinecone": ["pinecone"], "faiss": ["faiss"], "weaviate": ["weaviate"], "elasticsearch": ["elasticsearch"],
    "rlhf": ["rlhf"], "grpo": ["grpo"], "ppo": ["ppo"], "dpo": ["dpo"],
    "reinforcement learning": ["reinforcement learning"], "knowledge distillation": ["knowledge distillation", "distillation"],
    "fastapi": ["fastapi"], "flask": ["flask"], "django": ["django"], "node.js": ["node.js", "nodejs", "node"],
    "react": ["react", "react.js"], "next.js": ["next.js", "nextjs"], "graphql": ["graphql"], "grpc": ["grpc"],
    "postgresql": ["postgresql", "postgres"], "mysql": ["mysql"], "mongodb": ["mongodb"], "redis": ["redis"],
    "sqlite": ["sqlite"], "supabase": ["supabase"], "bigquery": ["bigquery"], "snowflake": ["snowflake"],
    "databricks": ["databricks"], "spark": ["spark", "pyspark", "apache spark"], "kafka": ["kafka"],
    "airflow": ["airflow"], "dbt": ["dbt"], "flink": ["flink"], "hadoop": ["hadoop"],
    "docker": ["docker", "containerization", "containers"], "kubernetes": ["kubernetes", "k8s"],
    "helm": ["helm"], "terraform": ["terraform"], "ansible": ["ansible"], "pulumi": ["pulumi"],
    "azure ml": ["azure ml", "azureml", "azure machine learning"], "imitation learning": ["imitation learning", "behavior cloning", "behaviour cloning"],
    "distributed systems": ["distributed systems", "distributed system"], "cuda kernels": ["cuda kernel", "cuda kernels", "custom kernels"],
    "aws": ["aws", "amazon web services"], "sagemaker": ["sagemaker"], "gcp": ["gcp", "google cloud"],
    "vertex ai": ["vertex ai"], "azure": ["azure"], "github actions": ["github actions"], "jenkins": ["jenkins"],
    "ci/cd": ["ci/cd", "continuous integration", "ci pipelines"], "mlflow": ["mlflow"], "kubeflow": ["kubeflow"],
    "weights & biases": ["weights & biases", "wandb", "w&b"], "prometheus": ["prometheus"], "grafana": ["grafana"],
    "datadog": ["datadog"], "slurm": ["slurm"], "linux": ["linux"], "git": ["git"],
    "pytest": ["pytest"], "playwright": ["playwright"], "selenium": ["selenium"],
    "opencv": ["opencv"], "ros": ["ros", "ros2"], "raspberry pi": ["raspberry pi"],
    "tableau": ["tableau"], "power bi": ["power bi"], "excel": ["excel"],
    "security clearance": ["security clearance", "ts/sci", "secret clearance"],
    "phd": ["phd", "ph.d"], "publications": ["first-author", "publications at", "neurips", "icml", "iclr"],
}

_COMPILED = {t: [re.compile(r"(?<![\w+#.-])" + re.escape(a) + r"(?![\w+#-])", re.I) for a in al]
             for t, al in TECH_TERMS.items()}
# Short aliases that are ordinary English words are matched case-sensitively in their technical form.
_CASE_SENSITIVE = {"go": re.compile(r"\bGo\b(?! (?:to|beyond|above|through)\b)"), "c": re.compile(r"(?<![\w+#])C(?![\w+#])(?=[,/ )]|$)"),
                   "node": re.compile(r"\bNode\b"), "ts": re.compile(r"\bTS\b"), "js": re.compile(r"\bJS\b"),
                   "torch": re.compile(r"\btorch\b"), "containers": re.compile(r"\bcontainers\b", re.I),
                   "distillation": re.compile(r"\bdistillation\b", re.I), "excel": re.compile(r"\b(MS |Microsoft )?Excel\b(?! at| in)")}


# A more specific term whose match contains the general one: drop the general term unless it also occurs on its own.
SUBSUMES = {"azure ml": "azure", "cuda kernels": "cuda", "pgvector": "vector database"}


def find_terms(text: str) -> list[str]:
    """Return technology terms named in text (lexicon keys), in lexicon order."""
    out = []
    for term, pats in _COMPILED.items():
        for alias, p in zip(TECH_TERMS[term], pats):
            hit = _CASE_SENSITIVE[alias].search(text) if alias in _CASE_SENSITIVE else p.search(text)
            if hit:
                out.append(term)
                break
    for specific, general in SUBSUMES.items():
        if specific in out and general in out:
            rest = text
            for a in TECH_TERMS[specific]:
                rest = re.sub(re.escape(a), " ", rest, flags=re.I)
            if not any(p.search(rest) for p in _COMPILED[general]):
                out.remove(general)
    if "knowledge distillation" in out and "qlora" in out and "lora" in out and not re.search(r"(?<!q)lora", text, re.I):
        out.remove("lora")
    if "qlora" in out and "lora" in out and not re.search(r"(?<![qQ])LoRA|(?<![qQ])lora", text):
        out.remove("lora")
    return out


# Requirement qualifiers that project evidence can never satisfy (checked before any retrieval-based upgrade).
QUALIFIERS = [
    ("years_of_experience", re.compile(r"\b(extensive|several|multiple|many) years\b|\b(\d+|one|two|three|four|five|six|seven|eight|ten)\s*(?:(?:-|–|to)\s*\d+\s*)?\+?\s*(?:or more\s+)?(?:years?|yrs)\b", re.I)),
    ("industry_employment", re.compile(r"\b(industry|professional|paid|full[- ]time|commercial)\s+(work\s+)?(experience|employment|engineering experience)|"
                                       r"\b(employment|internship|work experience)\b|\bfast-paced,? high-growth\b", re.I)),
    ("customer_facing", re.compile(r"\b(enterprise\s+)?customers?\b|\bclient-facing\b|\bcustomer-facing\b", re.I)),
    ("financial_performance", re.compile(r"\bprofitab|\breal (capital|money)\b|\balpha\b|\bbeat the market\b", re.I)),
    ("advanced_degree", re.compile(r"\bph\.?\s?d\b|\bdoctorate\b", re.I)),
    ("publications", re.compile(r"\bpublications?\b|\bfirst[- ]author\b|\b(neurips|icml|iclr|acl|cvpr)\b|"
                                r"\bpublish(ed|ing)? (research|papers?)\b|\bpeer[- ]reviewed\b|\btop (ml |ai )?(venues|conferences)\b", re.I)),
    ("oss_contribution", re.compile(r"\bcontribut\w*\s+(to|in)\s+(\w+\s+){0,3}(oss|open[- ]source|upstream|projects?\s+such\s+as)\b|\b(oss|open[- ]source) contribut", re.I)),
    ("non_engineering_partners", re.compile(r"\b(sales|finance|support|people|marketing|legal|hr|operations) teams?\b|\bbusiness (operations|stakeholders|partners)\b", re.I)),
    ("production_scale", re.compile(r"\bat scale\b|\breal users\b|\bmillions of\b|\bhigh[- ]traffic\b|\bserving (users|customers)\b", re.I)),
    ("clearance", re.compile(r"\bclearance\b|\bts/sci\b", re.I)),
    ("people_management", re.compile(r"\b(manag(e|ing)|led)\s+(a\s+)?team of\b|\bpeople manag|\bdirect reports\b", re.I)),
]
DEGREE = re.compile(r"\b(bachelor'?s?|b\.?s\.?|bs/ms|master'?s?|m\.?s\.?|degree)\b", re.I)
DISJUNCTION = re.compile(r"\b(or|e\.g\.|such as|any of|one of|like|including|any part of|for example|of (your )?choice|etc)\b|/|\.\.\.|…", re.I)
# A clause describing the employer's stack, not a requirement on the candidate ("We work mostly in Java and Go").
STACK_CONTEXT = re.compile(r"\bwe (work|build|code|write)\b[^.]{0,30}\b(in|with)\b|\bour (tech(nology)? )?stack\b|\bnew (programming )?languages can be learned\b", re.I)

# Hard qualifiers can never be met by project evidence -> not_demonstrated. Soft ones cap support at "adjacent".
HARD_QUALIFIERS = {"logistics", "years_of_experience", "industry_employment", "financial_performance", "advanced_degree", "publications",
                   "clearance", "people_management"}

# Behavioural / attitude requirements: project text is at best indirect evidence (interview topic, not a resume claim).
BEHAVIOURAL = re.compile(r"\b(communicat\w*|collaborat\w*|team player|agency|initiative|ownership mindset|own your work|ambigu\w*|"
                         r"priorit\w*|adapt\w*|thrive|passion\w*|curious|curiosity|excited|enthusias\w*|eager|growth mindset|"
                         r"self-starter|proactive|holistic\w*|empath\w*|care about|humble|feedback|mentor\w*|chaos|fast learner|"
                         r"learn quickly|willing(ness)? to|desire to|interest in|heard of)\b", re.I)

# Generic capability phrases -> the specific skills that evidence them (expansion is general -> any listed specific skill
# the candidate has; it never asserts an unlisted specific technology). Reviewed 2026-12-12 on calibration errors only.
CONCEPTS: dict[str, tuple[re.Pattern, tuple[str, ...]]] = {
    "programming": (re.compile(r"\b(programming|coding skills|coding|software development|write (clean|production) code)\b", re.I),
                    ("SKL-python", "SKL-typescript", "SKL-sql")),
    "ml_framework": (re.compile(r"\b(ml|machine learning|deep learning) frameworks?\b", re.I), ("SKL-pytorch", "SKL-hugging-face-transformers", "SKL-scikit-learn")),
    "llms": (re.compile(r"\b(llms?|large language models?|foundation models?|generative ai|genai)\b", re.I),
             ("SKL-llm", "SKL-llm-post-training", "SKL-qlora", "SKL-lora", "SKL-knowledge-distillation", "SKL-llm-evaluation", "SKL-rag")),
    "fine_tuning": (re.compile(r"\b(fine[- ]?tun\w*|post[- ]training|adapters?)\b", re.I), ("SKL-fine-tuning", "SKL-lora", "SKL-qlora", "SKL-peft")),
    "data_analysis": (re.compile(r"\b(analytical skills|work with data|data analysis|analy[sz]e data|statistical analysis|statistics)\b", re.I),
                      ("SKL-statistical-analysis", "SKL-pandas", "SKL-feature-engineering", "SKL-bootstrap-statistics")),
    "api_design": (re.compile(r"\b(api design|apis?|rest(ful)?|web services?|backend services?)\b", re.I), ("SKL-rest-api", "SKL-fastapi")),
    "async": (re.compile(r"\b(asynchronous|async|concurren\w*)\b", re.I), ("SKL-concurrency",)),
    "performance": (re.compile(r"\b(performance optimi[sz]ation|optimi[sz]e performance|latency|memory optimi[sz]ation)\b", re.I),
                    ("SKL-gpu-memory-engineering", "SKL-inference-optimization")),
    "prod_change_safety": (re.compile(r"\b(safely update production|database migrations?|schema migrations?|code review)\b", re.I),
                           ("SKL-database-migrations", "SKL-ci-cd")),
    "evaluation": (re.compile(r"\b(evaluat\w+ (models?|llms?)|model evaluation|benchmark\w*|evals?)\b", re.I),
                   ("SKL-model-evaluation", "SKL-llm-evaluation")),
    "experimentation": (re.compile(r"\b(experiment\w*|research rigor|engineering rigor|reproducib\w*|ablation\w*)\b", re.I),
                        ("SKL-experiment-design", "SKL-reproducibility", "SKL-research-methodology")),
    "leading_projects": (re.compile(r"\blead(ing)? (small )?projects\b|\bproject lead\b|\bled (a|the) (project|team)\b", re.I), ("SKL-technical-planning",)),
    "specialization": (re.compile(r"\b(frontend|front-end|backend|back-end|infrastructure)\b", re.I),
                       ("SKL-nextjs", "SKL-react", "SKL-fastapi", "SKL-docker", "SKL-azure-container-apps")),
    "ml_general": (re.compile(r"\b(machine learning|ml models?|ml systems?|ml pipelines?)\b", re.I), ("SKL-machine-learning",)),
    "retrieval": (re.compile(r"\b(retrieval|semantic search|search systems?|information retrieval)\b", re.I),
                  ("SKL-rag", "SKL-vector-search", "SKL-hybrid-retrieval", "SKL-bm25")),
    "agents": (re.compile(r"\b(agents?|agentic|tool[- ]use|tool[- ]calling)\b", re.I), ("SKL-agents", "SKL-tool-calling")),
    "cloud": (re.compile(r"\b(cloud platforms?|cloud (services|infrastructure|deployment))\b", re.I), ("SKL-gcp", "SKL-aws", "SKL-azure")),
    "testing": (re.compile(r"\b(testing|unit tests?|test coverage|automated tests?)\b", re.I), ("SKL-unit-testing", "SKL-e2e-testing", "SKL-pytest")),
    "society": (re.compile(r"\b(technology and society|responsible ai|ai ethics|ethical)\b", re.I), ("SKL-responsible-ai",)),
}


def concepts(text: str) -> list[str]:
    return [name for name, (rx, _) in CONCEPTS.items() if rx.search(text)]


# Upper bounds on experience ("less than two years", "no more than 18 months", "new grad") are met by a student.
EXPERIENCE_CAP = re.compile(r"\b(less than|fewer than|no more than|at most|up to|under)\s+\S+\s+(years?|months?)\b|\b0\s*(-|–|to)\s*\d+\s+years?\b|"
                            r"\b(fresh|new|recent)[- ]grad(uate)?s?\b|\blimited (professional|industry) experience\b|\bearly[- ]career\b", re.I)
# Employment asked as one alternative among research/projects/open source: the other alternatives can satisfy it.
EMPLOYMENT_ALTERNATIVE = re.compile(r"\b(research|projects?|coursework|open[- ]source|side[- ]projects?|hackathons?)\b[^.]{0,60}\bor\b|"
                                    r"\bor\b[^.]{0,60}\b(research|projects?|coursework|open[- ]source|side[- ]projects?|hackathons?)\b", re.I)
# Non-skill eligibility conditions (cannot be evidenced by projects; the owner decides).
LOGISTICS = re.compile(r"\b(travel|in[- ]person|on[- ]?site|in (the )?office|relocat\w*|coordination hours|time ?zone|citizen\w*|"
                       r"work authori[sz]ation|visa|sponsorship|fluen(t|cy) in (?!python|sql)\w+|days a week|graduat\w+ (by|between|in) )\b", re.I)


POST_HOC_V21 = {"oss_contribution", "non_engineering_partners"}


def qualifiers(text: str, rules: str = "v2.1") -> list[str]:
    out = [name for name, rx in QUALIFIERS if rx.search(text) and (rules != "v2" or name not in POST_HOC_V21)]
    if LOGISTICS.search(text):
        out.append("logistics")
    if EXPERIENCE_CAP.search(text):
        out = [q for q in out if q not in ("years_of_experience", "industry_employment")]
    if "industry_employment" in out and EMPLOYMENT_ALTERNATIVE.search(text):
        out.remove("industry_employment")
    if "years_of_experience" in out and years_required(text) == 0:     # "0-2 years", "less than two years": met
        out.remove("years_of_experience")
    return out


_NUM = {"zero": 0, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8, "ten": 10}
_YEARS = re.compile(r"(?P<lt>less than|fewer than|under|up to|no more than|at most)?\s*(?P<a>\d+|zero|one|two|three|four|five|six|seven|eight|ten)"
                    r"(?:\s*(?:-|–|to)\s*(?P<b>\d+))?\s*\+?\s*(?:or more\s+)?(?:years?|yrs)\b", re.I)


def years_required(text: str):
    """Minimum years of experience a requirement demands: 0 for "0-2 years" / "less than two years", None if no years."""
    best = None
    for m in _YEARS.finditer(text):
        a = int(m["a"]) if m["a"].isdigit() else _NUM[m["a"].lower()]
        n = 0 if m["lt"] else a
        best = n if best is None else max(best, n)
    return best


# ---------------------------------------------------------------- experience requirement classification (Phase 3)
_EQUIV = re.compile(r"or equivalent|equivalent (practical |academic |project |hands-on )?experience|academic or (industry|professional)|"
                    r"(industry|professional) or academic|academic (and|or) industry|including (academic|graduate|research|internship)|"
                    r"(academic|research|graduate|project|internship|open[- ]source)[^.;]{0,50}\b(count|counts|accepted|considered|qualif\w*|is fine|welcome)\b", re.I)
_FLEX = re.compile(r"\btypically\b|\bideally\b|\busually\b|\bpreferably\b|\bor so\b|\broughly\b|\bwe care more about\b|"
                   r"\bnot a hard requirement\b|\bguideline\b|\bflexible\b|\bif you have less\b", re.I)
_PROFESSIONAL = re.compile(r"\b(professional|industry|industrial|full[- ]time|work|working|paid|commercial|post[- ]graduat\w+)\b[^.;]{0,25}\bexperience\b|"
                           r"\byears?\b[^.;]{0,30}\b(as an? |in an? )?(software|engineering|development|developer|data science|ml|machine learning|"
                           r"research|product)\b[^.;]{0,20}\b(experience|role|engineer)\b|\bexperience (as|working as) an?\b", re.I)


def experience_requirement(text: str, mandatory: bool = True) -> dict | None:
    """Classify a years-of-experience requirement. Never converts project or course duration into professional years.
    kind: cap_met | preferred_only | mandatory_with_equivalent | flexible | mandatory_professional | mandatory_skill_years."""
    yrs = years_required(text)
    if yrs is None:
        return None
    if yrs == 0 or EXPERIENCE_CAP.search(text):
        return {"kind": "cap_met", "years": yrs}
    if not mandatory:
        return {"kind": "preferred_only", "years": yrs}
    if _EQUIV.search(text):
        return {"kind": "mandatory_with_equivalent", "years": yrs}
    if _FLEX.search(text):
        return {"kind": "flexible", "years": yrs}
    if _PROFESSIONAL.search(text):
        return {"kind": "mandatory_professional", "years": yrs}
    return {"kind": "mandatory_skill_years", "years": yrs}

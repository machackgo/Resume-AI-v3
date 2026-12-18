"""Skill taxonomy: id -> (display name, category, aliases). Ids not listed get a derived name and
category 'other'; the build report lists them so the taxonomy can be extended. Presence here means
nothing about the candidate: proficiency is derived only from evidence-linked claims."""

T = {}


def add(cat, *rows):
    for sid, name, *aliases in rows:
        T["SKL-" + sid] = {"name": name, "category": cat, "aliases": list(aliases)}


add("language",
    ("python", "Python"), ("typescript", "TypeScript", "ts"), ("javascript", "JavaScript", "js"), ("sql", "SQL"),
    ("bash", "Bash", "shell scripting", "shell"), ("java", "Java"), ("c", "C"), ("cpp", "C++", "c++"), ("r", "R"),
    ("html-css", "HTML/CSS", "html", "css"), ("latex", "LaTeX"))
add("ml-framework",
    ("pytorch", "PyTorch", "torch"), ("tensorflow", "TensorFlow"), ("keras", "Keras"),
    ("scikit-learn", "scikit-learn", "sklearn"), ("lightgbm", "LightGBM"), ("xgboost", "XGBoost"),
    ("hugging-face-transformers", "Hugging Face Transformers", "hugging face", "huggingface", "transformers"),
    ("peft", "PEFT"), ("bitsandbytes", "bitsandbytes"), ("trl", "TRL"), ("sentence-transformers", "Sentence Transformers"),
    ("numpy", "NumPy"), ("pandas", "pandas"), ("matplotlib", "Matplotlib"), ("opencv", "OpenCV"), ("gradio", "Gradio"),
    ("streamlit", "Streamlit"), ("accelerate", "Accelerate"), ("vllm", "vLLM"), ("mediapipe", "MediaPipe"))
add("ml-technique",
    ("machine-learning", "Machine learning"), ("deep-learning", "Deep learning"), ("nlp", "NLP", "natural language processing"),
    ("computer-vision", "Computer vision"), ("llm", "LLMs", "large language models", "llm"),
    ("lora", "LoRA"), ("qlora", "QLoRA"), ("fine-tuning", "Fine-tuning", "fine tuning", "sft", "supervised fine-tuning"),
    ("quantization", "Quantization", "nf4", "4-bit quantization", "fp8"), ("knowledge-distillation", "Knowledge distillation", "distillation"),
    ("llm-post-training", "LLM post-training", "post-training"), ("reinforcement-learning", "Reinforcement learning", "rl", "deep reinforcement learning"),
    ("cnn", "CNNs", "convolutional neural networks"), ("transformers-architecture", "Transformer architecture"),
    ("object-detection", "Object detection"), ("classification", "Classification"), ("multi-label-classification", "Multi-label classification"),
    ("recommendation-systems", "Recommendation systems", "recommender systems"), ("feature-engineering", "Feature engineering"),
    ("model-evaluation", "Model evaluation", "evaluation", "evals"), ("experiment-design", "Experimental design", "ablation"),
    ("statistical-analysis", "Statistical analysis", "statistics"), ("time-series", "Time series"),
    ("reasoning-models", "Reasoning models"), ("inference-optimization", "LLM inference optimization", "llm inference"),
    ("gpu-memory-engineering", "GPU memory engineering", "gpu memory"), ("prompt-engineering", "Prompt engineering", "prompt design"),
    ("structured-outputs", "Structured outputs", "json schema outputs"), ("speech-to-text", "Speech-to-text", "whisper", "asr"),
    ("semantic-similarity", "Semantic similarity"), ("multiple-instance-learning", "Multiple-instance learning", "mil"),
    ("data-leakage-prevention", "Data-leakage prevention", "leakage prevention"))
add("genai-systems",
    ("rag", "RAG", "retrieval-augmented generation", "retrieval augmented generation"), ("embeddings", "Embeddings", "vector embeddings"),
    ("vector-search", "Vector search", "vector database", "vector store", "semantic search"), ("bm25", "BM25"),
    ("hybrid-retrieval", "Hybrid retrieval", "reciprocal rank fusion", "rrf"), ("reranking", "Reranking", "cross-encoder"),
    ("agents", "AI agents", "agentic ai", "llm agents", "agent orchestration", "agentic"), ("tool-calling", "Tool calling", "function calling"),
    ("multi-agent-systems", "Multi-agent systems", "multi-agent orchestration"), ("agent-memory", "Agent memory"),
    ("llm-evaluation", "LLM evaluation", "llm evals"), ("grounded-generation", "Evidence-grounded generation", "grounding", "hallucination prevention"),
    ("claude-api", "Claude API", "anthropic api"), ("openai-api", "OpenAI API"), ("qwen", "Qwen models"), ("gemma", "Gemma models"))
add("backend-web",
    ("fastapi", "FastAPI"), ("rest-api", "REST APIs", "rest", "restful apis", "api design"), ("nextjs", "Next.js", "nextjs"),
    ("react", "React", "react.js"), ("tailwind", "Tailwind CSS", "tailwind"), ("nodejs", "Node.js", "node.js"),
    ("chrome-extensions", "Chrome extensions", "manifest v3"), ("authentication", "Authentication and authorization", "auth", "oauth"),
    ("pydantic", "Pydantic"), ("websockets", "WebSockets"), ("ffmpeg", "FFmpeg"), ("full-stack", "Full-stack development", "full stack"))
add("data",
    ("postgresql", "PostgreSQL", "postgres"), ("supabase", "Supabase"), ("sqlite", "SQLite"), ("row-level-security", "Row-level security", "rls"),
    ("full-text-search", "Full-text search"), ("database-migrations", "Database migrations", "schema migrations"),
    ("bigquery", "BigQuery"), ("etl", "ETL", "data pipelines", "data pipeline"), ("data-validation", "Data validation"),
    ("data-cleaning", "Data cleaning", "data preprocessing"), ("exploratory-data-analysis", "Exploratory data analysis", "eda"), ("geospatial", "Geospatial analysis", "balltree", "haversine"),
    ("parquet", "Parquet"))
add("cloud-devops",
    ("docker", "Docker", "containerization", "containers"), ("github-actions", "GitHub Actions"), ("ci-cd", "CI/CD", "continuous integration"),
    ("azure", "Microsoft Azure", "azure"), ("azure-container-apps", "Azure Container Apps"), ("aws", "AWS", "amazon web services"),
    ("gcp", "Google Cloud", "gcp", "google cloud platform"), ("cloud-run", "Cloud Run"), ("vercel", "Vercel"), ("render", "Render"),
    ("hugging-face-spaces", "Hugging Face Spaces"), ("ghcr", "GitHub Container Registry", "container registry"),
    ("dns-tls", "DNS and TLS", "custom domains", "https"), ("terraform", "Terraform"), ("ansible", "Ansible"),
    ("infrastructure-as-code", "Infrastructure as code", "iac"), ("kubernetes", "Kubernetes", "k8s"),
    ("prometheus", "Prometheus"), ("grafana", "Grafana"), ("monitoring", "Monitoring", "observability"),
    ("mlops", "MLOps"), ("model-deployment", "Model deployment", "model serving"), ("model-versioning", "Model versioning"),
    ("launchd", "launchd"), ("linux", "Linux"), ("git", "Git", "github"), ("oracle-cloud", "Oracle Cloud", "oci"))
add("hpc",
    ("slurm", "Slurm"), ("hpc", "HPC", "high-performance computing"), ("apptainer", "Apptainer", "singularity"),
    ("cuda", "CUDA"), ("multi-gpu", "Two-GPU model-parallel training", "multi-gpu training", "multi-gpu"), ("checkpointing", "Checkpoint management", "checkpointing"),
    ("reproducibility", "Reproducibility", "reproducible ml"), ("sandboxing", "Sandboxed execution", "sandbox", "seatbelt"))
add("testing-security",
    ("pytest", "pytest"), ("playwright", "Playwright"), ("vitest", "Vitest"), ("react-testing-library", "React Testing Library"),
    ("e2e-testing", "End-to-end testing", "e2e testing"), ("regression-testing", "Regression testing"),
    ("unit-testing", "Unit testing", "automated testing", "test automation"), ("security", "Application security", "security"),
    ("threat-modeling", "Threat modeling"))
add("robotics",
    ("raspberry-pi", "Raspberry Pi"), ("lidar", "LiDAR"), ("robotics", "Robotics"), ("path-planning", "Path planning", "dijkstra"),
    ("graph-algorithms", "Graph algorithms"), ("simulation", "Simulation", "digital twin"), ("sensor-integration", "Sensor integration", "ultrasonic"))
add("cs-fundamentals",
    ("algorithms", "Algorithms and data structures", "data structures"), ("search-algorithms", "Search algorithms", "a*", "minimax", "alpha-beta"),
    ("system-design", "System design"), ("concurrency", "Concurrency", "asyncio"), ("backtesting", "Backtesting"),
    ("financial-data", "Financial data analysis"))

add("cloud-devops", ("aws-ecs", "AWS ECS Fargate", "ecs", "fargate"), ("cloud-sql", "Cloud SQL"),
    ("gcp-secret-manager", "GCP Secret Manager", "secret manager"), ("gcs", "Google Cloud Storage", "gcs"),
    ("vertex-ai", "Vertex AI"), ("docker-compose", "Docker Compose"), ("hugging-face-hub", "Hugging Face Hub"),
    ("macos-seatbelt", "macOS Seatbelt sandboxing"))
add("genai-systems", ("gemini-api", "Gemini API"), ("ollama", "Ollama"), ("llama-cpp", "llama.cpp"),
    ("claude-code", "AI coding agents (Claude Code)", "claude code", "ai-assisted development"))
add("ml-technique", ("class-imbalance", "Class-imbalance handling", "imbalanced data", "smote"),
    ("explainability", "Model explainability", "interpretability"), ("data-labeling", "Data labeling"),
    ("bootstrap-statistics", "Bootstrap confidence intervals", "bootstrap"),
    ("numerical-verification", "Numerical verification"))
add("ml-framework", ("imbalanced-learn", "imbalanced-learn"), ("unittest", "unittest"))
add("data", ("sqlalchemy", "SQLAlchemy"), ("google-maps-api", "Google Maps / Routes API"), ("alpaca-api", "Alpaca trading API"))
add("backend-web", ("threejs", "Three.js"))
add("robotics", ("embedded-serial-protocols", "Embedded serial protocols", "uart", "i2c"),
    ("safety-critical-design", "Safety-critical design", "fail-closed design"), ("robotics-simulation", "Robotics simulation"))
add("cs-fundamentals", ("debugging", "Debugging"), ("technical-writing", "Technical writing"),
    ("technical-planning", "Technical planning"), ("research-methodology", "Research methodology", "pre-registration"),
    ("linux-security", "Linux security", "seccomp"))

# Duplicate ids produced by different extractors -> canonical id (applied at merge time).
SKILL_ID_ALIASES = {
    "SKL-anthropic-api": "SKL-claude-api", "SKL-cross-encoder-reranking": "SKL-reranking",
    "SKL-fp8-quantization": "SKL-quantization", "SKL-geospatial-analysis": "SKL-geospatial",
    "SKL-google-cloud-run": "SKL-cloud-run", "SKL-gpu-memory-optimization": "SKL-gpu-memory-engineering",
    "SKL-llm-inference": "SKL-inference-optimization", "SKL-multi-gpu-training": "SKL-multi-gpu",
    "SKL-statistics": "SKL-statistical-analysis", "SKL-ai-assisted-development": "SKL-claude-code",
    # Integrator 2026-12-12 (calibration finding ADV-7): extractors tagged PyTorch GPU training as CUDA; no CUDA/C++
    # kernel code exists. CUDA programming stays unevidenced; the honest skill is GPU training via PyTorch.
    "SKL-cuda": "SKL-gpu-training",
}
add("ml-technique", ("behavior-cloning", "Behavior cloning", "imitation learning"),
    ("imbalanced-classification", "Imbalanced classification"), ("model-selection", "Model selection", "cross-validation"),
    ("responsible-ai", "Responsible AI", "ai ethics"))
add("cs-fundamentals", ("product-planning", "Product planning"))
add("hpc", ("gpu-training", "GPU training (PyTorch on CUDA devices)", "gpu training", "nvidia gpus"))
add("ml-technique", ("imitation-learning", "Imitation learning"))
add("cloud-devops", ("azure-ml", "Azure Machine Learning", "azure ml", "azureml"))
add("cs-fundamentals", ("distributed-systems", "Distributed systems"))

# Specific -> general implications (child skill evidence is also evidence for the parent). Only edges where every
# use of the child necessarily is a use of the parent. Never general -> specific, never lateral. Reviewed 2026-12-12.
IMPLIES: dict[str, tuple[str, ...]] = {
    "SKL-lora": ("SKL-fine-tuning",), "SKL-qlora": ("SKL-fine-tuning", "SKL-lora"), "SKL-peft": ("SKL-fine-tuning",),
    "SKL-fine-tuning": ("SKL-machine-learning",), "SKL-llm-post-training": ("SKL-llm",),
    "SKL-knowledge-distillation": ("SKL-machine-learning",),
    "SKL-pytorch": ("SKL-deep-learning",), "SKL-hugging-face-transformers": ("SKL-deep-learning",),
    "SKL-gpu-training": ("SKL-deep-learning",), "SKL-multi-gpu": ("SKL-gpu-training",),
    "SKL-deep-learning": ("SKL-machine-learning",), "SKL-scikit-learn": ("SKL-machine-learning",),
    "SKL-lightgbm": ("SKL-machine-learning",), "SKL-imbalanced-classification": ("SKL-classification",),
    "SKL-multi-label-classification": ("SKL-classification",), "SKL-classification": ("SKL-machine-learning",),
    "SKL-object-detection": ("SKL-computer-vision",), "SKL-mediapipe": ("SKL-computer-vision",),
    "SKL-opencv": ("SKL-computer-vision",), "SKL-llm": ("SKL-nlp",),
    "SKL-claude-api": ("SKL-llm",), "SKL-ollama": ("SKL-llm",), "SKL-llama-cpp": ("SKL-llm",), "SKL-tool-calling": ("SKL-llm",),
    "SKL-llm-evaluation": ("SKL-model-evaluation",), "SKL-fastapi": ("SKL-rest-api",),
    "SKL-postgresql": ("SKL-sql",), "SKL-sqlite": ("SKL-sql",), "SKL-supabase": ("SKL-postgresql",),
    "SKL-row-level-security": ("SKL-security", "SKL-postgresql"), "SKL-macos-seatbelt": ("SKL-sandboxing",),
    "SKL-sandboxing": ("SKL-security",), "SKL-slurm": ("SKL-hpc", "SKL-linux"), "SKL-apptainer": ("SKL-linux",),
    "SKL-docker-compose": ("SKL-docker",), "SKL-aws-ecs": ("SKL-aws", "SKL-docker"),
    "SKL-cloud-run": ("SKL-gcp",), "SKL-vertex-ai": ("SKL-gcp",), "SKL-gcs": ("SKL-gcp",), "SKL-bigquery": ("SKL-gcp", "SKL-sql"),
    "SKL-gcp-secret-manager": ("SKL-gcp",), "SKL-cloud-sql": ("SKL-gcp",),
    "SKL-azure-container-apps": ("SKL-azure", "SKL-docker"), "SKL-github-actions": ("SKL-ci-cd",),
    "SKL-grafana": ("SKL-monitoring",), "SKL-prometheus": ("SKL-monitoring",),
    "SKL-pytest": ("SKL-unit-testing",), "SKL-unittest": ("SKL-unit-testing",), "SKL-playwright": ("SKL-e2e-testing",),
    "SKL-bootstrap-statistics": ("SKL-statistical-analysis",), "SKL-hybrid-retrieval": ("SKL-vector-search",),
    "SKL-path-planning": ("SKL-algorithms",), "SKL-graph-algorithms": ("SKL-algorithms",),
    "SKL-nextjs": ("SKL-react",), "SKL-typescript": ("SKL-javascript",), "SKL-behavior-cloning": ("SKL-imitation-learning",),
}
# Distinctions the matcher must preserve (asserted in tests): evidence for the left never satisfies the right.
NON_IMPLICATIONS = [
    ("SKL-gpu-training", "SKL-cuda", "PyTorch training on NVIDIA GPUs is not CUDA kernel programming"),
    ("SKL-multi-gpu", "SKL-distributed-systems", "two-GPU model placement is not distributed-systems engineering"),
    ("SKL-azure-container-apps", "SKL-azure-ml", "deploying an app container on Azure is not Azure ML model serving"),
    ("SKL-behavior-cloning", "SKL-reinforcement-learning", "imitation learning is not reinforcement learning"),
    ("SKL-docker", "SKL-kubernetes", "containers are not orchestration"),
    ("SKL-knowledge-distillation", "SKL-reinforcement-learning", "KD is not RLHF/RL post-training"),
]


def ancestors(sid: str) -> list[str]:
    out, stack = [], list(IMPLIES.get(sid, ()))
    while stack:
        p = stack.pop(0)
        if p not in out and p != sid:
            out.append(p)
            stack.extend(IMPLIES.get(p, ()))
    return out

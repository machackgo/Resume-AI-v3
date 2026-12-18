"""Paths and runtime configuration.

Private data (database, artifacts, KB runtime snapshots, logs) lives OUTSIDE the git repository in
RAI3_HOME (default ~/.resume-ai-v3, mode 0700). The repository holds code, country configs, examples and tests only.
Overrides: $RAI3_HOME/config.json (shallow-merged over DEFAULTS) and environment variables.
"""
from __future__ import annotations

import json
import os
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
PKG = Path(__file__).resolve().parent

DEFAULTS = {
    # your career knowledge base (built with `bin/rai3 kb build`); empty = $RAI3_HOME/kb
    "kb_root": "",
    # optional: run career_kb from a pinned snapshot ($kb_snapshot_root/kb_runtime/<commit>); empty = the copy in this repo
    "kb_runtime_commit": "",
    # committed KB data snapshot (rai3 kb-pin); empty = read the live KB folder (development only, reported as UNPINNED)
    "kb_data_snapshot": "",
    # immutable KB snapshots (`bin/rai3 kb pin`); empty = $RAI3_HOME
    "kb_snapshot_root": "",
    # retrieval embeddings: "hashing" (no download, works everywhere) or "minilm" (better retrieval; needs
    # `pip install -r requirements-minilm.txt` and a ~90 MB model download). Rebuild the KB after changing it.
    "kb_embedding_provider": "hashing",
    "kb_service_host": "127.0.0.1",
    "kb_service_port": 8767,
    "dashboard_port": 8766,
    "python": "",                          # interpreter for helper subprocesses; empty = the one running rai3
    "claude_bin": "claude",
    # routing by task: a strong model for matching, qualification, resumes/letters/answers and the independent review;
    # a faster model for routine extraction, research and straightforward drafting. Served model verified on every call.
    "model": "claude-opus-5-5",
    "reviewer_model": "claude-opus-5-5",
    "model_routing": {"extract_requirements": "claude-sonnet-5-5", "deep_research": "claude-sonnet-5-5",
                      "research_company": "claude-sonnet-5-5", "research_professionals": "claude-sonnet-5-5",
                      "outreach_drafts": "claude-sonnet-5-5", "form_answers": "claude-sonnet-5-5"},
    # reasoning effort per task (unset = CLI default): routine extraction and bounded research need little reasoning
    "effort_routing": {"extract_requirements": "low", "deep_research": "low", "research_company": "low",
                       "research_professionals": "low"},
    "llm_timeout_s": 600,
    # concurrency (not usage) limits: model calls run in parallel up to "llm", handed out fairly by country.
    # Start with 1; raise to 2 only if your subscription comfortably allows it (see CONFIGURATION.md).
    "slots": {"llm": 1, "browser": 1, "render": 1, "net": 3},
    "lease_s": 900,
    "heartbeat_s": 15,
    "max_attempts": 5,
    "backoff_base_s": 60,
    "backoff_max_s": 3600,
    "rate_limit_default_wait_s": 1800,
    "min_free_disk_gb": 6.0,
    "discovery_interval_s": 4 * 3600,
    "match_hold_tiers": ["C"],                # pre-match ranking tiers deferred before any model call (owner may add "B")
    "deep_research_interval_s": 12 * 3600,    # low yield per run; verified research is reused
    "reflection_interval_s": 6 * 3600,        # cadence of Reflection per country
    # optional self-imposed cap on model calls per UTC day (-1 = none; provider/subscription limits always pause work)
    "daily_llm_task_budget": -1,
    "policy_version": "2026-12-13-unlimited-v1",
    # supervised launch: new document packages started per country per UTC day (0 = none, -1 = unlimited)
    "max_packages_per_country_per_day": -1,
    "live_discovery": True,
}


def home() -> Path:
    return Path(os.environ.get("RAI3_HOME", "~/.resume-ai-v3")).expanduser()


def load() -> dict:
    cfg = json.loads(json.dumps(DEFAULTS))
    p = home() / "config.json"
    if p.exists():
        over = json.loads(p.read_text())
        for k, v in over.items():
            if isinstance(v, dict) and isinstance(cfg.get(k), dict):
                cfg[k].update(v)
            else:
                cfg[k] = v
    if cfg.get("kb_root"):
        cfg["kb_root"] = str(Path(cfg["kb_root"]).expanduser())
    if os.environ.get("RAI3_KB_PORT"):
        cfg["kb_service_port"] = int(os.environ["RAI3_KB_PORT"])
    if os.environ.get("RAI3_DASHBOARD_PORT"):
        cfg["dashboard_port"] = int(os.environ["RAI3_DASHBOARD_PORT"])
    if os.environ.get("RAI3_OFFLINE"):
        cfg["live_discovery"] = False
    return cfg


def db_path() -> Path:
    return Path(os.environ["RAI3_DB"]) if os.environ.get("RAI3_DB") else home() / "rai3.db"


def artifacts() -> Path:
    return home() / "artifacts"


def run_dir() -> Path:
    return home() / "run"


def logs() -> Path:
    return home() / "logs"


def snapshot_root(cfg: dict | None = None) -> Path:
    cfg = cfg or load()
    return Path(cfg["kb_snapshot_root"]).expanduser() if cfg.get("kb_snapshot_root") else home()


def kb_data_dir(cfg: dict | None = None) -> Path:
    cfg = cfg or load()
    if cfg.get("kb_data_snapshot"):
        return snapshot_root(cfg) / "kb_data" / cfg["kb_data_snapshot"]
    return Path(cfg["kb_root"]).expanduser() if cfg.get("kb_root") else home() / "kb"


def kb_runtime_dir(cfg: dict | None = None) -> Path:
    """Where `career_kb` + `resume_ai` are imported from: this repository unless a pinned snapshot commit is configured."""
    cfg = cfg or load()
    if cfg.get("kb_runtime_commit"):
        return snapshot_root(cfg) / "kb_runtime" / cfg["kb_runtime_commit"]
    return REPO


def python_bin(cfg: dict | None = None) -> str:
    import sys
    cfg = cfg or load()
    return cfg.get("python") or os.environ.get("RAI3_PYTHON") or sys.executable


def ensure_dirs():
    h = home()
    for d in (h, artifacts(), run_dir(), logs(), h / "kb_runtime", h / "cache"):
        d.mkdir(parents=True, exist_ok=True)
    os.chmod(h, 0o700)


COUNTRIES = ("US", "CA", "UK", "DE", "AE", "AU")


def country_config(code: str) -> dict:
    p = PKG / "countries" / f"{code}.json"
    cfg = json.loads(p.read_text())
    local = home() / "countries" / f"{code}.json"         # optional private override (e.g. owner-specific cities)
    if local.exists():
        cfg.update(json.loads(local.read_text()))
    return cfg

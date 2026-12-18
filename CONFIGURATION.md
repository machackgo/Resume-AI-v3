# Configuration

There are four places you configure Resume AI v3. None of them is ever committed to the repository.

| Where | What |
|---|---|
| `.env` (repo root, from `.env.example`) | `RAI3_HOME` and a few optional environment overrides |
| `$RAI3_HOME/config.json` | runtime settings (this page). Only keys you set override the defaults; re-read while workers run |
| your **KB source** (built with `bin/rai3 kb build`) | your facts: profile, projects, claims, constraints, presentation (see examples/README.md) |
| `$RAI3_HOME/owner_profile.json` | facts the visible form hand-off may type for you (copy `examples/owner_profile.example.json`) |

Per-country search settings live in `rai3/countries/<CC>.json`, employer boards in `rai3/boards.json` (and your own in
`$RAI3_HOME/boards_extra.json`). `examples/config.example.json` shows a typical config.json.

## Environment variables (`.env`)

| Variable | Default | Meaning |
|---|---|---|
| `RAI3_HOME` | `~/.resume-ai-v3` | folder for all personal data: `rai3.db`, `kb/`, `artifacts/`, `logs/`, `run/`, `config.json` |
| `RAI3_PYTHON` | `.venv/bin/python`, then `python3` | interpreter used by `bin/rai3` and helper subprocesses |
| `RAI3_KB_PORT` | `8767` | KB service port (overrides `kb_service_port`) |
| `RAI3_DASHBOARD_PORT` | `8766` | dashboard port (overrides `dashboard_port`) |
| `RAI3_OFFLINE` | unset | `1` = never contact real job boards (`live_discovery: false`) |
| `RAI3_DB` | `$RAI3_HOME/rai3.db` | alternative database path (tests) |
| `RAI3_SHOW_FIXTURES` | unset | `1` = the dashboard also shows simulated/test postings (used for the demo) |
| `RAI3_DEMO_HOME` | `~/.resume-ai-v3-demo` | where `bin/rai3 demo` puts its throw-away data |
| `HF_HUB_CACHE` | Hugging Face default | model cache for the optional MiniLM embeddings |

There is no API-key variable by design (see "Model provider" below).

## Knowledge base

| Key | Default | Meaning |
|---|---|---|
| `kb_root` | `""` = `$RAI3_HOME/kb` | the built KB that `kb build` writes and the KB service reads |
| `kb_embedding_provider` | `"hashing"` | `"hashing"`: no download, works everywhere. `"minilm"`: better retrieval; `pip install -r requirements-minilm.txt` (PyTorch, ~2 GB) and ~90 MB model download. Rebuild the KB after changing |
| `kb_data_snapshot` | `""` | advanced: serve a pinned, immutable copy made with `bin/rai3 kb pin` (needs the KB source to be a git repository) |
| `kb_snapshot_root` | `""` = `$RAI3_HOME` | where pinned snapshots live |
| `kb_runtime_commit` | `""` | advanced: run `career_kb` from a pinned snapshot instead of this repository |
| `kb_service_host` / `kb_service_port` | `127.0.0.1` / `8767` | KB service address (local only) |

## Model provider and usage

All model calls go through the **Claude Code CLI** with your **Claude subscription login**. `ANTHROPIC_API_KEY`,
`ANTHROPIC_AUTH_TOKEN` and `CLAUDE_API_KEY` are removed from the CLI's environment, so nothing is billed to an API account.

| Key | Default | Meaning |
|---|---|---|
| `claude_bin` | `"claude"` | the CLI executable (absolute path if it is not on `PATH`) |
| `model` | `"claude-opus-5-5"` | default model for writing, matching and repairs |
| `reviewer_model` | `"claude-opus-5-5"` | the independent quality review |
| `model_routing` | extraction/research/outreach/form answers → `"claude-sonnet-5-5"` | per task kind: `extract_requirements`, `deep_research`, `research_company`, `research_professionals`, `outreach_drafts`, `form_answers`, `repair`, `reflection`, `resume_synthesis`, `cover_letter`, `application_answers`, `qualification_gate`, `quality_review` |
| `effort_routing` | low for extraction/research | per task kind reasoning effort passed to the CLI (`low`/`medium`/`high`); unset = CLI default |
| `llm_timeout_s` | `600` | one model call's time limit |
| `slots.llm` | `1` | **maximum concurrent model calls** across all workers. Start at 1. 2 roughly doubles throughput *and* usage; raise only if your plan allows. Calls are shared fairly between countries |
| `slots.browser` / `slots.render` / `slots.net` | 1 / 1 / 3 | other shared limits |
| `daily_llm_task_budget` | `-1` | optional self-imposed cap on model calls per UTC day; `-1` = none. Provider limits always pause work regardless |
| `rate_limit_default_wait_s` | `1800` | how long to park model work when a limit gives no reset time |
| `max_packages_per_country_per_day` | `-1` | optional cap on new packages started per country per day; `-1` = none |

If your subscription does not include a configured model, set `model`, `reviewer_model` and `model_routing` to models it
does include.

## Countries, discovery and ranking

Countries: `US`, `CA`, `UK`, `DE`, `AE`, `AU`. Start the ones you want (`bin/rai3 start US UK`).

| Key | Default | Meaning |
|---|---|---|
| `live_discovery` | `true` | poll real job boards (false = only fixture/simulated boards) |
| `discovery_interval_s` | `14400` | how often each country polls its boards |
| `deep_research_interval_s` | `43200` | model-assisted search for new employer boards per country (12 h) |
| `match_hold_tiers` | `["C"]` | ranking tiers deferred before any model call (add `"B"` to save usage; never rejected, only deferred) |
| `tier_b_release` | `{"enabled": true, "max_active": 3, "max_per_country": 2, "busy_threshold": 0.85}` | when a country has no runnable Tier A work, release the best deferred Tier B postings a few at a time; capacity drops to 1 when the model slot is busier than `busy_threshold` |
| `queue_fairness` | `{"match_min_share": 0.25, "starve_after_min": 90}` | matches waiting longer than `starve_after_min` get at least this share of a worker's tasks, so document repairs cannot starve them |
| `layered_matching` | `true` | retrieval → one model judgement → deterministic verification (set false for retrieval-only screening) |

`rai3/countries/<CC>.json` (edit in your clone): `target_titles`, `location_patterns`, `preferred_cities`,
`eligibility.conflict_patterns` / `support_patterns` (sentences that block or support work authorization),
`eligibility_extra_conflict`, `document_conventions` (CV vs resume, photo policy), `manual_sources`,
`official_references` (pointers only, not legal advice).

## Your eligibility facts (KB `02_EMPLOYMENT/EMPLOYMENT_CONSTRAINTS.json`)

Read locally, never sent to a model, never printed in documents. Unknown facts are never guessed.

| Field | Example | Effect |
|---|---|---|
| `citizen_of` | `["US"]` | citizenship requirements in that country are satisfied |
| `authorized_without_sponsorship` | `["CA"]` | "no sponsorship" postings there are fine |
| `requires_sponsorship` | `{"UK": true}` (or `true` for all) | "we do not sponsor" → ineligible there |
| `holds_security_clearance` | `false` | clearance-required postings are ineligible unless true |
| `languages` | `["English", "German"]` | language requirements |
| `availability.coursework_completion` / `degree_conferral` | `"2027-05-31"` | graduation-window and start-date checks; empty = those checks never conflict |

## Holds, approvals and employer rules (`config.json`)

| Key | Meaning |
|---|---|
| `owner_holds` | `{"P00012": "reason"}` — **persistent hold**: no worker ever claims any task of that posting, whatever its schedule. Only removing the entry releases it |
| `availability` | `{"confirmed": true, "statement": "Available from June 2027"}` — printed only where a posting asks for availability, and only once `confirmed` is true; otherwise such packages are held for you |
| `employer_application_caps` | `[{"name": "...", "match": ["company substring"], "max": 2, "chosen": ["P00012"]}]` — employers that accept at most N applications per candidate; only the postings you choose proceed |
| `employer_ai_policies` | `{"company substring": "note"}` — employers whose guidance asks for your own first draft; their packages are reference material only (one public example is built in) |
| `approved_resumes` | `{"P00012": "/path/to/owner_review"}` — reuse a resume you approved exactly, never regenerate it |
| `legacy_tracker_db` | path to an older tracker SQLite file whose submitted applications should be imported once by `init` |

## Quality, rules and reflection

The independent review standard is not configurable on purpose. Rules learned from review findings are stored in the
database (`lessons` table) with four tiers: `mandatory_owner` (your pinned rules; never changed automatically),
`mandatory` (factual accuracy, numbers and conditions, attribution, evidence, eligibility — always applied), `normal`
(contextual; selected by relevance within a prompt budget) and `experimental` (new reflection lessons on trial; rolled back
automatically only when per-rule evidence over at least 20 reviews shows harm). New lessons are vetted before activation
(prohibited wording, contradictions with mandatory rules, near-duplicates, size). Pin a rule yourself:

```bash
sqlite3 "$RAI3_HOME/rai3.db" "UPDATE lessons SET priority='mandatory_owner' WHERE id=<id>"
```

| Key | Default | Meaning |
|---|---|---|
| `reflection_interval_s` | `21600` | how often each country runs a reflection cycle (one model call) |

## Reliability

| Key | Default | Meaning |
|---|---|---|
| `lease_s` | `900` | task lease; a crashed worker's tasks return to the queue after this |
| `heartbeat_s` | `15` | worker heartbeat |
| `max_attempts` | `5` | attempts before a task is dead-lettered (`bin/rai3 recover --dead` re-queues) |
| `backoff_base_s` / `backoff_max_s` | `60` / `3600` | retry backoff with jitter |
| `min_free_disk_gb` | `6.0` | below this, document generation pauses (discovery, verification and eligibility continue) |

## Dashboard and paths

| Key | Default | Meaning |
|---|---|---|
| `dashboard_port` | `8766` | dashboard on `http://127.0.0.1:<port>` (local only) |
| `python` / `render_python` | `""` | interpreter for helper subprocesses / PDF rendering; empty = the running one |

## Advanced / internal

`cv_policy`, `cv_rollout` (batch re-preparation of existing packages after a policy change; inactive unless set),
`fixture_heuristic`, `policy_version`: leave unset unless you know you need them (see the code in `rai3/cli.py` and
`rai3/server.py`).

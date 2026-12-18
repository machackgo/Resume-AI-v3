# Architecture

Resume AI v3 is a set of local processes around one SQLite database. Everything runs on your machine; the only outbound
traffic is to public job boards, employer career pages, the model provider (through the Claude Code CLI) and, during
company research, public web pages.

```
                 ┌─────────────────────────────┐
 your KB source ─┤ bin/rai3 kb build           ├─► $RAI3_HOME/kb  (canonical records + retrieval index)
                 └─────────────────────────────┘          │
                                                           ▼
 ┌──────────────┐   tasks / leases   ┌──────────────┐   HTTP 127.0.0.1   ┌──────────────┐
 │ worker-us … │ ◄────────────────► │  rai3.db     │                     │ KB service   │
 │ worker-au   │ ──────────────────────────────────────────────────────► │ (career_kb)  │
 │ (6 procs)   │                    │ (SQLite WAL) │                     └──────────────┘
 └──────┬──────┘                    └──────┬───────┘
        │ shared model slots                │
        ▼                                   ▼
 ┌──────────────┐                    ┌──────────────┐        ┌──────────────┐
 │ claude CLI   │                    │  dashboard   │ ◄───── │  you         │
 │ (your login) │                    │ 127.0.0.1    │ ─────► │ Open & Fill  │
 └──────────────┘                    └──────────────┘        └──────────────┘
        ▲
 supervisor (recover --restart every 5 min): crashed/hung workers, expired leases, KB service, dashboard
```

## Code map

| Path | Role |
|---|---|
| `rai3/worker.py` | one process per country: claims tasks, runs stage handlers, heartbeats, honours pause/stop/e-stop |
| `rai3/queue.py` | durable task queue: idempotent enqueue, atomic claim under `BEGIN IMMEDIATE`, leases, retries with backoff, dead-letter, rate-limit parking, shared slots, owner holds, starvation guard |
| `rai3/states.py`, `rai3/db.py` | posting state machine; schema; SQLite triggers that enforce legal transitions and gates |
| `rai3/stages.py` | stage handlers (discover → verify → eligibility → match → evidence → documents → outreach → quality → browser → register) |
| `rai3/discovery.py`, `rai3/deep_research.py`, `rai3/dedup.py` | board polling, model-assisted board discovery, requisition de-duplication |
| `rai3/eligibility.py` | deterministic eligibility against your self-reported facts |
| `rai3/priority.py` | deterministic pre-match ranking (Tier A/B/C), adaptive Tier B release |
| `rai3/matching.py` | requirement extraction, layered matching, mandatory gate, decision |
| `rai3/kb_service.py`, `rai3/kb_client.py` | local HTTP service over the KB: retrieval, coverage, resume baseline, claim lookup, text validation |
| `career_kb/` | the knowledge-base engine: schemas, build, checks, retrieval, resume baseline/rendering |
| `resume_ai/` | supporting library: RAG primitives (chunking, embeddings, vector store), grounding validator, job-page parsing |
| `rai3/cv.py`, `rai3/cv_render.py`, `rai3/profile.py` | resume synthesis from verified claims, deterministic verification, evidence-aware headline, rendering |
| `rai3/generate.py` | cover letter, answers, outreach, company research, story planning |
| `rai3/ats.py` | ATS checks on the rendered PDF/DOCX |
| `rai3/quality.py` | deterministic checks + independent review + gate |
| `rai3/reflection.py` | learning from review findings: rule tiers, vetting, selection, per-rule evaluation |
| `rai3/llm.py` | the only path to a model: Claude Code CLI subprocess, schema-validated JSON, slot + fairness, limit detection, usage accounting |
| `rai3/browser_engine.py`, `rai3/handoff.py` | headless form preparation; visible owner hand-off |
| `rai3/server.py`, `rai3/static/` | dashboard |
| `rai3/cli.py`, `bin/rai3` | command line, supervisor duties, demo, doctor |
| `rai3/fakellm.py`, `rai3/sim_ats.py` | deterministic mock model and local simulated job board (tests and demo only) |

## Posting lifecycle

```
DISCOVERED → SOURCE_VERIFIED → ELIGIBILITY_CHECKED → TECHNICALLY_MATCHED → EVIDENCE_RETRIEVED → DOCUMENTS_GENERATED
  → OUTREACH_PREPARED → QUALITY_VERIFIED → BROWSER_PREPARING → FORM_VERIFIED / MANUAL_ENTRY_READY → READY_FOR_REVIEW
  → SUBMITTED (candidate only) → CONFIRMATION_RECEIVED
side states: REJECTED, NEEDS_CANDIDATE_INPUT, QUALITY_FAILED, AUTHENTICATION_REQUIRED, EXPIRED, DUPLICATE, FAILED
```

Every transition is checked twice: in code (`states.T`) and by a database trigger, so even a bug cannot jump a state.
`READY_FOR_REVIEW → SUBMITTED` is **candidate-only**: the trigger refuses it unless an application record confirmed by the
candidate exists. `QUALITY_VERIFIED` requires a PASS gate audit on record. Every transition is appended to an append-only
`status_events` table (triggers forbid updates and deletes).

## Task queue and workers

Each stage handler finishes by enqueuing the next stage (`states.NEXT_TASK`) in the same transaction as the state
change. Workers claim the highest-priority runnable task for their country atomically, with a lease they extend by
heartbeat. Priorities finish started packages first (register 12, browser 14, quality 16, outreach 18, documents 20,
evidence 22, verify 24, eligibility 26, match 30).

- **Crash safety:** a crashed worker's lease expires and `recover` returns the task to the queue without counting a
  failed attempt twice. Graceful stop finishes the current step.
- **Retries:** exponential backoff with jitter; after `max_attempts` the task is dead-lettered (visible, re-queueable).
- **Holds:** tasks of postings in `owner_holds` are never claimed, whatever their schedule.
- **Starvation guard:** matches waiting long get a minimum share of a worker's tasks.
- **Tier B release:** when a country has no runnable Tier A work, the scheduler releases a few deferred Tier B postings,
  deadline-urgent first, within a capacity that shrinks when the model slot is busy.

## Model calls

`rai3/llm.py` is the single gateway. Each call acquires one of `slots.llm` shared slots (fair between countries), runs
`claude -p --output-format json --json-schema …` with no session persistence and an explicit tool allow-list, validates
the structured output, verifies which model actually served it, and records tokens, duration and API-equivalent cost in
`provider_usage`. Provider limits are detected and recorded once; every worker then parks model work (attempt refunded)
until the reset, while non-model stages keep running. Job-description text is always passed as untrusted data inside
delimiters with an instruction guard.

## Knowledge base and RAG

The KB source is a folder of JSON/JSONL records validated against strict JSON Schemas (`career_kb/schema.py`):
projects, claims (each with evidence, ownership, contribution type, limitations, evaluation conditions, eligibility for
resumes and interviews), approved bullets, evidence, restrictions. `kb build` compiles it into canonical files, derives a
verified skills list (only skills backed by resume-eligible claims), writes registries and views, and builds a versioned
retrieval index (hashing or MiniLM embeddings + BM25, fused). The KB service answers:

- `/context` – the job-specific evidence package (compact, resume-eligible claims only, with conditions);
- `/coverage` – per-requirement support classification that never upgrades a missing named technology;
- `/resume` – a deterministic baseline resume and fit assessment (seniority / PhD / experience gates);
- `/validate_text` – the free-text claim validator (numbers must trace to the claims used, never-claim patterns,
  founder/employment claims, owner-only facts);
- `/claims`, `/layer1`, `/layer3` – claim lookup and the layered-matching retrieval and verification layers.

## Matching

1. Requirement extraction (model) splits mandatory vs preferred requirements.
2. Layer 1: broad retrieval per requirement.
3. One model judgement for all requirements (direct / transferable / not supported / needs owner).
4. Layer 3: deterministic verification (can only *lower* a verdict; uncited "direct" verdicts are downgraded).
5. Mandatory gate + KB fit policy → PASS / PASS_WITH_MINOR_GAPS / MANUAL_REVIEW_REQUIRED (your decision) / REJECT.

## Document generation

- **Resume:** synthesised by the model from technical project records and verified claims, then verified
  deterministically: every bullet cites claims of its own project, every number traces to them, restrictions and
  never-claims are enforced, team work says so, no hand-coding claims, no AI-tool boilerplate unless the employer asks,
  skills must be demonstrated by printed bullets, and every capability in the role headline must be shown by the printed
  resume (verified equivalents such as QLoRA → fine-tuning) or it is dropped from the headline. Bounded retries carry the
  verifier's findings; issues the deterministic clean-up resolves never cost another call. Rendered to one-page PDF and
  DOCX, then checked as an ATS would read them (selectable text, headings, contact block, keyword presence, hyphenation).
- **Cover letter, answers:** a deterministic story plan assigns each document a project and a claim whitelist; outputs
  are validated (claim text validator, company-fact citations, policy phrases) before review.
- **Outreach (optional):** contacts only with a verified public evidence quote; drafts are never sent, and outreach
  issues never block the application package.

## Independent review and repair

`quality.py` runs deterministic checks first (ATS, validator issues, page count, length, similarity, policy phrases); a
certain failure skips the model review. Otherwise a separate review call judges factual support, numbers and their
conditions, attribution, company claims, professional quality and job relevance. The gate fails on blocking categories
and material criteria. A failure enqueues a **targeted repair**: unflagged documents are carried forward unchanged and
only flagged passages are rewritten. Repairs stop after a bounded number of rounds or when the same blocking finding
persists; the package is then held for you (not retried forever).

## Reflection and rules

Each country periodically summarises recent review findings and proposes lessons (one model call). Generation rules are
vetted before activation (prohibited wording, contradictions with mandatory/owner rules, near-duplicates, size), start
as *experimental*, and are judged **per rule** by comparing target-finding rates for packages generated with and without
them (no verdict below 20 reviews on either side). Only experimental rules are rolled back automatically; history is
kept. Prompts receive every mandatory rule for the task plus the most relevant others within a budget, so older critical
rules are never crowded out by newer ones. Every documents run records which rules it applied.

## Form preparation and the approval gate

The headless browser stage opens the employer's form, inventories fields, plans values from reviewed answers, and records
an honest state (`FORM_VERIFIED`, `MANUAL_ENTRY_READY`, `AUTHENTICATION_REQUIRED`, …). It never clicks submit and refuses
platforms that forbid automation. The **visible hand-off** is started only by your click: it fills only unambiguous
profile facts and reviewed answers, reads every value back, outlines what is left, and never submits, uploads, logs in,
solves CAPTCHAs or answers legal / immigration / demographic / consent questions. You submit, then record it with
`bin/rai3 submitted`.

## Recovery and supervision

`bin/rai3 recover --restart` (the supervisor, every 5 minutes via `supervise`, launchd or systemd) returns expired leases,
restarts workers whose process died or whose heartbeat / current task stalled, keeps the KB service and dashboard up, and
runs the Tier B scheduler. Workers re-read `config.json` while running.

## Data layout (`$RAI3_HOME`, mode 0700)

```
rai3.db                SQLite (WAL): postings, tasks, documents, audits, usage, lessons, applications
config.json            your settings
owner_profile.json     facts for the visible hand-off
kb/                    built knowledge base (+ .built_by_rai3 marker)
artifacts/<CC>/<PID>/v<N>/   resume/, cover_letter/, answers.json, outreach.json, QUALITY_AUDIT.json …
logs/  run/  cache/
```

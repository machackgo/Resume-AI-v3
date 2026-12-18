# Resume AI v3

**Evidence-grounded job-application preparation that never applies for you.**

Resume AI v3 finds early-career software / AI / ML roles in six countries, checks whether you are actually eligible,
matches each posting against a knowledge base of *your verified work*, and prepares a complete application package —
tailored one-page resume, cover letter, application answers and optional outreach drafts — that an independent review
must pass before you ever see it as "ready". You review every package and submit it yourself. The system has no code path
that submits an application or sends a message.

> Status: working software used daily by its author; v3.0.0 is its first public release. It is built around the
> **Claude Code CLI** (your own Claude subscription) as the model provider. Other providers are not supported yet.

## What it does

| Stage | What happens | Model? |
|---|---|---|
| Discovery | Polls public employer job boards (Greenhouse, Lever, Ashby; 50+ boards included) per country, dedupes requisitions | no |
| Source verification | Confirms each posting is live on the employer's own board | no |
| Eligibility | Work authorization / sponsorship, citizenship & clearance, graduation and start dates, years of experience, employment term — judged against *your* self-reported facts, never guessed | no |
| Ranking | Deterministic tiers (A / B / C) so the strongest, most urgent roles go first | no |
| Matching | Every mandatory requirement is checked against your evidence (retrieval + one model judgement + deterministic verification) | yes |
| Documents | Resume synthesised from your verified claims (every number traceable), cover letter, answers; ATS checks on the rendered PDF/DOCX | yes |
| Independent review | A separate review pass with hard factual, attribution and professional-quality criteria; failures get targeted repairs, then stop | yes |
| Form preparation | A headless browser reads the application form and pre-plans fields — **never clicks submit** | no |
| Your review | Dashboard: ready packages, decisions waiting for you, one-click visible "Open & Fill" that stops before submit | — |

Around it: six country workers (US, UK, Canada, Germany, UAE, Australia) with a durable task queue and leases, bounded
concurrent model calls, provider-limit parking and automatic resume, a supervisor that restarts crashed or hung workers,
persistent owner holds, a rule system that learns from review findings (with contradiction checks and per-rule
measurement), and a live dashboard.

The local dashboard after `bin/rai3 demo` (fictional candidate, simulated posting):

![Dashboard showing one demo package cleared for review](docs/images/dashboard-demo.png)

## Architecture

```mermaid
flowchart LR
  subgraph You
    KBsrc[Your KB source<br/>profile + projects + claims]
    Dash[Dashboard<br/>review · decide · Open & Fill]
  end
  KBsrc -->|bin/rai3 kb build| KB[(Knowledge base<br/>+ retrieval index)]
  KB --> KBS[KB service<br/>127.0.0.1]
  Boards[Public job boards] --> W
  subgraph W[Country workers ×6]
    direction TB
    D[discover] --> V[verify] --> E[eligibility] --> M[match] --> EV[evidence] --> DOC[documents] --> O[outreach] --> Q[independent review] --> B[form prep]
  end
  KBS --> W
  W <--> DB[(SQLite: tasks, leases,<br/>postings, audits)]
  W -->|bounded slots| LLM[Claude Code CLI<br/>your subscription]
  DB --> Dash
  Sup[Supervisor] -.restarts/recovers.-> W
  Dash -->|you submit| Employer[Employer site]
```

Details: [ARCHITECTURE.md](ARCHITECTURE.md).

## Quick start (about 10 minutes)

```bash
git clone https://github.com/machackgo/Resume-AI-v3.git
cd Resume-AI-v3
scripts/setup.sh          # venv, dependencies, Chromium, checks, then the offline demo
```

The demo runs the whole pipeline on a **fictional candidate** against a **local simulated job board** with a
**deterministic mock model**: no account, no network job boards, nothing submitted (the simulated site counts submission
attempts and the demo fails if there is even one).

To use it for real you need: the Claude Code CLI logged in to your Claude subscription, and your own knowledge base.
Follow [SETUP_GUIDE.md](SETUP_GUIDE.md) step by step.

## Supported platforms

| Platform | Status |
|---|---|
| macOS (Apple Silicon / Intel) | Supported (developed and used daily on macOS) |
| Linux (Ubuntu/Debian; other distros with equivalent packages) | Supported (CI runs on Ubuntu) |
| Windows | **Via WSL2 only** (Ubuntu). Native Windows is not supported: the workers use POSIX file locks and process groups |

Python 3.11+, Node.js 18+ (for the Claude Code CLI), poppler-utils, Playwright Chromium.

## Documentation

- [SETUP_GUIDE.md](SETUP_GUIDE.md) — installation and first real run, for beginners
- [CONFIGURATION.md](CONFIGURATION.md) — every setting: countries, concurrency, models, limits, rules, holds
- [ARCHITECTURE.md](ARCHITECTURE.md) — workers, queue, RAG, generation, validation, review, reflection, recovery, gates
- [SECURITY.md](SECURITY.md) — privacy, credentials, browser safety, authorization, limitations
- [CONTRIBUTING.md](CONTRIBUTING.md) — development, tests, pull requests
- [examples/README.md](examples/README.md) — writing your own knowledge base
- [THIRD_PARTY.md](THIRD_PARTY.md) — external software and services, licenses and terms

## Limitations (read before using)

- **Model provider:** only the Claude Code CLI with a Claude subscription. Usage counts against your plan's limits;
  when a limit is reached, work pauses and resumes automatically. API-key billing is deliberately disabled.
- **Your knowledge base is the ceiling.** The system only writes what your evidence supports. A thin KB produces few,
  honest packages; building a good KB (examples/README.md) is the main setup effort.
- **Eligibility rules are pointers, not legal advice.** Country rules in `rai3/countries/*.json` are maintained by hand;
  always verify work-authorization questions yourself.
- **Job boards change.** Discovery covers public Greenhouse / Lever / Ashby boards. LinkedIn, Indeed and similar sites
  are not automated (their terms forbid it); they are listed as manual sources.
- **Form preparation is best-effort.** Many forms need logins, CAPTCHAs or uploads; those are left to you.
- **Six countries** (US, UK, CA, DE, AE, AU) with English-language documents.
- It costs model usage: preparing one complete package typically takes 15–30 model calls including review and repairs.

## License

MIT — see [LICENSE](LICENSE). External software and services keep their own terms ([THIRD_PARTY.md](THIRD_PARTY.md)).
The example knowledge base is entirely fictional.

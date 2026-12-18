# Security and privacy

Resume AI v3 handles personal data (your history, contact details, work-authorization facts) and acts on the web
(job boards, employer forms). This page explains what it protects, how, and what it does **not** protect.

## Principles

1. **You submit. The software never does.** There is no code path that clicks a submit button or sends a message.
2. **Your data stays on your machine** in `$RAI3_HOME` (default `~/.resume-ai-v3`, permissions 0700), never in the
   repository.
3. **Nothing is claimed without evidence.** Documents are built from your verified knowledge base and checked before you
   see them.
4. **No pay-per-use billing by accident.** Model calls use your Claude Code subscription login; API keys are stripped.

## Application authorization (human-in-the-loop)

| Safeguard | Where |
|---|---|
| `READY_FOR_REVIEW → SUBMITTED` is a candidate-only transition; a database trigger refuses it unless an application record confirmed by the candidate exists | `rai3/db.py`, `rai3/states.py` |
| Headless form preparation never clicks submit; the simulated site in the tests and demo counts submission attempts and tests fail on any | `rai3/browser_engine.py`, `tests/rai3/test_browser.py`, `bin/rai3 demo` |
| The visible "Open & Fill" hand-off starts only on your click and never submits, uploads files, logs in, solves CAPTCHAs, overwrites what you typed, or answers personal / legal / immigration / sponsorship / demographic / consent questions | `rai3/handoff.py` |
| Platforms whose terms forbid automation (LinkedIn, Indeed, …) are never automated | `rai3/browser_engine.py` (`BLOCKED_PLATFORM`) |
| Outreach drafts are never sent | `rai3/stages.py` (no send path exists) |
| Gmail reconciliation is an optional, read-only matcher with no stored credential | `rai3/gmail.py` |
| Owner holds: a held posting's tasks are never claimed until you remove the hold | `rai3/queue.py` |
| Emergency stop pauses every worker after its current step | `bin/rai3 estop` |

## Credentials

- The repository contains **no** credentials, tokens, cookies or keys, and `.gitignore` excludes `.env`, databases and
  data folders. Keep it that way: never commit `$RAI3_HOME` contents, `.env`, `config.json` or your KB source.
- **Claude:** the Claude Code CLI stores its own login (in your user profile, managed by the CLI). rai3 never reads it and
  removes `ANTHROPIC_API_KEY`, `ANTHROPIC_AUTH_TOKEN` and `CLAUDE_API_KEY` from the environment it passes to the CLI.
- **Browsers:** headless preparation uses per-platform Chromium profiles under `$RAI3_HOME/run/browser/`; the visible
  hand-off uses a separate profile per application. They may hold cookies of sites you visited through them. Treat
  `$RAI3_HOME/run/` as sensitive; delete it to clear all browser state. rai3 never logs in for you.
- Job boards are read through public, unauthenticated APIs.

## Privacy of your data

| Data | Stored | Sent to the model | Printed in documents |
|---|---|---|---|
| KB claims, projects, skills | `$RAI3_HOME/kb` | relevant, resume-eligible claims only | only what passes verification |
| Work authorization, citizenship, clearance, study dates (`EMPLOYMENT_CONSTRAINTS.json`) | `$RAI3_HOME/kb` | **never** | **never** |
| Contact details, links | KB profile, `owner_profile.json` | header only, for rendering | resume header |
| Generated documents, answers, audits | `$RAI3_HOME/artifacts`, `rai3.db` | during review/repair of that package | — |
| Job postings, company research | `rai3.db`, `artifacts` | yes (as untrusted data) | cited facts only |

Model calls go to Anthropic under your Claude account's terms. Read them before using real personal data.

## Prompt injection and untrusted content

Job descriptions, web pages and form labels are passed to the model inside `<untrusted>` delimiters with an instruction
guard, and every model output is schema-validated and then verified deterministically (numbers, claims, restrictions,
policy phrases) before it can enter a document. Company "facts" need a quote that is verified on the source page. The
model runs with no session persistence and an explicit tool allow-list (web search/fetch only for research tasks).

## Limitations (what this does not protect)

- It does not make legal or immigration determinations. Eligibility checks are text heuristics plus *your* reported
  facts; country rule files are pointers, not legal advice.
- It cannot guarantee a job board's or employer's terms allow automated reading; it uses public APIs and avoids known
  prohibited platforms, but you are responsible for how you use it.
- The knowledge base is only as truthful as what you enter. The validators check consistency with your KB, not with
  reality.
- The local dashboard and KB service listen on 127.0.0.1 without authentication. Do not expose these ports to a network.
- A machine with malware or other users with access to your account can read `$RAI3_HOME`.

## Reporting a vulnerability

Please open a GitHub security advisory ("Report a vulnerability" on the repository's Security tab) rather than a public
issue, and do not include anyone's personal data in the report.

# Setup guide

This guide takes you from a fresh computer to your first real, reviewed application package. Allow about an hour, most
of it for step 8 (your knowledge base). Commands are copy-paste. Lines starting with `#` are comments.

**Platforms.** macOS and Linux are supported directly. **Windows is supported only through WSL2** (a Linux system inside
Windows). Native Windows does not work (the workers rely on POSIX file locks and process groups); there are no native
Windows instructions on purpose.

**What you need.**
- Python 3.11 or newer
- Git
- Node.js 18+ (only to install the Claude Code CLI)
- poppler-utils (`pdftotext`, `pdfinfo`)
- A Claude subscription that includes Claude Code (for real runs; the demo needs nothing)
- About 2 GB of free disk space (Chromium + your generated documents)

---

## 1. System requirements

| | Minimum |
|---|---|
| OS | macOS 13+, Ubuntu 22.04+/Debian 12+, or Windows 10/11 with WSL2 (Ubuntu) |
| CPU / RAM | any 64-bit CPU, 8 GB RAM (16 GB comfortable) |
| Disk | 2 GB free (6 GB if you enable the optional MiniLM embeddings) |
| Network | needed for discovery, company research and model calls; the demo runs offline |

### Windows only: install WSL2 first

Open **PowerShell as Administrator** and run:

```powershell
wsl --install -d Ubuntu
```

Restart when asked, open the **Ubuntu** app, create a Linux user, and follow the **Linux** commands below inside that
Ubuntu window. Clone the repository inside the Linux file system (for example `~/Resume-AI-v3`), not under `/mnt/c`.

## 2. Install Git, Python, Node.js and poppler

**macOS** (install [Homebrew](https://brew.sh) first if you do not have it):

```bash
brew install git python@3.12 node poppler
python3.12 --version
```

**Ubuntu / Debian / WSL2:**

```bash
sudo apt update
sudo apt install -y git python3 python3-venv python3-pip poppler-utils curl
python3 --version          # must be 3.11 or newer
# Node.js 18+ (the distro package is often too old); NodeSource LTS:
curl -fsSL https://deb.nodesource.com/setup_lts.x | sudo -E bash -
sudo apt install -y nodejs
node --version
```

If `python3 --version` is older than 3.11 on Ubuntu 22.04: `sudo apt install -y python3.11 python3.11-venv` and use
`python3.11` wherever this guide says `python3`.

Other Linux distributions: install the equivalent packages (Python ≥ 3.11 with venv, Node ≥ 18, poppler-utils).

## 3. Clone the repository

```bash
git clone https://github.com/machackgo/Resume-AI-v3.git
cd Resume-AI-v3
```

## 4–5. Virtual environment and requirements

The setup script does steps 4–6 and runs the demo as a smoke test:

```bash
scripts/setup.sh
```

Or by hand:

```bash
python3 -m venv .venv
.venv/bin/python -m pip install --upgrade pip
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python -m playwright install chromium
# Linux/WSL only, if Chromium complains about missing system libraries:
sudo .venv/bin/python -m playwright install-deps chromium
```

`bin/rai3` automatically uses `.venv/bin/python`; you never need to activate the environment.

## 6. Create and configure `.env`

```bash
cp .env.example .env
```

The defaults are fine. `RAI3_HOME` (default `~/.resume-ai-v3`) is the folder for **all** your personal data: database,
knowledge base, generated documents and logs. It is created with owner-only permissions and must stay outside the
repository. There is deliberately no API key in `.env` (see §7).

Check everything:

```bash
bin/rai3 doctor
```

Then try the safe demo (fictional candidate, simulated job board on 127.0.0.1, mock model, never submits):

```bash
bin/rai3 demo
RAI3_HOME=~/.resume-ai-v3-demo RAI3_SHOW_FIXTURES=1 bin/rai3 dashboard start     # then open http://127.0.0.1:8766
RAI3_HOME=~/.resume-ai-v3-demo bin/rai3 dashboard stop
```

## 7. Set up the model provider (Claude Code CLI)

Resume AI v3 calls models through the **Claude Code CLI** (`claude`) using **your own Claude subscription login**. This is
the only supported provider. Install and log in once:

```bash
npm install -g @anthropic-ai/claude-code
claude          # follow the login prompt in the browser, then type /exit
claude --version
```

(See Anthropic's [Claude Code setup documentation](https://docs.claude.com/en/docs/claude-code/setup) for other install
methods.) Tested with Claude Code 2.1.

Important:
- **No API billing.** rai3 removes `ANTHROPIC_API_KEY` / `ANTHROPIC_AUTH_TOKEN` from the CLI's environment, so calls use
  your subscription login and count against your plan's usage limits — never a pay-per-use API account. When a limit is
  reached, workers park their model work and resume automatically after the reset.
- **Models.** The defaults (`model`, `reviewer_model`, `model_routing` in [CONFIGURATION.md](CONFIGURATION.md)) name a
  strong model for writing and review and a faster one for routine extraction. If your plan does not include a model,
  set the ones it does include in `$RAI3_HOME/config.json`.
- **Usage.** A complete package typically takes 15–30 model calls. Start with one worker and `"slots": {"llm": 1}`.

## 8. Your candidate profile and personal knowledge base

The knowledge base (KB) is the heart of the system: **documents only ever contain what your KB evidence supports.**
Start from the fictional example and replace it with your own facts:

```bash
cp -R examples/kb_source ~/my-kb-source        # keep your KB source OUTSIDE the repository
# edit the files (see examples/README.md for every field):
#   00_PROFILE/MASTER_CAREER_PROFILE.json      name, contact, links, education
#   00_PROFILE/RESUME_PRESENTATION.json        degree line, coursework, optional presentation rules
#   02_EMPLOYMENT/EMPLOYMENT_CONSTRAINTS.json  citizenship, sponsorship, clearance, languages, study dates (private)
#   17_RESUME_TEMPLATES/project_display.json   how each project is printed
#   _staging/<YOURNAME>/projects.jsonl, claims.jsonl, bullets.jsonl, evidence.jsonl, restrictions.jsonl
bin/rai3 kb build --source ~/my-kb-source --force
```

`kb build` validates every record (unknown fields, missing evidence, metrics without their conditions, bullets that
drop a required qualifier) and refuses to build until the KB is consistent. Rebuild after every edit.

Then the form-filling profile used by the visible hand-off:

```bash
cp examples/owner_profile.example.json "$HOME/.resume-ai-v3/owner_profile.json"    # then edit it
```

## 9. Target countries and job preferences

- Countries: `US`, `CA`, `UK`, `DE`, `AE`, `AU`. You start only the ones you want (§11).
- Titles, locations and eligibility patterns per country: `rai3/countries/<CC>.json` (`target_titles`, `location_patterns`,
  `eligibility.*`). Edit them in your fork or clone.
- Employer job boards polled: `rai3/boards.json`; add your own in `$RAI3_HOME/boards_extra.json`
  (`{"boards": [{"ats": "greenhouse", "board": "acme", "company": "Acme"}]}`; `ats` is `greenhouse`, `lever` or `ashby`).
- Ranking and which tiers wait for you: `match_hold_tiers`, `tier_b_release` in [CONFIGURATION.md](CONFIGURATION.md).

## 10. Job discovery and browser automation

- Discovery uses public board APIs over HTTPS; no login, no scraping of sites that forbid automation (LinkedIn, Indeed
  and similar are listed as manual sources only).
- Form preparation runs a **headless** Chromium per job platform. It reads the form and plans field values. It never
  clicks submit, never uploads files, never logs in and never solves CAPTCHAs.
- The visible **Open & Fill** hand-off (dashboard button) opens the real application in a normal Chrome/Chromium window,
  fills only facts from your `owner_profile.json` and answers that passed review, and leaves the rest — and the submit
  button — to you.

## 11. Start the system

```bash
bin/rai3 init                 # create the database and register the six countries
bin/rai3 kb start             # knowledge-base service on 127.0.0.1
bin/rai3 dashboard start      # http://127.0.0.1:8766
bin/rai3 start US             # one country first; later: bin/rai3 start US UK CA  (or: all)
bin/rai3 status               # workers, heartbeats, queues, limits
bin/rai3 watch US             # live read-only monitor (Ctrl-C to leave)
```

Keep a supervisor running so crashed or hung workers are restarted and expired task leases are recovered:

```bash
bin/rai3 supervise            # foreground; leave it in a terminal tab
```

Or install it as a background service:

**macOS (launchd):**

```bash
sed -e "s#REPO_DIR#$PWD#g" -e "s#HOME_DIR#$HOME#g" deploy/launchd/local.resume-ai-v3.supervisor.plist.template \
  > ~/Library/LaunchAgents/local.resume-ai-v3.supervisor.plist
launchctl load ~/Library/LaunchAgents/local.resume-ai-v3.supervisor.plist
# remove: launchctl unload ~/Library/LaunchAgents/local.resume-ai-v3.supervisor.plist
```

**Linux / WSL2 with systemd** (the unit assumes the clone is at `~/Resume-AI-v3`; edit the paths otherwise):

```bash
mkdir -p ~/.config/systemd/user
cp deploy/systemd/resume-ai-v3-supervisor.* ~/.config/systemd/user/
systemctl --user daemon-reload
systemctl --user enable --now resume-ai-v3-supervisor.timer
# remove: systemctl --user disable --now resume-ai-v3-supervisor.timer
```

On WSL2, systemd must be enabled (`/etc/wsl.conf`: `[boot]` / `systemd=true`, then `wsl --shutdown` in PowerShell); if
not, use `bin/rai3 supervise` in a terminal.

Keep the computer awake while workers run (macOS: `caffeinate -i` in a terminal; Linux: your power settings).

## 12. The application approval workflow

1. Open the dashboard. **Ready** lists packages that passed the independent review and ATS checks.
2. Read the resume, cover letter and answers (PDF/DOCX links). Nothing is final until you say so.
3. **Decisions** lists postings waiting for *your* judgement (stretch fits, eligibility questions, personal questions):
   `bin/rai3 proceed P00012 --note "why"` or `bin/rai3 reject P00012 --note "why"`, or use the dashboard buttons.
4. **Open & Fill** opens the real employer form in a visible browser and pre-fills safe fields. You check every field,
   answer the personal ones, upload files yourself and click submit yourself.
5. Record it: `bin/rai3 submitted P00012 --confirm "I submitted it"`. The database refuses to mark any posting submitted
   without this candidate confirmation.

To keep a posting out of all automatic work until you decide, add it to `owner_holds` in `$RAI3_HOME/config.json`
(see CONFIGURATION.md); only removing the entry releases it.

## 13. Stopping and restarting

```bash
bin/rai3 pause all            # stop claiming new work, keep processes (resume: bin/rai3 resume all)
bin/rai3 stop all             # graceful: each worker finishes its current step, checkpoints, exits
bin/rai3 estop                # emergency: every worker pauses after its current step (clear: bin/rai3 estop-clear)
bin/rai3 dashboard stop
bin/rai3 kb stop
# restart later
bin/rai3 kb start && bin/rai3 dashboard start && bin/rai3 start US
```

Nothing is lost on a stop or a crash: tasks are leased, checkpointed and returned to the queue by `recover`.

## 14. Troubleshooting

| Symptom | Fix |
|---|---|
| `bin/rai3 doctor` reports FAIL | follow the fix printed under each line |
| `playwright ... Executable doesn't exist` | `.venv/bin/python -m playwright install chromium` (Linux: also `install-deps`) |
| `pdftotext: command not found` | macOS `brew install poppler`; Linux/WSL `sudo apt install poppler-utils` |
| `KB service did not become healthy` | `bin/rai3 kb build ...` first; read `$RAI3_HOME/logs/kb_service.out` |
| `KB validation failed: ...` | fix the named record (examples/README.md explains every field), rebuild |
| Workers idle | `bin/rai3 watch US` prints the exact reason (no work, provider limit, holds, Tier B scheduler) |
| `rate limit` / provider limit in status | your plan's usage limit was reached; work resumes automatically after the reset |
| Model calls fail with "not logged in" | run `claude` once and log in; check `claude --version` |
| A model your plan lacks | set `model`, `reviewer_model`, `model_routing` in `$RAI3_HOME/config.json` |
| Port already in use | change `dashboard_port` in config.json or `RAI3_KB_PORT` in `.env` |
| Everything stuck after sleep | `bin/rai3 recover --restart` (the supervisor does this every 5 min) |
| Start completely fresh (demo) | `rm -rf ~/.resume-ai-v3-demo && bin/rai3 demo` |

Still stuck? Open an issue with the output of `bin/rai3 doctor` and `bin/rai3 status` (check it contains no personal
data first).

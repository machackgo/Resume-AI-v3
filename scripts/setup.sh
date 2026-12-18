#!/usr/bin/env bash
# Resume AI v3 setup for macOS, Linux and Windows-via-WSL2. Safe to re-run. Never touches your personal data folder
# except to create it. Usage: scripts/setup.sh [--no-demo]
set -euo pipefail
cd "$(dirname "$0")/.."
say() { printf '\n== %s\n' "$*"; }

say "1/6 Python 3.11+"
PY="$(command -v python3.13 || command -v python3.12 || command -v python3.11 || command -v python3 || true)"
[ -z "$PY" ] && { echo "python3 not found: see SETUP_GUIDE.md §2"; exit 1; }
"$PY" - <<'P' || { echo "Python 3.11 or newer is required (found $("$PY" --version)); see SETUP_GUIDE.md §2"; exit 1; }
import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)
P
echo "using $("$PY" --version) at $PY"

say "2/6 virtual environment (.venv)"
[ -d .venv ] || "$PY" -m venv .venv
.venv/bin/python -m pip install --upgrade pip >/dev/null
.venv/bin/python -m pip install -r requirements.txt

say "3/6 Playwright Chromium (headless browser for PDFs and job pages)"
.venv/bin/python -m playwright install chromium

say "4/6 poppler (pdftotext / pdfinfo)"
if ! command -v pdftotext >/dev/null; then
  case "$(uname -s)" in
    Darwin) echo "missing: install with   brew install poppler" ;;
    Linux)  echo "missing: install with   sudo apt install poppler-utils   (Debian/Ubuntu/WSL)   or your distro's package" ;;
  esac
  MISSING_POPPLER=1
fi

say "5/6 configuration"
[ -f .env ] || { cp .env.example .env; echo "created .env from .env.example"; }
set -a; . ./.env; set +a
mkdir -p "$(eval echo "${RAI3_HOME:-~/.resume-ai-v3}")"
bin/rai3 doctor || true

say "6/6 smoke test (offline demo: fictional candidate, simulated job board, mock model, never submits)"
if [ "${1:-}" = "--no-demo" ] || [ -n "${MISSING_POPPLER:-}" ]; then
  echo "skipped$( [ -n "${MISSING_POPPLER:-}" ] && echo ' (install poppler first, then run: bin/rai3 demo)')"
else
  bin/rai3 demo
fi
echo
echo "Next: SETUP_GUIDE.md §7 (Claude Code login) and §8 (your own knowledge base)."

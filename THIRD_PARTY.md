# Third-party software, services and terms

This repository's own code, documentation and fictional example data are MIT-licensed (see LICENSE). It bundles no
third-party source code: `resume_ai/` and `career_kb/` are the same author's code, previously published under MIT in
[machackgo/Resume-AI](https://github.com/machackgo/Resume-AI) (`resume_ai/rag`, `resume_ai/grounding`) or written for this
project. Everything below is installed separately and keeps its own license or terms.

## Python packages (installed by `pip install -r requirements.txt`)

| Package | License | Used for |
|---|---|---|
| playwright | Apache-2.0 | headless/visible Chromium: PDF rendering, job pages, forms |
| python-docx | MIT | DOCX documents |
| jsonschema | MIT | KB record validation |
| pytest | MIT | tests |
| sentence-transformers, torch (optional, `requirements-minilm.txt`) | Apache-2.0 / BSD-3-Clause | MiniLM embeddings |

## Downloaded at setup or run time (not redistributed here)

| Component | License / terms | Notes |
|---|---|---|
| Chromium (via `playwright install chromium`) | BSD-3-Clause and others (Chromium licenses) | browser engine |
| sentence-transformers/all-MiniLM-L6-v2 model (optional) | Apache-2.0 | downloaded from Hugging Face on first use |
| poppler-utils (`pdftotext`, `pdfinfo`) | GPL-2.0-or-later | installed from your OS package manager; called as an external program, not linked |
| Node.js | MIT | only to install the Claude Code CLI |
| **Claude Code CLI** (`@anthropic-ai/claude-code`) | **proprietary**, Anthropic commercial / consumer terms | not open source and not redistributed; you install it and use it under your own Claude account and its terms and usage policies |

## External services

- **Anthropic (Claude):** all model calls, through your Claude Code login. Your use is governed by your Claude plan's
  terms, usage policy and limits. This project does not grant any rights to Anthropic services or models.
- **Job boards** (Greenhouse, Lever, Ashby public board APIs; employer career pages): read-only access to public
  endpoints. Respect each site's terms and rate limits. Sites whose terms forbid automation (LinkedIn, Indeed, SEEK,
  StepStone, Bayt, GulfTalent) are deliberately not automated.
- **Public web pages** fetched during company research are used to cite facts with verified quotes; their content belongs
  to their owners.

## Names and trademarks

Employer names in `rai3/boards.json` identify public job boards so the software can read them; no affiliation or
endorsement is implied. "Claude" and "Claude Code" are trademarks of Anthropic.

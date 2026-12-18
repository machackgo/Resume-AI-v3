# Contributing

Thanks for helping. Resume AI v3 prepares job applications for real people, so correctness and honesty matter more than
features: never add a path that submits applications or sends messages, never weaken a verification check to make output
look better, and never commit personal data.

## Development setup

```bash
git clone https://github.com/machackgo/Resume-AI-v3.git && cd Resume-AI-v3
scripts/setup.sh --no-demo
.venv/bin/python -m pytest -q tests            # ~330 tests, about 1-2 minutes, fully offline
bin/rai3 demo                                    # end-to-end smoke test (mock model, simulated job board)
```

The tests never touch your `$RAI3_HOME`: every test uses a temporary home and database, builds the fictional example KB
with the hashing embedding provider and runs the KB service on a test port (`RAI3_TEST_KB_PORT`, default 8778). They use
the deterministic mock model (`rai3/fakellm.py`) and the local simulated job board (`rai3/sim_ats.py`); no network and no
model account are needed.

## Layout

See [ARCHITECTURE.md](ARCHITECTURE.md). Tests: `tests/rai3/` (pipeline, queue, eligibility, matching, CV policy, ATS,
browser, reflection) and `tests/career_kb/` (KB schemas, build, retrieval, coverage).

## Pull requests

1. Open an issue first for anything larger than a bug fix.
2. Keep changes focused; add or update tests for every behaviour change (a failing test first for bugs).
3. Run the full suite and `bin/rai3 demo`; both must pass.
4. If you touch prompts or validators, explain how you checked that output stayed truthful (the review gate is the
   standard; it is not configurable on purpose).
5. No personal data, credentials, real application records or real job-application screenshots in commits, issues or
   test fixtures. Use the fictional example candidate or invented data.
6. By contributing you agree your contribution is licensed under the MIT license of this repository.

## Style

Python 3.11+, standard library first, small dependency footprint. Comments explain *why*. Deterministic checks are
preferred over model calls wherever possible.

# Evidence Tracker API (example)

Problem: track evidence records per user securely.
Architecture: FastAPI + PostgreSQL (row-level security) in Docker on Azure Container Apps; CI on GitHub Actions.
Results: 24 endpoints, 120 tests, RLS on 6 tables, p95 420 ms -> 180 ms in a staging load test.

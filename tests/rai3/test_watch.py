"""Owner 2026-12-16: read-only country monitor; must work on a live database without model calls or writes."""
from rai3 import watch


def test_watch_snapshot_and_overview_read_only(kb, con, sim):
    from tests.rai3.test_pipeline import run_worker
    run_worker("US")
    before = con.execute("SELECT COUNT(*) FROM provider_usage").fetchone()[0]
    s = watch.snapshot("US")
    assert "Resume AI V3 · US" in s and "Tier A matches runnable" in s and "usage" in s
    o = watch.overview()
    assert "US" in o and "next discovery" in o
    assert con.execute("SELECT COUNT(*) FROM provider_usage").fetchone()[0] == before
    assert "deterministic" in watch.stage_models("discover") and "opus" in watch.stage_models("quality")

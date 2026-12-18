"""Optional: import application history from an older tracker database (read-only SQLite URI; never written). Set config
"legacy_tracker_db" to its path to enable; by default nothing is imported.

Imported submitted applications become permanent application records (confirmed_by='legacy_candidate_record') and their
posting URLs become known sources, so no V3 worker can prepare a second application to the same requisition.
"""
from __future__ import annotations

import json
import sqlite3
from pathlib import Path

from . import db, dedup

def import_submitted(con, path: Path | None = None) -> dict:
    from . import config
    path = path or (Path(config.load().get("legacy_tracker_db") or "").expanduser() if config.load().get("legacy_tracker_db") else None)
    if not path or not Path(path).exists():
        return {"legacy_import": "skipped (config legacy_tracker_db not set)"}
    src = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    src.row_factory = sqlite3.Row
    rows = src.execute("SELECT a.job_id, a.status, a.package_version, a.submitted_at, a.submission_ref, j.company, j.title,"
                       " j.country, j.city, j.posting_url, j.ats FROM applications a JOIN jobs j USING(job_id)"
                       " WHERE a.status='submitted'").fetchall()
    src.close()
    n_new = 0
    for r in rows:
        key = dedup.canonical_key(r["posting_url"])
        pid = f"L-{r['job_id']}"
        with db.tx(con):
            if con.execute("SELECT 1 FROM applications WHERE legacy_ref=?", (r["job_id"],)).fetchone():
                continue
            hit = con.execute("SELECT posting_id FROM posting_sources WHERE canonical_url=?", (key,)).fetchone()
            if hit:
                pid = hit["posting_id"]
            else:
                rkey = dedup.requisition_key(r["company"], r["title"], None, None, key)
                con.execute("INSERT INTO postings(posting_id, requisition_key, company, company_norm, title, title_norm, country, city,"
                            " discovered_at, ats, source_url, apply_url, canonical_url, availability, state, state_at, discovered_by)"
                            " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                            (pid, rkey, r["company"], dedup.company_norm(r["company"]), r["title"], dedup.title_norm(r["title"]),
                             r["country"], r["city"], db.now(), r["ats"], r["posting_url"], r["posting_url"], key, "UNKNOWN",
                             "DUPLICATE", db.now(), "legacy-import"))
                con.execute("INSERT INTO posting_sources(posting_id, source, url, canonical_url, seen_at, seen_by) VALUES (?,?,?,?,?,?)",
                            (pid, "legacy v2", r["posting_url"], key, db.now(), "legacy-import"))
                con.execute("INSERT INTO status_events(posting_id, from_state, to_state, actor, worker_id, reason, at) VALUES"
                            " (?,?,?,?,?,?,?)", (pid, None, "DUPLICATE", "system", "legacy-import",
                                                 "submitted via v2 control center; history record only", db.now()))
            rk = con.execute("SELECT requisition_key FROM postings WHERE posting_id=?", (pid,)).fetchone()["requisition_key"]
            app_id = f"APP-{r['job_id']}"
            con.execute("INSERT INTO applications(app_id, posting_id, requisition_key, company, title, country_code, submitted_at,"
                        " confirmed_by, documents_json, confirmation_source, status, notes, legacy_ref, created_at)"
                        " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                        (app_id, pid, rk, r["company"], r["title"], "US" if (r["country"] or "").startswith("United States") else None,
                         r["submitted_at"], "legacy_candidate_record", json.dumps({"v2_package_version": r["package_version"]}),
                         r["submission_ref"], "Submitted", "imported from v2 control center (read-only)", r["job_id"], db.now()))
            con.execute("INSERT INTO application_events(app_id, status, source, detail, actor, at) VALUES (?,?,?,?,?,?)",
                        (app_id, "Submitted", "legacy v2", r["submission_ref"], "legacy_candidate_record", r["submitted_at"]))
            n_new += 1
    return {"legacy_submitted": len(rows), "imported": n_new}

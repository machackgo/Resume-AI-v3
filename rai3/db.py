"""Shared transactional store: SQLite in WAL mode.

Why SQLite (see docs/v3/DATABASE_SCHEMA.md): one machine, six logical workers that spend almost all their time in
network/LLM waits, writes measured in a few per second. WAL gives concurrent readers + one writer; every write
transaction is short and uses BEGIN IMMEDIATE with a busy timeout, so writers queue instead of failing. The existing
control center already runs on SQLite; PostgreSQL would add a daemon and a migration with no measured need.

Integrity is enforced in the database, not only in Python:
  * append-only tables (status_events, assessments, audits, audit_log, application_events) reject UPDATE/DELETE;
  * postings.state may only change along the transition table (trigger);
  * a posting can become SUBMITTED only if an applications row exists with confirmed_by='candidate';
  * a posting can enter READY_FOR_REVIEW / QUALITY_VERIFIED only with a PASS quality audit on record;
  * one application per requisition_key (UNIQUE), one posting per canonical source URL (UNIQUE).
"""
from __future__ import annotations

import contextlib
import json
import sqlite3
import time
from datetime import datetime, timezone

from . import config, states

SCHEMA_VERSION = 1


def now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def ts(s: str | None) -> float:
    if not s:
        return 0.0
    return datetime.strptime(s, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc).timestamp()


def iso(t: float) -> str:
    return datetime.fromtimestamp(t, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


DDL = r"""
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS control (key TEXT PRIMARY KEY, value TEXT, updated_at TEXT, actor TEXT);

CREATE TABLE IF NOT EXISTS kb_versions (
  id INTEGER PRIMARY KEY, code_commit TEXT NOT NULL, index_dir TEXT NOT NULL, corpus_sha256 TEXT NOT NULL,
  kb_built_at TEXT, pinned_at TEXT NOT NULL, eval_json TEXT, active INTEGER NOT NULL DEFAULT 0,
  UNIQUE(code_commit, index_dir, corpus_sha256));
CREATE TABLE IF NOT EXISTS candidate_snapshots (
  id INTEGER PRIMARY KEY, kb_version_id INTEGER REFERENCES kb_versions(id), worker_id TEXT, sha256 TEXT NOT NULL,
  briefing_path TEXT NOT NULL, tokens_est INTEGER, created_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS countries (code TEXT PRIMARY KEY, name TEXT, config_sha256 TEXT, config_json TEXT, updated_at TEXT);

CREATE TABLE IF NOT EXISTS workers (
  worker_id TEXT PRIMARY KEY, country TEXT NOT NULL, pid INTEGER, status TEXT NOT NULL DEFAULT 'STOPPED',
  desired TEXT NOT NULL DEFAULT 'RUNNING', current_task TEXT, heartbeat_at TEXT, started_at TEXT,
  rate_limited_until TEXT, last_error TEXT, rss_mb REAL, cycles INTEGER NOT NULL DEFAULT 0);

CREATE TABLE IF NOT EXISTS tasks (
  task_id INTEGER PRIMARY KEY, kind TEXT NOT NULL, country TEXT, posting_id TEXT, payload_json TEXT,
  idempotency_key TEXT NOT NULL UNIQUE, status TEXT NOT NULL DEFAULT 'QUEUED',
  priority INTEGER NOT NULL DEFAULT 50, attempts INTEGER NOT NULL DEFAULT 0, max_attempts INTEGER NOT NULL DEFAULT 5,
  run_after TEXT NOT NULL, lease_owner TEXT, lease_expires TEXT, last_error TEXT, result_json TEXT,
  created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
  CHECK (status IN ('QUEUED','LEASED','RETRY_PENDING','RATE_LIMITED','DONE','DEAD','CANCELLED')));
CREATE INDEX IF NOT EXISTS ix_tasks_claim ON tasks(status, country, run_after, priority);

CREATE TABLE IF NOT EXISTS slots (name TEXT NOT NULL, idx INTEGER NOT NULL, holder TEXT, expires TEXT,
  PRIMARY KEY(name, idx));

CREATE TABLE IF NOT EXISTS postings (
  posting_id TEXT PRIMARY KEY, requisition_key TEXT NOT NULL, company TEXT NOT NULL, company_norm TEXT NOT NULL,
  title TEXT NOT NULL, title_norm TEXT NOT NULL, country TEXT, country_code TEXT, city TEXT, location_raw TEXT,
  workplace TEXT, employment_type TEXT, seniority TEXT, date_posted TEXT, discovered_at TEXT NOT NULL,
  deadline TEXT, salary TEXT, sponsorship_text TEXT, ats TEXT, board TEXT, external_id TEXT, req_id TEXT,
  source_url TEXT, apply_url TEXT, canonical_url TEXT NOT NULL, verified_at TEXT, verification_note TEXT,
  availability TEXT NOT NULL DEFAULT 'UNKNOWN', jd_sha256 TEXT, content_sig TEXT,
  state TEXT NOT NULL DEFAULT 'DISCOVERED', state_at TEXT NOT NULL, discovered_by TEXT,
  duplicate_of TEXT, decision TEXT, readiness TEXT, quality_passed_at TEXT, fixture INTEGER NOT NULL DEFAULT 0,
  UNIQUE(canonical_url));
CREATE INDEX IF NOT EXISTS ix_postings_req ON postings(requisition_key);
CREATE INDEX IF NOT EXISTS ix_postings_state ON postings(state, country_code);

CREATE TABLE IF NOT EXISTS posting_sources (
  id INTEGER PRIMARY KEY, posting_id TEXT NOT NULL REFERENCES postings(posting_id), source TEXT, url TEXT NOT NULL,
  canonical_url TEXT NOT NULL UNIQUE, external_id TEXT, seen_at TEXT NOT NULL, seen_by TEXT);
CREATE TABLE IF NOT EXISTS jd_versions (
  id INTEGER PRIMARY KEY, posting_id TEXT NOT NULL, sha256 TEXT NOT NULL, text TEXT NOT NULL, raw_json TEXT,
  fetched_at TEXT NOT NULL, UNIQUE(posting_id, sha256));

CREATE TABLE IF NOT EXISTS requirements (
  id INTEGER PRIMARY KEY, posting_id TEXT NOT NULL, jd_sha256 TEXT NOT NULL, method TEXT NOT NULL,
  req_json TEXT NOT NULL, created_at TEXT NOT NULL, UNIQUE(posting_id, jd_sha256, method));
CREATE TABLE IF NOT EXISTS eligibility_assessments (
  id INTEGER PRIMARY KEY, posting_id TEXT NOT NULL, verdict TEXT NOT NULL, checks_json TEXT NOT NULL,
  rules_version TEXT, worker_id TEXT, created_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS technical_assessments (
  id INTEGER PRIMARY KEY, posting_id TEXT NOT NULL, decision TEXT NOT NULL, summary TEXT, requirements_json TEXT NOT NULL,
  kb_version_id INTEGER, engine_version TEXT, worker_id TEXT, created_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS evidence_packages (
  id INTEGER PRIMARY KEY, posting_id TEXT NOT NULL, cache_key TEXT NOT NULL UNIQUE, kb_version_id INTEGER,
  package_path TEXT NOT NULL, tokens_est INTEGER, created_at TEXT NOT NULL);

CREATE TABLE IF NOT EXISTS documents (
  doc_id TEXT PRIMARY KEY, posting_id TEXT NOT NULL, kind TEXT NOT NULL, version INTEGER NOT NULL,
  path_pdf TEXT, path_docx TEXT, path_json TEXT, path_txt TEXT, sha256 TEXT, validation_json TEXT,
  generator TEXT, kb_version_id INTEGER, created_at TEXT NOT NULL, UNIQUE(posting_id, kind, version));
CREATE TABLE IF NOT EXISTS application_answers (
  id INTEGER PRIMARY KEY, posting_id TEXT NOT NULL, version INTEGER NOT NULL, question TEXT NOT NULL,
  question_key TEXT NOT NULL, field_type TEXT, required INTEGER, char_limit INTEGER, answer TEXT,
  status TEXT NOT NULL, source TEXT, created_at TEXT NOT NULL, UNIQUE(posting_id, version, question_key),
  CHECK (status IN ('VERIFIED','USER_CONFIRMED','DRAFT','NEEDS_CANDIDATE','REQUIRES_CONSENT')));

CREATE TABLE IF NOT EXISTS company_research (
  id INTEGER PRIMARY KEY, company_norm TEXT NOT NULL, research_path TEXT NOT NULL, sources_verified INTEGER,
  sources_total INTEGER, created_at TEXT NOT NULL, expires_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS contacts (
  id INTEGER PRIMARY KEY, posting_id TEXT NOT NULL, company_norm TEXT, name TEXT NOT NULL, public_role TEXT,
  team TEXT, team_verified INTEGER NOT NULL DEFAULT 0, profile_url TEXT, evidence_url TEXT, evidence_quote TEXT,
  evidence_verified INTEGER NOT NULL DEFAULT 0, relevance TEXT, recipient_kind TEXT, verified_at TEXT,
  created_at TEXT NOT NULL, UNIQUE(posting_id, name));
CREATE TABLE IF NOT EXISTS outreach_drafts (
  id INTEGER PRIMARY KEY, posting_id TEXT NOT NULL, contact_id INTEGER, kind TEXT NOT NULL, text TEXT NOT NULL,
  char_count INTEGER NOT NULL, char_limit INTEGER, validation_json TEXT, version INTEGER NOT NULL DEFAULT 1,
  status TEXT NOT NULL DEFAULT 'DRAFT', sent_marked_at TEXT, created_at TEXT NOT NULL,
  CHECK (status IN ('DRAFT','DISCARDED','SENT_BY_CANDIDATE')));

CREATE TABLE IF NOT EXISTS browser_states (
  id INTEGER PRIMARY KEY, posting_id TEXT NOT NULL, platform TEXT, status TEXT NOT NULL, url TEXT,
  fields_json TEXT, filled_json TEXT, blockers_json TEXT, screenshot_path TEXT, context_dir TEXT,
  verified_at TEXT NOT NULL, created_at TEXT NOT NULL,
  CHECK (status IN ('FORM_VERIFIED','PARTIALLY_FILLED','MANUAL_ENTRY_READY','AUTHENTICATION_REQUIRED',
                    'CAPTCHA_PRESENT','AUTOMATION_NOT_PERMITTED','FORM_NOT_FOUND','EXPIRED','STALE','ERROR')));

CREATE TABLE IF NOT EXISTS quality_audits (
  id INTEGER PRIMARY KEY, posting_id TEXT NOT NULL, kind TEXT NOT NULL, verdict TEXT NOT NULL, issues_json TEXT,
  doc_ids_json TEXT, reviewer TEXT, created_at TEXT NOT NULL, CHECK (verdict IN ('PASS','FAIL')));

CREATE TABLE IF NOT EXISTS status_events (
  id INTEGER PRIMARY KEY, posting_id TEXT NOT NULL, from_state TEXT, to_state TEXT NOT NULL, actor TEXT NOT NULL,
  worker_id TEXT, reason TEXT, at TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS ix_events_posting ON status_events(posting_id, id);

CREATE TABLE IF NOT EXISTS applications (
  app_id TEXT PRIMARY KEY, posting_id TEXT NOT NULL UNIQUE, requisition_key TEXT NOT NULL UNIQUE,
  company TEXT, title TEXT, country_code TEXT, submitted_at TEXT NOT NULL, confirmed_by TEXT NOT NULL,
  documents_json TEXT, confirmation_source TEXT, status TEXT NOT NULL DEFAULT 'Submitted', follow_up_at TEXT,
  notes TEXT, legacy_ref TEXT, created_at TEXT NOT NULL, CHECK (confirmed_by IN ('candidate','legacy_candidate_record')));
CREATE TABLE IF NOT EXISTS application_events (
  id INTEGER PRIMARY KEY, app_id TEXT NOT NULL, status TEXT NOT NULL, source TEXT, detail TEXT, actor TEXT NOT NULL,
  at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS email_refs (
  id INTEGER PRIMARY KEY, message_id TEXT NOT NULL UNIQUE, thread_id TEXT, app_id TEXT, sender_domain TEXT,
  subject TEXT, received_at TEXT, category TEXT, confidence REAL, match_reason TEXT, created_at TEXT NOT NULL);

CREATE TABLE IF NOT EXISTS provider_usage (
  id INTEGER PRIMARY KEY, provider TEXT NOT NULL, model TEXT, worker_id TEXT, country TEXT, task_kind TEXT,
  posting_id TEXT, started_at TEXT NOT NULL, duration_s REAL, tokens_in INTEGER, tokens_out INTEGER,
  cost_equiv_usd REAL, outcome TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS rate_limits (provider TEXT PRIMARY KEY, limited_until TEXT, detail TEXT, recorded_at TEXT);
CREATE TABLE IF NOT EXISTS errors (
  id INTEGER PRIMARY KEY, worker_id TEXT, task_id INTEGER, posting_id TEXT, kind TEXT, message TEXT, at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS audit_log (
  id INTEGER PRIMARY KEY, actor TEXT NOT NULL, action TEXT NOT NULL, target TEXT, detail TEXT, at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS transitions (src TEXT NOT NULL, dst TEXT NOT NULL, PRIMARY KEY(src, dst));
"""

APPEND_ONLY = ["status_events", "eligibility_assessments", "technical_assessments", "quality_audits", "audit_log",
               "application_events", "jd_versions", "documents"]


def _triggers() -> str:
    out = []
    for t in APPEND_ONLY:
        out.append(f"CREATE TRIGGER IF NOT EXISTS ao_{t}_u BEFORE UPDATE ON {t} BEGIN "
                   f"SELECT RAISE(ABORT, 'append-only table {t}'); END;")
        out.append(f"CREATE TRIGGER IF NOT EXISTS ao_{t}_d BEFORE DELETE ON {t} BEGIN "
                   f"SELECT RAISE(ABORT, 'append-only table {t}'); END;")
    out.append("""CREATE TRIGGER IF NOT EXISTS postings_state_guard BEFORE UPDATE OF state ON postings
      WHEN NEW.state <> OLD.state BEGIN
        SELECT RAISE(ABORT, 'illegal state transition')
          WHERE NOT EXISTS (SELECT 1 FROM transitions WHERE src = OLD.state AND dst = NEW.state);
        SELECT RAISE(ABORT, 'SUBMITTED requires a candidate-confirmed application record')
          WHERE NEW.state = 'SUBMITTED' AND NOT EXISTS (
            SELECT 1 FROM applications WHERE posting_id = NEW.posting_id AND confirmed_by = 'candidate');
        SELECT RAISE(ABORT, 'quality gate: no PASS audit on record')
          WHERE NEW.state IN ('QUALITY_VERIFIED') AND NOT EXISTS (
            SELECT 1 FROM quality_audits WHERE posting_id = NEW.posting_id AND verdict = 'PASS'
              AND kind = 'gate' AND id = (SELECT MAX(id) FROM quality_audits
                                           WHERE posting_id = NEW.posting_id AND kind = 'gate'));
      END;""")
    out.append("""CREATE TRIGGER IF NOT EXISTS postings_insert_state BEFORE INSERT ON postings
      WHEN NEW.state NOT IN ('DISCOVERED', 'DUPLICATE') BEGIN
        SELECT RAISE(ABORT, 'postings must start DISCOVERED'); END;""")
    out.append("""CREATE TRIGGER IF NOT EXISTS applications_no_delete BEFORE DELETE ON applications BEGIN
        SELECT RAISE(ABORT, 'application history is permanent'); END;""")
    return "\n".join(out)


def connect(path=None, timeout=30.0) -> sqlite3.Connection:
    path = str(path or config.db_path())
    con = sqlite3.connect(path, timeout=timeout, isolation_level=None, check_same_thread=False)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA journal_mode=WAL")
    con.execute("PRAGMA synchronous=NORMAL")
    con.execute("PRAGMA foreign_keys=ON")
    con.execute(f"PRAGMA busy_timeout={int(timeout * 1000)}")
    return con


def init(path=None) -> sqlite3.Connection:
    con = connect(path)
    con.executescript(DDL)
    con.executescript(_triggers())
    from . import reflection
    reflection.ensure(con)
    have = {r[1] for r in con.execute("PRAGMA table_info(provider_usage)")}
    for col in ("tokens_fresh", "cache_read", "cache_create"):        # 2026-12-16: split input tokens (additive migration)
        if col not in have:
            con.execute(f"ALTER TABLE provider_usage ADD COLUMN {col} INTEGER")
    with tx(con):
        con.execute("DELETE FROM transitions")
        con.executemany("INSERT INTO transitions(src, dst) VALUES (?, ?)", states.transition_rows())
        con.execute("INSERT OR REPLACE INTO meta(key, value) VALUES ('schema_version', ?)", (str(SCHEMA_VERSION),))
    return con


@contextlib.contextmanager
def tx(con: sqlite3.Connection, retries: int = 8):
    """BEGIN IMMEDIATE transaction; retried on SQLITE_BUSY at BEGIN (the busy timeout covers statements)."""
    for i in range(retries):
        try:
            con.execute("BEGIN IMMEDIATE")
            break
        except sqlite3.OperationalError as e:
            if "locked" not in str(e) and "busy" not in str(e):
                raise
            time.sleep(0.05 * (2 ** i))
    else:
        raise sqlite3.OperationalError("could not acquire write lock")
    try:
        yield con
        con.execute("COMMIT")
    except BaseException:
        con.execute("ROLLBACK")
        raise


class TransitionError(Exception):
    pass


def transition(con, posting_id: str, dst: str, actor: str, worker_id: str | None = None, reason: str = "",
               expect: str | tuple | None = None, extra: dict | None = None, in_tx: bool = False) -> str:
    """Move a posting along the state machine, recording an append-only event. Returns the previous state.
    `expect` makes the move conditional (optimistic concurrency): if the posting is not in that state, nothing changes."""
    def run():
        row = con.execute("SELECT state FROM postings WHERE posting_id = ?", (posting_id,)).fetchone()
        if not row:
            raise TransitionError(f"unknown posting {posting_id}")
        src = row["state"]
        if expect is not None and src not in ((expect,) if isinstance(expect, str) else expect):
            raise TransitionError(f"{posting_id}: expected {expect}, is {src}")
        if (src, dst) in states.CANDIDATE_ONLY and actor != "candidate" and not (
                actor == "system-maintenance" and (src, dst) in states.MAINTENANCE_OK and reason.startswith("engine correction:")):
            raise TransitionError(f"{src}->{dst} is candidate-only")
        if not states.allowed(src, dst):
            raise TransitionError(f"{posting_id}: illegal {src}->{dst}")
        sets, vals = ["state = ?", "state_at = ?"], [dst, now()]
        for k, v in (extra or {}).items():
            sets.append(f"{k} = ?")
            vals.append(v)
        con.execute(f"UPDATE postings SET {', '.join(sets)} WHERE posting_id = ?", (*vals, posting_id))
        con.execute("INSERT INTO status_events(posting_id, from_state, to_state, actor, worker_id, reason, at)"
                    " VALUES (?,?,?,?,?,?,?)", (posting_id, src, dst, actor, worker_id, reason[:1000], now()))
        return src
    if in_tx:
        return run()
    with tx(con):
        return run()


def audit(con, actor: str, action: str, target: str = "", detail=None):
    if isinstance(detail, (dict, list)):
        detail = json.dumps(detail, ensure_ascii=False)[:4000]
    con.execute("INSERT INTO audit_log(actor, action, target, detail, at) VALUES (?,?,?,?,?)",
                (actor, action, (target or "")[:500], detail, now()))


def error(con, worker_id, kind, message, task_id=None, posting_id=None):
    con.execute("INSERT INTO errors(worker_id, task_id, posting_id, kind, message, at) VALUES (?,?,?,?,?,?)",
                (worker_id, task_id, posting_id, kind, str(message)[:2000], now()))


def get_control(con, key, default=None):
    r = con.execute("SELECT value FROM control WHERE key = ?", (key,)).fetchone()
    return r["value"] if r else default


def set_control(con, key, value, actor="system"):
    con.execute("INSERT INTO control(key, value, updated_at, actor) VALUES (?,?,?,?) ON CONFLICT(key) DO UPDATE SET"
                " value = excluded.value, updated_at = excluded.updated_at, actor = excluded.actor",
                (key, value, now(), actor))

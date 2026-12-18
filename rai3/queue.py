"""Durable task queue with leases, idempotency, retries, backoff, rate-limit parking and a dead-letter state.

Claiming happens inside BEGIN IMMEDIATE (the single SQLite writer lock), so two workers can never lease the same task.
A lease expires if its owner stops heartbeating (crash, kill -9, sleep); `recover_expired` returns such tasks to the
queue without counting a failed attempt against them more than once.
"""
from __future__ import annotations

import json
import random

from . import db

TERMINAL = ("DONE", "DEAD", "CANCELLED")


def enqueue(con, kind: str, key: str, country: str | None = None, posting_id: str | None = None,
            payload: dict | None = None, priority: int = 50, delay_s: float = 0, max_attempts: int = 5,
            in_tx: bool = False) -> int | None:
    """Idempotent: a second enqueue with the same key is a no-op while the first is not terminal; after it is terminal
    the key is reused only if the caller passes a new key (e.g. with a version suffix). Returns task_id or None."""
    t = db.now()
    run_after = db.iso(db.ts(t) + delay_s) if delay_s else t

    def run():
        cur = con.execute(
            "INSERT INTO tasks(kind, country, posting_id, payload_json, idempotency_key, priority, max_attempts,"
            " run_after, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?) ON CONFLICT(idempotency_key) DO NOTHING",
            (kind, country, posting_id, json.dumps(payload or {}), key, priority, max_attempts, run_after, t, t))
        return cur.lastrowid if cur.rowcount else None
    if in_tx:
        return run()
    with db.tx(con):
        return run()


def held_postings() -> list:
    """Owner holds (config `owner_holds`: posting_id -> reason). Persistent: a held posting's tasks are never claimed,
    whatever their run_after; only removing the entry from config.json releases it (owner 2026-12-18)."""
    try:
        from . import config
        return sorted((config.load().get("owner_holds") or {}).keys())
    except Exception:
        return []


def fairness() -> dict:
    """Re-match starvation guard (owner 2026-12-18): when match tasks have waited longer than `starve_after_min` and they
    made up less than `match_min_share` of this worker's completed tasks in the last hour, the oldest such match runs next."""
    try:
        from . import config
        f = config.load().get("queue_fairness") or {}
    except Exception:
        f = {}
    return {"match_min_share": float(f.get("match_min_share", 0.25)), "starve_after_min": float(f.get("starve_after_min", 90))}


def _starving_match(con, t: str, countries: tuple, hold_sql: str, hold_args: list):
    fr = fairness()
    if fr["match_min_share"] <= 0:
        return None
    cin = ",".join("?" * len(countries))
    since = db.iso(db.ts(t) - 3600)
    done = con.execute(f"SELECT kind FROM tasks WHERE status='DONE' AND updated_at >= ? AND country IN ({cin})"
                       " AND kind NOT IN ('discover','research','reflect')", (since, *countries)).fetchall()
    if done and sum(1 for r in done if r["kind"] == "match") / len(done) >= fr["match_min_share"]:
        return None
    old = db.iso(db.ts(t) - fr["starve_after_min"] * 60)
    return con.execute("SELECT task_id FROM tasks WHERE status IN ('QUEUED','RETRY_PENDING','RATE_LIMITED') AND kind='match'"
                       f" AND run_after <= ? AND country IN ({cin}){hold_sql} ORDER BY run_after ASC, task_id ASC LIMIT 1",
                       (old, *countries, *hold_args)).fetchone()


def claim(con, worker_id: str, countries: tuple, kinds: tuple | None = None, lease_s: int = 900, posting_id: str | None = None):
    """Atomically lease the highest-priority runnable task for these countries (None = global tasks too).
    Owner-held postings are never claimed; starving re-matches get a minimum share (see `fairness`)."""
    t = db.now()
    holds = held_postings()
    hold_sql = (f" AND (posting_id IS NULL OR posting_id NOT IN ({','.join('?' * len(holds))}))" if holds else "")
    with db.tx(con):
        row = None
        if not posting_id and (not kinds or "match" in kinds):
            row = _starving_match(con, t, countries, hold_sql, holds)
        q = ("SELECT task_id FROM tasks WHERE status IN ('QUEUED','RETRY_PENDING','RATE_LIMITED') AND run_after <= ?"
             f" AND (country IN ({','.join('?' * len(countries))}) OR country IS NULL)" + hold_sql)
        args = [t, *countries, *holds]
        if kinds:
            q += f" AND kind IN ({','.join('?' * len(kinds))})"
            args += list(kinds)
        if posting_id:
            q += " AND posting_id = ?"
            args.append(posting_id)
        q += " ORDER BY priority ASC, run_after ASC, task_id ASC LIMIT 1"
        row = row or con.execute(q, args).fetchone()
        if not row:
            return None
        con.execute("UPDATE tasks SET status='LEASED', lease_owner=?, lease_expires=?, attempts=attempts+1,"
                    " updated_at=? WHERE task_id=? AND status IN ('QUEUED','RETRY_PENDING','RATE_LIMITED')",
                    (worker_id, db.iso(db.ts(t) + lease_s), t, row["task_id"]))
        task = dict(con.execute("SELECT * FROM tasks WHERE task_id=?", (row["task_id"],)).fetchone())
    task["payload"] = json.loads(task.get("payload_json") or "{}")
    return task


def extend(con, task_id: int, worker_id: str, lease_s: int = 900) -> bool:
    with db.tx(con):
        cur = con.execute("UPDATE tasks SET lease_expires=?, updated_at=? WHERE task_id=? AND lease_owner=?"
                          " AND status='LEASED'", (db.iso(db.ts(db.now()) + lease_s), db.now(), task_id, worker_id))
    return cur.rowcount == 1


def complete(con, task_id: int, worker_id: str, result: dict | None = None, in_tx: bool = False) -> bool:
    def run():
        cur = con.execute("UPDATE tasks SET status='DONE', result_json=?, lease_owner=NULL, lease_expires=NULL,"
                          " updated_at=? WHERE task_id=? AND lease_owner=? AND status='LEASED'",
                          (json.dumps(result or {})[:20000], db.now(), task_id, worker_id))
        return cur.rowcount == 1
    if in_tx:
        return run()
    with db.tx(con):
        return run()


def backoff_s(attempts: int, base: float = 60, cap: float = 3600) -> float:
    return min(cap, base * (2 ** max(0, attempts - 1))) * (0.8 + 0.4 * random.random())


def fail(con, task_id: int, worker_id: str, error: str, base: float = 60, cap: float = 3600, permanent=False) -> str:
    """Retry with exponential backoff + jitter, or dead-letter after max_attempts / on a permanent error."""
    with db.tx(con):
        r = con.execute("SELECT attempts, max_attempts FROM tasks WHERE task_id=?", (task_id,)).fetchone()
        dead = permanent or r["attempts"] >= r["max_attempts"]
        status = "DEAD" if dead else "RETRY_PENDING"
        run_after = db.now() if dead else db.iso(db.ts(db.now()) + backoff_s(r["attempts"], base, cap))
        con.execute("UPDATE tasks SET status=?, last_error=?, run_after=?, lease_owner=NULL, lease_expires=NULL,"
                    " updated_at=? WHERE task_id=? AND lease_owner=?",
                    (status, error[:2000], run_after, db.now(), task_id, worker_id))
    return status


def park_rate_limited(con, task_id: int, worker_id: str, until_iso: str, detail: str):
    """Provider limit: the attempt is refunded (a limit is not the task's fault) and the task waits until `until`."""
    with db.tx(con):
        con.execute("UPDATE tasks SET status='RATE_LIMITED', attempts=MAX(0, attempts-1), run_after=?, last_error=?,"
                    " lease_owner=NULL, lease_expires=NULL, updated_at=? WHERE task_id=? AND lease_owner=?",
                    (until_iso, ("rate limit: " + detail)[:2000], db.now(), task_id, worker_id))


def release(con, task_id: int, worker_id: str, delay_s: float = 0):
    """Graceful shutdown / pause: hand the task back untouched (attempt refunded)."""
    with db.tx(con):
        con.execute("UPDATE tasks SET status='QUEUED', attempts=MAX(0, attempts-1), run_after=?, lease_owner=NULL,"
                    " lease_expires=NULL, updated_at=? WHERE task_id=? AND lease_owner=? AND status='LEASED'",
                    (db.iso(db.ts(db.now()) + delay_s), db.now(), task_id, worker_id))


def recover_expired(con) -> int:
    """Leases whose owner stopped heartbeating go back to the queue (the attempt stays counted: a crash mid-task
    may have been caused by the task)."""
    with db.tx(con):
        cur = con.execute("UPDATE tasks SET status='RETRY_PENDING', last_error=COALESCE(last_error,'') ||"
                          " ' | lease expired (owner ' || COALESCE(lease_owner,'?') || ')', lease_owner=NULL,"
                          " lease_expires=NULL, updated_at=? WHERE status='LEASED' AND lease_expires < ?",
                          (db.now(), db.now()))
    return cur.rowcount


def requeue_dead(con, task_id: int | None = None) -> int:
    with db.tx(con):
        q = "UPDATE tasks SET status='QUEUED', attempts=0, run_after=?, updated_at=? WHERE status='DEAD'"
        args = [db.now(), db.now()]
        if task_id:
            q += " AND task_id=?"
            args.append(task_id)
        return con.execute(q, args).rowcount


def depth(con, country: str | None = None) -> dict:
    q = "SELECT status, COUNT(*) n FROM tasks"
    args = []
    if country:
        q += " WHERE country=?"
        args.append(country)
    return {r["status"]: r["n"] for r in con.execute(q + " GROUP BY status", args)}


# ---------------------------------------------------------------- resource slots (bounded concurrency across processes)
def acquire_slot(con, name: str, capacity: int, holder: str, ttl_s: int = 900) -> int | None:
    with db.tx(con):
        t = db.now()
        for i in range(capacity):
            con.execute("INSERT OR IGNORE INTO slots(name, idx) VALUES (?, ?)", (name, i))
        r = con.execute("SELECT idx FROM slots WHERE name=? AND idx < ? AND (holder IS NULL OR expires < ?)"
                        " ORDER BY idx LIMIT 1", (name, capacity, t)).fetchone()
        if not r:
            return None
        con.execute("UPDATE slots SET holder=?, expires=? WHERE name=? AND idx=?",
                    (holder, db.iso(db.ts(t) + ttl_s), name, r["idx"]))
        return r["idx"]


def release_slot(con, name: str, idx: int, holder: str):
    with db.tx(con):
        con.execute("UPDATE slots SET holder=NULL, expires=NULL WHERE name=? AND idx=? AND holder=?", (name, idx, holder))

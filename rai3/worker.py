"""Country worker process. Six of these (US, CA, UK, DE, AE, AU) share one database, KB service and artifact store.

    python -m rai3.worker --country US            (normally via `rai3 start US`)

A worker is a deterministic orchestrator: it claims leased tasks for its country, runs the stage handler, and records
results. Claude Opus is invoked per task with targeted context (never the whole corpus). Long-running operation is
durable because state lives in the database, not in a conversation: kill -9 at any point loses at most the current
task attempt, whose lease then expires and is retried.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import resource
import shutil
import signal
import sys
import threading
import time
import traceback

from . import config, db, kb_client, llm, queue, stages

LLM_KINDS = ("match", "documents", "outreach", "quality", "research", "reflect")
NON_LLM_KINDS = ("discover", "verify", "eligibility", "evidence", "browser", "register")


class Worker:
    def __init__(self, country: str, worker_id: str | None = None, runner=None, max_tasks: int | None = None,
                 idle_exit: bool = False, headless: bool = True, log=None, only_posting: str | None = None, seed: bool = True):
        self.cfg = config.load()
        self.country = country
        self.cc = config.country_config(country)
        self.worker_id = worker_id or self.cc["worker_id"]
        self.con = db.init()
        self.runner = runner
        self.max_tasks = max_tasks
        self.idle_exit = idle_exit
        self.stop = threading.Event()
        self.hard_stop = False
        self.current = None
        self.done = 0
        self.headless = headless
        self.only_posting = only_posting
        self.do_seed = seed
        self.logf = open(config.logs() / f"{self.worker_id}.log", "a", buffering=1)
        self.log = log or self._log

    def _log(self, msg, **kv):
        line = json.dumps({"at": db.now(), "worker": self.worker_id, "msg": msg, **kv}, ensure_ascii=False, default=str)
        self.logf.write(line + "\n")

    # ------------------------------------------------------------------ lifecycle
    def register(self):
        with db.tx(self.con):
            self.con.execute("INSERT INTO workers(worker_id, country, pid, status, desired, started_at, heartbeat_at) VALUES"
                             " (?,?,?,?,?,?,?) ON CONFLICT(worker_id) DO UPDATE SET pid=excluded.pid, status='STARTING',"
                             " desired='RUNNING', started_at=excluded.started_at, heartbeat_at=excluded.heartbeat_at, last_error=NULL",
                             (self.worker_id, self.country, os.getpid(), "STARTING",
                              "RUNNING", db.now(), db.now()))
            self.con.execute("INSERT OR REPLACE INTO countries(code, name, config_sha256, config_json, updated_at) VALUES (?,?,?,?,?)",
                             (self.country, self.cc["name"], hashlib.sha256(json.dumps(self.cc, sort_keys=True).encode()).hexdigest(),
                              json.dumps(self.cc), db.now()))
            db.audit(self.con, self.worker_id, "worker_start", self.country, {"pid": os.getpid()})

    def initialize_candidate_context(self):
        """Stage 0: versioned candidate snapshot from the KB resume layer (broad knowledge; retrieval does the rest)."""
        try:
            b = kb_client.briefing()
        except kb_client.KBUnavailable as e:
            self.log("kb unavailable at start", error=str(e))
            return None
        body = json.dumps(b, sort_keys=True, ensure_ascii=False)
        sha = hashlib.sha256(body.encode()).hexdigest()
        d = config.artifacts() / "briefings"
        d.mkdir(parents=True, exist_ok=True)
        p = d / f"briefing_{sha[:16]}.json"
        if not p.exists():
            p.write_text(body)
        kbv = stages.kb_version_id(self.con, b["manifest"])
        with db.tx(self.con):
            self.con.execute("INSERT INTO candidate_snapshots(kb_version_id, worker_id, sha256, briefing_path, tokens_est, created_at)"
                             " VALUES (?,?,?,?,?,?)", (kbv, self.worker_id, sha, str(p), len(body) // 4, db.now()))
        self.log("candidate snapshot", sha=sha[:16], tokens_est=len(body) // 4, kb=b["manifest"].get("code_commit"))
        return sha

    def heartbeat_loop(self):
        hcon = db.connect()                     # own connection: sqlite connections are not shared across threads
        while not self.stop.is_set():
            try:
                rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / (1024 * 1024)     # macOS: bytes
                cur = self.current
                with db.tx(hcon):
                    hcon.execute("UPDATE workers SET heartbeat_at=?, rss_mb=? WHERE worker_id=?",
                                 (db.now(), round(rss, 1), self.worker_id))
                if cur:
                    queue.extend(hcon, cur["task_id"], self.worker_id, self.cfg["lease_s"])
            except Exception as e:
                self.log("heartbeat error", error=str(e))
            self.stop.wait(self.cfg["heartbeat_s"])

    def set_status(self, status, **kw):
        sets = ", ".join(["status=?"] + [f"{k}=?" for k in kw])
        with db.tx(self.con):
            self.con.execute(f"UPDATE workers SET {sets} WHERE worker_id=?", (status, *kw.values(), self.worker_id))

    def desired(self) -> str:
        r = self.con.execute("SELECT desired FROM workers WHERE worker_id=?", (self.worker_id,)).fetchone()
        if db.get_control(self.con, "estop") == "1":
            return "PAUSED"
        return r["desired"] if r else "RUNNING"

    def disk_ok(self) -> bool:
        free = shutil.disk_usage(str(config.home())).free / 2 ** 30
        return free >= self.cfg["min_free_disk_gb"]

    def ack_policy(self):
        """Record which policy version this worker is running (verifiable from any session: `bin/rai3 status`)."""
        with db.tx(self.con):
            db.set_control(self.con, f"policy_ack:{self.worker_id}",
                           json.dumps({"policy_version": self.cfg.get("policy_version"), "budget": self.cfg.get("daily_llm_task_budget"),
                                       "package_cap": self.cfg.get("max_packages_per_country_per_day"), "pid": os.getpid(),
                                       "at": db.now()}), self.worker_id)

    def maybe_reload_policy(self):
        """Live reload: a changed $RAI3_HOME/config.json is picked up within ~30 s without restarting the worker."""
        now = time.time()
        if now - getattr(self, "_policy_checked", 0) < 30:
            return
        self._policy_checked = now
        p = config.home() / "config.json"
        m = p.stat().st_mtime if p.exists() else 0
        if m != getattr(self, "_policy_mtime", None):
            first = getattr(self, "_policy_mtime", None) is None
            self._policy_mtime = m
            if not first:
                self.cfg = config.load()
                self.log("policy reloaded", version=self.cfg.get("policy_version"))
                self.ack_policy()

    def seed(self):
        day = db.now()[:10]
        queue.enqueue(self.con, "discover", f"discover:{self.country}:boot:{day}", self.country, None, priority=10)
        queue.enqueue(self.con, "research", f"research:{self.country}:boot:{day}", self.country, None, priority=11)
        queue.enqueue(self.con, "reflect", f"reflect:{self.country}:boot:{day}", self.country, None, priority=60, delay_s=1800)

    # ------------------------------------------------------------------ main loop
    def run(self):
        self.register()
        self.initialize_candidate_context()
        if self.do_seed:
            self.seed()
        hb = threading.Thread(target=self.heartbeat_loop, daemon=True)
        hb.start()
        self.set_status("RUNNING")
        self.log("started", country=self.country)
        last_recover = 0
        self.ack_policy()
        try:
            while not self.stop.is_set():
                self.maybe_reload_policy()
                d = self.desired()
                if d == "STOPPED":
                    break
                if d == "PAUSED":
                    self.set_status("PAUSED")
                    time.sleep(3)
                    continue
                if time.time() - last_recover > 60:
                    n = queue.recover_expired(self.con)
                    if n:
                        self.log("recovered expired leases", n=n)
                    last_recover = time.time()
                lim = llm.limited_until(self.con)
                kinds = None
                if lim:
                    kinds = NON_LLM_KINDS                      # keep doing non-model work while the provider limit lasts
                cap = self.cfg.get("max_packages_per_country_per_day", -1)
                if cap >= 0:
                    started = self.con.execute(
                        "SELECT COUNT(DISTINCT posting_id) FROM tasks WHERE kind='documents' AND country=? AND status IN ('LEASED','DONE')"
                        " AND updated_at >= ?", (self.country, db.now()[:10])).fetchone()[0]
                    if started >= cap:
                        kinds = tuple(k for k in (kinds or (LLM_KINDS + NON_LLM_KINDS)) if k != "documents")
                if not self.disk_ok():
                    kinds = ("discover", "verify", "eligibility", "register")
                    self.log("low disk: generation paused")
                task = queue.claim(self.con, self.worker_id, (self.country,), kinds, self.cfg["lease_s"], self.only_posting)
                if not task:
                    status = "RATE_LIMITED" if lim else "IDLE"
                    self.set_status(status, rate_limited_until=lim, current_task=None)   # idle: no stale task for the hung check
                    if self.idle_exit:            # test/one-shot mode; services wait for the provider instead
                        break
                    time.sleep(5 if not lim else 15)
                    continue
                self.execute(task)
                self.done += 1
                if self.max_tasks and self.done >= self.max_tasks:
                    break
        finally:
            self.stop.set()
            if self.current:
                queue.release(self.con, self.current["task_id"], self.worker_id)
            self.set_status("STOPPED", current_task=None)
            with db.tx(self.con):
                db.audit(self.con, self.worker_id, "worker_stop", self.country, {"tasks_done": self.done})
            self.log("stopped", tasks=self.done)

    def execute(self, task):
        self.current = {"task_id": task["task_id"], "kind": task["kind"], "posting_id": task["posting_id"], "since": db.now()}
        self.set_status("WORKING", current_task=json.dumps(self.current))
        c = stages.Ctx(self.con, self.worker_id, self.country, runner=self.runner, log=self.log, browser_headless=self.headless)
        t0 = time.time()
        try:
            res = stages.HANDLERS[task["kind"]](c, task)
            queue.complete(self.con, task["task_id"], self.worker_id, res)
            self.log("task done", kind=task["kind"], posting=task["posting_id"], s=round(time.time() - t0, 1), result=res)
        except stages.Skip as e:
            queue.complete(self.con, task["task_id"], self.worker_id, {"skipped": str(e)})
        except llm.RateLimited as e:
            queue.park_rate_limited(self.con, task["task_id"], self.worker_id, e.until, e.detail)
            self.set_status("RATE_LIMITED", rate_limited_until=e.until, last_error=e.detail[:300])
            self.log("rate limited", until=e.until, detail=e.detail[:200])
        except Exception as e:
            msg = f"{type(e).__name__}: {e}"
            st = queue.fail(self.con, task["task_id"], self.worker_id, msg + "\n" + traceback.format_exc()[-1500:],
                            self.cfg["backoff_base_s"], self.cfg["backoff_max_s"],
                            permanent=isinstance(e, llm.LLMError) and not e.transient)
            with db.tx(self.con):
                db.error(self.con, self.worker_id, task["kind"], msg, task["task_id"], task["posting_id"])
                self.con.execute("UPDATE workers SET last_error=? WHERE worker_id=?", (msg[:300], self.worker_id))
                if st == "DEAD" and task["posting_id"]:
                    p = self.con.execute("SELECT state FROM postings WHERE posting_id=?", (task["posting_id"],)).fetchone()
                    if p and "FAILED" in __import__("rai3.states", fromlist=["T"]).T.get(p["state"], []):
                        db.transition(self.con, task["posting_id"], "FAILED", "worker", self.worker_id,
                                      f"{task['kind']} dead-lettered: {msg[:300]}", in_tx=True)
            self.log("task failed", kind=task["kind"], posting=task["posting_id"], status=st, error=msg[:300])
        finally:
            self.current = None


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--country", required=True, choices=config.COUNTRIES)
    ap.add_argument("--worker-id")
    ap.add_argument("--max-tasks", type=int)
    ap.add_argument("--idle-exit", action="store_true")
    ap.add_argument("--fake-llm", action="store_true", help="deterministic mock model (tests/offline pilot only)")
    ap.add_argument("--headed", action="store_true")
    ap.add_argument("--only-posting", help="pilot mode: run only this posting's tasks")
    ap.add_argument("--no-seed", action="store_true", help="do not schedule a discovery cycle")
    a = ap.parse_args(argv)
    config.ensure_dirs()
    runner = None
    if a.fake_llm:
        from .fakellm import runner as fake
        runner = fake
    w = Worker(a.country, a.worker_id, runner=runner, max_tasks=a.max_tasks, idle_exit=a.idle_exit, headless=not a.headed,
               only_posting=a.only_posting, seed=not a.no_seed)

    def term(sig, frm):
        if w.stop.is_set():
            sys.exit(1)
        w.stop.set()                     # finish the current step, release nothing mid-write, then exit
    signal.signal(signal.SIGTERM, term)
    signal.signal(signal.SIGINT, term)
    (config.run_dir() / f"{w.worker_id}.pid").write_text(str(os.getpid()))
    w.run()


if __name__ == "__main__":
    main()

"""`rai3` command line: launch, pause, resume, stop, status, recovery and candidate actions.

    bin/rai3 doctor                     check prerequisites and print fixes
    bin/rai3 demo                       safe offline demo (example KB, simulated job board, MOCK model; never submits)
    bin/rai3 init                       create DB and register countries (optional legacy import: config legacy_tracker_db)
    bin/rai3 kb build [--source DIR]    build your knowledge base from a KB source folder (default: the example)
    bin/rai3 supervise                  foreground supervisor loop (recover --restart every 5 min)
    bin/rai3 kb start|stop|status|reload|pin [--kb-commit C]
    bin/rai3 start US [CA ...] | all    start country workers (detached, one process each)
    bin/rai3 stop US | all              graceful stop (finish the current step, checkpoint, exit)
    bin/rai3 pause US | all             keep the process, stop claiming work (checkpoints preserved)
    bin/rai3 resume US | all
    bin/rai3 estop / estop-clear        global emergency stop: every worker pauses after its current step
    bin/rai3 status [--json]            workers, heartbeats, queues, rate limits, counts
    bin/rai3 recover [--dead] [--restart]  expired leases back to the queue; dead-lettered tasks re-queued; crashed workers restarted
    bin/rai3 dashboard start|stop       dashboard on http://127.0.0.1:8766 (config dashboard_port)
    bin/rai3 launch-all                 kb service + dashboard + six workers
    bin/rai3 submitted P00012 --confirm "I submitted it"   record a submission YOU made (candidate action)
"""
from __future__ import annotations

import argparse
import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

from . import config, db, kb_client, queue, stages, states

PY = sys.executable


def alive(pid: int | None, marker: str) -> bool:
    if not pid:
        return False
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    cmd = subprocess.run(["ps", "-p", str(pid), "-o", "command="], capture_output=True, text=True).stdout
    return marker in cmd


def pidfile(name) -> Path:
    return config.run_dir() / f"{name}.pid"


def read_pid(name):
    p = pidfile(name)
    try:
        return int(p.read_text().strip())
    except (OSError, ValueError):
        return None


def spawn(name: str, args: list, marker: str) -> int:
    pid = read_pid(name)
    if alive(pid, marker):
        print(f"{name}: already running (pid {pid})")
        return pid
    log = open(config.logs() / f"{name}.out", "a")
    p = subprocess.Popen([PY, *args], cwd=str(config.REPO), stdout=log, stderr=subprocess.STDOUT, start_new_session=True,
                         env={**os.environ, "PYTHONUNBUFFERED": "1"})
    pidfile(name).write_text(str(p.pid))
    (config.run_dir() / f"{name}.args.json").write_text(json.dumps(args))      # recover --restart reuses the same mode
    print(f"{name}: started pid {p.pid}")
    return p.pid


def terminate(name: str, marker: str, wait_s: float = 60) -> bool:
    pid = read_pid(name)
    if not alive(pid, marker):
        print(f"{name}: not running")
        return True
    os.kill(pid, signal.SIGTERM)
    t = time.time()
    while time.time() - t < wait_s and alive(pid, marker):
        time.sleep(0.5)
    ok = not alive(pid, marker)
    print(f"{name}: {'stopped' if ok else 'still finishing its current step (SIGTERM sent)'}")
    return ok


def countries(arg: list) -> list:
    if not arg or arg == ["all"]:
        return list(config.COUNTRIES)
    out = [a.upper() for a in arg]
    bad = [c for c in out if c not in config.COUNTRIES]
    if bad:
        sys.exit(f"unknown country {bad}; use {config.COUNTRIES} or all")
    return out


def wid(cc):
    return config.country_config(cc)["worker_id"]


def kb_build(source: str | None, force: bool = False, provider: str | None = None) -> dict:
    """Compile a KB source folder (00_PROFILE, 02_EMPLOYMENT, 16_ROLE_MAPPINGS, 17_RESUME_TEMPLATES, _staging/<shard>/*.jsonl)
    into the runtime KB ($RAI3_HOME/kb or config kb_root): career_kb.build -> views -> index build + verify. Deterministic,
    no model calls. Never overwrites a folder it did not build unless --force."""
    import shutil
    cfg = config.load()
    src = Path(source).expanduser() if source else config.REPO / "examples" / "kb_source"
    dst = config.kb_data_dir(cfg)
    prov = provider or cfg.get("kb_embedding_provider", "hashing")
    if not (src / "_staging").is_dir() or not (src / "00_PROFILE" / "MASTER_CAREER_PROFILE.json").exists():
        sys.exit(f"{src} is not a KB source folder (needs 00_PROFILE/MASTER_CAREER_PROFILE.json and _staging/<shard>/)")
    if dst.exists():
        if not (dst / ".built_by_rai3").exists() and not force:
            sys.exit(f"{dst} exists and was not built by `rai3 kb build`; pass --force to replace it")
        shutil.rmtree(dst)
    shutil.copytree(src, dst)
    (dst / ".built_by_rai3").write_text(json.dumps({"source": str(src), "at": db.now(), "provider": prov}) + "\n")
    shards = sorted(p.name for p in (dst / "_staging").iterdir() if p.is_dir())
    env = {**os.environ, "PYTHONPATH": str(config.kb_runtime_dir(cfg))}
    rt = str(config.kb_runtime_dir(cfg))
    sys.path.insert(0, rt)
    from career_kb import build as kbb  # noqa: E402
    m = kbb.build(dst, shards)
    if m.get("check_errors"):
        from career_kb.check import check
        errs, _, _ = check([dst / "CANONICAL"])
        sys.exit("KB validation failed:\n  " + "\n  ".join(errs[:30]))
    for cmd in (["-m", "career_kb.views", "--kb", str(dst)],
                ["-m", "career_kb.index", "build", "--kb", str(dst), "--provider", prov],
                ["-m", "career_kb.index", "verify", "--kb", str(dst), "--provider", prov]):
        r = subprocess.run([PY, *cmd], cwd=rt, env=env, capture_output=True, text=True)
        if r.returncode:
            sys.exit(f"{' '.join(cmd[:3])} failed:\n{r.stdout[-1500:]}\n{r.stderr[-1500:]}")
    return {"kb": str(dst), "shards": shards, "counts": m["counts"], "resume_eligible_claims": m["claims_resume_eligible"],
            "verified_skills": m["skills_resume_eligible"], "provider": prov,
            "index": (dst / "18_RAG_INGESTION" / "index" / "CURRENT").read_text().strip()}


def kb_cmd(a):
    if a.action == "build":
        print(json.dumps(kb_build(a.source, a.force, a.provider), indent=1))
        return
    if a.action == "start":
        spawn("kb_service", ["-m", "rai3.kb_service"], "rai3.kb_service")
        for _ in range(90):
            try:
                print(json.dumps(kb_client.health()))
                return
            except kb_client.KBUnavailable:
                time.sleep(1)
        sys.exit("kb service did not become healthy; see logs/kb_service.out")
    if a.action == "stop":
        terminate("kb_service", "rai3.kb_service", 10)
    if a.action == "status":
        try:
            print(json.dumps(kb_client.health(), indent=1))
        except kb_client.KBUnavailable as e:
            print(f"KB service DOWN: {e}")
    if a.action == "reload":
        print(json.dumps(kb_client.call("/reload", {}), indent=1))
    if a.action == "pin":
        print(json.dumps(pin_kb(a.kb_commit), indent=1))


def pin_kb(kb_commit: str | None) -> dict:
    """Snapshot the KB data at a COMMITTED revision (+ the git-ignored index dir it names) into kb_data/. Read-only on
    the KB folder: uses `git archive` and a copy; never writes there."""
    import shutil
    cfg = config.load()
    kb = Path(cfg["kb_root"])
    c = kb_commit or subprocess.run(["git", "-C", str(kb), "rev-parse", "--short", "HEAD"], capture_output=True, text=True).stdout.strip()
    cur = (kb / "18_RAG_INGESTION/index/CURRENT").read_text().strip()
    name = f"{c}-{cur}"
    root = config.snapshot_root(cfg) / "kb_data"
    dst = root / name
    if not dst.exists():
        tmp = root / (name + ".tmp")
        shutil.rmtree(tmp, ignore_errors=True)
        tmp.mkdir(parents=True)
        arch = subprocess.run(["git", "-C", str(kb), "archive", c], capture_output=True, check=True).stdout
        subprocess.run(["tar", "-x", "-C", str(tmp)], input=arch, check=True)
        idx = tmp / "18_RAG_INGESTION" / "index"
        idx.mkdir(parents=True, exist_ok=True)
        shutil.copytree(kb / "18_RAG_INGESTION" / "index" / cur, idx / cur)
        (idx / "CURRENT").write_text(cur + "\n")
        cache = kb / "18_RAG_INGESTION" / "embedding_cache_minilm.sqlite3"
        if cache.exists():
            shutil.copy2(cache, tmp / "18_RAG_INGESTION" / cache.name)
        tmp.rename(dst)
    man = json.loads((dst / "MANIFEST.json").read_text())
    p = config.home() / "config.json"
    over = json.loads(p.read_text()) if p.exists() else {}
    over["kb_data_snapshot"] = name
    p.write_text(json.dumps(over, indent=1))
    rec = {"at": db.now(), "pinned": name, "kb_commit": c, "index_dir": cur, "corpus_sha256": man.get("corpus_sha256"),
           "code_commit": cfg["kb_runtime_commit"]}
    return rec


def status(a):
    con = db.init()
    now = db.ts(db.now())
    out = {"at": db.now(), "estop": db.get_control(con, "estop") == "1", "workers": [], "queues": {}, "rate_limit": None}
    try:
        out["kb"] = kb_client.health()
    except kb_client.KBUnavailable as e:
        out["kb"] = {"down": str(e)}
    for cc in config.COUNTRIES:
        w = con.execute("SELECT * FROM workers WHERE country=?", (cc,)).fetchone()
        w = dict(w) if w else {"worker_id": wid(cc), "status": "NEVER_STARTED"}
        pid = read_pid(w["worker_id"])
        w["process_alive"] = alive(pid, "rai3.worker")
        w["heartbeat_age_s"] = int(now - db.ts(w.get("heartbeat_at"))) if w.get("heartbeat_at") else None
        w["queue"] = queue.depth(con, cc)
        w["postings"] = {r["state"]: r["n"] for r in con.execute("SELECT state, COUNT(*) n FROM postings WHERE country_code=?"
                                                                    " GROUP BY state", (cc,))}
        w["ready"] = con.execute("SELECT COUNT(*) FROM postings WHERE country_code=? AND quality_passed_at IS NOT NULL AND state IN"
                                 f" ({','.join('?' * len(states.READY_SECTION))})", (cc, *states.READY_SECTION)).fetchone()[0]
        ack = con.execute("SELECT value FROM control WHERE key=?", (f"policy_ack:{w['worker_id']}",)).fetchone()
        w["policy"] = json.loads(ack["value"]).get("policy_version") if ack else None
        w["needs_decision"] = w["postings"].get("NEEDS_CANDIDATE_INPUT", 0) + w["postings"].get("QUALITY_FAILED", 0)
        out["workers"].append(w)
    r = con.execute("SELECT * FROM rate_limits").fetchall()
    out["rate_limit"] = [dict(x) for x in r]
    out["applications_submitted"] = con.execute("SELECT COUNT(*) FROM applications").fetchone()[0]
    if a.json:
        print(json.dumps(out, indent=1, default=str))
        return
    print(f"{out['at']}  estop={'ON' if out['estop'] else 'off'}  kb={out['kb'].get('code_commit', 'DOWN')}"
          f"/{out['kb'].get('kb_data_snapshot', '')}  submitted={out['applications_submitted']}")
    for w in out["workers"]:
        print(f"  {w['worker_id']:<10} {w['status']:<13} alive={str(w['process_alive']):<5} hb={w['heartbeat_age_s']}s"
              f"  policy={w.get('policy')}  queue={w['queue']}  ready={w['ready']}  needs_decision={w['needs_decision']}  postings={sum(w['postings'].values())}"
              + (f"  limited_until={w.get('rate_limited_until')}" if w.get("rate_limited_until") else ""))
    for x in out["rate_limit"]:
        print(f"  provider {x['provider']}: limited until {x['limited_until']} — {(x['detail'] or '')[:100]}")


def set_desired(ccs, desired):
    con = db.init()
    with db.tx(con):
        for cc in ccs:
            con.execute("INSERT INTO workers(worker_id, country, desired) VALUES (?,?,?) ON CONFLICT(worker_id) DO UPDATE SET"
                        " desired=excluded.desired", (wid(cc), cc, desired))
            db.audit(con, "candidate-cli", f"worker_{desired.lower()}", cc)
    print(f"{', '.join(ccs)}: desired={desired}")


def start(a):
    config.ensure_dirs()
    set_desired(countries(a.countries), "RUNNING")
    for cc in countries(a.countries):
        args = ["-m", "rai3.worker", "--country", cc] + (["--fake-llm"] if a.fake_llm else [])
        spawn(wid(cc), args, "rai3.worker")


def stop(a):
    ccs = countries(a.countries)
    set_desired(ccs, "STOPPED")
    for cc in ccs:
        terminate(wid(cc), "rai3.worker", a.wait)


HUNG_HEARTBEAT_S = 300          # the heartbeat thread writes every few seconds
STALLED_TASK_S = 5400           # longest legitimate step (several model calls at the 600 s timeout) is well below this


HELD_ROLLOUT = "held: CV V3 rollout paused%"


def maybe_release_cv_rollout(con) -> dict:
    """Owner condition (2026-12-16): correct the remaining packages only after the representative packages pass.
    Release the held rollout once >= min_pass of the representative postings have a CV-V2 resume version that passed the
    whole gate; stagger releases. Deterministic, no model calls; runs with the supervisor."""
    rc = config.load().get("cv_rollout") or {}
    if rc.get("order") is not None and rc.get("auto_release", True):
        return batch_rollout(con, rc)
    demo, need = rc.get("representatives") or [], int(rc.get("min_pass", 4))
    held = con.execute("SELECT COUNT(*) FROM tasks WHERE kind='documents' AND status='QUEUED' AND last_error LIKE ?",
                       (HELD_ROLLOUT,)).fetchone()[0]
    if not rc.get("auto_release", True):
        return {"held": held, "auto_release": False, "note": "owner approval required"}
    if not demo or not held:
        return {"held": held}
    passed = []
    for pid in demo:
        r = con.execute("SELECT d.generator FROM quality_audits q JOIN documents d ON d.posting_id=q.posting_id AND d.kind='resume'"
                        " AND d.doc_id = json_extract(q.doc_ids_json, '$[0]') WHERE q.posting_id=? AND q.kind='gate' AND q.verdict='PASS'"
                        " ORDER BY q.id DESC LIMIT 1", (pid,)).fetchone()
        if r and str(r["generator"]).startswith("cv-v2"):
            passed.append(pid)
    if len(passed) < need:
        return {"held": held, "representatives_passed": passed, "needed": need}
    spacing, now = int(rc.get("spacing_s", 480)), db.ts(db.now())
    ids = [r[0] for r in con.execute("SELECT task_id FROM tasks WHERE kind='documents' AND status='QUEUED' AND last_error LIKE ?"
                                     " ORDER BY task_id", (HELD_ROLLOUT,))]
    with db.tx(con):
        for i, tid in enumerate(ids):
            con.execute("UPDATE tasks SET run_after=?, last_error=NULL, updated_at=? WHERE task_id=?",
                        (db.iso(now + 60 + i * spacing), db.now(), tid))
        db.audit(con, "system-supervisor", "cv_v3_rollout_released", "documents",
                 {"representatives_passed": passed, "released": len(ids), "spacing_s": spacing})
    return {"released": len(ids), "representatives_passed": passed}


ACTIVE_STATES = ("EVIDENCE_RETRIEVED", "DOCUMENTS_GENERATED", "OUTREACH_PREPARED", "QUALITY_VERIFIED", "BROWSER_PREPARING", "FORM_VERIFIED")
PIPE_KINDS = ("documents", "outreach", "quality", "browser", "register")


def batch_rollout(con, rc: dict) -> dict:
    """Owner 2026-12-17: correct the held packages in batches of `batch_size`, in plan order; the next batch is released only
    when every posting of the current batch has settled (no pipeline task pending, not in a preparation state). A progress
    report with model usage is appended after each batch. Deterministic; runs with the supervisor."""
    cur, done = rc.get("current") or [], rc.get("done") or []
    live = lambda pid: con.execute(
        f"SELECT 1 FROM tasks WHERE posting_id=? AND kind IN ({','.join('?' * len(PIPE_KINDS))}) AND status IN"
        " ('QUEUED','LEASED','RETRY_PENDING','RATE_LIMITED') AND (last_error IS NULL OR last_error NOT LIKE 'held:%')",
        (pid, *PIPE_KINDS)).fetchone()
    state = lambda pid: (con.execute("SELECT state FROM postings WHERE posting_id=?", (pid,)).fetchone() or {"state": "?"})["state"]
    active = [pid for pid in cur if live(pid) or state(pid) in ACTIVE_STATES]
    if active:
        return {"batch": rc.get("batch_no"), "active": active}
    started = rc.get("batch_started") or db.now()
    if cur:                                                      # report the finished batch
        u = con.execute("SELECT COUNT(*), COALESCE(SUM(cost_equiv_usd),0) FROM provider_usage WHERE started_at >= ?", (started,)).fetchone()
        rows = []
        for pid in cur:
            p = con.execute("SELECT company, title, state FROM postings WHERE posting_id=?", (pid,)).fetchone()
            q = con.execute("SELECT verdict FROM quality_audits WHERE posting_id=? AND kind='gate' AND created_at >= ? ORDER BY id DESC LIMIT 1",
                            (pid, started)).fetchone()
            rows.append(f"| {pid} | {p['company']} — {p['title'][:55]} | {p['state']} | {q['verdict'] if q else '—'} |")
        rep = config.home().parent / "resume-ai-v3-ops" / "cv_v2" / "BATCH_PROGRESS.md"
        rep.parent.mkdir(parents=True, exist_ok=True)
        with rep.open("a") as f:
            f.write(f"\n## Batch {rc.get('batch_no')} — finished {db.now()} (started {started})\n"
                    f"Model calls {u[0]}, ~${u[1]:.2f} API-equivalent (all workers, same period; not a charge).\n\n"
                    "| id | company — title | state | latest gate verdict |\n|---|---|---|---|\n" + "\n".join(rows) + "\n")
        done = done + cur
    nxt = [pid for pid in rc["order"] if pid not in done and pid not in cur][: int(rc.get("batch_size", 5))]
    now = db.ts(db.now())
    with db.tx(con):
        for i, pid in enumerate(nxt):
            con.execute("UPDATE tasks SET run_after=?, last_error=NULL, updated_at=? WHERE posting_id=? AND kind='documents' AND status='QUEUED'"
                        " AND last_error LIKE ?", (db.iso(now + 30 * i), db.now(), pid, HELD_ROLLOUT))
        db.audit(con, "system-supervisor", "cv_batch_released", "documents", {"batch": (rc.get("batch_no") or 0) + 1, "postings": nxt})
    cfg_path = config.home() / "config.json"
    full = json.loads(cfg_path.read_text())
    full["cv_rollout"].update(current=nxt, done=done, batch_no=(rc.get("batch_no") or 0) + (1 if nxt else 0), batch_started=db.now())
    cfg_path.write_text(json.dumps(full, indent=1) + "\n")
    return {"released_batch": full["cv_rollout"]["batch_no"], "postings": nxt, "finished": cur}


def recover(a):
    con = db.init()
    n = queue.recover_expired(con)
    print(f"expired leases returned to queue: {n}")
    try:
        print(f"cv rollout: {maybe_release_cv_rollout(con)}")
    except Exception as e:                                  # never let this block worker recovery
        print(f"cv rollout check failed: {e}")
    try:                                                    # owner 2026-12-18: Tier B trickle when a country's Tier A is exhausted
        from . import priority
        print(f"tier B release: {priority.release_tier_b(con)}")
    except Exception as e:
        print(f"tier B release check failed: {e}")
    if a.dead:
        print(f"dead-lettered tasks re-queued: {queue.requeue_dead(con)}")
    with db.tx(con):
        for r in con.execute("SELECT worker_id, country FROM workers WHERE desired='RUNNING' AND status NOT IN ('STOPPED')").fetchall():
            if not alive(read_pid(r["worker_id"]), "rai3.worker"):
                con.execute("UPDATE workers SET status='CRASHED' WHERE worker_id=?", (r["worker_id"],))
                print(f"{r['worker_id']}: process gone (marked CRASHED)")
    if a.restart:
        # supervisor duties (owner 2026-12-16): shared services up; a worker that is alive but hung is restarted
        if not alive(read_pid("kb_service"), "rai3.kb_service"):
            print("kb_service down: starting")
            kb_cmd(type("A", (), {"action": "start"})())
        if not alive(read_pid("dashboard"), "rai3.server"):
            print("dashboard down: starting")
            spawn("dashboard", ["-m", "rai3.server"], "rai3.server")
        now = time.time()
        for r in con.execute("SELECT worker_id, country, heartbeat_at, current_task FROM workers WHERE desired='RUNNING'").fetchall():
            pid = read_pid(r["worker_id"])
            if not alive(pid, "rai3.worker"):
                continue
            hb_age = now - db.ts(r["heartbeat_at"]) if r["heartbeat_at"] else 0
            ct = json.loads(r["current_task"]) if r["current_task"] else {}
            task_age = now - db.ts(ct["since"]) if ct.get("since") else 0
            if hb_age > HUNG_HEARTBEAT_S or task_age > STALLED_TASK_S:
                print(f"{r['worker_id']}: hung (heartbeat {int(hb_age)} s, task {int(task_age)} s): restarting")
                os.kill(pid, signal.SIGTERM)
                for _ in range(60):
                    if not alive(pid, "rai3.worker"):
                        break
                    time.sleep(0.5)
                if alive(pid, "rai3.worker"):
                    os.kill(pid, signal.SIGKILL)
                with db.tx(con):
                    con.execute("UPDATE workers SET status='CRASHED' WHERE worker_id=?", (r["worker_id"],))
                    db.audit(con, "supervisor", "worker_hung_restart", r["worker_id"], {"heartbeat_s": int(hb_age), "task_s": int(task_age), "task": ct})
        queue.recover_expired(con)
        crashed = [(r["worker_id"], r["country"]) for r in
                   con.execute("SELECT worker_id, country FROM workers WHERE status='CRASHED' AND desired='RUNNING'")]
        for name, cc in crashed:                # by worker id: a country may run a second worker (owner 2026-12-18, 2 slots)
            f = config.run_dir() / f"{name}.args.json"
            args = json.loads(f.read_text()) if f.exists() else \
                ["-m", "rai3.worker", "--country", cc] + ([] if name == wid(cc) else ["--worker-id", name, "--no-seed"])
            spawn(name, args, "rai3.worker")


def estop(a, on: bool):
    con = db.init()
    with db.tx(con):
        db.set_control(con, "estop", "1" if on else "0", "candidate-cli")
        db.audit(con, "candidate-cli", "estop" if on else "estop_clear", "all")
    print("EMERGENCY STOP " + ("ON: workers pause after their current step; nothing is lost" if on else "cleared"))


def dashboard(a):
    if a.action == "start":
        spawn("dashboard", ["-m", "rai3.server"], "rai3.server")
        print(f"http://127.0.0.1:{config.load()['dashboard_port']}")
    else:
        terminate("dashboard", "rai3.server", 10)


def submitted(a):
    from . import applications
    if a.confirm != "I submitted it":
        sys.exit('refusing: pass --confirm "I submitted it" (only the candidate records a submission)')
    con = db.init()
    print(json.dumps(applications.record_submission(con, a.posting_id, "candidate", a.source or "candidate CLI", a.notes or ""), indent=1))


def reassess(a):
    """Re-open a posting that an engine defect rejected (audited; never touches submissions)."""
    con = db.init()
    with db.tx(con):
        p = con.execute("SELECT state, country_code FROM postings WHERE posting_id=?", (a.posting_id,)).fetchone()
        db.transition(con, a.posting_id, "ELIGIBILITY_CHECKED", "system-maintenance", None, f"engine correction: {a.reason}",
                      expect="REJECTED", in_tx=True)
        con.execute("UPDATE postings SET decision=NULL WHERE posting_id=?", (a.posting_id,))
        con.execute("DELETE FROM requirements WHERE posting_id=?", (a.posting_id,))      # cache only; re-extract with the fixed engine
        # match reads the latest stored eligibility assessment: re-evaluate it with the current rules (append-only)
        from . import discovery, eligibility
        jd = con.execute("SELECT text FROM jd_versions WHERE posting_id=? ORDER BY id DESC LIMIT 1", (a.posting_id,)).fetchone()
        if jd:
            req, _ = discovery.sections(jd[0])
            t = con.execute("SELECT title FROM postings WHERE posting_id=?", (a.posting_id,)).fetchone()[0]
            e = eligibility.evaluate(jd[0], "\n".join(req) or jd[0], p["country_code"], title=t or "")
            prior = con.execute("SELECT reason FROM status_events WHERE posting_id=? AND actor='candidate' AND reason LIKE"
                                " 'candidate chose to proceed%' ORDER BY id DESC LIMIT 1", (a.posting_id,)).fetchone()
            if prior and e["verdict"] in ("REVIEW", "INELIGIBLE"):
                e = {**e, "verdict": "OWNER_OVERRIDE", "overridden": e["verdict"], "owner_note": prior["reason"][:300]}
            con.execute("INSERT INTO eligibility_assessments(posting_id, verdict, checks_json, rules_version, worker_id, created_at)"
                        " VALUES (?,?,?,?,?,?)", (a.posting_id, e["verdict"], json.dumps(e), e["rules_version"], "reassess", db.now()))
        ev = con.execute("SELECT MAX(id) FROM status_events WHERE posting_id=?", (a.posting_id,)).fetchone()[0]
        queue.enqueue(con, "match", f"match:{a.posting_id}:{ev}", p["country_code"], a.posting_id, priority=10, in_tx=True)
        db.audit(con, "system-maintenance", "reassess", a.posting_id, {"reason": a.reason})
    print(f"{a.posting_id}: re-opened for matching ({a.reason})")


def rescreen(a):
    """Re-apply the current eligibility rules to postings that have not been prepared yet (audited, append-only)."""
    from . import discovery, eligibility
    con = db.init()
    n = 0
    q = ("SELECT posting_id, country_code, state FROM postings WHERE state IN ('ELIGIBILITY_CHECKED','TECHNICALLY_MATCHED',"
         "'NEEDS_CANDIDATE_INPUT') AND quality_passed_at IS NULL AND fixture=0")
    args = []
    if getattr(a, "country", None):
        q += " AND country_code=?"
        args.append(a.country.upper())
    for r in con.execute(q, args).fetchall():
        jd = con.execute("SELECT text FROM jd_versions WHERE posting_id=? ORDER BY id DESC LIMIT 1", (r["posting_id"],)).fetchone()[0]
        req, _ = discovery.sections(jd)
        t = con.execute("SELECT title FROM postings WHERE posting_id=?", (r["posting_id"],)).fetchone()[0]
        e = eligibility.evaluate(jd, "\n".join(req) or jd, r["country_code"], title=t or "")
        with db.tx(con):
            con.execute("INSERT INTO eligibility_assessments(posting_id, verdict, checks_json, rules_version, worker_id, created_at)"
                        " VALUES (?,?,?,?,?,?)", (r["posting_id"], e["verdict"], json.dumps(e), e["rules_version"], "rescreen", db.now()))
            if e["verdict"] == "INELIGIBLE":
                db.transition(con, r["posting_id"], "REJECTED", "worker", "rescreen", "eligibility (rescreen): " + e["summary"], in_tx=True)
                con.execute("UPDATE postings SET decision='REJECT' WHERE posting_id=?", (r["posting_id"],))
                con.execute("UPDATE tasks SET status='CANCELLED', updated_at=? WHERE posting_id=? AND status IN ('QUEUED','RETRY_PENDING')",
                            (db.now(), r["posting_id"]))
                n += 1
                print(f"{r['posting_id']} {r['country_code']}: REJECTED — {e['summary'][:150]}")
    print(f"rescreen: {n} newly ineligible")


def rereview(a):
    """Re-run ONLY the quality gate on the existing package (no document changes), e.g. after a review-evidence defect."""
    from pathlib import Path
    from . import kb_client, stages
    con = db.init()
    p = stages.posting(con, a.posting_id)
    v = stages.latest_doc(con, a.posting_id, "resume")["version"]
    out = stages.pkg_dir(p, v)
    ctx = json.loads((out / "evidence_used.json").read_text())
    plan = json.loads((out / "story_plan.json").read_text())
    have = {c["claim_id"] for c in ctx["claims"]}
    ids = {cl["claim_id"] for st in ([*plan.get("letter", [])] + [x for k, x in plan.items() if k != "letter"]) if isinstance(st, dict)
           for cl in st.get("claims", [])}
    if ids - have:
        ctx["claims"] += kb_client.claims(sorted(ids - have))
        (out / "evidence_used.json").write_text(json.dumps(ctx, indent=1, ensure_ascii=False))
    with db.tx(con):
        db.transition(con, a.posting_id, "OUTREACH_PREPARED", "system-maintenance", None, f"engine correction: re-review only: {a.reason}",
                      expect="QUALITY_FAILED", in_tx=True)
        ev = con.execute("SELECT MAX(id) FROM status_events WHERE posting_id=?", (a.posting_id,)).fetchone()[0]
        queue.enqueue(con, "quality", f"quality:{a.posting_id}:{ev}", p["country_code"], a.posting_id, priority=10, in_tx=True)
        db.audit(con, "system-maintenance", "rereview", a.posting_id, {"reason": a.reason, "added_claims": sorted(ids - have)})
    print(f"{a.posting_id}: re-review queued for package v{v} (+{len(ids - have)} evidence claims)")


def _open_questions(con, pid):
    b = con.execute("SELECT fields_json, status, verified_at FROM browser_states WHERE posting_id=? ORDER BY id DESC LIMIT 1", (pid,)).fetchone()
    if not b:
        return None, []
    f = json.loads(b["fields_json"] or "[]")
    return b, [x for x in f if x.get("required") and x.get("status") not in ("VERIFIED", "DRAFT", "CANDIDATE_ATTACHES")]


def ready_cmd(a):
    """Applications ready for the candidate (passed the quality gate), with every question only the candidate can answer."""
    con = db.init()
    q = "SELECT * FROM postings WHERE quality_passed_at IS NOT NULL AND state IN ('READY_FOR_REVIEW','NEEDS_CANDIDATE_INPUT','AUTHENTICATION_REQUIRED')"
    args = []
    if a.country:
        q += " AND country_code=?"
        args.append(a.country.upper())
    rows = con.execute(q, args).fetchall()
    print(f"{len(rows)} application(s) ready for your review")
    for p in rows:
        b, open_q = _open_questions(con, p["posting_id"])
        print(f"\n{p['posting_id']}  {p['company']} — {p['title']}  [{p['country_code']}]")
        print(f"  apply: {p['apply_url']}")
        print(f"  form: {b['status'] if b else 'not prepared'} (verified {b['verified_at'] if b else '-'}) — NOT fully prepared until you answer:")
        for x in open_q:
            print(f"   • {x['label'][:150]}")
        d = con.execute("SELECT path_pdf FROM documents WHERE posting_id=? AND kind IN ('resume','cover_letter') ORDER BY version DESC LIMIT 2",
                        (p["posting_id"],)).fetchall()
        for r in d:
            print(f"  doc: {r['path_pdf']}")


def decisions_cmd(a):
    con = db.init()
    q = ("SELECT posting_id, country_code, company, title, state FROM postings WHERE fixture=0 AND "
         "(state='QUALITY_FAILED' OR (state='NEEDS_CANDIDATE_INPUT' AND quality_passed_at IS NULL))")
    args = []
    if a.country:
        q += " AND country_code=?"
        args.append(a.country.upper())
    rows = con.execute(q + " ORDER BY country_code, posting_id", args).fetchall()
    print(f"{len(rows)} posting(s) need your decision")
    for r in rows:
        why = con.execute("SELECT reason FROM status_events WHERE posting_id=? ORDER BY id DESC LIMIT 1", (r["posting_id"],)).fetchone()["reason"]
        print(f"{r['posting_id']} [{r['country_code']}] {r['company']} — {r['title'][:60]}\n   {r['state']}: {why[:260]}")


def show_cmd(a):
    from .server import detail
    con = db.init()
    d = detail(con, a.posting_id)
    p = d["posting"]
    print(f"{p['posting_id']} {p['company']} — {p['title']} [{p['country_code']}] state={p['state']}")
    t = d.get("technical") or {}
    print("match:", t.get("summary"))
    for r in (t.get("requirements") or {}).get("requirements", []):
        print(f"  {'M' if r['mandatory'] else 'P'} {(r.get('layer_verdict') or r['support']):<22} {r['text'][:90]}")
    e = d.get("eligibility") or {}
    print("eligibility:", e.get("verdict"), "|", (e.get("checks") or {}).get("summary"))
    b, open_q = _open_questions(con, a.posting_id)
    if open_q:
        print("questions only you can answer:")
        for x in open_q:
            print("   •", x["label"][:150])


def decide_cmd(a, proceed: bool):
    from . import applications
    con = db.init()
    if proceed:
        applications.continue_review(con, a.posting_id, "candidate", f"owner via supervisor session: {a.note}")
    else:
        applications.reject(con, a.posting_id, "candidate", f"owner via supervisor session: {a.note}")
    print(f"{a.posting_id}: {'proceeding' if proceed else 'rejected'}")


def gmail_import(a):
    """Reconcile application emails from a metadata JSON list [{id, thread_id, from, subject, date, snippet}] exported by an
    interactive session's read-only Gmail search. Only matching metadata is stored; the file is deleted afterwards."""
    from pathlib import Path
    from . import gmail
    con = db.init()
    print(json.dumps(gmail.reconcile(con, gmail.FixtureProvider(a.file))))
    Path(a.file).unlink(missing_ok=True)


def regenerate(a):
    """Re-run document generation for a QUALITY_FAILED posting after an engine fix (audited; regeneration budget restarts)."""
    con = db.init()
    with db.tx(con):
        p = con.execute("SELECT country_code FROM postings WHERE posting_id=?", (a.posting_id,)).fetchone()
        cur = con.execute("SELECT state FROM postings WHERE posting_id=?", (a.posting_id,)).fetchone()["state"]
        src = "READY_FOR_REVIEW" if (getattr(a, "include_ready", False) and cur == "READY_FOR_REVIEW") else "QUALITY_FAILED"
        db.transition(con, a.posting_id, "EVIDENCE_RETRIEVED", "system-maintenance", None,
                      f"engine correction{' (owner-authorized re-preparation of a ready package)' if src != 'QUALITY_FAILED' else ''}: {a.reason}",
                      expect=src, in_tx=True)
        ev = con.execute("SELECT MAX(id) FROM status_events WHERE posting_id=?", (a.posting_id,)).fetchone()[0]
        qa = con.execute("SELECT issues_json FROM quality_audits WHERE posting_id=? AND kind='gate' ORDER BY id DESC LIMIT 1",
                         (a.posting_id,)).fetchone()
        fb = [{"document": i.get("document"), "problem": i.get("problem"), "quote": i.get("quote"), "fix": i.get("fix")}
              for i in (json.loads(qa["issues_json"])["issues"] if qa else [])][:20]
        ro = getattr(a, "resume_only", False)
        queue.enqueue(con, "documents", f"documents:{a.posting_id}:{ev}", p["country_code"], a.posting_id,
                      payload={"resume_only": True} if ro else ({"review_feedback": fb} if fb else None), priority=10, in_tx=True)
        db.audit(con, "system-maintenance", "regenerate", a.posting_id, {"reason": a.reason, "findings": len(fb)})
        if getattr(a, "engine_reset", None):
            # the repair-round cap restarts ONLY when the generation engine itself changed (recorded with its version)
            db.audit(con, "system-maintenance", "repair_cap_engine_reset", a.posting_id, {"engine": a.engine_reset, "reason": a.reason})
    print(f"{a.posting_id}: regeneration queued ({a.reason})")


def cv_compare(a):
    """Blind old-vs-new resume comparison (one model call); default old = newest reviewed pre-V2 resume, new = newest V2."""
    from . import cv_compare as cc
    con = db.init()
    rows = [dict(r) for r in con.execute("SELECT version, generator FROM documents WHERE posting_id=? AND kind='resume' ORDER BY version",
                                         (a.posting_id,))]
    p = stages.posting(con, a.posting_id)
    passed = lambda v: (stages.pkg_dir(p, v) / "QUALITY_AUDIT.json").exists() and \
        json.loads((stages.pkg_dir(p, v) / "QUALITY_AUDIT.json").read_text()).get("verdict") == "PASS"
    old = a.old or max((r["version"] for r in rows if not str(r["generator"]).startswith("cv-v2") and passed(r["version"])), default=None)
    new = a.new or max((r["version"] for r in rows if str(r["generator"]).startswith("cv-v2")), default=None)
    if not old or not new:
        raise SystemExit(f"{a.posting_id}: need a reviewed pre-V2 version and a V2 version (old={old}, new={new})")
    r = cc.compare(con, a.posting_id, old, new)
    print(json.dumps({k: r[k] for k in ("posting_id", "old_version", "new_version", "preference_unblinded", "factual_concerns")},
                     ensure_ascii=False))


def prioritize(a):
    """Deterministic pre-match ranking of the match backlog (no model calls); tier C is deferred, never rejected."""
    from . import priority
    print(json.dumps(priority.rank_backlog(db.init(), release_min=a.release_min, dry_run=a.dry_run)))


def init(a):
    config.ensure_dirs()
    con = db.init()
    from . import legacy
    try:
        print(json.dumps(legacy.import_submitted(con)))
    except Exception as e:
        print(f"legacy import skipped: {e}")
    for cc in config.COUNTRIES:
        c = config.country_config(cc)
        with db.tx(con):
            con.execute("INSERT OR IGNORE INTO workers(worker_id, country, desired, status) VALUES (?,?, 'STOPPED', 'NEVER_STARTED')",
                        (c["worker_id"], cc))
    print(f"database {config.db_path()} ready")


def doctor() -> int:
    """Check prerequisites; print a fix for each problem. Exit code = number of blocking problems."""
    import importlib.util
    import shutil
    rows, bad = [], 0

    def row(ok, what, fix="", blocking=True):
        nonlocal bad
        bad += (not ok) and blocking
        rows.append(("OK  " if ok else ("FAIL" if blocking else "WARN")) + f"  {what}" + ("" if ok else f"\n        -> {fix}"))
    row(sys.version_info >= (3, 11), f"Python {sys.version.split()[0]} (3.11+)", "install Python 3.11 or newer (SETUP_GUIDE.md §2)")
    row(os.name == "posix", f"POSIX platform ({sys.platform})", "native Windows is not supported: use WSL2 (SETUP_GUIDE.md)")
    for mod, pkg in (("docx", "python-docx"), ("jsonschema", "jsonschema"), ("playwright", "playwright"), ("pytest", "pytest")):
        row(importlib.util.find_spec(mod) is not None, f"Python package {pkg}", "pip install -r requirements.txt")
    try:
        from playwright.sync_api import sync_playwright
        with sync_playwright() as p:
            ok = Path(p.chromium.executable_path).exists()
    except Exception:
        ok = False
    row(ok, "Playwright Chromium browser", "python -m playwright install chromium")
    for b in ("pdftotext", "pdfinfo"):
        row(shutil.which(b) is not None, f"poppler {b}", "macOS: brew install poppler · Debian/Ubuntu/WSL: sudo apt install poppler-utils")
    cb = config.load().get("claude_bin", "claude")
    row(shutil.which(cb) is not None, f"Claude Code CLI '{cb}' (needed for real runs; not for the demo)",
        "npm install -g @anthropic-ai/claude-code, then run `claude` once to log in (SETUP_GUIDE.md §7)", blocking=False)
    kb = config.kb_data_dir()
    row((kb / "18_RAG_INGESTION" / "index" / "CURRENT").exists(), f"knowledge base built at {kb}",
        "bin/rai3 kb build --source <your KB source>   (or the example: bin/rai3 kb build)", blocking=False)
    print("\n".join(rows))
    print(f"\n{bad} blocking problem(s)")
    return bad


def demo(country: str = "US", keep: bool = False) -> int:
    """Safe end-to-end demonstration: fictional example KB, a local simulated job board / application site on 127.0.0.1
    and the deterministic MOCK model. No model account, no real job board, no employer, nothing is ever submitted."""
    home = Path(os.environ.get("RAI3_DEMO_HOME", "~/.resume-ai-v3-demo")).expanduser()
    if home.exists() and not keep:
        import shutil
        if not (home / ".rai3_demo").exists():
            sys.exit(f"{home} exists and is not a demo folder; set RAI3_DEMO_HOME to an empty path")
        shutil.rmtree(home)
    os.environ["RAI3_HOME"] = str(home)
    os.environ["RAI3_OFFLINE"] = "1"
    os.environ.setdefault("RAI3_KB_PORT", "8787")
    config.ensure_dirs()
    (home / ".rai3_demo").write_text("demo home: safe to delete\n")
    (home / "config.json").write_text(json.dumps({"kb_embedding_provider": "hashing", "slots": {"llm": 1}}))
    print(f"demo home: {home}")
    if not (config.kb_data_dir() / "18_RAG_INGESTION" / "index" / "CURRENT").exists():
        print("building the example knowledge base (fictional candidate)...")
        kb_build(None, force=True, provider="hashing")
    from . import fakellm, sim_ats, worker
    db.init()
    sim = sim_ats.SimATS().start()
    (home / "boards_extra.json").write_text(json.dumps({"boards": [sim.board()]}))
    kbp = subprocess.Popen([PY, "-m", "rai3.kb_service"], cwd=str(config.REPO), env={**os.environ},
                           stdout=open(home / "kb_service.out", "w"), stderr=subprocess.STDOUT)
    try:
        for _ in range(120):
            try:
                kb_client.health()
                break
            except kb_client.KBUnavailable:
                time.sleep(0.5)
        else:
            sys.exit("KB service did not start; see " + str(home / "kb_service.out"))
        print(f"running the {country} worker with the MOCK model against the simulated job board...")
        w = worker.Worker(country, runner=fakellm.runner, idle_exit=True)
        w.run()
        con = db.connect()
        st = {r["posting_id"]: r["state"] for r in con.execute("SELECT posting_id, state FROM postings")}
        docs = con.execute("SELECT posting_id, kind, path_pdf FROM documents ORDER BY posting_id, kind").fetchall()
        subs = len(sim.submissions)
        print("\npostings:", json.dumps(st, indent=1))
        print("documents:")
        for d in docs:
            print(f"  {d['posting_id']} {d['kind']:<13} {d['path_pdf'] or ''}")
        print(f"\nsubmissions received by the simulated site: {subs}  (must be 0: the system never submits)")
        print(f"\nnext: RAI3_HOME={home} RAI3_SHOW_FIXTURES=1 bin/rai3 dashboard start   then open "
              f"http://127.0.0.1:{config.load()['dashboard_port']}   (stop: RAI3_HOME={home} bin/rai3 dashboard stop)")
        return 0 if subs == 0 else 1
    finally:
        kbp.terminate()
        sim.stop()


def supervise(interval_s: int = 300):
    """Portable supervisor loop (foreground): every interval, run `recover --restart` (crash/hung-worker restart,
    expired-lease recovery, KB service and dashboard up). For background use see deploy/ (launchd / systemd)."""
    print(f"supervisor: recover --restart every {interval_s} s (Ctrl-C to stop)")
    while True:
        subprocess.run([PY, "-m", "rai3.cli", "recover", "--restart"], cwd=str(config.REPO))
        time.sleep(interval_s)


def main(argv=None):
    ap = argparse.ArgumentParser(prog="rai3", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sp = ap.add_subparsers(dest="cmd", required=True)
    sp.add_parser("init")
    sp.add_parser("doctor", help="check prerequisites and print fixes")
    dm = sp.add_parser("demo", help="safe offline demo: example KB, simulated job board, MOCK model, never submits")
    dm.add_argument("--country", default="US")
    dm.add_argument("--keep", action="store_true", help="reuse the existing demo home")
    sv = sp.add_parser("supervise", help="foreground supervisor loop (recover --restart every N s)")
    sv.add_argument("--interval", type=int, default=300)
    k = sp.add_parser("kb")
    k.add_argument("action", choices=["build", "start", "stop", "status", "reload", "pin"])
    k.add_argument("--kb-commit")
    k.add_argument("--source", help="kb build: KB source folder (default: examples/kb_source)")
    k.add_argument("--force", action="store_true", help="kb build: replace a folder not built by rai3")
    k.add_argument("--provider", choices=["hashing", "minilm"], help="kb build: embedding provider (default: config)")
    for name in ("start", "stop", "pause", "resume"):
        p = sp.add_parser(name)
        p.add_argument("countries", nargs="*")
        if name == "start":
            p.add_argument("--fake-llm", action="store_true", help="MOCK model (tests/offline only)")
        if name == "stop":
            p.add_argument("--wait", type=float, default=60)
    s = sp.add_parser("status")
    s.add_argument("--json", action="store_true")
    sp.add_parser("estop")
    sp.add_parser("estop-clear")
    r = sp.add_parser("recover")
    r.add_argument("--dead", action="store_true")
    r.add_argument("--restart", action="store_true")
    d = sp.add_parser("dashboard")
    d.add_argument("action", choices=["start", "stop"])
    la = sp.add_parser("launch-all")
    la.add_argument("--fake-llm", action="store_true")
    m = sp.add_parser("submitted")
    m.add_argument("posting_id")
    m.add_argument("--confirm", required=True)
    m.add_argument("--source")
    m.add_argument("--notes")
    rs = sp.add_parser("rescreen")
    rs.add_argument("--country")
    gi = sp.add_parser("gmail-import")
    gi.add_argument("file")
    for nm in ("ready", "decisions"):
        x = sp.add_parser(nm)
        x.add_argument("country", nargs="?")
    sh = sp.add_parser("show")
    sh.add_argument("posting_id")
    for nm in ("proceed", "reject"):
        x = sp.add_parser(nm)
        x.add_argument("posting_id")
        x.add_argument("--note", required=True)
    rr = sp.add_parser("rereview")
    rr.add_argument("posting_id")
    rr.add_argument("--reason", required=True)
    cvc = sp.add_parser("cv-compare")
    cvc.add_argument("posting_id")
    cvc.add_argument("--old", type=int)
    cvc.add_argument("--new", type=int)
    rg = sp.add_parser("regenerate")
    rg.add_argument("--include-ready", action="store_true", help="also re-prepare a READY_FOR_REVIEW package (owner-authorized)")
    rg.add_argument("--resume-only", action="store_true",
                    help="KB change affects resume bullets only: rebuild the resume, carry the reviewed letter/answers forward if they still validate")
    rg.add_argument("--engine-reset", metavar="ENGINE_VERSION",
                    help="the generation engine changed: restart the 3-round repair cap for this posting (audited)")
    rg.add_argument("posting_id")
    rg.add_argument("--reason", required=True)
    wt = sp.add_parser("watch", help="read-only live monitor of one country (or ALL); no model calls")
    wt.add_argument("country")
    wt.add_argument("--once", action="store_true")
    wt.add_argument("--interval", type=float, default=10)
    pz = sp.add_parser("prioritize", help="deterministic pre-match ranking; tier C deferred (never rejected)")
    pz.add_argument("--release-min", type=int, default=None, help="release deferred postings scoring at least this")
    pz.add_argument("--dry-run", action="store_true")
    ra = sp.add_parser("reassess")
    ra.add_argument("posting_id")
    ra.add_argument("--reason", required=True)
    a = ap.parse_args(argv)
    config.ensure_dirs()
    if a.cmd == "doctor":
        sys.exit(doctor())
    if a.cmd == "demo":
        sys.exit(demo(a.country, a.keep))
    if a.cmd == "supervise":
        supervise(a.interval)
        return
    if a.cmd == "init":
        init(a)
    elif a.cmd == "watch":
        from . import watch
        try:
            watch.run(a.country, a.once, a.interval)
        except KeyboardInterrupt:
            pass
    elif a.cmd == "prioritize":
        prioritize(a)
    elif a.cmd == "kb":
        kb_cmd(a)
    elif a.cmd == "start":
        start(a)
    elif a.cmd == "stop":
        stop(a)
    elif a.cmd == "pause":
        set_desired(countries(a.countries), "PAUSED")
    elif a.cmd == "resume":
        set_desired(countries(a.countries), "RUNNING")
    elif a.cmd == "status":
        status(a)
    elif a.cmd == "estop":
        estop(a, True)
    elif a.cmd == "estop-clear":
        estop(a, False)
    elif a.cmd == "recover":
        recover(a)
    elif a.cmd == "dashboard":
        dashboard(a)
    elif a.cmd == "gmail-import":
        gmail_import(a)
    elif a.cmd == "ready":
        ready_cmd(a)
    elif a.cmd == "decisions":
        decisions_cmd(a)
    elif a.cmd == "show":
        show_cmd(a)
    elif a.cmd in ("proceed", "reject"):
        decide_cmd(a, a.cmd == "proceed")
    elif a.cmd == "rereview":
        rereview(a)
    elif a.cmd == "rescreen":
        rescreen(a)
    elif a.cmd == "cv-compare":
        cv_compare(a)
    elif a.cmd == "regenerate":
        regenerate(a)
    elif a.cmd == "reassess":
        reassess(a)
    elif a.cmd == "submitted":
        submitted(a)
    elif a.cmd == "launch-all":
        init(a)
        kb_cmd(argparse.Namespace(action="start", kb_commit=None))
        dashboard(argparse.Namespace(action="start"))
        start(argparse.Namespace(countries=["all"], fake_llm=a.fake_llm))


if __name__ == "__main__":
    main()

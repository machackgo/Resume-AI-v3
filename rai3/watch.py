"""Live, read-only country monitor (owner 2026-12-16). Reads the database, worker logs and supervisor log only:
no model calls, no writes, safe to run any number of times next to the workers.

    bin/rai3 watch US            refresh every 10 s (Ctrl-C to quit)
    bin/rai3 watch US --once     one snapshot (for a Remote Control session or a script)
    bin/rai3 watch ALL           one line per country"""
from __future__ import annotations

import json
import os
import sqlite3
import time
from pathlib import Path

from . import config, db

STAGE_LLM = {"match": ["extract_requirements", "qualification_gate", "qualification_gate_pass2"],
             "documents": ["cover_letter", "application_answers", "repair"], "quality": ["quality_review"],
             "outreach": ["outreach_drafts", "research_professionals", "research_company"], "research": ["deep_research"],
             "reflect": ["reflection"], "browser": ["form_answers"]}


def _con():
    c = sqlite3.connect(f"file:{config.db_path()}?mode=ro", uri=True, timeout=5)
    c.row_factory = sqlite3.Row
    return c


def _age(ts):
    if not ts:
        return "—"
    s = int(time.time() - db.ts(ts))
    return f"{s}s" if s < 90 else f"{s // 60}m" if s < 5400 else f"{s // 3600}h{(s % 3600) // 60:02d}m"


def _posting(c, pid):
    if not pid:
        return ""
    r = c.execute("SELECT company, title FROM postings WHERE posting_id=?", (pid,)).fetchone()
    return f"{pid} {r['company']} — {r['title']}" if r else pid


def stage_models(kind: str) -> str:
    if kind not in STAGE_LLM:
        return "deterministic (no model)"
    cfg = config.load()
    rt = cfg.get("model_routing") or {}
    ms = sorted({rt.get(k) or (cfg["reviewer_model"] if k == "quality_review" else cfg["model"]) for k in STAGE_LLM[kind]})
    return " / ".join(m.replace("claude-", "") for m in ms)


def cleared_by_country() -> dict:
    try:
        from . import server
        c = db.connect()
        return server.ready(c)["by_country"]
    except Exception as e:                                      # the monitor never fails because of the ready view
        return {"_error": str(e)[:80]}


def snapshot(cc: str) -> str:
    c = _con()
    cfg = config.country_config(cc)
    wid = cfg["worker_id"]
    w = c.execute("SELECT * FROM workers WHERE worker_id=?", (wid,)).fetchone()
    pid = w["pid"] if w else None
    alive = bool(pid) and _alive(pid)
    ct = json.loads(w["current_task"]) if w and w["current_task"] else None
    now_utc = db.now()
    L = [f"Resume AI V3 · {cc} ({cfg['name']})   {now_utc}   read-only monitor, no model calls",
         f"worker   {wid} pid {pid} {'ALIVE' if alive else 'NOT RUNNING'} · status {w['status'] if w else '—'} · desired {w['desired'] if w else '—'}"
         f" · heartbeat {_age(w['heartbeat_at']) if w else '—'} ago"]
    if ct:
        L.append(f"NOW      {ct.get('kind')} for {_post_line(c, ct.get('posting_id'))} (for {_age(ct.get('since'))})")
        L.append(f"model    {stage_models(ct.get('kind'))}")
        lc = c.execute("SELECT detail, at FROM audit_log WHERE action='llm_call' AND actor=? AND at>=? ORDER BY id DESC LIMIT 1",
                       (wid, ct.get("since") or now_utc)).fetchone()
        if lc:
            d = json.loads(lc["detail"])
            L.append(f"         last call in this task: served {', '.join(d.get('served') or [])} {_age(lc['at'])} ago ({d.get('outcome')})")
    else:
        L.append("NOW      idle — " + idle_reason(c, cc, now_utc))
    lim = c.execute("SELECT limited_until, detail FROM rate_limits WHERE provider='claude-subscription'").fetchone()
    if lim and lim["limited_until"] and lim["limited_until"] > now_utc:
        L.append(f"LIMIT    model work paused until {lim['limited_until']}: {lim['detail'][:90]}")
    last = c.execute("SELECT kind, posting_id, updated_at, result_json FROM tasks WHERE country=? AND status='DONE' ORDER BY updated_at DESC LIMIT 5",
                     (cc,)).fetchall()
    L.append("recent   " + ("\n         ".join(f"{_age(t['updated_at']):>6} ago  {t['kind']:<11} {_post_line(c, t['posting_id'])[:70]}"
                                               f"  {(t['result_json'] or '')[:60]}" for t in last) or "—"))
    tier_a = c.execute("SELECT COUNT(*) FROM tasks WHERE country=? AND kind='match' AND status IN ('QUEUED','RETRY_PENDING')"
                       " AND run_after<=? AND (payload_json IS NULL OR payload_json NOT LIKE '%deferred_score%')", (cc, now_utc)).fetchone()[0]
    held = c.execute("SELECT COUNT(*) FROM tasks WHERE country=? AND kind='match' AND status='QUEUED' AND payload_json LIKE '%deferred_score%'",
                     (cc,)).fetchone()[0]
    nd = c.execute("SELECT MIN(run_after) FROM tasks WHERE country=? AND kind='discover' AND status IN ('QUEUED','RETRY_PENDING')", (cc,)).fetchone()[0]
    nx = c.execute("SELECT kind, posting_id, run_after FROM tasks WHERE country=? AND status IN ('QUEUED','RETRY_PENDING')"
                   " ORDER BY (run_after > ?), priority, run_after LIMIT 1", (cc, now_utc)).fetchone()
    cl = cleared_by_country()
    L.append(f"queue    Tier A matches runnable {tier_a} · Tier B/C held {held} · cleared for your review {cl.get(cc, '?')}")
    L.append(f"next     {nx['kind'] + ' ' + _post_line(c, nx['posting_id'])[:70] + (' at ' + nx['run_after'] if nx['run_after'] > now_utc else ' (due now)') if nx else '—'}")
    L.append(f"discover next run {nd or '—'}")
    day = now_utc[:10]
    us = c.execute("SELECT model, COUNT(*) n, SUM(tokens_in) i, SUM(tokens_out) o, ROUND(SUM(cost_equiv_usd),2) u FROM provider_usage"
                   " WHERE country=? AND started_at>=? GROUP BY model", (cc, day)).fetchall()
    L.append("usage    today (UTC): " + ("; ".join(f"{u['model'].replace('claude-', '')} {u['n']} calls, {(u['i'] or 0) / 1e6:.2f}M in, "
                                                  f"{(u['o'] or 0) / 1e3:.0f}k out, ${u['u']}-equiv" for u in us) or "no model calls")
             + "  (API-equivalent, not a charge or quota %)")
    errs = c.execute("SELECT kind, message, at FROM errors WHERE worker_id=? ORDER BY id DESC LIMIT 3", (wid,)).fetchall()
    rec = c.execute("SELECT action, target, at FROM audit_log WHERE action IN ('worker_hung_restart','repair_stalled','match_deferred')"
                    " AND (actor=? OR target=?) ORDER BY id DESC LIMIT 3", (wid, wid)).fetchall()
    sup = _supervisor_lines(wid)
    L.append("errors   " + ("\n         ".join(f"{_age(e['at'])} ago {e['kind']}: {(e['message'] or '').splitlines()[0][:110]}" for e in errs) or "none recorded"))
    L.append("recovery " + ("\n         ".join([f"{_age(r['at'])} ago {r['action']} {r['target']}" for r in rec] + sup) or "none"))
    return "\n".join(L)


def idle_reason(c, cc: str, now_utc: str) -> str:
    """Exact reason a country is idle: provider cooldown, Tier A/B queue state, the scheduler's last decision, next action."""
    parts = []
    lim = c.execute("SELECT limited_until FROM rate_limits WHERE provider='claude-subscription'").fetchone()
    if lim and lim["limited_until"] and lim["limited_until"] > now_utc:
        parts.append(f"provider usage-limit cooldown until {lim['limited_until']} (tasks keep checkpoints, resume automatically)")
    try:
        st = json.loads((config.run_dir() / "tier_b_status.json").read_text())
        d = st["countries"].get(cc) or {}
        nc = d.get("next_candidate") or {}
        parts.append(f"Tier A runnable {d.get('tier_a_runnable', '?')} · Tier B eligible {d.get('tier_b_eligible', '?')}"
                     f" · in flight {d.get('in_flight', '?')} · scheduler ({_age(st['at'])} ago): {d.get('decision', '?')}"
                     f" · capacity {st.get('active')}/{st.get('capacity')} (model slot busy {int(100 * st.get('slot_utilisation_1h', 0))}% last hour)")
        if nc:
            parts.append(f"next Tier B candidate {nc.get('posting_id')} {nc.get('company', '')[:24]} — {nc.get('title', '')[:40]} (score {nc.get('score')})")
    except (OSError, ValueError, KeyError):
        parts.append("Tier B scheduler status not written yet")
    nx = c.execute("SELECT kind, run_after FROM tasks WHERE country=? AND status IN ('QUEUED','RETRY_PENDING') AND run_after>?"
                   " AND (last_error IS NULL OR last_error NOT LIKE 'held:%') ORDER BY run_after LIMIT 1", (cc, now_utc)).fetchone()
    if nx:
        parts.append(f"next scheduled action {nx['kind']} at {nx['run_after']}")
    return "\n         ".join(parts)


def _post_line(c, pid):
    return _posting(c, pid) if pid else "(country-wide)"


def _alive(pid) -> bool:
    try:
        os.kill(int(pid), 0)
        return True
    except (OSError, ValueError):
        return False


def _supervisor_lines(wid) -> list:
    f = config.logs() / "supervisor.out"
    try:
        lines = [x for x in f.read_text().splitlines()[-400:] if x.startswith(wid) or "down: starting" in x]
    except OSError:
        return []
    return [f"supervisor: {x[:110]}" for x in lines[-3:]]


def overview() -> str:
    c = _con()
    cl = cleared_by_country()
    now_utc = db.now()
    out = [f"Resume AI V3 — all countries   {now_utc}   (read-only, no model calls)",
           f"{'CC':<3} {'status':<13} {'hb':>5}  {'now':<62} {'TierA':>5} {'clear':>5}  next discovery"]
    for w in c.execute("SELECT * FROM workers ORDER BY country"):
        cc = w["country"]
        ct = json.loads(w["current_task"]) if w["current_task"] else None
        now = f"{ct['kind']} {_post_line(c, ct.get('posting_id'))}"[:62] if ct else "idle"
        ta = c.execute("SELECT COUNT(*) FROM tasks WHERE country=? AND kind='match' AND status IN ('QUEUED','RETRY_PENDING') AND run_after<=?"
                       " AND (payload_json IS NULL OR payload_json NOT LIKE '%deferred_score%')", (cc, now_utc)).fetchone()[0]
        nd = c.execute("SELECT MIN(run_after) FROM tasks WHERE country=? AND kind='discover' AND status IN ('QUEUED','RETRY_PENDING')", (cc,)).fetchone()[0]
        st = w["status"] if _alive(w["pid"]) else "NOT RUNNING"
        out.append(f"{cc:<3} {st:<13} {_age(w['heartbeat_at']):>5}  {now:<62} {ta:>5} {cl.get(cc, '?'):>5}  {nd or '—'}")
    return "\n".join(out)


def run(cc: str, once: bool, interval: float):
    cc = cc.upper()
    while True:
        text = overview() if cc == "ALL" else snapshot(cc)
        if once:
            print(text)
            return
        print("\033[2J\033[H" + text + f"\n\nrefreshing every {interval:g}s — Ctrl-C to quit", flush=True)
        time.sleep(interval)

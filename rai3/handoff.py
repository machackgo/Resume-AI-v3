"""Owner handoff: "Open & Fill Application" (started only by your click in the dashboard, or `python -m rai3.handoff PID`).

Opens the REAL employer application in a visible Chrome window that stays open, fills only:
  * fields whose label identifies exactly one fact in the owner-approved profile ($RAI3_HOME/owner_profile.json),
  * fields whose label is exactly the question of an independently reviewed answer in the current package,
reads every filled value back from the live page, outlines what is left for the owner, and records an honest state.

Never: clicks submit, uploads files, answers personal / legal / immigration / sponsorship / prior-employment /
demographic / consent questions, solves CAPTCHAs, logs in, or overwrites a value the owner already typed (unless the
owner explicitly asked to overwrite). Closing the window ends the session; the state then says CLOSED, never "filled".
"""
from __future__ import annotations

import fcntl
import json
import os
import re
import sys
from pathlib import Path

from . import browser_engine, config, db, stages

DDL = """CREATE TABLE IF NOT EXISTS browser_handoffs(
  id INTEGER PRIMARY KEY AUTOINCREMENT, posting_id TEXT NOT NULL, version INTEGER, started_at TEXT NOT NULL, os_pid INTEGER,
  status TEXT NOT NULL, url TEXT, filled_json TEXT, owner_fields_json TEXT, kept_json TEXT, blockers_json TEXT,
  verified_at TEXT, ended_at TEXT, screenshot TEXT)"""

# exact identities: normalized label (lowercase, no '*', collapsed spaces, no trailing ':'/'?') -> profile key
PROFILE_LABELS = [
    (r"(legal )?first name|given name|vorname|first", "first_name"),
    (r"(legal )?last name|surname|family name|nachname|last", "last_name"),
    (r"(full )?name|your name|full legal name", "full_name"),
    (r"e-?mail( address)?|your email", "email"),
    (r"phone( number)?|mobile( phone)?( number)?|telephone( number)?|cell phone", "phone"),
    (r"linkedin( profile)?( url)?|linkedin profile url", "linkedin"),
    (r"github( profile)?( url)?", "github"),
    (r"(portfolio|personal website|website)( url)?", "portfolio"),
    (r"country|country of residence|(what is your )?current country of residence|in which country do you (currently )?(reside|live)",
     "country_of_residence"),
    (r"(current )?location( \(city\))?|city|location \(city\)", "current_location"),
    (r"school|university|college|school name", "school"),
    (r"degree", "degree"),
    (r"discipline|field of study|major", "discipline"),
    (r"(expected )?graduation date|expected graduation", "expected_graduation"),
]
NEVER = re.compile(r"\b(sponsor\w*|visa|authori[sz]\w*|citizen\w*|right to work|work permit|previously (worked|applied|employed)|"
                   r"consulted for|employment agreements?|post-employment|non-compete|restrictions?|relocat\w*|notice|start date|"
                   r"salary|compensation|gender|race|ethnic\w*|hispanic|latin|veteran|disab\w*|sexual|orientation|pronoun\w*|"
                   r"accessib\w*|adjustments?|accommodat\w*|criminal|background check|consent|agree\w*|privacy|declar\w*|"
                   r"certif\w*|attest|signature|clearance|preferred name|username|how did you hear|refer\w*)\b", re.I)


def norm_label(s: str) -> str:
    s = re.sub(r"[*✱＊]|\(required\)", " ", s or "")
    s = re.sub(r"\s+", " ", s).strip().lower()
    return re.sub(r"[\s:?.]+$", "", s)


def profile() -> dict:
    p = config.home() / "owner_profile.json"
    return json.loads(p.read_text()) if p.exists() else {}


def profile_key(label: str) -> str | None:
    n = norm_label(label)
    if not n or NEVER.search(n):
        return None
    for rx, key in PROFILE_LABELS:
        if re.fullmatch(rx, n):
            return key
    return None


def profile_values(prof: dict, key: str) -> list[str]:
    """Acceptable exact values for a profile fact (first = the one typed into free-text fields)."""
    edu = (prof.get("education") or [{}])[0]                 # current programme
    if key == "country_of_residence":
        return [prof.get("country_of_residence")] + [a for a in prof.get("country_aliases", []) if a != prof.get("country_of_residence")]
    if key == "school":
        return list(edu.get("school_aliases") or [edu.get("school")])
    if key == "degree":
        return [edu.get("degree")] + list(edu.get("degree_aliases") or [])
    if key == "discipline":
        return [edu.get("discipline")]
    v = prof.get(key)
    return [v] if v else []


def reviewed_version(p: dict) -> int | None:
    """Newest package version whose own QUALITY_AUDIT.json says PASS (a version still being regenerated never counts)."""
    root = config.artifacts() / p["country_code"] / p["posting_id"]
    for d in sorted(root.glob("v*"), key=lambda x: int(x.name[1:]) if x.name[1:].isdigit() else -1, reverse=True):
        qa = d / "QUALITY_AUDIT.json"
        if qa.exists() and json.loads(qa.read_text()).get("verdict") == "PASS":
            return int(d.name[1:])
    return None


def reviewed_answers(con, p: dict, v: int | None) -> dict:
    """norm(question) -> answer, only from a package version that passed the independent quality gate."""
    out = {}
    if v is None:
        return out
    path = stages.pkg_dir(p, v) / "answers.json"
    if not path.exists():
        return out
    for a in json.loads(path.read_text()):
        txt = a.get("answer") or ""
        q = a.get("question", "")
        if (a.get("generated") and txt and (a.get("validation") or {}).get("ok") and not re.search(r"\[[^\]]*\]", txt)
                and not browser_engine.PLACEHOLDER_A.search(txt) and not browser_engine.candidate_only(q) and not NEVER.search(q)):
            out[norm_label(a.get("question", ""))] = a
    return out


def plan(fields: list, prof: dict, answers: dict) -> list:
    """Decide per real form field what (if anything) to enter. Pure function (tested)."""
    out = []
    for f in fields:
        lab = f.get("label") or ""
        d = {**f, "action": "owner", "why": "owner-controlled question"}
        if f["type"] == "file":
            d.update(action="owner", why="file upload — you attach the reviewed resume / cover letter")
        elif (k := profile_key(lab)) and profile_values(prof, k):
            d.update(action="fill", values=profile_values(prof, k), source=f"owner profile: {k}")
        elif norm_label(lab) in answers and not NEVER.search(lab):
            a = answers[norm_label(lab)]
            if f.get("maxlength") and len(a["answer"]) > f["maxlength"]:
                d.update(action="owner", why=f"reviewed answer is {len(a['answer'])} chars > field limit {f['maxlength']}")
            elif f["type"] not in ("text", "textarea"):
                d.update(action="owner", why="reviewed answer exists but the field is not free text")
            else:
                d.update(action="fill", values=[a["answer"]], source=f"reviewed answer: {a['key']}")
        out.append(d)
    return out


INVENTORY_PLUS = browser_engine.INVENTORY_JS.replace(
    "out.push({ key,", "out.push({ role: el.getAttribute('role'), key,")


def _combobox_value(page, sel):
    return page.locator(sel).first.evaluate(
        "e => { const c = e.closest('[class*=\"select__control\"], [class*=\"control\"]') || e.parentElement.parentElement;"
        " return (c ? c.innerText : '').replace(/\\s+/g,' ').trim(); }")


def _flag_selected(page, sel, text) -> bool:
    """Phone-country pickers show a flag, not text: confirm via the widget's selected-value element when present."""
    return bool(page.locator(sel).first.evaluate(
        "(e, t) => { const c = e.closest('div'); const v = c && c.parentElement && c.parentElement.querySelector('[class*=single-value]');"
        " return v ? (v.innerText || '').includes(t.replace(/\\s*\\+\\d+$/, '')) : false; }", text))


def fill_one(page, f: dict, overwrite: bool) -> dict:
    sel, vals = f["selector"], f["values"]
    loc = page.locator(sel).first
    r = {"label": f["label"][:140], "source": f["source"], "selector": sel}
    if f.get("role") == "combobox" or f["type"] == "select":
        cur = _combobox_value(page, sel) if f.get("role") == "combobox" else loc.evaluate("e => e.options[e.selectedIndex]?.text || ''")
        if cur and not re.fullmatch(r"(select\.*|select…|please select|--.*--|)", cur.strip(), re.I) and not overwrite:
            return {**r, "result": "kept_owner_value", "value": cur}
        if f["type"] == "select":
            opts = loc.evaluate("e => [...e.options].map(o => o.text.trim())")
            pick = next((o for v in vals for o in opts if o == v), None)
            if not pick:
                return {**r, "result": "no_exact_option", "expected": vals[:4]}
            loc.select_option(label=pick)
            back = loc.evaluate("e => e.options[e.selectedIndex]?.text.trim() || ''")
            return {**r, "result": "verified" if back == pick else "mismatch", "value": back}
        loc.click()
        loc.fill(vals[0][:40])
        page.wait_for_timeout(700)
        lb = loc.evaluate("e => e.getAttribute('aria-controls') || e.getAttribute('aria-owns') || ''")
        opts = page.locator(f"[id='{lb}'] [role=option]") if lb else page.locator("[role=option]:visible")
        texts = [t.strip() for t in opts.all_inner_texts()]
        # exact option text, optionally followed by a dialling code ("United States +1") on phone-country selectors
        pick = next((i for v in vals for i, t in enumerate(texts) if re.fullmatch(re.escape(v) + r"(\s*\+\d{1,4})?", t)), None)
        if pick is None:
            loc.fill("")
            page.keyboard.press("Escape")
            return {**r, "result": "no_exact_option", "expected": vals[:4], "offered": texts[:8]}
        oid = opts.nth(pick).get_attribute("id")
        flag = opts.nth(pick).evaluate("o => { const f = o.querySelector('.iti__flag'); return f ? f.className : ''; }")
        opts.nth(pick).click()
        page.wait_for_timeout(400)
        page.keyboard.press("Escape")
        back = _combobox_value(page, sel)
        want = re.sub(r"\s*\+\d{1,4}$", "", texts[pick])
        sel_ok = bool(oid) and page.evaluate("id => { const o = document.getElementById(id); return !!o && o.getAttribute('aria-selected') === 'true'; }", oid)
        if not sel_ok and flag:                                    # phone-country pickers display a flag + dialling code only
            sel_ok = loc.evaluate("(e, f) => { const c = e.closest('[class*=select__control]'); const v = c && c.querySelector('[class*=single-value] .iti__flag');"
                                  " return !!v && v.className === f; }", flag)
        return {**r, "want": want, "flag": flag, "widget": True,
                "result": "verified" if (want in back or sel_ok) else "mismatch", "value": want if sel_ok else back,
                "readback_note": f"selection confirmed by the widget's selected flag/option ({texts[pick]})" if sel_ok and want not in back else None}
    cur = loc.input_value()
    if cur.strip() and cur.strip() != vals[0].strip() and not overwrite:
        return {**r, "result": "kept_owner_value", "value": cur}
    loc.fill(vals[0])
    back = loc.input_value()
    return {**r, "result": "verified" if back.strip() == vals[0].strip() else "mismatch", "value": back}


def main(pid: str, overwrite: bool = False):
    con = db.connect()
    con.execute(DDL)
    p = stages.posting(con, pid)
    v = reviewed_version(p)                                    # None => profile fields only, no generated answers
    url = p.get("apply_url") or p.get("source_url")
    lock_dir = config.run_dir() / "handoff"
    lock_dir.mkdir(parents=True, exist_ok=True)
    lock = open(lock_dir / f"{pid}.lock", "w")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)        # one live window per application; workers never touch it
    except BlockingIOError:
        print(f"{pid}: already open in a handoff window"); return
    with db.tx(con):
        cur = con.execute("INSERT INTO browser_handoffs(posting_id, version, started_at, os_pid, status, url) VALUES (?,?,?,?,?,?)",
                          (pid, v, db.now(), os.getpid(), "OPENING", url))
    hid = cur.lastrowid

    def save(**kw):
        with db.tx(con):
            sets = ", ".join(f"{k}=?" for k in kw)
            con.execute(f"UPDATE browser_handoffs SET {sets} WHERE id=?", (*[json.dumps(x, ensure_ascii=False) if isinstance(x, (list, dict)) else x
                                                                             for x in kw.values()], hid))
    if browser_engine.BLOCKED_PLATFORM.search(url or ""):
        save(status="MANUAL_ENTRY_REQUIRED", blockers_json=["platform does not permit automation"], ended_at=db.now()); return
    prof, answers = profile(), reviewed_answers(con, p, v)
    from playwright.sync_api import sync_playwright
    with sync_playwright() as pw:
        kw = dict(headless=False, viewport=None, args=["--start-maximized"])
        udir = str(config.run_dir() / "browser" / "handoff" / pid)   # isolated from the workers' headless contexts
        try:
            ctx = pw.chromium.launch_persistent_context(udir, channel="chrome", **kw)
        except Exception:
            ctx = pw.chromium.launch_persistent_context(udir, **kw)
        page = ctx.pages[0] if ctx.pages else ctx.new_page()
        page.goto(url, wait_until="domcontentloaded", timeout=60000)
        page.wait_for_timeout(2500)
        if not page.locator("form input, form textarea").count():
            btn = page.get_by_role("link", name=re.compile(r"^\s*(apply( for this job| now)?|i'?m interested)\s*$", re.I))
            if btn.count() and btn.first.get_attribute("href"):           # navigation links only, never a submit control
                page.goto(btn.first.get_attribute("href") if btn.first.get_attribute("href").startswith("http")
                          else page.url, wait_until="domcontentloaded"); page.wait_for_timeout(3500)
        fields = [f for f in page.evaluate(INVENTORY_PLUS) if f.get("selector") and (f.get("label") or "").strip().lower()
                  not in ("select...", "select", "select…", "")]
        # a CAPTCHA blocks only when nothing is fillable (most ATS check it invisibly at submit, which is the owner's step)
        blockers = [b for b in browser_engine.page_blockers(page) if b != "CAPTCHA_PRESENT" or not fields]
        if blockers or not fields:
            save(status="MANUAL_ENTRY_REQUIRED", blockers_json=blockers or ["no fillable form found on the page"])
        else:
            filled, owner, kept = [], [], []
            for f in plan(fields, prof, answers):
                if f["action"] == "fill":
                    try:
                        r = fill_one(page, f, overwrite)
                    except Exception as e:
                        r = {"label": f["label"][:140], "result": "error", "error": str(e)[:200]}
                    (kept if r["result"] == "kept_owner_value" else filled).append(r)
                    if r["result"] != "verified":
                        owner.append({"label": f["label"][:200], "required": f["required"], "why": r["result"]})
                else:
                    owner.append({"label": f["label"][:200], "required": f["required"], "why": f["why"], "type": f["type"]})
                    page.locator(f["selector"]).first.evaluate("e => e.style.outline = '3px solid #d97706'")
            # authoritative read-back from the live page after every widget settled: the field's own value, or the widget's
            # selected-value element (never the surrounding label text); widget flags only for phone-country pickers
            for r in filled:
                if r.get("result") != "verified" or not r.get("selector"):
                    continue
                try:
                    el = page.locator(r["selector"]).first
                    val = el.input_value()
                    if r.get("widget"):
                        sv = el.evaluate("e => { const c = e.closest('[class*=select__control]') || e.closest('[class*=control]');"
                                         " const v = c && c.querySelector('[class*=single-value]'); return v ? v.innerText.trim() : ''; }")
                        val = val or sv
                        flag_ok = bool(r.get("flag")) and el.evaluate(
                            "(e, f) => { const c = e.closest('[class*=select__control]'); const v = c && c.querySelector('[class*=single-value] .iti__flag');"
                            " return !!v && v.className === f; }", r["flag"])
                        ok = bool(val and r["want"] in val) or flag_ok
                    else:
                        ok = val.strip() == str(r.get("value", "")).strip()
                    r["readback"] = val
                    if not ok:
                        r["result"] = "mismatch"
                        owner.append({"label": r["label"], "required": False, "why": "could not confirm the value on the page — please check"})
                except Exception as e:
                    r["result"], r["readback_error"] = "mismatch", str(e)[:120]
            shot = str(config.artifacts() / p["country_code"] / pid / f"handoff_{hid}.png")
            page.screenshot(path=shot, full_page=True)
            ok = [r for r in filled if r["result"] == "verified"]
            st = "VISIBLE_FILLED_VERIFIED" if ok and len(ok) == len(filled) else ("VISIBLE_PARTIAL" if ok else "MANUAL_ENTRY_REQUIRED")
            save(status=st, filled_json=filled, owner_fields_json=owner, kept_json=kept, verified_at=db.now(), screenshot=shot,
                 blockers_json=["CAPTCHA checked by the employer at submit — yours"] if "CAPTCHA_PRESENT" in browser_engine.page_blockers(page) else [])
            print(json.dumps({"status": st, "filled": len(ok), "owner_fields": len(owner), "kept": len(kept)}), flush=True)
        db.audit(con, "owner-handoff", "open_fill", pid, {"handoff_id": hid, "version": v})
        try:
            page.wait_for_event("close", timeout=0)              # the window stays with the owner until they close it
        finally:
            save(status="CLOSED", ended_at=db.now())
            try:
                ctx.close()
            except Exception:
                pass


def live(con, pid: str) -> dict | None:
    con.execute(DDL)
    r = con.execute("SELECT * FROM browser_handoffs WHERE posting_id=? ORDER BY id DESC LIMIT 1", (pid,)).fetchone()
    if not r:
        return None
    d = dict(r)
    alive = False
    if d["os_pid"] and not d["ended_at"]:
        try:
            os.kill(d["os_pid"], 0)
            import subprocess
            st = subprocess.run(["ps", "-o", "stat=", "-p", str(d["os_pid"])], capture_output=True, text=True).stdout.strip()
            alive = bool(st) and not st.startswith("Z")          # an exited-but-unreaped process is not an open window
        except OSError:
            alive = False
    d["window_open"] = alive
    if not alive and d["status"] not in ("CLOSED", "MANUAL_ENTRY_REQUIRED"):
        d["status"] = "CLOSED"                                     # never report a vanished window as still filled
    for k in ("filled_json", "owner_fields_json", "kept_json", "blockers_json"):
        d[k[:-5]] = json.loads(d.pop(k) or "[]")
    return d


if __name__ == "__main__":
    import signal

    def _stop(*_):                                            # a stopped window records CLOSED and releases its lock at once
        try:
            c = db.connect()
            with db.tx(c):
                c.execute("UPDATE browser_handoffs SET status='CLOSED', ended_at=? WHERE os_pid=? AND ended_at IS NULL", (db.now(), os.getpid()))
        finally:
            os._exit(0)
    signal.signal(signal.SIGTERM, _stop)
    main(sys.argv[1], overwrite="--overwrite" in sys.argv)

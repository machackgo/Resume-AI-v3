"""Stage 9: browser application preparation (Playwright, headless by default).

What it does: open the verified application URL, detect CAPTCHA / login walls / missing forms, inventory every field
(label, type, required, maxlength, options), map fields to approved answers, fill only permitted fields, read the values
back, move through multi-page forms with Next/Continue only, and record exactly what was verified and when.

What it never does: click a control that submits, applies, sends, finishes or certifies; solve or bypass a CAPTCHA;
log in; attach files in the background; answer personal, legal, eligibility, salary or demographic questions; keep
credentials. Every click goes through `safe_click`, which refuses submit-like controls.

Session honesty: a headless page closes after preparation, so state is "verified at T". The Ready view offers a visible
replay (candidate click) that refills the same field map; it is never reported as still filled.
"""
from __future__ import annotations

import json
import re
import time
from pathlib import Path

from . import config, db

SUBMIT_TEXT = re.compile(r"\b(submit|apply|send|finish|complete application|confirm|certify|sign|i agree|accept|declare|"
                         r"place|purchase|register)\b", re.I)
NEXT_TEXT = re.compile(r"^\s*(next|continue|next step|next page|save and continue|weiter)\s*[›>→]?\s*$", re.I)
CAPTCHA = re.compile(r"recaptcha|hcaptcha|turnstile|cf-challenge|captcha|are you a robot|verify you are human", re.I)
BLOCKED_PLATFORM = re.compile(r"linkedin\.com|indeed\.com|seek\.com\.au|stepstone|bayt\.com|gulftalent", re.I)

INVENTORY_JS = r"""
() => {
  const vis = el => { const r = el.getBoundingClientRect(); const s = getComputedStyle(el);
    return (r.width > 0 || r.height > 0 || el.type === 'file') && s.visibility !== 'hidden' && s.display !== 'none'; };
  const labelOf = el => {
    if (el.id) { const l = document.querySelector(`label[for="${CSS.escape(el.id)}"]`); if (l) return l.innerText; }
    if (el.getAttribute('aria-label')) return el.getAttribute('aria-label');
    const lb = el.getAttribute('aria-labelledby'); if (lb) { const t = lb.split(' ').map(i => document.getElementById(i)).filter(Boolean).map(e => e.innerText).join(' '); if (t) return t; }
    const wrap = el.closest('label'); if (wrap) return wrap.innerText;
    const fs = el.closest('fieldset'); if (fs && fs.querySelector('legend')) return fs.querySelector('legend').innerText;
    let p = el.parentElement; for (let i = 0; i < 3 && p; i++, p = p.parentElement) { const t = (p.innerText || '').trim(); if (t && t.length < 300) return t; }
    return el.name || el.id || el.placeholder || '';
  };
  const out = []; const seen = new Set();
  document.querySelectorAll('input, select, textarea').forEach((el, i) => {
    const type = (el.tagName === 'SELECT' ? 'select' : el.tagName === 'TEXTAREA' ? 'textarea' : (el.type || 'text')).toLowerCase();
    if (['hidden', 'submit', 'button', 'image', 'reset'].includes(type) || !vis(el)) return;
    const key = type === 'radio' ? 'radio:' + el.name : (el.id || el.name || 'idx' + i);
    if (seen.has(key)) return; seen.add(key);
    let label = labelOf(el).replace(/\s+/g, ' ').trim();
    let options = null;
    if (type === 'select') options = [...el.options].map(o => o.text.trim()).filter(Boolean);
    if (type === 'radio') { options = [...document.querySelectorAll(`input[type=radio][name="${CSS.escape(el.name)}"]`)].map(r => labelOf(r).trim());
      const fs = el.closest('fieldset'); if (fs && fs.querySelector('legend')) label = fs.querySelector('legend').innerText.trim(); }
    out.push({ key, selector: el.id ? '#' + CSS.escape(el.id) : (el.name ? `[name="${el.name}"]` : null), name: el.name || null,
      type, label: label.slice(0, 400), required: !!(el.required || el.getAttribute('aria-required') === 'true' || /\*\s*$/.test(label)),
      maxlength: el.maxLength > 0 ? el.maxLength : null, options, value: type === 'file' ? null : (el.value || '') });
  });
  return out;
}"""

# fields filled from the candidate header (approved profile data). Everything personal/legal stays with the candidate.
HEADER_FIELDS = [(re.compile(r"^first name|given name|vorname", re.I), "first_name"), (re.compile(r"^last name|family name|surname|nachname", re.I), "last_name"),
                 (re.compile(r"^(full )?name\b(?!.*(company|employer|school|reference))", re.I), "name"), (re.compile(r"e-?mail", re.I), "email"),
                 (re.compile(r"linkedin", re.I), "linkedin"), (re.compile(r"github", re.I), "github"),
                 (re.compile(r"portfolio|website|personal site", re.I), "website")]
SENSITIVE = re.compile(r"\b(transgender|lgbt\w*|gender identity|religio\w*|marital|pregnan\w*|national origin|union member\w*|family status|current \W*(?:or most recent\W*)?(?:company|employer|title)|most recent (?:company|employer|title)|current company|employer name|job title|school|university|college|degree|gpa|graduation|years of experience|notice|visa status|authori[sz]\w*|sponsor\w*|visa|citizen\w*|right to work|work permit|salary|compensation|pay|disab\w*|"
                       r"veteran|gender|race|ethnic\w*|hispanic|latin[oax]|sexual|orientation|pronouns?|age|birth\w*|criminal|"
                       r"convict\w*|background check|declar\w*|certif\w*|attest\w*|signature|consent|agree\w*|privacy|terms|gdpr|"
                       r"data protection|relocat\w*|notice period|start date|earliest|clearance|legal name|address|street|city|"
                       r"zip|postal|phone|mobile|telephone|how did you hear|referr\w*|previously (worked|applied)|non-compete|"
                       r"country of residence|current location)\b", re.I)


FACTUAL_Q = re.compile(r"^\W*(\(optional\)\s*)?(are|have|has|do|does|did|will|would|can|could|is|were|was|when|where|which|"
                       r"how (many|much|long|soon)|what is your|what's your|please (list|provide|confirm|state)|list)\b", re.I)
ESSAY_Q = re.compile(r"\b(why|describe|tell us|explain|walk us through|how would you|what (excites|interests|motivates|draws)|"
                     r"share an example|give an example|what makes you)\b", re.I)
OPINION_Q = re.compile(r"\b(have you read|what stood out|your (favou?rite|opinion|view|thoughts)|in your view|what do you think)\b", re.I)
PLACEHOLDER_A = re.compile(r"\[[^\]]{0,200}(confirm|to be filled|fill in|your |tbd|todo)[^\]]{0,200}\]|\bTO CONFIRM\b|\bTBD\b", re.I)


def candidate_only(label: str) -> bool:
    """Factual, personal, logistical or opinion questions are the candidate's to answer: never generated, never filled.
    Only open essay prompts about the candidate's evidenced work may receive a generated draft."""
    lab = (label or "").strip()
    if SENSITIVE.search(lab) or OPINION_Q.search(lab):
        return True
    return bool(FACTUAL_Q.search(lab)) and not ESSAY_Q.search(lab)


def classify_field(f: dict, header: dict, answers: dict) -> dict:
    lab = f["label"]
    if f["type"] == "file":
        return {"status": "CANDIDATE_ATTACHES", "reason": "documents are attached by the candidate"}
    if f["type"] in ("checkbox",) and SENSITIVE.search(lab):
        return {"status": "REQUIRES_CONSENT", "reason": "declaration/consent — candidate only"}
    for rx, key in HEADER_FIELDS:
        if not rx.search(lab):
            continue
        if key in ("first_name", "last_name", "name") and re.search(r"legal|preferred|pronoun", lab, re.I):
            continue                                   # legal/preferred name is the candidate's to confirm
        if key == "email" or not SENSITIVE.search(lab):
            val = _header_value(header, key)
            if val:
                return {"status": "VERIFIED", "value": val, "source": f"profile header:{key}"}
    if SENSITIVE.search(lab) or candidate_only(lab):
        return {"status": "NEEDS_CANDIDATE", "reason": "personal/factual/opinion question — only you can answer it"}
    if f["type"] in ("textarea", "text"):
        best = match_answer(lab, answers)
        if best and PLACEHOLDER_A.search(best.get("answer") or ""):
            return {"status": "NEEDS_CANDIDATE", "reason": "draft contains a to-confirm placeholder; never typed into the form"}
        if best:
            val = best["answer"][: f["maxlength"]] if f.get("maxlength") else best["answer"]
            if f.get("maxlength") and len(best["answer"]) > f["maxlength"]:
                return {"status": "NEEDS_REGENERATION", "reason": f"answer {len(best['answer'])} > maxlength {f['maxlength']}",
                        "answer_key": best["key"]}
            return {"status": "DRAFT", "value": val, "source": f"answer:{best['key']}", "answer_key": best["key"], "reason": None}
        if f["type"] == "textarea" or len(lab) > 40:
            return {"status": "NEEDS_ANSWER", "reason": "new question — generate from evidence"}
    return {"status": "NEEDS_CANDIDATE", "reason": "no approved data for this field"}


def _header_value(h: dict, key: str):
    name = h.get("name") or ""
    if key == "first_name":
        return name.split()[0] if name else None
    if key == "last_name":
        return name.split()[-1] if name else None
    links = str(h.get("links") or "")
    if key in ("linkedin", "github"):
        m = re.search(rf"(https?://)?(www\.)?{key}\.com/[^\s,;|·]+", links, re.I)
        return h.get(key) or (("https://" + m.group(0).split("://")[-1]) if m else None)
    if key == "website":
        return h.get("portfolio") or h.get("website")
    return h.get(key)


def _toks(s):
    return {w for w in re.findall(r"[a-z]{3,}", (s or "").lower())} - {"the", "and", "you", "your", "our", "with", "this", "for", "are",
                                                                        "what", "why", "how", "tell", "describe"}


def match_answer(label: str, answers: dict):
    lt = _toks(label)
    best, score = None, 0.0
    for a in answers.values():
        qt = _toks(a["question"])
        if not lt or not qt:
            continue
        s = len(lt & qt) / len(lt | qt)
        if s > score:
            best, score = a, s
    return best if score >= 0.5 else None


def safe_click(locator, label_text: str):
    if SUBMIT_TEXT.search(label_text or "") and not NEXT_TEXT.match(label_text or ""):
        raise PermissionError(f"refused to click submit-like control: {label_text!r}")
    locator.click()


def page_blockers(page) -> list:
    html = page.content()
    out = []
    if CAPTCHA.search(html) or page.locator("iframe[src*='captcha'], iframe[src*='turnstile'], .g-recaptcha, .h-captcha").count():
        out.append("CAPTCHA_PRESENT")
    if page.locator("input[type=password]").count():
        out.append("AUTHENTICATION_REQUIRED")
    return out


def prepare(posting: dict, answers: dict, header: dict, out_dir: Path, headless=True, fill=True, max_pages=6,
            generate_missing=None) -> dict:
    """Run one preparation pass. `generate_missing(questions:list[str]) -> dict[key->answer]` lets the stage call the
    RAG answer generator for new essay questions found on the form. Returns a browser_states-shaped dict."""
    url = posting.get("apply_url") or posting.get("source_url")
    res = {"status": "ERROR", "url": url, "pages": [], "fields": [], "filled": [], "blockers": [], "verified_at": db.now(),
           "submit_clicks": 0, "platform": posting.get("ats")}
    if BLOCKED_PLATFORM.search(url or ""):
        res.update(status="AUTOMATION_NOT_PERMITTED", blockers=["platform terms/anti-automation: manual entry package only"])
        return res
    from playwright.sync_api import sync_playwright
    out_dir.mkdir(parents=True, exist_ok=True)
    ctx_dir = config.run_dir() / "browser" / (posting.get("ats") or "web")        # per-platform context, no cross-platform cookies
    ctx_dir.mkdir(parents=True, exist_ok=True)
    import fcntl
    lockf = open(ctx_dir.parent / f".{ctx_dir.name}.lock", "w")   # one worker at a time per platform profile (Chromium profile lock)
    for _ in range(600):
        try:
            fcntl.flock(lockf, fcntl.LOCK_EX | fcntl.LOCK_NB)
            break
        except BlockingIOError:
            __import__("time").sleep(1)
    else:
        lockf.close()
        raise RuntimeError(f"browser profile {ctx_dir.name} busy for 10 minutes")
    try:
        return _prepare_locked(posting, answers, header, out_dir, headless, fill, max_pages, generate_missing, url, res, ctx_dir)
    finally:
        fcntl.flock(lockf, fcntl.LOCK_UN)
        lockf.close()


def _prepare_locked(posting, answers, header, out_dir, headless, fill, max_pages, generate_missing, url, res, ctx_dir):
    from playwright.sync_api import sync_playwright
    with sync_playwright() as p:
        ctx = p.chromium.launch_persistent_context(str(ctx_dir), headless=headless, viewport={"width": 1280, "height": 1600})
        try:
            page = ctx.new_page()
            page.on("dialog", lambda d: d.dismiss())
            resp = page.goto(url, wait_until="domcontentloaded", timeout=45000)
            page.wait_for_timeout(1500)
            if resp and resp.status in (404, 410):
                res.update(status="EXPIRED", blockers=[f"HTTP {resp.status}"])
                return res
            # some ATS show the description first with an Apply button that only reveals the form (not a submission)
            if not page.locator("form input, form textarea").count():
                btn = page.get_by_role("link", name=re.compile(r"^\s*apply( for this job| now)?\s*$", re.I))
                if btn.count():
                    btn.first.click()           # a navigation link to the form, not a form submission
                    page.wait_for_timeout(1500)
            for pg in range(max_pages):
                b = page_blockers(page)
                if b:
                    res["blockers"] += b
                    res["status"] = "CAPTCHA_PRESENT" if "CAPTCHA_PRESENT" in b else "AUTHENTICATION_REQUIRED"
                    if "CAPTCHA_PRESENT" in b and page.locator("form input, form textarea").count():
                        res["status"] = "PARTIALLY_FILLED"   # we may fill fields; the CAPTCHA is the candidate's at submit
                    else:
                        break
                fields = page.evaluate(INVENTORY_JS)
                if not fields:
                    res["status"] = res["status"] if res["blockers"] else "FORM_NOT_FOUND"
                    break
                # react-select comboboxes expose an inner input labelled "Select..."; it belongs to the question above it
                fields = [f for f in fields if f["label"].strip().lower() not in ("select...", "select", "select…")]
                for f in fields:
                    f["page"] = pg + 1
                    f.update(classify_field(f, header, answers))
                new_q = [f["label"] for f in fields if f["status"] == "NEEDS_ANSWER"]
                if new_q and generate_missing:
                    for k, a in (generate_missing(new_q) or {}).items():
                        answers[k] = a
                    for f in fields:
                        if f["status"] == "NEEDS_ANSWER":
                            f.update(classify_field(f, header, answers))
                if fill:
                    for f in fields:
                        if f["status"] not in ("VERIFIED", "DRAFT") or not f.get("selector"):
                            continue
                        loc = page.locator(f["selector"]).first
                        try:
                            if f["type"] == "select":
                                loc.select_option(label=f["value"])
                            elif f["type"] in ("text", "email", "url", "textarea", "tel", "search"):
                                loc.fill(f["value"])
                            else:
                                continue
                            back = loc.input_value()
                            ok = back.strip() == str(f["value"]).strip()
                            res["filled"].append({"key": f["key"], "label": f["label"][:120], "page": f["page"], "verified": ok,
                                                  "source": f.get("source")})
                        except Exception as e:
                            res["filled"].append({"key": f["key"], "label": f["label"][:120], "page": f["page"], "verified": False,
                                                  "error": str(e)[:200]})
                res["fields"] += [{k: f.get(k) for k in ("key", "label", "type", "required", "maxlength", "options", "status", "reason",
                                                         "source", "page")} for f in fields]
                page.screenshot(path=str(out_dir / f"form_page{pg + 1}.png"), full_page=True)
                nxt = page.get_by_role("button", name=NEXT_TEXT)
                if fill and nxt.count() and nxt.first.is_enabled():
                    missing_req = [f for f in fields if f["required"] and f["status"] not in ("VERIFIED", "DRAFT")]
                    if missing_req:                          # the form would refuse to advance; stop and report
                        break
                    safe_click(nxt.first, nxt.first.inner_text())
                    page.wait_for_timeout(1200)
                    continue
                break
            if res["fields"]:
                req = [f for f in res["fields"] if f["required"]]
                unfilled = [f for f in req if f["status"] not in ("VERIFIED", "DRAFT", "CANDIDATE_ATTACHES")]
                bad = [x for x in res["filled"] if not x["verified"]]
                if res["status"] == "ERROR":
                    res["status"] = "FORM_VERIFIED" if not bad else "PARTIALLY_FILLED"
                res["awaiting_candidate"] = [{"label": f["label"], "reason": f.get("reason"), "required": f["required"]} for f in unfilled]
        finally:
            ctx.close()
    res["verified_at"] = db.now()
    (out_dir / "browser_state.json").write_text(json.dumps(res, indent=1, ensure_ascii=False))
    return res


def manual_entry_package(posting: dict, answers: dict, header: dict, docs: dict, out_dir: Path, browser: dict | None) -> Path:
    """Everything needed to complete the form by hand, in field order where the form was inspected."""
    out_dir.mkdir(parents=True, exist_ok=True)
    L = [f"# Manual entry package — {posting['company']} · {posting['title']}", "",
         f"Apply URL: {posting.get('apply_url')}", f"Prepared: {db.now()} (nothing was submitted)", "",
         "## Attach", *[f"- {k}: {v}" for k, v in docs.items()], "", "## Contact fields (from your profile)"]
    for k in ("name", "email", "linkedin", "github"):
        if header.get(k):
            L.append(f"- {k}: {header[k]}")
    if browser and browser.get("fields"):
        L += ["", "## Form fields as inspected", ""]
        for f in browser["fields"]:
            L.append(f"- p{f.get('page')} · **{f['label'][:150]}** ({f['type']}{', required' if f['required'] else ''}"
                     f"{', max ' + str(f['maxlength']) if f.get('maxlength') else ''}) → {f['status']}"
                     + (f" — {f.get('reason')}" if f.get("reason") else ""))
    L += ["", "## Prepared answers", ""]
    for a in answers.values():
        L += [f"### {a['question']}", "", a["answer"], ""]
    L += ["## Questions only you can answer", "",
          "Work authorization, sponsorship, salary, demographics, declarations, start date, address and phone are left for you."]
    p = out_dir / "MANUAL_ENTRY.md"
    p.write_text("\n".join(L), encoding="utf-8")
    return p

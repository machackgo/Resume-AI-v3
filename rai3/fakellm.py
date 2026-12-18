"""MOCK model for automated tests and the offline six-worker concurrency test. Never used for real applications.

It answers the same JSON schemas as the real calls, deterministically, using only the evidence placed in the prompt,
so the pipeline, validators, state machine and gate can be exercised without spending subscription quota. Usage rows
are recorded with model='MOCK'. Behaviour can be steered for fault-injection tests through environment variables:
  RAI3_FAKE_LIMIT=1        every call reports a usage limit
  RAI3_FAKE_REVIEW=FAIL    the reviewer fails every package
  RAI3_FAKE_SLEEP=<s>      each call sleeps (to test leases/heartbeats)
"""
from __future__ import annotations

import json
import os
import re
import time

model_name = "MOCK"


def _block(prompt, tag):
    i, j = prompt.rfind(f"<{tag}>"), prompt.rfind(f"</{tag}>")
    if i < 0 or j < i:
        return None
    try:
        return json.loads(prompt[i + len(tag) + 2:j])
    except ValueError:
        return None


def _untrusted(prompt):
    m = re.search(r"<untrusted[^>]*>\n(.*?)\n</untrusted>", prompt, re.S)
    return m.group(1) if m else ""


def respond(schema: dict, prompt: str) -> dict:
    req = set(schema.get("required", []))
    ev = _block(prompt, "evidence") or {}
    claims = ev.get("claims", [])
    if "changes" in req and "paragraphs" in req:
        return {"paragraphs": _block(prompt, "letter") or ["x", "y"], "changes": ["mock: no change"],
                "answers": [{"key": a["key"], "answer": a["answer"]} for a in (_block(prompt, "answers") or [])]}
    if {"postings", "boards", "sources_searched"} <= req:
        return json.loads(os.environ.get("RAI3_FAKE_RESEARCH", '{"postings": [], "boards": [], "sources_searched": ["mock"]}'))
    if {"lessons", "self_assessment"} <= req:
        return {"lessons": [{"scope": "global", "category": "generation", "lesson": "mock lesson",
                             "evidence": "reviewer flagged attribution twice", "action_type": "generation_rule",
                             "action": "State team contributions as team work.", "metric": "gate_first_pass_rate"}],
                "self_assessment": "mock"}
    if {"requirements", "role_family"} <= req:
        from resume_ai.discovery import sections
        r, p = sections(_untrusted(prompt))
        t = prompt.lower()
        fam = "llm_genai" if "llm" in t[:600] else "ai_ml"
        return {"requirements": [{"text": x, "mandatory": True, "category": "other"} for x in r] +
                                [{"text": x, "mandatory": False, "category": "other"} for x in p],
                "responsibilities": [], "role_family": fam, "seniority": "new_grad", "two_page_ok": False, "application_questions": []}
    if {"summary", "facts", "hypotheses"} <= req:
        return {"summary": "Fixture company (mock research; no web access in mock mode).", "facts": [], "hypotheses":
                ["The team may value engineers who can evaluate and ship LLM features end to end."]}
    if "paragraphs" in req:
        plan = _block(prompt, "story_plan") or []
        clean = lambda c: not re.search(r"AI|agent|Claude|Codex|mine\b", c.get("claim_text", ""))
        pc = [c for st in plan for c in st.get("claims", []) if clean(c)]
        pc += [c for c in claims if clean(c) and c not in pc]          # mock only: enough verified claims for a full letter
        pc = pc or claims
        texts = [c["claim_text"].rstrip(".") + "." for c in pc[:9]]
        paras = ["This application concerns the role described in the posting and the engineering work it lists. The examples "
                 "below come from my own projects and coursework, and each one states the conditions under which it was measured.",
                 " ".join(texts[:3]) or "Evidence pending.", " ".join(texts[3:6]) or "Further evidence pending.",
                 " ".join(texts[6:9]),
                 "I expect this experience could transfer to the team's work, although the production scale and the codebase "
                 "would be new to me. I would welcome a conversation about the role and about how the team reviews and ships changes."]
        paras = [x for x in paras if x]
        return {"paragraphs": paras, "company_fact_ids": [], "claim_ids": [c["claim_id"] for c in claims[:6]], "hypotheses": []}
    if "answers" in req:
        qs = json.loads(re.search(r"Questions: (\[.*?\])\n", prompt, re.S).group(1)) if "Questions: " in prompt else []
        plan = _block(prompt, "story_plan") or {}
        out = []
        for q in qs:
            st = plan.get(q["key"]) or {"project_id": "PRJ-NONE", "claims": claims[:2]}
            cl = [c for c in st["claims"] if not re.search(r"AI|agent|Claude|Codex|mine\b", c.get("claim_text", ""))][:2] or st["claims"][:2]
            text = " ".join(c["claim_text"] for c in cl)[: q.get("char_limit", 1500) - 1]
            out.append({"key": q["key"], "question": q["question"], "answer": text or "Evidence pending.",
                        "primary_project_id": st["project_id"] or "PRJ-NONE", "claim_ids": [c["claim_id"] for c in cl],
                        "company_fact_ids": []})
        return {"answers": out}
    if "judgements" in req:
        reqs = _block(prompt, "requirements") or []
        out = []
        for r in reqs:
            sup = (r.get("rule_based_screening") or {}).get("support") or ""
            v = "direct" if ("demonstrated" in sup and not sup.startswith("not")) else "transferable" if sup in (
                "transferable_adjacent", "theoretical_exposure") else "needs_owner" if sup == "unknown" else "not_supported"
            ids = [e["claim_id"] for e in r.get("evidence", [])[:3]] if v in ("direct", "transferable") else []
            out.append({"id": r["id"], "verdict": v, "claim_ids": ids, "missing": [], "rationale": "mock: mirrors screening"})
        return {"judgements": out}
    if "contacts" in req:
        return {"contacts": []}
    if "drafts" in req:
        return {"drafts": []}
    if {"positioning", "projects", "skills"} <= req:          # CV policy V2 synthesis: verified claims, verbatim
        dos = _block(prompt, "dossiers") or []
        cat = _block(prompt, "skills_catalogue") or {}
        m = re.search(r"MUST appear\s+in the skills section or a bullet: (\[.*?\])", prompt, re.S)
        need = json.loads(m.group(1)) if m else []
        bad = re.compile(r"\bAI\b|\bagents?\b|\bwrote\b|\bcoded\b|\bmine\b|\bdirect\w*|Claude|Codex|commission|from scratch|"
                         r"\b[0-9a-f]{7,}\b", re.I)
        projs = []
        for d in dos:
            cl = [c for c in d.get("claims", []) if len(c.get("claim_text", "")) <= 200 and not bad.search(c["claim_text"])][:3]
            if len(cl) == 1:                              # mock only: a second, distinct clean claim (never a duplicate bullet)
                more = [c for c in d.get("claims", []) if c not in cl and len(c.get("claim_text", "")) <= 240 and not bad.search(c["claim_text"])]
                cl = cl + more[:1]
            if len(cl) >= 2:
                ctx = "Team project" if "team" in (d.get("team_and_role_facts") or "").lower() else "Independent project"
                if "hackathon" in (d.get("team_and_role_facts") or "").lower():
                    ctx = "Hackathon team project"
                projs.append({"project_id": d["project_id"], "heading": (d.get("name") or d["project_id"])[:70],
                              "context": ctx, "stack": [], "bullets": [{"text": c["claim_text"], "claim_ids": [c["claim_id"]]} for c in cl]})
            if len(projs) == 4:
                break
        names = [n for v in cat.values() for n in v]
        text = " ".join(b["text"] for pr in projs for b in pr["bullets"]).lower()
        shown = [n for n in names if n not in need and re.search(r"(?<![\w-])" + re.escape(n.lower()) + r"(?![\w-])", text)]
        lines = [{"label": "Core", "items": list(dict.fromkeys(need))[:8]},
                 {"label": "Demonstrated", "items": shown[:8]}]
        return {"positioning": "mock", "projects": projs, "skills": [l for l in lines if l["items"]]}
    if {"verdict", "issues"} <= req:
        if os.environ.get("RAI3_FAKE_REVIEW") == "FAIL":
            o = {"verdict": "FAIL", "issues": [{"document": "cover_letter", "category": "generic", "quote": "",
                                                "problem": "mock reviewer failure", "fix": "regenerate"}], "strengths": []}
            if "professional" in req:
                o["professional"] = {"verdict": "READY", "summary": "mock", "criteria": {k: "adequate" for k in
                                     schema["properties"]["professional"]["properties"]["criteria"]["required"]}}
            return o
        out = {"verdict": "PASS", "issues": [], "strengths": ["mock review"]}
        if "professional" in req:
            out["professional"] = {"verdict": "READY", "summary": "mock", "criteria": {k: "adequate" for k in
                                   schema["properties"]["professional"]["required"] and schema["properties"]["professional"]["properties"]["criteria"]["required"]}}
        return out
    raise ValueError(f"mock model: unknown schema {sorted(req)}")


def runner(cmd, prompt, env, timeout):
    if os.environ.get("RAI3_FAKE_SLEEP"):
        time.sleep(float(os.environ["RAI3_FAKE_SLEEP"]))
    if os.environ.get("RAI3_FAKE_LIMIT") == "1":
        return 1, json.dumps({"is_error": True, "result": "Claude usage limit reached. Your limit will reset at 3pm"}), ""
    schema = json.loads(cmd[cmd.index("--json-schema") + 1])
    so = respond(schema, prompt)
    return 0, json.dumps({"is_error": False, "result": json.dumps(so), "structured_output": so, "total_cost_usd": 0,
                          "usage": {"input_tokens": len(prompt) // 4, "output_tokens": 200}}), ""


runner.model_name = model_name

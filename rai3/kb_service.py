"""Shared career-knowledge-base service: ONE process holds the MiniLM index for all six workers.

Runs the RAG agent's `career_kb` package from a pinned, read-only snapshot (git archive of a committed revision) so this
platform never imports files that agent is still editing. Only the RESUME layer is opened: claims that are
resume-eligible and publication-permitted. Binds 127.0.0.1 only.

Run (from the repo root):  bin/rai3 kb start   (or: python -m rai3.kb_service)
Endpoints (JSON):
  GET  /health                -> version manifest (code commit, index dir, corpus sha256, counts)
  GET  /briefing              -> candidate briefing (resume layer only) for worker initialization
  POST /context   {jd}        -> assemble_context package (per-requirement evidence, gaps, restrictions)
  POST /coverage  {requirements:[{id,text,mandatory}]}
  POST /match     {jd}        -> coverage + KB fit_assessment (good_fit / partial_fit / stretch / not_eligible)
  POST /resume    {jd, template, out_dir, max_pages?}  -> deterministic build_resume audit (PDF/DOCX/TXT written)
  POST /claims    {ids}       -> resume-layer claims by id (unknown / non-resume ids are omitted)
  POST /validate_text {text, kind, job_text, claim_ids?} -> free-text claim validation for letters/answers/outreach
"""
from __future__ import annotations

import json
import re
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
from rai3 import config  # noqa: E402  (stdlib-only module)

CFG = config.load()
RUNTIME = config.kb_runtime_dir(CFG)
sys.path.insert(0, str(RUNTIME))            # career_kb + its resume_ai (public repo) shadow the control-center package here

from career_kb.adapter import CareerCorpus  # noqa: E402
from career_kb.index import open_index  # noqa: E402
from career_kb.resume import build_resume, fit_assessment, load_profile  # noqa: E402
from career_kb.retrieve import CareerRetriever, assemble_context  # noqa: E402
from career_kb import layers  # noqa: E402
from resume_ai.grounding.profile import Profile  # noqa: E402
from resume_ai.grounding.validate import check_document  # noqa: E402

KB = config.kb_data_dir(CFG)
EXEC = ThreadPoolExecutor(1, thread_name_prefix="kb")   # the index's SQLite handle is bound to one thread: all KB work runs there

GLOBAL_NEVER = [  # candidate-wide never-claims recorded in the KB report and owner decisions (in addition to KB patterns)
    (r"\b(kubernetes|k8s|terraform|ansible|infrastructure as code|IaC)\b", "unsupported infrastructure tool"),
    (r"\bCUDA (kernel|programming|kernels)\b|\bwrote (custom )?CUDA\b", "CUDA programming is not claimable"),
    (r"\b(RLHF|GRPO|RLAIF)\b", "RL post-training is not claimable"),
    (r"\bJava\b(?!Script)", "Java is not claimable"),
    (r"\b(?:my|I (?:hold|have|earned|completed|received))\b[^.]{0,20}\b(Ph\.?D|doctorate)\b", "no doctorate"),
    (r"\b(\d+|one|two|three|four|five)\+? years? of (professional|industry|production) experience\b", "years of professional experience"),
    (r"\bI (?:am|was|have been)\b[^.]{0,30}\b(?:co-?founder|founder|CEO)\b|\bmy role as (?:the )?(?:co-?founder|founder|CEO)\b"
     r"|\bas (?:the |a )?(?:co-?)?founder\b|\bI (?:co-?)?founded\b|\bself-employed\b",
     "founder/employment framing is not claimable"),
    (r"\b(completed|earned|hold) (a|my) (master'?s|M\.?S\.?)\b", "the master's degree is not completed"),
    (r"\b(intern(ed|ship) at)\b", "no internship on record"),
    (r"\bGPA\b", "no GPA until official documents"),
    # owner 2026-12-13/15: relocation, location commitments and start dates are owner-only answers, never generated text
    (r"\b(?:willing|ready|prepared|happy|able|open|eager|plan(?:ning)?)\s+to\s+(?:consider\s+)?(?:relocat\w*|move\s+to|be\s+based|"
     r"work\s+(?:on-?site\s+)?(?:in|from)\s+(?:dubai|the\s+uae|abu\s+dhabi))\b|\bI\s+(?:will|would|can|could|plan\s+to)\s+(?:relocate|move\s+to)\b"
     r"|\brelocat(?:e|ing|ion)\s+to\b", "relocation statements are owner-only"),
    (r"\b(?:available|availability)\s+(?:to\s+start|from|starting|in|as\s+of)\b|\bcan\s+start\s+(?:in|on|from|by)\b|\bmy\s+start\s+date\b"
     r"|\bstart(?:ing)?\s+(?:work\s+)?(?:in|from)\s+(?:january|february|march|april|may|june|july|august|september|october|"
     r"november|december|20\d\d)\b", "availability / start-date statements are owner-only"),
]
GENERIC = [r"i am (very )?(excited|thrilled) to apply", r"\bpassionate about\b", r"perfect (fit|match)", r"hit the ground running",
           r"team player", r"think outside the box", r"fast-paced environment", r"i believe i would be a great",
           r"dear sir or madam", r"to whom it may concern", r"cutting-edge", r"synergy", r"leverage my skills"]
HONEST_GAP = re.compile(r"\b(have not|haven't|not yet|no (prior |direct )?(professional )?experience|do not have|don't have|gap|"
                        r"would need to learn|am learning|limited (experience|exposure))\b", re.I)


class State:
    def __init__(self):
        self.load()

    def restriction_projects(self, r) -> list:
        """Project names a restriction is scoped to: `scope` PRJ-id, PRJ-ids in `applies_to`, or the projects of the
        claims in `applies_to`. Empty list = applies to the whole text (profile/education/employment-wide rules)."""
        pids = set()
        if str(r.get("scope") or "").startswith("PRJ-"):
            pids.add(r["scope"])
        for a in r.get("applies_to") or []:
            if str(a).startswith("PRJ-"):
                pids.add(a)
            elif a in self.corpus.records["claims"]:
                pids.add(self.corpus.records["claims"][a]["project_id"])
        return [n for pid in pids for n in self.project_names.get(pid, [])]

    def load(self):
        t0 = time.time()
        self.corpus = CareerCorpus.load(KB)
        self.index = open_index(KB, "resume", CFG.get("kb_embedding_provider", "hashing"), self.corpus)
        self.retriever = CareerRetriever(self.index)
        self.profile = Profile.load(KB / "18_RAG_INGESTION" / "resume_ai_profile_v2.json")
        manifest = json.loads((KB / "MANIFEST.json").read_text())
        self.manifest = {
            "code_commit": CFG["kb_runtime_commit"], "index_dir": (KB / "18_RAG_INGESTION/index/CURRENT").read_text().strip(),
            "corpus_sha256": manifest.get("corpus_sha256"), "kb_built_at": manifest.get("built_at"),
            "counts": manifest.get("counts"), "claims_resume_eligible": manifest.get("claims_resume_eligible"),
            "kb_data": str(KB), "kb_data_pinned": bool(CFG.get("kb_data_snapshot")),
            "kb_data_snapshot": CFG.get("kb_data_snapshot") or "UNPINNED (live KB folder)",
            "loaded_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "load_s": round(time.time() - t0, 2)}
        projects = self.corpus.records["projects"]
        self.project_names = {pid: [p["name"]] + list(p.get("aliases") or []) for pid, p in projects.items()}
        norm = lambda t: re.sub(r"\s+", " ", re.sub(r"[^a-z0-9%. ]", " ", (t or "").lower())).strip()
        self.norm = norm
        self.approved_texts = [norm(c.get("claim_text")) for c in self.corpus.claims("resume")] + \
            [norm(b.get(k)) for b in self.corpus.records["bullets"].values()
             if b.get("status") in ("approved", "approved_with_context") for k in ("short", "medium") if b.get(k)]
        self.restrictions = [r for r in self.corpus.records["restrictions"].values() if r.get("pattern")
                             and r["kind"] in ("never_claim", "publication_restricted", "wording_rule", "team_attribution_required")]


S: State | None = None


def briefing() -> dict:
    """Broad candidate knowledge for worker initialization: resume-layer only, compact (never the 183k-token corpus)."""
    c = S.corpus
    claims = c.claims("resume")
    by_proj: dict = {}
    for cl in claims:
        by_proj.setdefault(cl["project_id"], []).append(cl)
    projects = []
    for pid, cls in sorted(by_proj.items(), key=lambda kv: -len(kv[1])):
        p = c.records["projects"].get(pid) or {}
        projects.append({"project_id": pid, "name": p.get("name"), "classification": p.get("classification"),
                         "candidate_role": p.get("candidate_role"), "dates": [p.get("start_date"), p.get("end_date")],
                         "status": p.get("development_status"), "problem": (p.get("problem") or "")[:300],
                         "tech_stack": (p.get("tech_stack") or [])[:15], "resume_claims": len(cls),
                         "top_claims": [x["claim_text"][:220] for x in cls[:4]]})
    prof = json.loads((KB / "18_RAG_INGESTION" / "resume_ai_profile_v2.json").read_text())
    return {"manifest": S.manifest, "education": prof.get("education"), "roles": prof.get("roles"),
            "skills": prof.get("skills"), "gaps": prof.get("gaps"), "writing_rules": prof.get("writing_rules"),
            "projects": projects,
            "notice": "Resume layer only. Private constraints (work authorization etc.) are deliberately excluded."}


def enrich(pkg: dict) -> dict:
    """Add fields V3's planner needs and the KB package omits: claim_category per claim, applies_to per restriction."""
    claims = S.corpus.records["claims"]
    rs = S.corpus.records["restrictions"]
    for c in pkg.get("claims", []):
        c["claim_category"] = (claims.get(c["claim_id"]) or {}).get("claim_category")
    for r in pkg.get("restrictions", []):
        r["applies_to"] = (rs.get(r["restriction_id"]) or {}).get("applies_to") or []
    return pkg


def validate_text(text: str, kind: str, job_text: str = "", claim_ids=None) -> dict:
    issues, warnings = [], []
    for i in check_document(text, S.profile, job_text, kind):
        if i.startswith("unverified number"):
            continue                                           # re-checked below against the wider claim set
        issues.append(i)
    pool = S.corpus.claims("resume")
    if claim_ids:                                   # numbers must trace to the claims retrieved for THIS job
        ids = set(claim_ids)
        pool = [c for c in pool if c["claim_id"] in ids]
    allowed = " ".join(f"{c.get('claim_text')} {c.get('metric_value')} {c.get('result') or ''} {c.get('denominator') or ''}"
                       for c in pool) + " " + job_text + " " + \
        json.dumps(S.profile.education) + " " + \
        json.dumps(S.profile.header)
    allowed_nums = {n.rstrip(".,") for n in re.findall(r"\d[\d,.]*", allowed)} | set(re.findall(r"\d+", allowed))
    corpus_sizes = {m.upper() for c in S.corpus.claims("resume")
                    for m in re.findall(r"\d+(?:\.\d+)?[BMK]\b", str(c.get("claim_text")))}
    size_names = {m.group(1) for m in re.finditer(r"(?<![\w/#.-])(\d+(?:\.\d+)?)[BMK]\b", text)
                  if m.group(0).upper() in corpus_sizes}      # model-size names (27B, 1.7B) from approved claims
    for n in sorted(set(re.findall(r"(?<![\w/#.-])\d[\d,.]*%?", text))):
        core = n.rstrip(".,%")
        if core in size_names and not re.search(rf"(?<![\w/#.-]){re.escape(core)}(?![\d.,]*[BMK]\b)(?![\d])", text):
            continue                                       # every occurrence is a model-size name, never a bare metric
        if re.fullmatch(r"(19|20)\d\d", core) or core in ("1", "2", "3"):     # years and tiny ordinals
            continue
        if core not in allowed_nums and core.replace(",", "") not in {a.replace(",", "") for a in allowed_nums}:
            issues.append(f"untraceable number: {n}")
    def novel(p):
        """Drop sentences that are verbatim KB-approved claim/bullet text (already vetted); restriction patterns
        apply to everything the generator wrote itself."""
        keep = []
        for sent in re.split(r"(?<=[.!?])\s+", p):
            n = S.norm(sent).rstrip(".")
            if len(n) > 30 and any(n in a for a in S.approved_texts):
                continue
            keep.append(sent)
        return " ".join(keep)
    paras = [novel(p) for p in re.split(r"\n\s*\n|\n", text) if p.strip()]
    for r in S.restrictions:
        names = S.restriction_projects(r)
        targets = paras if not names else [p for p in paras if any(n.lower() in p.lower() for n in names)]
        for p in targets:
            try:
                m = re.search(r["pattern"], p, re.I if "(?i)" not in r["pattern"] else 0)
            except re.error:
                continue
            if m:
                if HONEST_GAP.search(p) and r["kind"] == "never_claim":
                    continue
                (warnings if r["kind"] == "wording_rule" else issues).append(
                    f"{r['restriction_id']} ({r['kind']}): '{m.group(0)}' — {r['rule'][:160]}")
                break
    for pat, why in GLOBAL_NEVER:
        for p in paras:
            m = re.search(pat, p, re.I if pat != r"\bJava\b(?!Script)" else 0)
            if m and not (HONEST_GAP.search(p) and re.search(pat, job_text, re.I)):
                issues.append(f"never-claim: '{m.group(0)}' ({why})")
                break
    gen = [g for g in GENERIC if re.search(g, text, re.I)]
    if gen:
        (issues if kind in ("cover_letter", "outreach") and len(gen) >= 2 else warnings).append(f"generic wording: {gen}")
    return {"ok": not issues, "issues": sorted(set(issues)), "warnings": warnings, "validator": "rai3-kb-text-1"}


class H(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _send(self, code, obj):
        b = json.dumps(obj, ensure_ascii=False, default=str).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)

    def do_GET(self):
        if self.path == "/health":
            return self._send(200, S.manifest)
        if self.path == "/briefing":
            return self._send(200, EXEC.submit(briefing).result())
        self._send(404, {"error": "not found"})

    def do_POST(self):
        try:
            body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))) or b"{}")
            code, obj = EXEC.submit(self.dispatch, body).result()
            return self._send(code, obj)
        except Exception as e:                                     # report, never crash the shared service
            self._send(500, {"error": f"{type(e).__name__}: {e}"[:1000]})

    def dispatch(self, body):
        try:
            if True:
                if self.path == "/context":
                    return (200, enrich(assemble_context(S.retriever, body["jd"], body.get("max_claims", 24), body.get("per_req", 3))))
                if self.path == "/coverage":
                    return (200, {"coverage": S.retriever.coverage(body["requirements"], per_req=body.get("per_req", 3))})
                if self.path == "/resume":
                    out = Path(body["out_dir"]).expanduser()
                    if not str(out.resolve()).startswith(str(config.artifacts().resolve())):
                        return (400, {"error": "out_dir must be inside the V3 artifact store"})
                    a = build_resume(KB, body["jd"], body["template"], out, retriever=S.retriever, corpus=S.corpus,
                                     max_pages=body.get("max_pages"))
                    return (200, a)
                if self.path == "/match":
                    jd = body["jd"]
                    reqs = [{"id": f"M{i}", "text": t, "mandatory": True} for i, t in enumerate(jd.get("mandatory", []), 1)] + \
                           [{"id": f"P{i}", "text": t, "mandatory": False} for i, t in enumerate(jd.get("preferred", []), 1)]
                    cov = S.retriever.coverage(reqs, per_req=3)
                    return (200, {"coverage": cov, "fit": fit_assessment(cov, jd, load_profile(KB)),
                                            "kb": S.manifest})
                if self.path == "/claims":
                    keep = ("claim_id", "project_id", "claim_text", "candidate_action", "result", "metric_name", "metric_value",
                            "metric_unit", "denominator", "evaluation_conditions", "contribution_type", "ownership",
                            "limitations", "evidence_ids", "date", "claim_category")
                    layer = {c["claim_id"]: c for c in S.corpus.claims("resume")}
                    return (200, {"claims": [{k: layer[i].get(k) for k in keep} for i in body.get("ids", []) if i in layer]})
                if self.path == "/layer1":
                    out = []
                    for r in body["requirements"]:
                        l1 = layers.broad_evidence(S.retriever, r["text"], k=body.get("k", 12), corpus=S.corpus)
                        out.append({"id": r["id"], "text": r["text"], "mandatory": r.get("mandatory", True), "l1": l1})
                    return (200, {"rubric": layers.RUBRIC, "items": out})
                if self.path == "/layer3":
                    MAP = {"direct": "directly_demonstrated", "transferable": "transferable_adjacent",
                           "not_supported": "not_demonstrated", "needs_owner": "unknown"}
                    cov, rows = [], []
                    for it in body["items"]:
                        reasoned = layers.validate_reasoning(it.get("response") or {}, it["l1"])
                        v = layers.verify_support(it["text"], reasoned, S.corpus, skills=S.corpus.records["skills"])
                        sc = it["l1"]["screening"]
                        row = {"requirement_id": it["id"], "text": it["text"], "mandatory": it.get("mandatory", True),
                               "support": MAP[v["verdict"]], "layer_verdict": v["verdict"],
                               "supporting_claim_ids": v["verified_claim_ids"] or (v["related_claim_ids"] if v["verdict"] == "transferable" else []),
                               "terms_missing": sc.get("terms_missing") or [], "qualifiers": sc.get("qualifiers") or [],
                               "screening_support": sc.get("support"), "missing": reasoned.get("missing"),
                               "reason": (v.get("rationale") or "") + ("; " + "; ".join(v["verification_notes"]) if v["verification_notes"] else "")}
                        cov.append(row)
                    return (200, {"coverage": cov, "fit": fit_assessment(cov, body["jd"], load_profile(KB))})
                if self.path == "/resume_provenance":
                    disp = json.loads((KB / "17_RESUME_TEMPLATES" / "project_display.json").read_text())
                    mp = KB / "00_PROFILE" / "MASTER_CAREER_PROFILE.json"        # owner-reported education incl. coursework lines
                    edu = json.loads(mp.read_text()).get("education") if mp.exists() else None
                    out = {"projects": {}, "skills": [], "education": edu}
                    for pid in body.get("project_ids", []):
                        pr = S.corpus.records["projects"].get(pid) or {}
                        out["projects"][pid] = {"display": disp.get(pid), "record": {k: pr.get(k) for k in (
                            "name", "classification", "candidate_role", "start_date", "end_date", "development_status",
                            "repository_urls", "live_urls", "team_members", "tech_stack")}}
                    names = {n.lower() for line in body.get("skill_lines", []) for n in (line[1] if isinstance(line, list) and len(line) > 1 else [])}
                    for sk in S.corpus.records["skills"].values():
                        if sk.get("name", "").lower() in names:
                            out["skills"].append({k: sk.get(k) for k in ("skill_id", "name", "proficiency", "evidence_ids", "claim_ids", "notes")})
                    return (200, out)
                if self.path == "/validate_text":
                    return (200, validate_text(body["text"], body.get("kind", "text"), body.get("job_text", ""),
                                                         body.get("claim_ids")))
                if self.path == "/reload":
                    S.load()
                    return (200, S.manifest)
            return (404, {"error": "not found"})
        except Exception as e:                                     # report, never crash the shared service
            return (500, {"error": f"{type(e).__name__}: {e}"[:1000]})


def main():
    global S
    config.ensure_dirs()
    S = EXEC.submit(State).result()
    srv = ThreadingHTTPServer((CFG["kb_service_host"], CFG["kb_service_port"]), H)
    (config.run_dir() / "kb_service.pid").write_text(str(__import__("os").getpid()))
    print(json.dumps({"kb_service": f"http://{CFG['kb_service_host']}:{CFG['kb_service_port']}", **S.manifest}), flush=True)
    srv.serve_forever()


if __name__ == "__main__":
    main()

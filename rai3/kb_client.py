"""Client for the shared KB service (rai3.kb_service). Workers never load the embedding model themselves."""
from __future__ import annotations

import json
import urllib.request

from . import config


class KBUnavailable(Exception):
    pass


def _url(path):
    c = config.load()
    return f"http://{c['kb_service_host']}:{c['kb_service_port']}{path}"


def call(path: str, body: dict | None = None, timeout: float = 300):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(_url(path), data=data, headers={"Content-Type": "application/json"},
                                 method="POST" if data is not None else "GET")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read())
    except urllib.error.HTTPError as e:
        raise KBUnavailable(f"KB service {path}: HTTP {e.code} {e.read()[:300]!r}")
    except Exception as e:
        raise KBUnavailable(f"KB service {path}: {e}")


def health():
    return call("/health", timeout=10)


def briefing():
    return call("/briefing")


def context(jd: dict, max_claims=24, per_req=3):
    return call("/context", {"jd": jd, "max_claims": max_claims, "per_req": per_req})


def coverage(reqs: list):
    return call("/coverage", {"requirements": reqs})["coverage"]


def match(jd: dict):
    return call("/match", {"jd": jd})


def claims(ids: list):
    return call("/claims", {"ids": sorted(set(ids))})["claims"]


def resume_provenance(project_ids: list, skill_lines: list):
    return call("/resume_provenance", {"project_ids": project_ids, "skill_lines": skill_lines})


def layer1(reqs: list, k: int = 12):
    return call("/layer1", {"requirements": reqs, "k": k})


def layer3(jd: dict, items: list):
    return call("/layer3", {"jd": jd, "items": items})


def resume(jd: dict, template: str, out_dir: str, max_pages=None):
    return call("/resume", {"jd": jd, "template": template, "out_dir": out_dir, "max_pages": max_pages}, timeout=600)


def validate_text(text: str, kind: str, job_text: str = "", claim_ids=None):
    return call("/validate_text", {"text": text, "kind": kind, "job_text": job_text, "claim_ids": claim_ids})

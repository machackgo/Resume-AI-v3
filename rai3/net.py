"""Outbound HTTP for public, unauthenticated sources only, with a shared on-disk cache and an audit trail.

No cookies, no credentials, no login, no CAPTCHA handling: a 401/403/429 or a challenge page is reported, never bypassed.
"""
from __future__ import annotations

import hashlib
import json
import os
import time
import urllib.error
import urllib.request

from . import config

UA = "ResumeAI-local/3.0 (personal job search tool; low volume)"


class FetchError(Exception):
    def __init__(self, msg, status=None):
        super().__init__(msg)
        self.status = status


def _cache_path(url: str):
    d = config.home() / "cache" / "http"
    d.mkdir(parents=True, exist_ok=True)
    return d / (hashlib.sha256(url.encode()).hexdigest()[:32] + ".json")


def fetch(url: str, ttl_s: float = 0, timeout: float = 25, accept="application/json", audit=None) -> tuple[int, str]:
    """Return (status, body). Cached bodies (status 200) are shared across workers for ttl_s seconds."""
    p = _cache_path(url)
    if ttl_s and p.exists() and time.time() - p.stat().st_mtime < ttl_s:
        d = json.loads(p.read_text())
        return d["status"], d["body"]
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": accept})
    t0 = time.time()
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            status, body = r.status, r.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        status, body = e.code, ""
        if e.code == 429:                                # respect the source's rate limit: wait once, never loop
            try:
                wait = min(60, int(e.headers.get("Retry-After") or 10))
            except (TypeError, ValueError):
                wait = 10
            time.sleep(wait)
            try:
                with urllib.request.urlopen(req, timeout=timeout) as r:
                    status, body = r.status, r.read().decode("utf-8", "replace")
            except urllib.error.HTTPError as e2:
                status, body = e2.code, ""
    except Exception as e:                                     # DNS, timeout, TLS
        if audit:
            audit("http_get", url, {"error": str(e)[:200]})
        raise FetchError(str(e)[:300])
    if audit:
        audit("http_get", url, {"status": status, "ms": int(1000 * (time.time() - t0)), "bytes": len(body)})
    if status == 200 and ttl_s:
        tmp = p.with_suffix(".tmp%d" % os.getpid())
        tmp.write_text(json.dumps({"status": status, "body": body, "url": url}))
        os.replace(tmp, p)                                     # atomic: concurrent workers never read half a file
    return status, body


def fetch_json(url: str, ttl_s: float = 0, audit=None):
    status, body = fetch(url, ttl_s=ttl_s, audit=audit)
    if status != 200:
        raise FetchError(f"HTTP {status} for {url}", status)
    return json.loads(body)

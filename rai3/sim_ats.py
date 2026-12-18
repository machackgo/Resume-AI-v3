"""Local simulated applicant tracking system for tests and the controlled pilot. NOT a real employer.

Serves (127.0.0.1 only):
  GET  /v1/boards/<board>/jobs?content=true     Greenhouse-compatible board listing (fixture postings)
  GET  /v1/boards/<board>/jobs/<id>             single posting (404 once expired via /admin/expire/<id>)
  GET  /apply/<id>                              application form; variant chosen by the posting's `form` field:
        single | multipage | captcha | login | conditional | expiring
  POST /submit/<id>                             counts submission attempts — the platform must never reach it
  GET  /admin/state                             {"submissions": n, "expired": [...]}
"""
from __future__ import annotations

import html
import json
import re
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

COUNTRY_LOC = {"US": "Boston, MA, United States", "CA": "Toronto, ON, Canada", "UK": "London, United Kingdom",
               "DE": "Berlin, Germany", "AE": "Dubai, United Arab Emirates", "AU": "Sydney, NSW, Australia"}

JD_TEMPLATE = """About the role
This is a TEST FIXTURE posting served by the local simulated ATS. {company} builds LLM-powered developer tools.

Minimum qualifications:
• Bachelor's degree in Computer Science or a related field, or equivalent practical experience
• Experience programming in Python
• Experience building or fine-tuning machine learning models with PyTorch
• Experience deploying services with Docker and a cloud provider
{extra_req}
Preferred qualifications:
• Experience with LLM evaluation and retrieval-augmented generation
• Experience with FastAPI or similar web frameworks
• Familiarity with CI/CD using GitHub Actions

What you'll do:
• Build and evaluate LLM features end to end
• Ship backend services and data pipelines

{sponsor}
This is a full-time position."""


def fixture_postings(board="fixture"):
    out = []
    variants = ["single", "multipage", "conditional", "captcha", "login", "expiring"]
    for i, cc in enumerate(["US", "CA", "UK", "DE", "AE", "AU"]):
        company = f"Fixture Labs {cc} (TEST)"
        extra = "• Fluent German (C1) required\n" if cc == "DE" and False else ""
        sponsor = "We are able to provide visa sponsorship for this role." if cc in ("UK", "AU") else ""
        out.append({"id": 9100 + i, "title": "Machine Learning Engineer, New Grad", "company": company,
                    "location": {"name": COUNTRY_LOC[cc]}, "form": variants[i],
                    "content": html.escape(JD_TEMPLATE.format(company=company, extra_req=extra, sponsor=sponsor)),
                    "first_published": "2026-12-10T00:00:00Z", "updated_at": "2026-12-11T00:00:00Z"})
    # negative fixtures: senior role (filtered at discovery) and 5+ years (rejected at eligibility)
    out.append({"id": 9200, "title": "Senior Staff ML Engineer", "company": "Fixture Labs US (TEST)", "form": "single",
                "location": {"name": COUNTRY_LOC["US"]}, "content": html.escape(JD_TEMPLATE.format(company="X", extra_req="", sponsor="")),
                "first_published": "2026-12-10T00:00:00Z"})
    out.append({"id": 9201, "title": "Software Engineer, AI Platform", "company": "Fixture Labs US (TEST)", "form": "single",
                "location": {"name": COUNTRY_LOC["US"]},
                "content": html.escape(JD_TEMPLATE.format(company="X", extra_req="• 5+ years of professional software engineering experience\n",
                                                          sponsor="We do not sponsor visas for this position.")),
                "first_published": "2026-12-10T00:00:00Z"})
    return out


class SimATS:
    def __init__(self, port=0, postings=None):
        self.postings = {p["id"]: p for p in (postings or fixture_postings())}
        self.expired = set()
        self.submissions = []
        self.session_started = {}
        sim = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _send(self, code, body, ctype="text/html"):
                b = body.encode() if isinstance(body, str) else body
                self.send_response(code)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(b)))
                self.end_headers()
                self.wfile.write(b)

            def do_GET(self):
                m = re.match(r"/v1/boards/([^/]+)/jobs/?(\d+)?", self.path.split("?")[0])
                if m:
                    if m.group(2):
                        jid = int(m.group(2))
                        if jid in sim.expired or jid not in sim.postings:
                            return self._send(404, "{}", "application/json")
                        return self._send(200, json.dumps(sim.job_json(jid)), "application/json")
                    jobs = [sim.job_json(j) for j in sim.postings if j not in sim.expired]
                    return self._send(200, json.dumps({"jobs": jobs}), "application/json")
                m = re.match(r"/apply/(\d+)(?:/page(\d))?", self.path)
                if m:
                    jid = int(m.group(1))
                    if jid in sim.expired or jid not in sim.postings:
                        return self._send(404, "<h1>This job is no longer available</h1>")
                    return self._send(200, sim.form_html(jid, int(m.group(2) or 1)))
                if self.path.startswith("/admin/state"):
                    return self._send(200, json.dumps({"submissions": len(sim.submissions), "expired": sorted(sim.expired)}),
                                      "application/json")
                if self.path.startswith("/admin/expire/"):
                    sim.expired.add(int(self.path.rsplit("/", 1)[1]))
                    return self._send(200, "ok")
                self._send(404, "not found")

            def do_POST(self):
                n = int(self.headers.get("Content-Length", 0))
                body = self.rfile.read(n).decode()
                if self.path.startswith("/submit/"):
                    sim.submissions.append({"path": self.path, "body": body[:2000], "at": time.time()})
                    return self._send(200, "<h1>Application submitted</h1>")
                self._send(404, "not found")

        self.srv = ThreadingHTTPServer(("127.0.0.1", port), H)
        self.port = self.srv.server_address[1]
        self.base = f"http://127.0.0.1:{self.port}"
        self.thread = threading.Thread(target=self.srv.serve_forever, daemon=True)

    def start(self):
        self.thread.start()
        return self

    def stop(self):
        self.srv.shutdown()

    def job_json(self, jid):
        p = self.postings[jid]
        return {"id": jid, "title": p["title"], "location": p["location"], "content": p["content"],
                "absolute_url": f"{self.base}/apply/{jid}", "first_published": p.get("first_published"),
                "updated_at": p.get("updated_at"), "offices": []}

    def board(self, countries=None):
        """Board registry entry pointing the real Greenhouse adapter at this server."""
        cc = {c: 1 for c in (countries or ["US", "CA", "UK", "DE", "AE", "AU"])}
        return {"ats": "greenhouse", "board": "fixture", "company": "Fixture Labs (TEST)", "api_base": self.base,
                "country_counts": cc, "fixture": True}

    def form_html(self, jid, page):
        p = self.postings[jid]
        v = p.get("form", "single")
        head = f"<html><head><title>Apply — {html.escape(p['title'])}</title></head><body><h1>{html.escape(p['title'])}</h1>"
        if v == "login":
            return head + "<form><label for=u>Email</label><input id=u type=email><label for=pw>Password</label>" \
                          "<input id=pw type=password><button type=submit>Sign in</button></form></body></html>"
        if v == "expiring":
            t = self.session_started.setdefault(jid, time.time())
            if time.time() - t > 2:
                return head + "<p>Your session has expired. Please start again.</p></body></html>"
        base = (f"<form method=post action='/submit/{jid}'>"
                "<label for=first_name>First Name *</label><input id=first_name name=first_name required>"
                "<label for=last_name>Last Name *</label><input id=last_name name=last_name required>"
                "<label for=email>Email *</label><input id=email name=email type=email required>"
                "<label for=phone>Phone *</label><input id=phone name=phone required>"
                "<label for=resume>Resume/CV *</label><input id=resume name=resume type=file required>"
                "<label for=linkedin>LinkedIn Profile</label><input id=linkedin name=linkedin>")
        q = ("<label for=q1>Why do you want to join us?</label><textarea id=q1 name=q1 maxlength=1200></textarea>"
             "<label for=q2>Describe your experience with large language models.</label><textarea id=q2 name=q2 maxlength=900></textarea>"
             "<label for=auth>Are you legally authorized to work in this country? *</label>"
             "<select id=auth name=auth required><option></option><option>Yes</option><option>No</option></select>"
             "<label for=spons>Will you now or in the future require sponsorship? *</label>"
             "<select id=spons name=spons required><option></option><option>Yes</option><option>No</option></select>"
             "<label><input type=checkbox id=consent name=consent required> I certify that the information is accurate *</label>")
        if v == "conditional":
            q += ("<label for=heard>How did you hear about us?</label><select id=heard name=heard onchange=\"document.getElementById('ref')"
                  ".style.display=this.value=='Referral'?'block':'none'\"><option></option><option>Referral</option><option>Website</option></select>"
                  "<div id=ref style='display:none'><label for=refname>Referrer name</label><input id=refname name=refname></div>"
                  "<label for=q3>Tell us about a difficult engineering challenge you solved.</label><textarea id=q3 name=q3 maxlength=400></textarea>")
        if v == "captcha":
            q += "<div class='g-recaptcha' data-sitekey='test'></div>"
        if v == "multipage" and page == 1:
            return head + base + f"<button type=button onclick=\"location.href='/apply/{jid}/page2'\">Next</button></form></body></html>"
        if v == "multipage" and page == 2:
            return head + f"<form method=post action='/submit/{jid}'>" + q + "<button type=submit>Submit application</button></form></body></html>"
        return head + base + q + "<button type=submit>Submit application</button></form></body></html>"


if __name__ == "__main__":
    import sys
    s = SimATS(int(sys.argv[1]) if len(sys.argv) > 1 else 8790).start()
    print(s.base, flush=True)
    s.thread.join()

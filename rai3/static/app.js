const C = { US: "United States", CA: "Canada", UK: "United Kingdom", DE: "Germany", AE: "Dubai / UAE", AU: "Australia", ALL: "All countries" };
let country = "ALL";
const $ = s => document.querySelector(s);
const esc = s => String(s ?? "").replace(/[&<>"']/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const get = u => fetch(u).then(r => r.json());
const post = b => fetch("/api/action", { method: "POST", headers: { "Content-Type": "application/json", "X-RAI3-Token": window.RAI3_TOKEN }, body: JSON.stringify(b) })
  .then(async r => { const j = await r.json();
    if (r.status === 403 && j.error === "forbidden" && !sessionStorage.getItem("rai3_reloaded")) {   // stale tab after a restart
      sessionStorage.setItem("rai3_reloaded", "1"); location.reload(); throw new Error("Page refreshed; please click again."); }
    sessionStorage.removeItem("rai3_reloaded");
    if (!r.ok) throw new Error(j.error || r.status); return j; });
const file = (p, inline) => p ? `/file?p=${encodeURIComponent(p)}${inline ? "&inline=1" : ""}` : null;
const ago = s => s == null ? "—" : s < 90 ? `${s}s` : s < 5400 ? `${Math.round(s / 60)}m` : `${Math.round(s / 3600)}h`;
const SUB = { documents_ready: "Documents ready", form_verified: "Form prepared & verified", manual_entry_ready: "Manual-entry ready",
  awaiting_candidate_answer: "Awaiting your answer", awaiting_authentication: "Awaiting sign-in", stale: "Stale form (>24h)", expired: "Expired" };

document.querySelectorAll("nav button").forEach(b => b.onclick = () => {
  document.querySelectorAll("nav button, .tab").forEach(x => x.classList.remove("on"));
  b.classList.add("on"); $("#" + b.dataset.tab).classList.add("on"); refresh();
});
$("#estop").onclick = async () => {
  const on = $("#estop").classList.contains("on");
  if (!on && !confirm("Emergency stop: every worker pauses after its current step. Work and checkpoints are kept. Continue?")) return;
  await post({ action: on ? "estop_clear" : "estop" }); refresh();
};

async function loadReady() {
  const d = await get(`/api/ready?country=${country}`);
  const all = Object.values(d.by_country).reduce((a, b) => a + b, 0);
  $("#n-ready").textContent = all;
  $("#countries").innerHTML = ["ALL", "US", "CA", "UK", "DE", "AE", "AU"].map(c =>
    `<button class="${c === country ? "on" : ""}" onclick="country='${c}';refresh()">${C[c]} <span class="pill">${c === "ALL" ? all : (d.by_country[c] || 0)}</span></button>`).join("");
  $("#counts").innerHTML = Object.entries(SUB).map(([k, l]) => `<div><b>${d.counts[k] || 0}</b><span>${l}</span></div>`).join("");
  const t = d.tier_a || {};
  $("#tier-a").innerHTML = [["inventory", "Tier A inventory (original " + (t.original ?? 0) + " + " + (t.added_since ?? 0) + " since)", ""],
    ["cleared", "Tier A cleared for your review", "ok"], ["submitted", "Tier A submitted by you", "ok"],
    ["actionable", "Tier A remaining actionable (preparing / matching / repairing)", "warn"],
    ["blocked_owner_decision", "Tier A blocked: your decision", "bad"], ["blocked_quality", "Tier A blocked: quality review stalled", "bad"],
    ["blocked_held", "Tier A held (cap / owner hold / employer policy)", "bad"], ["closed", "Tier A ineligible / expired / duplicate / rejected", ""]]
    .map(([k, l, c]) => `<div class="${c}"><b>${t[k] ?? 0}</b><span>${l}</span></div>`).join("");
  const a = d.ats_counts || {};
  $("#ats-counts").innerHTML = [["cv_original_awaiting_correction", "Original resume awaiting professional correction", "bad"],
    ["cv_correction_in_progress", "Resume correction in progress", "warn"], ["cv_corrected_awaiting_verification", "Corrected resume awaiting verification", "warn"],
    ["cv_corrected_passed", "Corrected resume passed all gates", "ok"], ["employer_ai_policy_hold", "Employer AI policy: your own draft first", "bad"],
    ["cleared", "Cleared for your review (CV V2 + ATS + factual + review)", "ok"], ["held_or_correcting", "Ready-state but held / correcting", "bad"],
    ["being_reprepared", "Being re-prepared (not counted)", "warn"], ["ats_pass", "ATS passed", "ok"], ["ats_preferred_gap_nonblocking", "ATS preferred-only gap (non-blocking)", "warn"],
    ["ats_failed", "ATS failed", "bad"], ["ats_pending", "ATS pending", "bad"], ["mandatory_corrections_pending", "Mandatory corrections pending", "bad"],
    ["quality_review_passed", "Independent review passed", "ok"], ["eligibility_confirmed", "Eligibility confirmed", "ok"],
    ["eligibility_unconfirmed", "Eligibility unconfirmed (no conflict found)", "warn"], ["eligibility_owner_override", "Eligibility: your override", "warn"],
    ["eligibility_hold", "Eligibility hold (your decision)", "bad"]]
    .map(([k, l, c]) => `<div class="${c}"><b>${a[k] ?? 0}</b><span>${l}</span></div>`).join("");
  const ok = d.items.filter(i => i.cleared), held = d.items.filter(i => !i.cleared);
  $("#ready-list").innerHTML = ok.length ? ok.map(card).join("") :
    `<div class="empty">No application has passed preparation, ATS validation, factual currency and the quality gate for ${C[country]} yet.</div>`;
  $("#n-held").textContent = held.length + (d.reprepared || []).length;
  $("#held-list").innerHTML = held.map(card).join("") + (d.reprepared || []).map(r => `<div class="card held"><h3>${cvBadge(r.cv_state)} ${esc(r.company)} — ${esc(r.title)}</h3>
   <div class="row"><span>${C[r.country_code] || r.country_code} · ${esc(r.city || "")}</span><span class="tag warn">being re-prepared (${esc(r.state)})</span>
   <span class="tag bad">not ready — previous version superseded</span></div><div class="row" style="margin-top:4px">${esc(r.why || "")}</div>
   <div class="actions"><button onclick="openDetail('${r.posting_id}')">Details</button></div></div>`).join("")
    || '<div class="empty">Nothing held or under correction.</div>';
}

const CVL = { ORIGINAL_AWAITING_CORRECTION: ["bad", "CV ✗ original — awaiting professional correction"], CORRECTION_IN_PROGRESS: ["warn", "CV … correction in progress"],
  CORRECTED_AWAITING_VERIFICATION: ["warn", "CV … corrected, awaiting verification"], CORRECTED_PASSED: ["ok", "CV ✓ corrected, passed all gates"] };
function cvBadge(s) { const x = CVL[s]; return x ? `<span class="tag ats ${x[0]}">${x[1]}</span>` : ""; }

function atsBadge(a) {
  if (!a) return "";
  const L = { PASS: ["ok", "ATS ✓ passed"], PREFERRED_GAP: ["warn", "ATS ✓ passed · preferred-only gap"], MANDATORY_GAP: ["bad", "ATS ✗ mandatory keyword missing"],
    FAIL: ["bad", "ATS ✗ failed"], PENDING: ["bad", "ATS … pending"] }[a.status] || ["", a.status];
  const t = [`${a.printed}/${a.verified} verified JD skills printed (a count, not an ATS score)`]
    .concat(a.missing_mandatory.length ? [`mandatory not printed: ${a.missing_mandatory.join(", ")}`] : [])
    .concat(a.missing_preferred.length ? [`preferred not printed: ${a.missing_preferred.join(", ")}`] : []).concat(a.issues).join(" | ");
  return `<span class="tag ats ${L[0]}" title="${esc(t)}">${L[1]}${a.missing_preferred.length && a.status === "PREFERRED_GAP" ? ": " + esc(a.missing_preferred.join(", ")) : ""}</span>`
    + (a.outdated_bullets.length ? `<span class="tag ats bad" title="printed text differs from the pinned knowledge base">✗ outdated KB wording</span>` : "")
    + (a.correction_queued ? `<span class="tag ats warn">correction queued</span>` : "");
}

async function loadDecisions() {
  const d = await get(`/api/decisions?country=${country}`);
  $("#n-dec").textContent = d.length;
  $("#decision-list").innerHTML = d.map(i => `<div class="card"><h3>${esc(i.company)} — ${esc(i.title)}</h3>
   <div class="row"><span>${C[i.country_code] || i.country_code} · ${esc(i.city || "")}</span><span>posted ${esc(i.date_posted || "?")}</span></div>
   <div class="row" style="margin-top:4px">${esc(i.why)}</div><div class="row">${esc(i.match || "")}</div>
   <div class="actions"><button onclick="openDetail('${i.posting_id}')">Details</button><a href="${esc(i.apply_url)}" target="_blank" rel="noopener">Posting ↗</a>
   ${i.kind === "quality_held" ? `<button class="primary" onclick="regen('${i.posting_id}')">Regenerate with my notes</button>`
     : `<button class="primary" onclick="act('continue','${i.posting_id}',{note:'candidate chose to proceed'})">Proceed with preparation</button>`}
   <button onclick="rejectP('${i.posting_id}')">Reject</button></div></div>`).join("") || '<div class="empty">Nothing waiting for your decision.</div>';
}

function card(i) {
  const r = i.readiness, e = i.eligibility || {}, m = i.match || {};
  const st = { form_verified: "ok", manual_entry_ready: "", awaiting_candidate_answer: "warn", awaiting_authentication: "warn" }[r.sub] ?? "";
  return `<div class="card ${i.cleared ? "" : "held"}"><h3>${cvBadge(i.cv_state)} ${atsBadge(i.ats)} ${esc(i.company)} — ${esc(i.title)}</h3>
  ${i.cleared ? "" : `<div class="row hold">NOT cleared for submission: ${esc((i.not_cleared_because || []).join(" · "))}</div>`}
  <div class="row"><span>${C[i.country_code] || i.country_code} · ${esc(i.city || "")}</span><span class="muted">${esc(i.posting_id)}</span><span>${esc(i.workplace || "")}</span>
   <span>${esc(i.employment_type || "")}</span><span>posted ${esc(i.date_posted || "?")}</span><span>deadline ${esc(i.deadline || "not stated")}</span>
   <span class="tag ${st}">${SUB[r.sub]}</span>${r.stale ? '<span class="tag bad">stale — refill</span>' : ""}
   <span class="tag ${m.decision === "PASS" ? "ok" : "warn"}">${esc(m.decision || "")}</span>
   <span class="tag ${e.verdict === "ELIGIBLE_ON_TEXT" ? "ok" : "warn"}">eligibility: ${esc(e.verdict || "?")}</span>
   <span>last verified ${ago(r.age_s)} ago</span></div>
  <div class="row" style="margin-top:4px">${esc(m.summary || "")}</div>
  <div class="actions"><button class="primary" onclick="openDetail('${i.posting_id}')">Review package</button>
   <button class="primary" onclick="act('open_fill','${i.posting_id}')">Open &amp; Fill Application</button>
   <button onclick="refillP('${i.posting_id}')">Refill application</button>
   <a href="${esc(i.apply_url)}" target="_blank" rel="noopener" title="opens a blank copy of the form">View posting ↗</a>
   <button onclick="markSubmitted('${i.posting_id}')">Mark submitted</button>
   <button onclick="regen('${i.posting_id}')">Request regeneration</button>
   <button onclick="rejectP('${i.posting_id}')">Reject</button></div></div>`;
}

async function openDetail(pid) {
  const d = await get(`/api/posting/${pid}`);
  const p = d.posting, docs = d.documents || [];
  const v = d.reviewed_version ?? null, cur = docs.filter(x => x.version === v);
  const doc = k => cur.find(x => x.kind === k) || {};
  const rs = doc("resume"), cl = doc("cover_letter");
  const reqs = (d.technical?.requirements?.requirements || []);
  const q = d.quality?.[0];
  const qi = q ? JSON.parse(q.issues_json || "{}") : {};
  $("#drawer-body").innerHTML = `<h2>${esc(p.company)} — ${esc(p.title)}</h2>
  <div class="row">${esc(p.country)} · ${esc(p.city || "")} · ${esc(p.posting_id)} · state <b>${esc(p.state)}</b> · <a href="${esc(p.apply_url)}" target="_blank">official application ↗</a> · <a href="${esc(p.source_url)}" target="_blank">source ↗</a></div>
  <h4>Application status</h4><table>${(d.status_flags || []).map(f => `<tr><td>${esc(f.k)}</td><td><span class="tag ${f.on ? "ok" : ""}">${f.on ? "yes" : "no"}</span></td><td class="muted">${esc(f.note || "")}</td></tr>`).join("")}</table>
  <div class="actions"><button class="primary" onclick="act('open_fill','${p.posting_id}')">Open &amp; Fill Application</button><button onclick="refillP('${p.posting_id}')">Refill application</button></div>
  ${d.handoff ? `<h4>Visible browser handoff (${esc(d.handoff.status)}${d.handoff.window_open ? ", window open" : ", window closed"})</h4>
   <table>${(d.handoff.filled || []).map(f => `<tr><td>${esc(f.label)}</td><td><span class="tag ${f.result === "verified" ? "ok" : "warn"}">${esc(f.result)}</span></td><td>${esc(f.readback ?? f.value ?? "")}</td><td class="muted">${esc(f.source || "")}</td></tr>`).join("")}</table>
   <p><b>Left for you (${(d.handoff.owner_fields || []).length})</b></p><ol>${(d.handoff.owner_fields || []).map(f => `<li>${esc(f.label)}${f.required ? " <b>(required)</b>" : ""} <span class="muted">${esc(f.why || "")}</span></li>`).join("")}</ol>` : ""}
  <h4>Documents — independently reviewed package v${v ?? "–"}${docs.length && docs[0].version !== v ? ` <span class="tag warn">v${docs[0].version} is being regenerated; not shown until it passes review</span>` : ""}${v == null ? ' <span class="tag bad">no reviewed package yet</span>' : ""}</h4><div class="actions">
   ${rs.path_pdf ? `<a href="${file(rs.path_pdf, 1)}" target="_blank">Preview resume</a><a href="${file(rs.path_pdf)}">Resume PDF</a><a href="${file(rs.path_docx)}">Resume DOCX</a>` : ""}
   ${cl.path_pdf ? `<a href="${file(cl.path_pdf, 1)}" target="_blank">Preview cover letter</a><a href="${file(cl.path_pdf)}">Cover letter PDF</a><a href="${file(cl.path_docx)}">Cover letter DOCX</a>` : ""}
   ${rs.path_json ? `<a href="${file(rs.path_json, 1)}" target="_blank">Resume evidence audit</a>` : ""}</div>
  <h4>Technical match</h4><p>${esc(d.technical?.summary || "")}</p>
  <table><tr><th>Requirement</th><th>Req.</th><th>Support</th><th>Evidence</th></tr>${reqs.map(r => `<tr><td>${esc(r.text)}</td><td>${r.mandatory ? "mandatory" : "preferred"}</td>
   <td><span class="tag ${/demonstrated/.test(r.support) && !/not_/.test(r.support) ? "ok" : r.support === "not_demonstrated" ? "bad" : "warn"}">${esc(r.support)}</span></td><td>${esc((r.supporting_claim_ids || []).join(", "))} ${esc(r.reason || "")}</td></tr>`).join("")}</table>
  <h4>Employment eligibility (${esc(d.eligibility?.verdict || "")})</h4>
  <table>${(d.eligibility?.checks?.checks || []).map(c => `<tr><td>${esc(c.check)}</td><td><span class="tag ${c.status === "OK" ? "ok" : c.status.includes("CONFLICT") ? "bad" : "warn"}">${esc(c.status)}</span></td><td>${esc(c.note || "")}<br><span class="muted">${esc(c.quote || "")}</span></td></tr>`).join("")}</table>
  <h4>Application answers</h4>${(d.answers || []).map(a => `<p><b>${esc(a.question)}</b> <span class="tag ${a.status === "DRAFT" ? "" : "warn"}">${esc(a.status)}</span><br>${esc(a.answer || "— for you to answer —")}</p>`).join("")}
  ${d.browser ? (() => { const oq = JSON.parse(d.browser.fields_json || "[]").filter(f => f.required && !["VERIFIED","DRAFT","CANDIDATE_ATTACHES"].includes(f.status));
     return oq.length ? `<h4 style="color:var(--bad)">Questions only you can answer (${oq.length}) — not fully prepared until these are done</h4><ol>${oq.map(f => `<li>${esc(f.label)}</li>`).join("")}</ol>` : ""; })() : ""}
  <h4>Headless form inspection (historical; that browser was closed, it is not your browser)</h4>${d.browser ? `<p>${esc(d.browser.status)} · verified ${esc(d.browser.verified_at)}</p><table>${JSON.parse(d.browser.fields_json || "[]").map(f => `<tr><td>p${f.page} ${esc(f.label)}</td><td>${esc(f.type)}${f.required ? " · required" : ""}</td><td><span class="tag ${["VERIFIED", "DRAFT"].includes(f.status) ? "ok" : "warn"}">${esc(f.status)}</span> ${esc(f.reason || f.source || "")}</td></tr>`).join("")}</table>` : "<p>not yet prepared</p>"}
  ${d.manual_entry ? `<details><summary>Manual-entry package</summary><pre>${esc(d.manual_entry)}</pre></details>` : ""}
  <h4>Company research</h4>${d.company_research ? `<p>${esc(d.company_research.summary)}</p><ul>${d.company_research.facts.map(f => `<li><span class="tag ${f.verified ? "ok" : "bad"}">${f.verified ? "quote verified" : "unverified — not used"}</span> ${esc(f.statement)} <a href="${esc(f.source_url)}" target="_blank">source</a></li>`).join("")}</ul><p class="muted">Hypotheses (framed as such): ${esc((d.company_research.hypotheses || []).join(" · "))}</p>` : "<p>—</p>"}
  <h4>Outreach</h4>${(d.contacts || []).map(c => `<div class="card"><b>${esc(c.name)}</b> — ${esc(c.public_role)} ${c.team ? "· " + esc(c.team) : ""} <span class="tag ${c.evidence_verified ? "ok" : "bad"}">${c.evidence_verified ? "public evidence verified" : "evidence not verified — no drafts"}</span>
   <div class="row">${esc(c.relevance)} · <a href="${esc(c.evidence_url)}" target="_blank">evidence</a> ${c.profile_url ? `· <a href="${esc(c.profile_url)}" target="_blank">profile</a>` : ""}</div>
   ${(d.outreach || []).filter(o => o.contact_id === c.id).map(o => `<p><span class="tag">${esc(o.kind)}</span> ${o.char_count}/${o.char_limit} chars · ${esc(o.status)}<br>${esc(o.text)}<br>
   <span class="actions"><button onclick="navigator.clipboard.writeText(${esc(JSON.stringify(o.text))})">Copy</button><button onclick="act('outreach_sent',null,{draft_id:${o.id}})">I sent this myself</button></span></p>`).join("")}</div>`).join("") || "<p>No contacts with verifiable public evidence.</p>"}
  <h4>Quality gate</h4>${q ? `<p><span class="tag ${q.verdict === "PASS" ? "ok" : "bad"}">${q.verdict}</span> ${esc(q.reviewer)} · ${esc(q.created_at)}</p><pre>${esc(JSON.stringify(qi.issues || [], null, 1))}</pre>` : ""}
  <h4>History</h4><table>${(d.events || []).map(e => `<tr><td>${esc(e.at)}</td><td>${esc(e.to_state)}</td><td>${esc(e.actor)} ${esc(e.worker_id || "")}</td><td>${esc(e.reason || "")}</td></tr>`).join("")}</table>
  <h4>Job description</h4><pre>${esc(d.jd)}</pre>`;
  $("#drawer").classList.add("on");
}
function closeDrawer() { $("#drawer").classList.remove("on"); }

async function act(action, pid, extra = {}) { try { const r = await post({ action, posting_id: pid, ...extra }); if (r.note) alert(r.note); refresh(); } catch (e) { alert(e.message); } }
function markSubmitted(pid) {
  const c = prompt('Only record a submission YOU made on the employer site. Type exactly: I submitted it');
  if (c == null) return; const src = prompt("Confirmation source (e.g. 'confirmation page', 'email received'):", "confirmation page");
  act("mark_submitted", pid, { confirm: c, source: src || "dashboard" });
}
function refillP(pid) {
  const o = confirm("Refill keeps anything you already typed. Press OK to keep your entries, Cancel to choose overwriting.");
  if (o) return act("refill", pid);
  const c = prompt('To overwrite fields you already typed, type exactly: overwrite my entries');
  if (c != null) act("refill", pid, { confirm_overwrite: c });
}
function regen(pid) { const f = prompt("What should change?"); if (f) act("regenerate", pid, { feedback: f }); }
function rejectP(pid) { const r = prompt("Reason for rejecting (kept in history):"); if (r) act("reject", pid, { reason: r }); }

async function loadSubmitted() {
  const d = await get("/api/submitted");
  $("#n-sub").textContent = d.length;
  const ST = ["Submitted", "Submission confirmation pending", "Under review", "Recruiter contacted", "Interview requested", "Interview scheduled", "Rejected", "Offer received", "Withdrawn", "Closed"];
  $("#sub-list").innerHTML = d.length ? d.map(a => `<div class="card"><h3>${esc(a.company)} — ${esc(a.title)}</h3>
   <div class="row"><span>${esc(a.app_id)}</span><span>${C[a.country_code] || esc(a.country_code || "")}</span><span>submitted ${esc(a.submitted_at)}</span>
   <span>by ${a.confirmed_by === "candidate" ? "you (recorded in V3)" : "you (imported from v2 records)"}</span><span>source: ${esc(a.confirmation_source || "—")}</span>
   <span>follow-up ${esc(a.follow_up_at || "—")}</span></div>
   <div class="actions"><select onchange="act('app_status',null,{app_id:'${a.app_id}',status:this.value})">${ST.map(s => `<option ${s === a.status ? "selected" : ""}>${s}</option>`).join("")}</select></div>
   <table>${a.events.map(e => `<tr><td>${esc(e.at)}</td><td>${esc(e.status)}</td><td>${esc(e.source || "")}</td><td>${esc(e.detail || "")}</td></tr>`).join("")}
   ${a.emails.map(e => `<tr><td>${esc(e.received_at)}</td><td>email: ${esc(e.category)}</td><td>${esc(e.subject)}</td><td>conf ${e.confidence}</td></tr>`).join("")}</table></div>`).join("")
    : '<div class="empty">No submissions recorded.</div>';
}

async function loadUsage() {
  const u = await get("/api/usage?hours=24"), t = u.total || {}, k = n => n == null ? "—" : n >= 1e6 ? (n / 1e6).toFixed(2) + "M" : n >= 1e3 ? (n / 1e3).toFixed(1) + "k" : n;
  const tbl = (title, rows) => `<h4>${title}</h4><table><tr><th></th><th>calls</th><th>fresh in</th><th>cache read</th><th>cache create</th><th>out</th><th>$-equiv</th></tr>${rows.map(r =>
    `<tr><td>${esc(r.key)}</td><td>${r.calls}</td><td>${k(r.fresh)}</td><td>${k(r.cache_read)}</td><td>${k(r.cache_create)}</td><td>${k(r.tokens_out)}</td><td>${r.usd_equiv ?? "—"}</td></tr>`).join("")}</table>`;
  return `<div class="card"><b>Model usage, last 24 h</b> — ${t.calls || 0} calls, ${k(t.tokens_in)} input (fresh ${k(t.fresh)}, cache-read ${k(t.cache_read)}, cache-create ${k(t.cache_create)}), ${k(t.tokens_out)} output, $-equiv ${t.usd_equiv ?? 0};
   ${u.packages_passed} packages passed review${u.per_passed_package ? ` (per passed package: ${u.per_passed_package.calls} calls, $-equiv ${u.per_passed_package.usd_equiv})` : ""}.
   <div class="muted">${esc(u.note)}. Older rows have no fresh/cache split.</div>${tbl("By model", u.by_model)}${tbl("By stage", u.by_stage)}${tbl("By country", u.by_country)}</div>`;
}

async function loadAgents() {
  const d = await get("/api/agents");
  const usageHtml = await loadUsage().catch(() => "");
  $("#estop").classList.toggle("on", d.estop); $("#estop").textContent = d.estop ? "Emergency stop ON — clear" : "Emergency stop";
  $("#agent-list").innerHTML = usageHtml + (d.rate_limits || []).map(r => `<div class="card"><b>Provider limit</b> ${esc(r.provider)} until ${esc(r.limited_until)} — ${esc(r.detail || "")}</div>`).join("") +
    d.agents.map(w => `<div class="card agent"><div><b>${C[w.country]}</b><br><span class="tag ${w.status === "WORKING" ? "ok" : ["RATE_LIMITED", "PAUSED", "CRASHED"].includes(w.status) ? "warn" : ""}">${esc(w.status)}</span>
     <div class="actions"><button onclick="act('pause',null,{country:'${w.country}'})">Pause</button><button onclick="act('resume',null,{country:'${w.country}'})">Resume</button></div></div>
     <div><div class="kv"><span>heartbeat <b>${ago(w.heartbeat_age_s)}</b> ago</span><span>desired <b>${esc(w.desired || "")}</b></span><span>RSS <b>${w.rss_mb ?? "—"} MB</b></span><span>next retry <b>${esc(w.rate_limited_until || "—")}</b></span>
     ${Object.entries(w.counters || {}).map(([k, v]) => `<span>${k.replace(/_/g, " ")} <b>${v}</b></span>`).join("")}
     <span>queue <b>${esc(JSON.stringify(w.queue))}</b></span><span>model calls today <b>${w.usage_today?.n ?? 0}</b></span></div>
     <div class="row">current: ${esc(w.current_task || "—")}</div>
     ${(w.errors || []).map(e => `<div class="row" style="color:var(--bad)">${esc(e.at)} ${esc(e.kind)}: ${esc((e.message || "").slice(0, 200))}</div>`).join("")}</div></div>`).join("");
}

function refresh() {
  const t = document.querySelector("nav button.on").dataset.tab;
  loadAgents(); loadSubmitted();
  if (t === "ready") { loadReady(); loadDecisions(); }
}
refresh(); setInterval(refresh, 10000);

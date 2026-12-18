"""Owner 2026-12-16: every ready card shows its ATS status; only packages that passed ATS (or have a preferred-only gap),
print current KB wording, have no queued correction and no eligibility hold are counted as cleared."""
import json

from rai3 import server


def _pkg(tmp_path, monkeypatch, ats, bullets_printed, kb_bullets):
    art = tmp_path / "art"
    rd = art / "US" / "P1" / "v2" / "resume"
    rd.mkdir(parents=True)
    (rd / "ATS_VALIDATION.json").write_text(json.dumps(ats))
    (rd / "P1_X_AUDIT.json").write_text(json.dumps({"bullets": bullets_printed}))
    kbd = tmp_path / "kb" / "CANONICAL"
    kbd.mkdir(parents=True)
    (kbd / "bullets.jsonl").write_text("\n".join(json.dumps(b) for b in kb_bullets))
    monkeypatch.setattr(server.config, "artifacts", lambda: art)
    monkeypatch.setattr(server.config, "kb_data_dir", lambda cfg=None: tmp_path / "kb")
    server._KB_BULLETS.clear()


class _C:
    def __init__(self, queued=False):
        self.queued = queued

    def execute(self, q, a=()):
        class R:
            def __init__(s, v): s.v = v
            def fetchone(s): return (1,) if s.v else None
        return R(self.queued)


P = {"posting_id": "P1", "country_code": "US"}
KB = [{"bullet_id": "B1", "medium": "Did X (9-step smoke, not a quality result).", "short": "Did X (smoke only)."}]


def kw(missing, mandatory):
    return {"verified_in_job_description": 3, "printed": ["a"], "mandatory_verified": mandatory, "preferred_verified": [],
            "missing_verified": missing}


def test_preferred_only_gap_does_not_block(tmp_path, monkeypatch):
    _pkg(tmp_path, monkeypatch, {"ok": False, "issues": [{"problem": f"ATS: {server.KW_ISSUE}: ['SQL']"}], "keywords": kw(["SQL"], [])},
         [{"bullet_id": "B1", "text": "Did X (smoke only)."}], KB)
    a = server.ats_status(_C(), P, 2)
    assert a["status"] == "PREFERRED_GAP" and a["missing_preferred"] == ["SQL"] and not a["outdated_bullets"]
    ok, why = server.clearance({"ats": a, "eligibility": {"verdict": "UNCONFIRMED"}})
    assert ok and not why


def test_mandatory_gap_outdated_wording_queue_and_hold_block(tmp_path, monkeypatch):
    _pkg(tmp_path, monkeypatch, {"ok": False, "issues": [{"problem": f"ATS: {server.KW_ISSUE}: ['Debugging']"}],
                                 "keywords": kw(["Debugging"], ["Debugging"])},
         [{"bullet_id": "B1", "text": "Fixed X."}], KB)                       # condition dropped -> outdated
    a = server.ats_status(_C(queued=True), P, 2)
    assert a["status"] == "MANDATORY_GAP" and a["outdated_bullets"] == ["B1"] and a["correction_queued"]
    ok, why = server.clearance({"ats": a, "eligibility": {"verdict": "REVIEW"}})
    assert not ok and len(why) == 4


def test_missing_report_or_review_is_pending(tmp_path, monkeypatch):
    _pkg(tmp_path, monkeypatch, {"ok": True, "issues": [], "keywords": kw([], [])}, [], KB)
    assert server.ats_status(_C(), P, None)["status"] == "PENDING"
    assert server.ats_status(_C(), P, 7)["status"] == "PENDING"            # no report for that version
    assert server.ats_status(_C(), P, 2)["status"] == "PASS"

"""Test fixtures. Every test runs against a temporary RAI3_HOME and its own database file; your real data folder is never
touched. The fictional example knowledge base (examples/kb_source) is built once per session with the hashing embedding
provider (no download) and served by one KB service on a test port."""
import json
import os
import subprocess
import sys
import time
import uuid

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT)
KB_PORT = os.environ.get("RAI3_TEST_KB_PORT", "8778")


@pytest.fixture(scope="session")
def home(tmp_path_factory):
    h = tmp_path_factory.mktemp("rai3home")
    os.environ.update(RAI3_HOME=str(h), RAI3_KB_PORT=KB_PORT, RAI3_OFFLINE="1")
    os.environ.pop("RAI3_DB", None)
    (h / "config.json").write_text(json.dumps({"kb_embedding_provider": "hashing"}))
    from rai3 import cli, config
    config.ensure_dirs()
    cli.kb_build(None, force=True, provider="hashing")                     # the fictional example KB
    return h


@pytest.fixture(scope="session")
def kb(home):
    from rai3 import kb_client
    p = subprocess.Popen([sys.executable, "-m", "rai3.kb_service"], cwd=ROOT, stdout=open(home / "kb.log", "w"),
                         stderr=subprocess.STDOUT, env={**os.environ})
    for _ in range(120):
        try:
            kb_client.health()
            break
        except Exception:
            time.sleep(0.5)
    else:
        p.kill()
        pytest.fail("KB service did not start: " + (home / "kb.log").read_text()[-800:])
    yield kb_client
    p.terminate()


@pytest.fixture
def con(home, tmp_path):
    os.environ["RAI3_DB"] = str(tmp_path / "t.db")
    from rai3 import db
    c = db.init()
    yield c
    c.close()
    os.environ.pop("RAI3_DB", None)


@pytest.fixture
def sim(home):
    from rai3 import sim_ats
    s = sim_ats.SimATS().start()
    (home / "boards_extra.json").write_text(json.dumps({"boards": [s.board()]}))
    yield s
    s.stop()
    (home / "boards_extra.json").unlink(missing_ok=True)

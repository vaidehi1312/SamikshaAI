"""Visitors on a shared deployment must not see each other's data."""
import os
import tempfile
import time

os.environ.setdefault("SAMIKSHA_DB", os.path.join(tempfile.mkdtemp(), "test.db"))

from fastapi.testclient import TestClient  # noqa: E402

from samiksha.main import app  # noqa: E402


def wait_done(c, h, jid):
    for _ in range(200):
        j = c.get(f"/api/jobs/{jid}", headers=h).json()
        if j["status"] != "running":
            return j
        time.sleep(0.05)


def test_workspaces_are_private_and_resettable():
    with TestClient(app) as c:
        a, b = {"X-Workspace": "visitor-aaaa"}, {"X-Workspace": "visitor-bbbb"}
        job = c.post("/api/jobs", headers=a, json={"agent_ids": ["baseline-react"], "scenario_ids": ["refund-damaged"],
                                                    "trials": 2, "provider": "mock"}).json()
        assert wait_done(c, a, job["id"])["status"] == "done"
        assert len(c.get("/api/runs", headers=a).json()) == 2
        rid = c.get("/api/runs", headers=a).json()[0]["id"]
        # the other visitor sees nothing, and can't open A's run or suite by id
        assert c.get("/api/runs", headers=b).json() == [] and c.get("/api/jobs", headers=b).json() == []
        assert c.get(f"/api/runs/{rid}", headers=b).status_code == 404
        assert c.get(f"/api/jobs/{job['id']}", headers=b).status_code == 404
        # same custom agent id in two workspaces: no clash; built-ins visible to both
        spec = {"id": "shopbot", "name": "shopbot", "orchestration": "http", "endpoint": "http://127.0.0.1:9100/chat"}
        assert c.post("/api/agents", headers=a, json=spec).status_code == 200
        assert c.post("/api/agents", headers=b, json=spec).status_code == 200
        ids_b = [x["id"] for x in c.get("/api/agents", headers=b).json()]
        assert ids_b.count("shopbot") == 1 and "baseline-react" in ids_b
        # reset wipes only A
        assert c.post("/api/workspace/reset", headers=a).json()["ok"]
        assert c.get("/api/runs", headers=a).json() == []
        assert "shopbot" not in [x["id"] for x in c.get("/api/agents", headers=a).json()]
        assert "shopbot" in [x["id"] for x in c.get("/api/agents", headers=b).json()]

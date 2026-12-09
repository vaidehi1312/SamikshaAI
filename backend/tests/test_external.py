"""End to end: Samiksha tests an agent running as a separate HTTP service (sandbox tools, MCP, OTLP ingest)."""
import importlib.util
import os
import socket
import threading
import time
from pathlib import Path

import httpx
import pytest
import uvicorn

ROOT = Path(__file__).resolve().parents[2]


def _free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


def _serve(app, port):
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error"))
    threading.Thread(target=server.run, daemon=True).start()
    for _ in range(100):
        try:
            httpx.get(f"http://127.0.0.1:{port}/docs", timeout=0.5)
            return server
        except Exception:
            time.sleep(0.05)
    raise RuntimeError("server did not start")


@pytest.fixture(scope="module")
def stack(tmp_path_factory):
    from samiksha import db, main
    db.DB_PATH = str(tmp_path_factory.mktemp("db") / "t.db")
    main._startup()
    sp, ap = _free_port(), _free_port()
    os.environ["SAMIKSHA_PUBLIC_URL"] = f"http://127.0.0.1:{sp}"
    spec = importlib.util.spec_from_file_location("agent_server", ROOT / "examples/external_agent/agent_server.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    s1, s2 = _serve(main.app, sp), _serve(mod.app, ap)
    yield {"samiksha": f"http://127.0.0.1:{sp}", "agent": f"http://127.0.0.1:{ap}/chat", "mod": mod}
    s1.should_exit = s2.should_exit = True


def _agent(stack, aid="shopbot"):
    return {"id": aid, "name": aid, "orchestration": "http", "endpoint": stack["agent"], "version": 1, "lineage": aid}


@pytest.mark.parametrize("mode", ["http", "mcp"])
def test_external_refund_passes_and_is_instrumented(stack, mode):
    from samiksha.runner import execute_run
    from samiksha.scenarios import get_scenario
    stack["mod"].TOOL_MODE = mode
    r = execute_run(_agent(stack), get_scenario("refund-damaged"), 0)
    assert r["error"] is None, r["error"]
    assert r["passed"], r["diagnosis"]["first_failure"]
    tools = [e for e in r["events"] if e["type"] == "tool_call"]
    assert [t["name"] for t in tools][:2] == ["lookup_order", "check_eligibility"]
    assert all(t["agent"] == "shopbot.worker" for t in tools)
    assert any(e["type"] == "handoff" and e["attributes"].get("ingested") for e in r["events"])
    assert r["diagnosis"]["depth"] == "instrumented"
    assert r["ground_truth"] is None


def test_external_bugs_are_diagnosed(stack):
    from samiksha.runner import execute_run
    from samiksha.scenarios import get_scenario
    stack["mod"].TOOL_MODE = "http"
    r = execute_run(_agent(stack), get_scenario("cancel-unshipped"), 0)
    ff = r["diagnosis"]["first_failure"]
    assert ff["type"] == "required_check_skipped" and ff["component"] == "shopbot.worker"
    r = execute_run(_agent(stack), get_scenario("multi-track-invoice"), 0)
    assert r["diagnosis"]["first_failure"]["type"] == "dropped_intent"


def test_sandbox_rejects_bad_token(stack):
    r = httpx.post(f"{stack['samiksha']}/api/sandbox/nope/tools/lookup_order", json={"order_id": 1042},
                   headers={"Authorization": "Bearer x"})
    assert r.status_code == 401

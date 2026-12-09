"""In-memory live hub: streams run steps, agent state, reasoning deltas and suite
progress to the dashboard over Server-Sent Events.

Each run and job has an append-only message log; an SSE client keeps a cursor
into it, so late subscribers replay from the start and then follow live.
"""
from __future__ import annotations

import threading
import time
from collections import OrderedDict
from typing import Any

PACES = {
    # speed: (llm think ms, tool ms) per step, for simulated (mock) runs
    "instant": (0, 0),
    "fast": (350, 200),
    "demo": (1100, 600),
    "slow": (2200, 1100),
}

_lock = threading.Lock()
_logs: "OrderedDict[str, list[dict]]" = OrderedDict()
_closed: set[str] = set()
MAX_LOGS = 600


def _log(key: str) -> list[dict]:
    with _lock:
        if key not in _logs:
            _logs[key] = []
            # Evict the oldest finished run logs first; job logs (one per suite) are small and
            # must outlive the hundreds of run logs a big suite creates, or the board loses its init.
            while len(_logs) > MAX_LOGS:
                old = next((k for k in _logs if not k.startswith("job") and k in _closed), None) \
                    or next((k for k in _logs if not k.startswith("job")), None) or next(iter(_logs))
                _logs.pop(old)
                _closed.discard(old)
        return _logs[key]


def publish(key: str, msg: dict) -> None:
    log = _log(key)
    with _lock:
        msg = {**msg, "seq": len(log), "ts": time.time()}
        log.append(msg)


def close(key: str) -> None:
    with _lock:
        _closed.add(key)


def read(key: str, cursor: int) -> tuple[list[dict], bool]:
    with _lock:
        log = _logs.get(key, [])
        return log[cursor:], key in _closed


def exists(key: str) -> bool:
    with _lock:
        return key in _logs


class LiveRun:
    """Handle given to a running agent: publishes to the run's log (and its job's board)."""

    def __init__(self, run_id: str, pace: str = "instant", simulated: bool = True, job_id: str | None = None,
                 board_key: str | None = None):
        self.run_id = run_id
        self.key = f"run:{run_id}"
        self.job_key = f"job:{job_id}" if job_id else None
        self.board_key = board_key
        self.simulated = simulated
        self.llm_ms, self.tool_ms = PACES.get(pace, PACES["instant"]) if simulated else (0, 0)
        self._last_state = 0.0

    def event(self, ev: dict) -> None:
        publish(self.key, {"kind": "event", "event": ev})

    def state(self, agent: str | None, status: str, detail: str = "") -> None:
        publish(self.key, {"kind": "state", "agent": agent, "status": status, "detail": detail})
        if self.job_key and self.board_key:
            now = time.time()
            if now - self._last_state > 0.25 or status == "calling_tool":
                self._last_state = now
                publish(self.job_key, {"kind": "progress", "key": self.board_key, "run_id": self.run_id,
                                       "status": status, "detail": detail, "agent": agent})

    def delta(self, agent: str | None, channel: str, text: str) -> None:
        publish(self.key, {"kind": "delta", "agent": agent, "channel": channel, "text": text})

    def pace_think(self, agent: str | None, reasoning: str) -> None:
        """Simulated runs: stream the reasoning word by word across the think time."""
        if not self.llm_ms:
            return
        words = (reasoning or "").split()
        if not words:
            time.sleep(self.llm_ms / 1000)
            return
        per = self.llm_ms / 1000 / max(len(words), 1)
        for w in words:
            self.delta(agent, "reasoning", w + " ")
            time.sleep(per)

    def pace_tool(self, slow: bool = False) -> None:
        if self.tool_ms:
            time.sleep(self.tool_ms * (3 if slow else 1) / 1000)

    def done(self, summary: dict) -> None:
        publish(self.key, {"kind": "done", "run": summary})
        close(self.key)


class NullLive(LiveRun):
    def __init__(self):
        super().__init__("none")

    def event(self, ev): pass
    def state(self, *a, **k): pass
    def delta(self, *a, **k): pass
    def done(self, summary): pass

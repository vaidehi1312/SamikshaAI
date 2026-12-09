"""Unified, OpenTelemetry-shaped event schema.

Every agent, whatever its orchestration, produces the same tree of spans:
run -> agent turns / handoffs / llm calls / tool calls / messages. Parent IDs
let the dashboard rebuild the execution tree, and the evaluator replays the
flat ordered list.
"""
from __future__ import annotations

import itertools
import time
import uuid
from contextlib import contextmanager
from dataclasses import asdict, dataclass, field
from typing import Any

EVENT_TYPES = {
    "run", "user_message", "agent_message", "llm_call", "tool_call",
    "handoff", "plan", "agent_span", "fault", "intervention", "final_response",
}


@dataclass
class Event:
    run_id: str
    event_id: str
    parent_id: str | None
    seq: int
    type: str
    name: str
    agent: str | None = None
    attributes: dict[str, Any] = field(default_factory=dict)
    status: str = "ok"            # ok | error
    start_ts: float = 0.0
    end_ts: float = 0.0
    state_diff: list[dict] | None = None

    def to_dict(self) -> dict:
        d = asdict(self)
        d["duration_ms"] = round((self.end_ts - self.start_ts) * 1000, 2)
        return d


class Tracer:
    def __init__(self, run_id: str, listener=None):
        self.run_id = run_id
        self.listener = listener  # called with each completed event (live streaming)
        self.events: list[Event] = []
        self._seq = itertools.count()
        self._stack: list[str] = []
        self.root_id = self.start("run", "run").event_id

    def start(self, type_: str, name: str, agent: str | None = None, **attrs: Any) -> Event:
        ev = Event(run_id=self.run_id, event_id=uuid.uuid4().hex[:12],
                   parent_id=self._stack[-1] if self._stack else None, seq=next(self._seq),
                   type=type_, name=name, agent=agent, attributes=attrs, start_ts=time.time())
        ev.end_ts = ev.start_ts
        self.events.append(ev)
        return ev

    def emit(self, type_: str, name: str, agent: str | None = None, status: str = "ok", **attrs: Any) -> Event:
        ev = self.start(type_, name, agent, **attrs)
        ev.status = status
        self._notify(ev)
        return ev

    def _notify(self, ev: Event) -> None:
        if self.listener:
            try:
                self.listener(ev.to_dict())
            except Exception:  # noqa: BLE001 - streaming must never break a run
                pass

    @contextmanager
    def span(self, type_: str, name: str, agent: str | None = None, **attrs: Any):
        ev = self.start(type_, name, agent, **attrs)
        self._stack.append(ev.event_id)
        try:
            yield ev
        finally:
            self._stack.pop()
            ev.end_ts = time.time()
            self._notify(ev)

    def finish(self) -> None:
        self.events[0].end_ts = time.time()

    def to_list(self) -> list[dict]:
        return [e.to_dict() for e in self.events]

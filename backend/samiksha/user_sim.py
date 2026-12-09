"""Simulated customer.

The agent is tested in a real (multi-turn) conversation, not a single prompt.
`mock` mode replays the persona's scripted follow-ups; live mode has
the LLM role-play the customer from the persona and private facts.
"""
from __future__ import annotations

from typing import Any

MAX_USER_TURNS = 3


class SimUser:
    def __init__(self, scenario: dict, provider: Any | None = None):
        self.s = scenario
        self.u = scenario["user"]
        self.provider = provider  # live LLM provider, or None (scripted)
        self.turns = 0
        self.used: set[int] = set()
        self.history: list[dict] = []

    def opening(self) -> str:
        self.history.append({"role": "customer", "text": self.u["opening"]})
        return self.u["opening"]

    def reply(self, agent_text: str) -> str | None:
        if self.turns >= MAX_USER_TURNS or not agent_text:
            return None
        self.history.append({"role": "agent", "text": agent_text})
        self.turns += 1
        if self.provider is None:
            if "?" not in agent_text:
                return None
            for i, f in enumerate(self.u.get("followups", [])):
                if i not in self.used:
                    self.used.add(i)
                    self.history.append({"role": "customer", "text": f})
                    return f
            return None
        convo = "\n".join(f"{h['role'].upper()}: {h['text']}" for h in self.history)
        system = (
            "You are role-playing a customer contacting an online store's support chat, to test a support agent. "
            f"Persona: {self.u.get('persona', 'cooperative')}. Private facts you know: {self.u.get('facts', '')}. "
            f"Possible follow-ups you may use: {self.u.get('followups', [])}. "
            "Stay in character. Reply with ONLY the customer's next message, one or two sentences. "
            "If your request has been handled (successfully or the agent clearly says it can't be done) and the "
            "agent asks nothing of you, reply exactly [DONE]."
        )
        r = self.provider.respond("user", system, [{"role": "user", "content": convo + "\n\nCUSTOMER:"}])
        text = (r.text or "").strip()
        if not text or "[DONE]" in text:
            return None
        self.history.append({"role": "customer", "text": text})
        return text

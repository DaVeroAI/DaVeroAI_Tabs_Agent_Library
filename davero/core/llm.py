"""Thin wrapper over the Claude API.

Rules and arithmetic stay deterministic in the agents. Claude is used for the judgment-heavy
steps: reading documents, explaining exceptions and drafting text. Structured output uses tool
use with a forced tool choice, so the agent always gets JSON that matches a schema.

Offline mode (no ANTHROPIC_API_KEY, or DAVERO_OFFLINE=1) runs every call through the agent's
deterministic fallback. The sandbox and the replay tests run offline by default.
"""
from __future__ import annotations

import json
import os


class LLM:
    def __init__(self, model: str | None = None, offline: bool | None = None):
        if offline is None:
            offline = os.getenv("DAVERO_OFFLINE") == "1" or not os.getenv("ANTHROPIC_API_KEY")
        self.offline = offline
        # Set DAVERO_MODEL to the Claude model your account uses.
        self.model = model or os.getenv("DAVERO_MODEL", "claude-sonnet-4-5")
        self.client = None
        self.calls: list[dict] = []
        if not self.offline:
            try:
                import anthropic  # type: ignore
                self.client = anthropic.Anthropic()
            except ImportError:
                self.offline = True

    @property
    def mode(self) -> str:
        return "rules only (offline)" if self.offline else f"Claude ({self.model})"

    SYSTEM = (
        "You are a finance operations agent working for a company's accounting team. "
        "Be precise, never invent figures, and say when information is missing. "
        "Your output is reviewed by an accountant before anything is posted."
    )

    def extract(self, instruction: str, document: str, schema: dict, fallback, tool_name: str = "record"):
        """Return a dict matching `schema`, read from `document`."""
        if self.offline:
            self.calls.append({"type": "extract", "mode": "fallback", "tool": tool_name})
            return fallback()
        resp = self.client.messages.create(
            model=self.model,
            max_tokens=2000,
            system=self.SYSTEM,
            tools=[{"name": tool_name, "description": instruction, "input_schema": schema}],
            tool_choice={"type": "tool", "name": tool_name},
            messages=[{"role": "user", "content": f"{instruction}\n\n<document>\n{document}\n</document>"}],
        )
        for block in resp.content:
            if getattr(block, "type", "") == "tool_use":
                self.calls.append({"type": "extract", "mode": "claude", "tool": tool_name})
                return dict(block.input)
        self.calls.append({"type": "extract", "mode": "fallback-after-empty", "tool": tool_name})
        return fallback()

    def write(self, instruction: str, context: dict | str, fallback) -> str:
        """Return drafted text (emails, memos, commentary)."""
        if self.offline:
            self.calls.append({"type": "write", "mode": "fallback"})
            return fallback()
        ctx = context if isinstance(context, str) else json.dumps(context, indent=2, default=str)
        resp = self.client.messages.create(
            model=self.model,
            max_tokens=1500,
            system=self.SYSTEM,
            messages=[{"role": "user", "content": f"{instruction}\n\n<context>\n{ctx}\n</context>"}],
        )
        text = "".join(getattr(b, "text", "") for b in resp.content).strip()
        self.calls.append({"type": "write", "mode": "claude"})
        return text or fallback()

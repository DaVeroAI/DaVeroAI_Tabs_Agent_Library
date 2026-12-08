"""Agent card and base agent class."""
from __future__ import annotations

import uuid
from dataclasses import asdict, dataclass, field

from .control import TIER_NAMES, Finding, Proposal, RunResult


@dataclass
class AgentCard:
    id: int
    name: str
    family: str
    purpose: str
    trigger: str
    reads: str
    writes: str
    steps: list
    approver: str
    default_tier: int
    exceptions: list
    evidence: str
    kpis: list
    builds_on: str
    discovery_questions: list
    auto_actions: set = field(default_factory=set)   # actions allowed without approval at tier 2
    version: str = "0.1.0"

    def to_markdown(self) -> str:
        steps = "<br>".join(f"{i}) {s}" for i, s in enumerate(self.steps, 1))
        rows = [
            ("Purpose", self.purpose),
            ("Trigger", self.trigger),
            ("Reads from", self.reads),
            ("Writes to", self.writes),
            ("Steps", steps),
            ("Human checkpoint", f"{self.approver} · default tier {self.default_tier} ({TIER_NAMES[self.default_tier]})"),
            ("Exceptions", "; ".join(self.exceptions)),
            ("Outputs and evidence", self.evidence),
            ("KPIs", "; ".join(self.kpis)),
            ("Builds on", self.builds_on),
            ("Discovery questions", " ".join(self.discovery_questions)),
            ("Version", self.version),
        ]
        out = [f"# Agent {self.id} · {self.name}", "", f"Family: {self.family}", "", "| Field | Detail |", "| --- | --- |"]
        out += [f"| {k} | {v} |" for k, v in rows]
        return "\n".join(out) + "\n"

    def to_dict(self) -> dict:
        d = asdict(self)
        d["auto_actions"] = sorted(self.auto_actions)
        return d


class Agent:
    card: AgentCard

    def __init__(self, ctx):
        self.ctx = ctx
        self.cfg = ctx.config.get("agents", {}).get(str(self.card.id), {})
        self.proposals: list[Proposal] = []
        self.findings: list[Finding] = []
        self.report: dict = {}
        self.run_id = ""

    # adapters, for readability inside agents
    @property
    def crm(self):
        return self.ctx.adapters["crm"]

    @property
    def billing(self):
        """Tabs: customers, contracts, billing terms, commitments, invoices, payments, revenue."""
        return self.ctx.adapters["billing"]

    @property
    def usage(self):
        """The client's own product usage data (warehouse table, event stream or file drop)."""
        return self.ctx.adapters["usage"]

    @property
    def portals(self):
        """Customer AP portals (Coupa, Ariba, Tungsten...)."""
        return self.ctx.adapters["portals"]

    @property
    def comms(self):
        return self.ctx.adapters["comms"]

    @property
    def llm(self):
        return self.ctx.llm

    @property
    def as_of(self) -> str:
        return self.ctx.config["as_of"]

    @property
    def period(self) -> str:
        return self.ctx.config["period"]

    def setting(self, key, default=None):
        return self.cfg.get(key, self.ctx.config.get("policy", {}).get(key, default))

    # ---- building blocks -------------------------------------------------
    def propose(self, target, action, payload, reason, confidence=1.0, amount=0.0, ref="", second=False) -> Proposal:
        p = Proposal(agent_id=self.card.id, action=action, target=target, payload=payload, reason=reason,
                     confidence=round(confidence, 3), amount=round(float(amount), 2), ref=ref,
                     requires_second_approver=second, run_id=self.run_id)
        self.proposals.append(p)
        return p

    def flag(self, code, message, ref="", severity="review") -> Finding:
        f = Finding(code=code, message=message, ref=ref, severity=severity)
        self.findings.append(f)
        return f

    # ---- lifecycle ---------------------------------------------------------
    def execute(self) -> None:  # implemented by each agent
        raise NotImplementedError

    def run(self) -> RunResult:
        control = self.ctx.control
        tier = control.tier_for(self.card)
        self.run_id = f"{self.card.id:02d}-" + uuid.uuid4().hex[:6]
        if control.paused(self.card):
            control.audit("paused", agent=self.card.id, run_id=self.run_id)
            return RunResult(self.card.id, self.card.name, self.run_id, tier, [], [], {"status": "paused by kill switch"}, self.llm.mode)
        control.audit("run_start", agent=self.card.id, run_id=self.run_id, version=self.card.version)
        self.execute()
        for p in self.proposals:
            control.route(self, p)
        for f in self.findings:
            control.audit("exception", agent=self.card.id, run_id=self.run_id, finding=f.to_dict())
        control.audit("run_end", agent=self.card.id, run_id=self.run_id,
                      proposals=len(self.proposals), exceptions=len(self.findings), report=self.report)
        return RunResult(self.card.id, self.card.name, self.run_id, tier, self.proposals, self.findings, self.report, self.llm.mode)

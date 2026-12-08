"""Control plane: autonomy tiers, approvals, segregation of duties, kill switch and audit log.

Every proposal an agent makes passes through ControlPlane.route(). The agent never writes to a
platform directly; the control plane decides whether a write is applied, queued for a person,
or only reported.

Tiers
  0  read      - report only, nothing is written
  1  draft     - every write waits for a named approver
  2  act       - writes inside configured limits are applied, the rest are queued
  3  never     - always queued, whatever the history (payments, bank changes, revenue judgment)
"""
from __future__ import annotations

import datetime as _dt
import uuid
from dataclasses import asdict, dataclass, field

TIER_NAMES = {0: "read", 1: "draft", 2: "act within limits", 3: "never autonomous"}

# Internal notifications (close digests, nudges to staff) are allowed at any tier.
INTERNAL_ACTIONS = {"notify"}


def now() -> str:
    return _dt.datetime.now(_dt.timezone.utc).isoformat(timespec="seconds")


@dataclass
class Proposal:
    agent_id: int
    action: str            # method name on the target adapter
    target: str            # adapter key: crm, billing, ledger, bank, p2p, comms, reporting
    payload: dict
    reason: str
    confidence: float = 1.0
    amount: float = 0.0
    ref: str = ""
    requires_second_approver: bool = False
    id: str = field(default_factory=lambda: "P-" + uuid.uuid4().hex[:8])
    status: str = "proposed"
    approvals: list = field(default_factory=list)
    run_id: str = ""

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict) -> "Proposal":
        return cls(**d)


@dataclass
class Finding:
    code: str
    message: str
    ref: str = ""
    severity: str = "review"   # info | review | block

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class RunResult:
    agent_id: int
    agent_name: str
    run_id: str
    tier: int
    proposals: list
    findings: list
    report: dict
    llm_mode: str

    def summary(self) -> str:
        counts: dict = {}
        for p in self.proposals:
            counts[p.status] = counts.get(p.status, 0) + 1
        status = ", ".join(f"{k}: {v}" for k, v in sorted(counts.items())) or "no proposals"
        lines = [
            f"Agent {self.agent_id} · {self.agent_name}  (tier {self.tier} {TIER_NAMES[self.tier]}, run {self.run_id}, AI: {self.llm_mode})",
            f"  Proposals: {len(self.proposals)} ({status})",
            f"  Exceptions: {len(self.findings)}",
        ]
        for f in self.findings:
            lines.append(f"    - [{f.severity}] {f.code}: {f.message}" + (f" ({f.ref})" if f.ref else ""))
        for p in self.proposals:
            lines.append(f"    > {p.id} {p.status:<16} {p.target}.{p.action} {p.ref} {('$' + format(p.amount, ',.2f')) if p.amount else ''}  {p.reason}")
        for k, v in self.report.items():
            if isinstance(v, (str, int, float)):
                lines.append(f"  {k}: {v}")
        return "\n".join(lines)


class ControlPlane:
    def __init__(self, config: dict, state):
        self.config = config
        self.state = state  # SandboxState: holds queue, audit and the adapters' store

    # ---- configuration -------------------------------------------------
    def agent_cfg(self, agent_id: int) -> dict:
        return self.config.get("agents", {}).get(str(agent_id), {})

    def tier_for(self, card) -> int:
        return int(self.agent_cfg(card.id).get("tier", card.default_tier))

    def paused(self, card) -> bool:
        return bool(self.config.get("kill_switch_all") or self.agent_cfg(card.id).get("paused"))

    # ---- audit -----------------------------------------------------------
    def audit(self, event: str, **data) -> None:
        self.state.audit.append({"ts": now(), "event": event, **data})

    # ---- routing -----------------------------------------------------------
    def route(self, agent, p: Proposal) -> Proposal:
        card = agent.card
        tier = self.tier_for(card)
        cfg = self.agent_cfg(card.id)
        if p.action in INTERNAL_ACTIONS:
            self._apply(agent.ctx, p)
            p.status = "sent"
        elif tier == 0:
            p.status = "reported"
        elif tier == 3 or p.requires_second_approver:
            p.status = "queued"
        elif tier == 1:
            p.status = "queued"
        else:  # tier 2
            max_amount = float(cfg.get("max_amount", 0))
            min_conf = float(cfg.get("min_confidence", 0.95))
            if p.action in card.auto_actions and p.amount <= max_amount and p.confidence >= min_conf:
                self._apply(agent.ctx, p)
                p.status = "auto_applied"
                p.approvals.append({"by": f"agent-{card.id} (tier 2 limits)", "ts": now()})
            else:
                p.status = "queued"
        if p.status == "queued":
            self.state.queue.append(p.to_dict())
        self.audit("proposal", agent=card.id, run_id=p.run_id, proposal=p.to_dict())
        return p

    # ---- human decisions ---------------------------------------------------
    def _find(self, pid: str) -> dict:
        for item in self.state.queue:
            if item["id"] == pid:
                return item
        raise KeyError(f"No queued proposal {pid}")

    def approve(self, pid: str, approver: str, ctx) -> Proposal:
        if not approver or approver.startswith("agent"):
            raise PermissionError("Approvals must come from a named person, never an agent")
        item = self._find(pid)
        p = Proposal.from_dict(item)
        if any(a["by"] == approver for a in p.approvals):
            raise PermissionError("Segregation of duties: the same person cannot approve twice")
        allowed = self.agent_cfg(p.agent_id).get("approvers")
        if allowed and approver not in allowed:
            raise PermissionError(f"{approver} is not an approver for agent {p.agent_id}: {allowed}")
        p.approvals.append({"by": approver, "ts": now()})
        if p.requires_second_approver and len(p.approvals) < 2:
            p.status = "awaiting_second_approval"
            item.update(p.to_dict())
            self.audit("first_approval", proposal_id=pid, by=approver)
            return p
        self._apply(ctx, p)
        p.status = "approved_applied"
        self.state.queue.remove(item)
        self.state.decided.append(p.to_dict())
        self.audit("approved", proposal_id=pid, by=approver)
        return p

    def reject(self, pid: str, approver: str, note: str = "") -> Proposal:
        item = self._find(pid)
        p = Proposal.from_dict(item)
        p.status = "rejected"
        p.approvals.append({"by": approver, "ts": now(), "note": note})
        self.state.queue.remove(item)
        self.state.decided.append(p.to_dict())
        self.audit("rejected", proposal_id=pid, by=approver, note=note)
        return p

    @staticmethod
    def _apply(ctx, p: Proposal) -> None:
        adapter = ctx.adapters[p.target]
        getattr(adapter, p.action)(**p.payload)

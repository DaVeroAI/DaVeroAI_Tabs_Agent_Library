"""Command line for the sandbox.

  python -m davero list                       list the five agents and their tiers
  python -m davero run 4                      run one agent (or: run all)
  python -m davero queue                      show proposals waiting for a person
  python -m davero approve P-1a2b3c4d --as billing.lead
  python -m davero reject  P-1a2b3c4d --as ar.specialist --note "wrong invoice"
  python -m davero cards                      write agent cards (Markdown + JSON) to cards/
  python -m davero audit                      export the audit log to outputs/audit_log.jsonl
  python -m davero reset                      start the sandbox again from sample data

Options: --config path/to/client.json   --state path/to/state.json
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from .agents import AGENTS
from .core.context import ROOT, Context, SandboxState, load_config
from .core.control import TIER_NAMES


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="davero", description="DaveroAI Tabs agent library sandbox")
    ap.add_argument("command", choices=["list", "run", "queue", "approve", "reject", "cards", "audit", "reset"])
    ap.add_argument("target", nargs="?", help="agent number, 'all', or a proposal id")
    ap.add_argument("--as", dest="person", help="approver name")
    ap.add_argument("--note", default="")
    ap.add_argument("--config", default=str(ROOT / "config" / "demo_client.json"))
    ap.add_argument("--state", default=str(ROOT / ".sandbox" / "state.json"))
    a = ap.parse_args(argv)

    config = load_config(Path(a.config))
    state_path = Path(a.state)
    if a.command == "reset":
        state_path.unlink(missing_ok=True)
        print("Sandbox reset to sample data.")
        return 0
    state = SandboxState.load(state_path)
    ctx = Context(config, state)

    if a.command == "list":
        print(f"{config['client']} · AI mode: {ctx.llm.mode}\n")
        for i, cls in AGENTS.items():
            c = cls.card
            tier = ctx.control.tier_for(c)
            print(f"{i:>2}  {c.name:<34} {c.family:<17} tier {tier} ({TIER_NAMES[tier]})")
    elif a.command == "run":
        ids = list(AGENTS) if a.target in (None, "all") else [int(x) for x in a.target.split(",")]
        for i in ids:
            print(AGENTS[i](ctx).run().summary(), end="\n\n")
    elif a.command == "queue":
        if not state.queue:
            print("Nothing waiting for approval.")
        for q in state.queue:
            who = ctx.control.agent_cfg(q["agent_id"]).get("approvers", [])
            print(f"{q['id']}  agent {q['agent_id']:>2}  {q['status']:<25} {q['target']}.{q['action']:<24} "
                  f"{q['ref']:<18} {('$' + format(q['amount'], ',.2f')) if q['amount'] else '':>14}  approvers: {', '.join(who)}\n"
                  f"            {q['reason']}")
    elif a.command in ("approve", "reject"):
        if not (a.target and a.person):
            print("Give a proposal id and --as <approver>", file=sys.stderr)
            return 2
        try:
            p = ctx.control.approve(a.target, a.person, ctx) if a.command == "approve" else ctx.control.reject(a.target, a.person, a.note)
        except (PermissionError, KeyError) as e:
            print(f"Refused: {e}", file=sys.stderr)
            return 1
        print(f"{p.id}: {p.status}")
    elif a.command == "cards":
        out = ROOT / "cards"
        out.mkdir(exist_ok=True)
        for i, cls in AGENTS.items():
            stem = f"{i:02d}_{cls.card.name.lower().replace(' ', '_').replace('-', '_')}"
            (out / f"{stem}.md").write_text(cls.card.to_markdown())
            (out / f"{stem}.json").write_text(json.dumps(cls.card.to_dict(), indent=2))
        print(f"Wrote {len(AGENTS)} agent cards to {out}")
    elif a.command == "audit":
        path = ctx.output_dir / "audit_log.jsonl"
        state.export_audit(path)
        print(f"{len(state.audit)} audit events written to {path}")

    state.save(state_path)
    return 0


if __name__ == "__main__":
    sys.exit(main())

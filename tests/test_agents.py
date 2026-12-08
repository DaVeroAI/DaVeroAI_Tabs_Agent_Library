"""Replay tests: every agent runs on the sample data and must catch the edge cases planted in it.

When an agent is configured for a client, copy these tests and replace the sample data with anonymised
history from that client (past contracts, usage feeds, invoice runs, payments...). A new agent version is
released only when its replay tests pass.
"""
import pytest

from davero.agents import AGENTS
from davero.core.context import ROOT, Context, SandboxState, load_config
from davero.core.llm import LLM


@pytest.fixture
def ctx(tmp_path):
    cfg = load_config(ROOT / "config" / "demo_client.json")
    cfg["output_dir"] = str(tmp_path)
    return Context(cfg, SandboxState.fresh(), LLM(offline=True))


def run(ctx, n):
    return AGENTS[n](ctx).run()


def codes(result):
    return sorted(f.code for f in result.findings)


def by_ref(result):
    return {p.ref: p for p in result.proposals}


def test_registry_has_5_agents_with_complete_cards():
    assert sorted(AGENTS) == [1, 2, 3, 4, 5]
    for cls in AGENTS.values():
        c = cls.card
        assert c.purpose and c.trigger and c.steps and c.exceptions and c.kpis and c.discovery_questions
        assert c.default_tier in (0, 1, 2, 3)


def test_01_reporting_pack(ctx, tmp_path):
    r = run(ctx, 1)
    assert codes(r) == ["ar_over_90", "renewals_due", "stale_draft_invoice"]
    assert r.report["ARR"] == 70450 * 12
    assert r.report["NRR %"] == 95.3
    pack = (tmp_path / "board_pack_2026-11.md").read_text()
    for line in ("| New | $3,000 |", "| Expansion | $1,500 |", "| Contraction | -$2,300 |", "| Churn | -$2,500 |", "| End | $70,450 |"):
        assert line in pack
    assert "Services revenue | $2,500" in pack          # implementation fees are not ARR
    assert r.proposals[0].status == "queued" and r.proposals[0].action == "publish_pack"


def test_02_commitments(ctx):
    r = run(ctx, 2)
    assert codes(r) == ["projected_overage", "projected_overage", "projected_shortfall", "renewal_due", "renewal_due",
                        "strategic_account", "tabs_true_up"]
    ups = {p.payload["commitment_id"]: p for p in r.proposals if p.action == "create_true_up_draft"}
    assert set(ups) == {"cm_02", "cm_06"}                   # cm_04 trues up in Tabs, cm_03 is under-consuming
    assert round(ups["cm_02"].amount) == 8952 and not ups["cm_02"].requires_second_approver
    assert ups["cm_06"].requires_second_approver            # over the 10,000 limit
    assert all(p.status == "queued" for p in ups.values())
    assert {p.ref for p in r.proposals if p.action == "notify"} == {"Globex Corp cm_03", "Fabrikam Inc cm_02 renewal",
                                                                    "Initech cm_04 renewal"}


def test_03_usage_feed(ctx):
    r = run(ctx, 3)
    assert codes(r) == ["duplicate_event", "late_event_closed_period", "negative_value", "no_history", "outside_service_period",
                        "unknown_metric", "unmapped_account", "usage_spike"]
    p = by_ref(r)
    assert p["Fabrikam Inc API calls"].status == "auto_applied" and p["Fabrikam Inc API calls"].amount == 10200.0
    assert p["Initech API calls"].status == "queued"        # 3.9x spike waits for a person
    assert p["Pied Piper Rows processed"].status == "queued"  # no history yet
    posted = ctx.state.store["tabs"]["usage_posted"]
    assert len(posted) == 4 and len({e["idempotencyKey"] for e in posted}) == 4   # E-1002 sent once
    # re-running cannot bill twice: same source events -> same idempotency keys
    run(ctx, 3)
    assert len(ctx.state.store["tabs"]["usage_posted"]) == 4


def test_04_contract_sync(ctx):
    r = run(ctx, 4)
    assert codes(r) == ["contract_crm_mismatch", "discount_above_policy", "missing_contract", "missing_item",
                        "non_standard_terms", "tabs_contract_mismatch"]
    p = by_ref(r)
    assert set(p) == {"D-3001", "D-3002"}                   # D-3003 blocked, D-3004 no contract, D-3005 verified, D-3006 open
    assert p["D-3001"].confidence > p["D-3002"].confidence
    terms = p["D-3002"].payload["billing_terms"]
    assert terms[0]["price"] == 5000.0                      # the signed contract governs, not the CRM
    hooli = {t["billing_type"]: t for t in p["D-3001"].payload["billing_terms"]}
    assert hooli["unit"]["event_type_id"] == "evt_api" and hooli["unit"]["timing"] == "arrears"
    assert hooli["flat"]["service_end"] == "2027-11-30"
    assert all(x.status == "queued" for x in r.proposals)


def test_04_approval_creates_draft_never_processed(ctx):
    r = run(ctx, 4)
    pid = by_ref(r)["D-3001"].id
    ctx.control.approve(pid, "billing.specialist", ctx)
    k = next(k for k in ctx.state.store["tabs"]["contracts"] if k.get("external_id") == "D-3001")
    assert k["status"] == "draft"


def test_05_portals_and_cash(ctx):
    r = run(ctx, 5)
    assert codes(r) == ["approved_not_paid", "missing_po", "portal_rejected", "short_pay", "unapplied_payment"]
    p = by_ref(r)
    assert p["INV-3001"].status == "auto_applied" and p["INV-3001"].payload["po_number"] == "PO-7781"
    assert "INV-3002" not in p                              # no PO: never submitted
    assert p["INV-3005 short-pay"].status == "auto_applied" and p["INV-3005 short-pay"].amount == 25
    inv = next(i for i in ctx.state.store["tabs"]["invoices"] if i["id"] == "inv_3005")
    assert inv["status"] == "paid"


# ---- control plane ----------------------------------------------------------------------

def test_second_approver_needs_two_different_people(ctx):
    r = run(ctx, 2)
    pid = next(p.id for p in r.proposals if p.payload.get("commitment_id") == "cm_06")
    assert ctx.control.approve(pid, "billing.lead", ctx).status == "awaiting_second_approval"
    with pytest.raises(PermissionError):
        ctx.control.approve(pid, "billing.lead", ctx)
    assert ctx.control.approve(pid, "controller", ctx).status == "approved_applied"


def test_agents_and_strangers_cannot_approve(ctx):
    pid = run(ctx, 4).proposals[0].id
    with pytest.raises(PermissionError):
        ctx.control.approve(pid, "agent-4", ctx)
    with pytest.raises(PermissionError):
        ctx.control.approve(pid, "sales.rep", ctx)


def test_kill_switch(tmp_path):
    cfg = load_config(ROOT / "config" / "demo_client.json")
    cfg["output_dir"], cfg["kill_switch_all"] = str(tmp_path), True
    ctx = Context(cfg, SandboxState.fresh(), LLM(offline=True))
    r = run(ctx, 3)
    assert r.report["status"] == "paused by kill switch" and not ctx.state.store["tabs"]["usage_posted"]


def test_tier_0_reports_only(tmp_path):
    cfg = load_config(ROOT / "config" / "demo_client.json")
    cfg["output_dir"] = str(tmp_path)
    cfg["agents"]["5"] = {"tier": 0}
    ctx = Context(cfg, SandboxState.fresh(), LLM(offline=True))
    r = run(ctx, 5)
    assert {p.status for p in r.proposals if p.action != "notify"} == {"reported"}
    assert not ctx.state.store["writes"]

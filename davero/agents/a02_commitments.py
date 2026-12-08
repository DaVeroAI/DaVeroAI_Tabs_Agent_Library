"""Agent 2 · Commitments and true-ups."""
from ..core.agent import Agent, AgentCard
from ..core.util import days_between, period_end


class CommitmentsAgent(Agent):
    card = AgentCard(
        id=2, name="Commitments and true-ups", family="Contract-to-cash",
        purpose="Every prepaid or minimum commitment is tracked, trued up and renewed on time, with no revenue left behind",
        trigger="Month end, and weekly in the last quarter of any commitment",
        reads="Tabs commitments, contracts, billing terms and renewals",
        writes="Draft true-up billing term on the Tabs contract; Slack alerts to the account owner",
        steps=["Read every commitment and what has been consumed so far",
               "Project consumption to the end of the term at the current burn rate",
               "Overage: draft a true-up, unless Tabs is set to true-up the commitment itself",
               "Shortfall: warn the account owner (breakage and churn risk)",
               "Ending soon with no signed renewal: prompt the renewal"],
        approver="Billing lead (second approver: controller over the true-up limit)", default_tier=1,
        exceptions=["Projected overage", "Projected shortfall", "Commitment already exhausted",
                    "Commitment ends soon with no renewal", "No true-up item in Tabs"],
        evidence="Burn-down per commitment (consumed, projected, gap), the draft true-up, the alert sent",
        kpis=["True-up revenue billed on time", "Breakage caught before term end", "Renewals started 60+ days out"],
        builds_on="Tabs commitments (prepaid, minimums, true-up schedules) and renewals",
        discovery_questions=["Which contracts carry commitments, and how are true-ups billed today?",
                             "Who owns the conversation when a customer is under-consuming?",
                             "Does Tabs true-up automatically for any of them?"],
    )

    def execute(self):
        as_of_end = period_end(self.period)          # measure consumption at the close of the period
        names = {c["id"]: c for c in self.billing.customers()}
        renewals = {r["contract_id"]: r for r in self.billing.renewals()}
        trueup_item = next((i["id"] for i in self.billing.items() if i["sku"] == self.setting("true_up_sku", "TRUEUP")), None)
        shortfall_pct = float(self.setting("shortfall_pct", 25))
        second_over = float(self.setting("true_up_second_approver_over", 10000))
        window = int(self.setting("renewal_window_days", 60))
        channel = self.setting("slack_cs_channel", "#customer-success")
        table = []
        for c in self.billing.commitments():
            cust = names.get(c["customer_id"], {"name": c["customer_id"], "owner": ""})
            total_days = max(1, days_between(c["start_date"], c["end_date"]) + 1)
            elapsed = min(total_days, max(0, days_between(c["start_date"], as_of_end) + 1))
            burn = c["consumed"] / elapsed if elapsed else 0.0
            projected = c["consumed"] + burn * (total_days - elapsed)
            gap = projected - c["amount"]
            row = {"commitment": c["id"], "customer": cust["name"], "amount": c["amount"], "consumed": c["consumed"],
                   "pct_time": round(100 * elapsed / total_days, 1), "pct_used": round(100 * c["consumed"] / c["amount"], 1) if c["amount"] else 0,
                   "projected": round(projected, 2), "gap": round(gap, 2)}
            table.append(row)
            ref = f"{cust['name']} {c['id']}"

            if gap > 0:
                if c["consumed"] >= c["amount"]:
                    self.flag("commitment_exhausted", f"{cust['name']} has used {c['consumed']:,.0f} of a {c['amount']:,.0f} commitment "
                              f"with {total_days - elapsed} days left", c["id"])
                if c["true_up"]:
                    self.flag("tabs_true_up", f"{cust['name']}: projected overage {gap:,.0f}; Tabs trues this commitment up "
                              f"itself at term end, so no draft", c["id"], "info")
                elif not trueup_item:
                    self.flag("no_true_up_item", "No true-up item in Tabs (items cannot be created through the API)", c["id"], "block")
                else:
                    self.flag("projected_overage", f"{cust['name']}: on track for {projected:,.0f} against {c['amount']:,.0f} "
                              f"({gap:,.0f} over)", c["id"])
                    big = gap > second_over
                    self.propose("billing", "create_true_up_draft",
                                 {"contract_id": c["contract_id"], "commitment_id": c["id"], "item_id": trueup_item,
                                  "amount": round(gap, 2), "service_date": c["end_date"],
                                  "note": f"projected from {c['consumed']:,.0f} used by {as_of_end}"},
                                 f"Draft true-up of {gap:,.0f} for {cust['name']}, billed at term end {c['end_date']}"
                                 + (" (over the limit: second approver)" if big else ""),
                                 confidence=0.8 if elapsed / total_days > 0.5 else 0.6, amount=gap, ref=ref, second=big)
                    if "strategic" in cust.get("tags", []):
                        self.flag("strategic_account", f"{cust['name']} is strategic: agree the true-up with the account owner first", c["id"])
            elif projected < c["amount"] * (1 - shortfall_pct / 100):
                self.flag("projected_shortfall", f"{cust['name']}: on track to use {projected:,.0f} of {c['amount']:,.0f} "
                          f"({100 * projected / c['amount']:.0f}%); breakage and churn risk", c["id"])
                self.propose("comms", "notify", {"channel": channel,
                             "text": f"@{cust.get('owner', '')} {cust['name']} has used {row['pct_used']}% of its commitment "
                                     f"{row['pct_time']}% of the way through the term. Projected {projected:,.0f} of {c['amount']:,.0f}."},
                             f"Warn the account owner about under-consumption at {cust['name']}", ref=ref)

            left = days_between(self.as_of, c["end_date"])
            ren = renewals.get(c["contract_id"])
            if 0 <= left <= window and not (ren and ren["status"] in ("signed", "won", "closed")):
                why = "the renewal is still open" if ren else "no renewal has been opened in Tabs"
                self.flag("renewal_due", f"{cust['name']}'s commitment ends {c['end_date']} ({left} days) and {why}", c["id"])
                self.propose("comms", "notify", {"channel": channel,
                             "text": f"@{cust.get('owner', '')} {cust['name']} commitment ends {c['end_date']}: used "
                                     f"{row['pct_used']}%, projected {projected:,.0f} of {c['amount']:,.0f}. Start the renewal."},
                             f"Prompt the {cust['name']} renewal", ref=ref + " renewal")
        self.report = {"commitments": len(table), "burn_down": table,
                       "true_up_value": round(sum(p.amount for p in self.proposals if p.action == "create_true_up_draft"), 2)}

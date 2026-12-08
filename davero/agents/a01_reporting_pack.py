"""Agent 1 · Last-mile reporting pack (read-only on Tabs)."""
import csv

from ..core.agent import Agent, AgentCard
from ..core.util import add_days, days_between, period_end, prev_period

RECURRING = ("subscription", "usage")


def usd(x: float) -> str:
    return f"${x:,.0f}" if x >= 0 else f"-${-x:,.0f}"


class ReportingPackAgent(Agent):
    card = AgentCard(
        id=1, name="Last-mile reporting pack", family="Report",
        purpose="Board, investor and lender pack straight from Tabs: ARR, MRR waterfall, retention, AR, cash and renewals",
        trigger="Month end, after the last invoice run (or on demand)",
        reads="Tabs revenue, invoices, payments, renewals, cash forecasting report (MCP or API)",
        writes="Pack (Markdown) and tie-out (CSV); distribution after CFO approval",
        steps=["Pull revenue for this month and last month by customer and category",
               "Build the MRR waterfall: new, expansion, contraction, churn", "Calculate ARR, net revenue retention and DSO",
               "Age receivables, total cash collected, list renewals due and the cash forecast",
               "Tie the waterfall back to Tabs revenue and flag anything that does not tie",
               "Route the pack to the CFO before it goes out"],
        approver="CFO", default_tier=1,
        exceptions=["Waterfall does not tie to Tabs revenue", "Revenue for a customer Tabs does not know",
                    "Receivables over 90 days", "Draft invoices never sent", "Renewals due with no decision"],
        evidence="Pack, tie-out CSV, the Tabs figures each number came from",
        kpis=["Days from month end to pack", "Corrections after distribution", "Hours of spreadsheet work removed"],
        builds_on="Tabs revenue and reporting (MCP revenue_list, renewals_list, reports_cash_forecasting_get)",
        discovery_questions=["Which packs go out monthly and quarterly, and to whom?",
                             "Which figures are rebuilt by hand in spreadsheets today?",
                             "How do you define ARR: subscription only, or subscription plus committed usage?"],
    )

    def execute(self):
        per, prior = self.period, prev_period(self.period)
        rows = self.billing.revenue(prior, per)
        names = {c["id"]: c["name"] for c in self.billing.customers()}
        by = {}   # customer -> {month: recurring revenue}
        for r in rows:
            if r["customer_id"] not in names:
                self.flag("unknown_customer_revenue", f"Revenue of {usd(r['amount'])} for {r['customer_id']}, which is not a Tabs customer",
                          r["customer_id"], "block")
            if r["category"] in RECURRING:
                by.setdefault(r["customer_id"], {}).setdefault(r["month"], 0.0)
                by[r["customer_id"]][r["month"]] += r["amount"]

        wf = {"start": 0.0, "new": 0.0, "expansion": 0.0, "contraction": 0.0, "churn": 0.0, "end": 0.0}
        lines = []
        for cid, m in sorted(by.items()):
            a, b = m.get(prior, 0.0), m.get(per, 0.0)
            wf["start"] += a
            wf["end"] += b
            kind = ("new" if not a and b else "churn" if a and not b else "expansion" if b > a
                    else "contraction" if b < a else "flat")
            if kind != "flat":
                wf[kind] += b - a if kind != "churn" else -a
            lines.append({"customer": names.get(cid, cid), "prior_mrr": a, "mrr": b, "change": b - a, "movement": kind})
        recomputed = wf["start"] + wf["new"] + wf["expansion"] + wf["contraction"] + wf["churn"]
        tabs_total = sum(r["amount"] for r in rows if r["month"] == per and r["category"] in RECURRING)
        if abs(recomputed - wf["end"]) > 0.005 or abs(wf["end"] - tabs_total) > 0.005:
            self.flag("tie_out_failed", f"Waterfall ends at {wf['end']:,.2f}, recomputed {recomputed:,.2f}, Tabs {tabs_total:,.2f}", per, "block")
        nrr = (wf["start"] + wf["expansion"] + wf["contraction"] + wf["churn"]) / wf["start"] * 100 if wf["start"] else 0.0
        services = sum(r["amount"] for r in rows if r["month"] == per and r["category"] not in RECURRING)

        # receivables, cash and DSO
        end = period_end(per)
        open_inv = [i for i in self.billing.invoices() if i["status"] in ("sent", "partially_paid") and i["amount_due"] > 0]
        ageing = {"current": 0.0, "1-30": 0.0, "31-60": 0.0, "61-90": 0.0, "90+": 0.0}
        for i in open_inv:
            late = days_between(i["due_date"], self.as_of)
            bucket = "current" if late <= 0 else "1-30" if late <= 30 else "31-60" if late <= 60 else "61-90" if late <= 90 else "90+"
            ageing[bucket] += i["amount_due"]
            if bucket == "90+":
                self.flag("ar_over_90", f"{names.get(i['customer_id'], i['customer_id'])} {i['number']}: {usd(i['amount_due'])}, "
                          f"{late} days past due", i["number"])
        ar = sum(ageing.values())
        billed_90 = sum(i["total"] for i in self.billing.invoices()
                        if i["status"] != "void" and add_days(end, -90) < i["issue_date"] <= end)
        dso = ar / billed_90 * 90 if billed_90 else 0.0
        cash = sum(p["amount"] for p in self.billing.payments() if p["date"][:7] == per)
        stale_days = int(self.setting("stale_draft_days", 7))
        for i in self.billing.invoices("draft"):
            if days_between(i["issue_date"], self.as_of) > stale_days:
                self.flag("stale_draft_invoice", f"{i['number']} for {names.get(i['customer_id'], '')} has been a draft since "
                          f"{i['issue_date']} ({usd(i['total'])} not billed)", i["number"])
        window = int(self.setting("renewal_window_days", 60))
        due = [r for r in self.billing.renewals() if r["status"] not in ("signed", "won", "closed")
               and 0 <= days_between(self.as_of, r["end_date"]) <= window]
        if due:
            self.flag("renewals_due", f"{len(due)} renewal(s) worth {usd(sum(r['arr'] for r in due))} ARR end within {window} days "
                      f"with no decision: " + ", ".join(names.get(r["customer_id"], r["customer_id"]) for r in due), per)
        forecast = self.billing.cash_forecast()

        kpis = {"ARR": wf["end"] * 12, "MRR": wf["end"], "Net revenue retention (month) %": round(nrr, 1),
                "Services revenue": services, "Receivables": ar, "DSO (days)": round(dso, 1), "Cash collected": cash,
                "Renewals due (ARR)": sum(r["arr"] for r in due)}
        facts = {"period": per, "waterfall": wf, "kpis": kpis, "exceptions": [f.message for f in self.findings]}
        summary = self.llm.write(
            "Write a 4-sentence CFO summary for a board pack. Lead with ARR and the MRR waterfall, then retention, "
            "receivables and cash, then risks. Use only these figures.", facts,
            lambda: (f"ARR closed {per} at {usd(kpis['ARR'])} (MRR {usd(wf['end'])}): {usd(wf['new'])} new, {usd(wf['expansion'])} "
                     f"expansion, {usd(wf['contraction'])} contraction and {usd(wf['churn'])} churn on {usd(wf['start'])}. "
                     f"Monthly net revenue retention was {nrr:.1f}%. Receivables stand at {usd(ar)} ({dso:.0f} days DSO) and "
                     f"{usd(cash)} was collected in the month. "
                     + (f"Watch items: {'; '.join(facts['exceptions'])}." if facts["exceptions"] else "No watch items.")))

        out = self.ctx.output_dir
        out.mkdir(parents=True, exist_ok=True)
        md = out / f"board_pack_{per}.md"
        body = [f"# {self.ctx.config.get('client', 'Company')} · Board pack {per}", "", "**Status: DRAFT for CFO review**", "",
                "## Summary", "", summary, "", "## MRR waterfall", "", "| | Amount |", "| --- | ---: |"]
        body += [f"| {k.capitalize()} | {usd(v)} |" for k, v in wf.items()]
        body += ["", "## KPIs", "", "| KPI | Value |", "| --- | ---: |"]
        body += [f"| {k} | {v:,.1f} |" if k.endswith(("%", "(days)")) else f"| {k} | {usd(v)} |" for k, v in kpis.items()]
        body += ["", "## Receivables ageing", "", "| Bucket | Amount |", "| --- | ---: |"] + [f"| {k} | {usd(v)} |" for k, v in ageing.items()]
        body += ["", "## Cash forecast (Tabs)", "", "| Month | Expected |", "| --- | ---: |"] + [f"| {f['month']} | {usd(f['expected'])} |" for f in forecast]
        if self.findings:
            body += ["", "## Watch items", ""] + [f"- {f.message}" for f in self.findings]
        md.write_text("\n".join(body) + "\n")
        tie = out / f"board_pack_{per}_tieout.csv"
        with tie.open("w", newline="") as fh:
            w = csv.DictWriter(fh, fieldnames=["customer", "prior_mrr", "mrr", "change", "movement"])
            w.writeheader()
            w.writerows(lines)
            w.writerow({"customer": "TOTAL", "prior_mrr": wf["start"], "mrr": wf["end"], "change": wf["end"] - wf["start"], "movement": ""})
        self.propose("reporting", "publish_pack", {"period": per, "path": str(md), "recipients": self.setting("recipients", [])},
                     "Distribute the board pack after CFO approval", confidence=0.9, ref=per)
        self.report = {"pack": str(md), "tie_out": str(tie), "ARR": kpis["ARR"], "NRR %": kpis["Net revenue retention (month) %"],
                       "DSO": kpis["DSO (days)"]}

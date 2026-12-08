"""Agent 5 · AP portals and cash exceptions."""
from ..core.agent import Agent, AgentCard
from ..core.util import days_between


class PortalsCashAgent(Agent):
    card = AgentCard(
        id=5, name="AP portals and cash exceptions", family="Collections",
        purpose="Invoices reach customers' AP portals correctly, and every payment exception is caught and cleared",
        trigger="Daily, after Tabs sends invoices and records payments",
        reads="Tabs invoices, payments and customer portal settings; portal submission statuses",
        writes="Invoice submissions to Coupa, Ariba and other portals; small write-offs as Tabs credit memos; Slack alerts",
        steps=["For portal customers, find sent invoices not yet submitted and check the PO number",
               "Submit the ones that are complete; stop the ones missing a PO",
               "Read portal statuses: rejections with their reason, approvals that are past due and unpaid",
               "Match payments: short-pays within tolerance become write-off drafts, larger ones and unapplied cash go to AR",
               "Alert AR and collections with the exact fix for each item"],
        approver="AR specialist", default_tier=1,
        exceptions=["PO number missing for a PO-required customer", "Portal rejection", "Approved in the portal but unpaid",
                    "Short-pay above tolerance", "Payment not applied to any invoice"],
        evidence="Submission log per invoice, portal status history, write-off drafts with the payment they clear",
        kpis=["Days from invoice to portal approval", "Portal rejections", "DSO for portal customers", "Unapplied cash"],
        builds_on="Tabs invoices, payments and credit memos; Tabs collections stays the dunning engine",
        discovery_questions=["Which customers require a portal, and which portals?", "Who keeps PO numbers current today?",
                             "What short-pay tolerance can be written off without review?"],
        auto_actions={"submit_invoice", "create_credit_memo"},
    )

    def execute(self):
        b = self.billing
        customers = {c["id"]: c for c in b.customers()}
        subs = {s["invoice_id"]: s for s in self.portals.submissions()}
        ar, coll = self.setting("slack_ar_channel", "#ar"), self.setting("slack_collections_channel", "#collections")
        grace = int(self.setting("approved_unpaid_grace_days", 5))
        submitted = 0
        for i in b.invoices():
            c = customers.get(i["customer_id"], {})
            portal = c.get("portal")
            if not portal or i["status"] not in ("sent", "partially_paid") or i["amount_due"] <= 0:
                continue
            s = subs.get(i["id"])
            who = f"{c['name']} {i['number']}"
            if not s:
                if portal.get("po_required") and not i["po_number"]:
                    self.flag("missing_po", f"{who}: {portal['name'].title()} needs a PO number and the invoice has none; "
                              f"get the PO from the customer and add it in Tabs before submitting", i["number"], "block")
                    self.propose("comms", "notify", {"channel": ar, "text": f"{who} cannot go to {portal['name'].title()}: no PO number. "
                                                                         f"Ask {c.get('email', 'the customer')} for it."},
                                 f"Ask AR to get the PO for {who}", ref=i["number"] + " po")
                    continue
                self.propose("portals", "submit_invoice", {"portal": portal["name"], "customer_id": c["id"], "invoice_id": i["id"],
                                                           "po_number": i["po_number"]},
                             f"Submit {who} ({i['total']:,.2f}, PO {i['po_number']}) to {portal['name'].title()}",
                             confidence=0.98, amount=i["amount_due"], ref=i["number"])
                submitted += 1
            elif s["status"] == "rejected":
                self.flag("portal_rejected", f"{who}: rejected in {portal['name'].title()} ({s['reason']})", i["number"])
                self.propose("comms", "notify", {"channel": ar, "text": f"{who} was rejected in {portal['name'].title()}: {s['reason']}. "
                                                                     f"Fix in Tabs and resubmit."},
                             f"Tell AR why {who} was rejected", ref=i["number"] + " rejected")
            elif s["status"] == "approved":
                late = days_between(i["due_date"], self.as_of)
                if late > grace:
                    self.flag("approved_not_paid", f"{who}: approved in {portal['name'].title()} on {s['updated']} but unpaid, "
                              f"{late} days past due", i["number"])
                    self.propose("comms", "notify", {"channel": coll, "text": f"{who} ({i['amount_due']:,.2f}) is approved in "
                                                                           f"{portal['name'].title()} but {late} days past due. Chase the payment run."},
                                 f"Ask collections to chase {who}", ref=i["number"] + " unpaid")

        tolerance = float(self.setting("short_pay_tolerance", 50))
        invoices = {i["id"]: i for i in b.invoices()}
        for p in b.payments():
            c = customers.get(p["customer_id"], {"name": p["customer_id"]})
            if not p["invoice_id"]:
                self.flag("unapplied_payment", f"{c['name']}: {p['amount']:,.2f} received {p['date']} is not applied to any invoice",
                          p["id"])
                continue
            i = invoices.get(p["invoice_id"])
            if not i or i["status"] != "partially_paid" or i["amount_due"] <= 0:
                continue
            if i["amount_due"] <= tolerance:
                self.propose("billing", "create_credit_memo", {"customer_id": i["customer_id"], "invoice_id": i["id"],
                                                               "amount": i["amount_due"],
                                                               "reason": f"Short-pay write-off (bank fees) on {p['id']}"},
                             f"Write off {i['amount_due']:,.2f} short-paid on {c['name']} {i['number']} (within {tolerance:,.0f} tolerance)",
                             confidence=0.97, amount=i["amount_due"], ref=i["number"] + " short-pay")
            elif days_between(p["date"], self.as_of) > 0:
                self.flag("short_pay", f"{c['name']} {i['number']}: paid {p['amount']:,.2f}, {i['amount_due']:,.2f} still open", i["number"])
        self.report = {"invoices_to_submit": submitted}

"""Sandbox adapters: the interfaces in base.py, implemented on the sample data in sample_data/.

Every write is applied to the in-memory store and recorded in store["writes"], so the replay tests
and the CLI can show exactly what an approved proposal would have done in Tabs or a portal.
"""
from __future__ import annotations

import uuid

from .base import BillingAdapter, CommsAdapter, CRMAdapter, PortalAdapter, ReportingAdapter, UsageFeedAdapter


class _Store:
    def __init__(self, store: dict):
        self.store = store

    def _write(self, system: str, action: str, **data):
        self.store["writes"].append({"system": system, "action": action, **data})


class MockCRM(_Store, CRMAdapter):
    def closed_won_deals(self):
        return [d for d in self.store["crm"]["deals"] if d["stage"] == "closed_won"]

    def contract_text(self, ref):
        return self.store["contract_texts"].get(ref, "")

    def price_book(self):
        return self.store["crm"]["price_book"]


class MockTabs(_Store, BillingAdapter):
    @property
    def t(self):
        return self.store["tabs"]

    # ---- reads --------------------------------------------------------------
    def customers(self):
        return self.t["customers"]

    def find_customer(self, name=None, external_id=None):
        for c in self.t["customers"]:
            if external_id and c.get("external_id") == external_id:
                return c
        for c in self.t["customers"]:
            if name and c["name"].lower() == name.lower():
                return c
        return None

    def contracts(self, customer_id=None):
        return [k for k in self.t["contracts"] if customer_id in (None, k["customer_id"])]

    def billing_terms(self, contract_id=None):
        return [b for b in self.t["billing_terms"] if contract_id in (None, b["contract_id"])]

    def items(self):
        return self.t["items"]

    def event_types(self):
        return self.t["event_types"]

    def commitments(self):
        return self.t["commitments"]

    def invoices(self, status=None):
        return [i for i in self.t["invoices"] if status in (None, i["status"])]

    def payments(self):
        return self.t["payments"]

    def revenue(self, start_month, end_month):
        return [r for r in self.t["revenue"] if start_month <= r["month"] <= end_month]

    def renewals(self):
        return self.t["renewals"]

    def cash_forecast(self):
        return self.t["cash_forecast"]

    def usage_history(self, customer_id, event_type_id):
        return self.t["usage_history"].get(f"{customer_id}|{event_type_id}", [])

    # ---- writes ---------------------------------------------------------------
    def create_contract_draft(self, customer, contract, billing_terms, file_name=None):
        if not customer.get("id"):
            customer = {**customer, "id": "cust_" + uuid.uuid4().hex[:6], "tags": customer.get("tags", []), "portal": None}
            self.t["customers"].append(customer)
        k = {**contract, "id": "con_" + uuid.uuid4().hex[:6], "customer_id": customer["id"], "status": "draft"}
        self.t["contracts"].append(k)
        for i, b in enumerate(billing_terms):
            self.t["billing_terms"].append({**b, "id": f"bt_{k['id']}_{i}", "contract_id": k["id"]})
        self._write("tabs", "create_contract_draft", customer_id=customer["id"], contract_id=k["id"],
                    external_id=contract.get("external_id"), terms=len(billing_terms), file=file_name)

    def post_usage_events(self, events):
        posted = {e["idempotencyKey"] for e in self.t["usage_posted"]}
        new = [e for e in events if e["idempotencyKey"] not in posted]   # Tabs de-duplicates for 45 days
        self.t["usage_posted"].extend(new)
        self._write("tabs", "post_usage_events", events=len(new), duplicates_ignored=len(events) - len(new))

    def create_true_up_draft(self, contract_id, commitment_id, item_id, amount, service_date, note):
        self.t["billing_terms"].append({"id": f"bt_trueup_{commitment_id}", "contract_id": contract_id, "item_id": item_id,
                                        "billing_type": "flat", "event_type_id": None, "price": amount, "frequency": "one_time",
                                        "service_start": service_date, "service_end": service_date, "timing": "arrears",
                                        "note": note})
        self._write("tabs", "create_true_up_draft", contract_id=contract_id, commitment_id=commitment_id, amount=amount)

    def create_credit_memo(self, customer_id, invoice_id, amount, reason):
        self.t["credit_memos"].append({"id": "cm_" + uuid.uuid4().hex[:6], "customer_id": customer_id,
                                       "invoice_id": invoice_id, "amount": amount, "reason": reason})
        for i in self.t["invoices"]:
            if i["id"] == invoice_id:
                i["amount_due"] = round(i["amount_due"] - amount, 2)
                if i["amount_due"] <= 0.005:
                    i["status"] = "paid"
        self._write("tabs", "create_credit_memo", invoice_id=invoice_id, amount=amount)

    def update_invoice_po(self, customer_id, invoice_id, po_number):
        for i in self.t["invoices"]:
            if i["id"] == invoice_id:
                i["po_number"] = po_number
        self._write("tabs", "update_invoice_po", invoice_id=invoice_id, po_number=po_number)


class MockUsageFeed(_Store, UsageFeedAdapter):
    def events(self, period):
        return list(self.store["usage_feed"]["events"])


class MockPortals(_Store, PortalAdapter):
    def submissions(self):
        return self.store["portals"]["submissions"]

    def submit_invoice(self, portal, customer_id, invoice_id, po_number):
        self.store["portals"]["submissions"].append({"invoice_id": invoice_id, "portal": portal, "status": "submitted",
                                                     "reason": "", "updated": ""})
        self._write(portal, "submit_invoice", invoice_id=invoice_id, po_number=po_number)


class MockComms(_Store, CommsAdapter):
    def notify(self, channel, text):
        self.store["outbox"].append({"channel": channel, "text": text})

    def send_email(self, to, subject, body, ref=""):
        self.store["outbox"].append({"to": to, "subject": subject, "body": body, "ref": ref})


class MockReporting(_Store, ReportingAdapter):
    def publish_pack(self, period, path, recipients):
        self._write("reporting", "publish_pack", period=period, path=path, recipients=recipients)


def build_mock_adapters(store: dict, config: dict) -> dict:
    return {"crm": MockCRM(store), "billing": MockTabs(store), "usage": MockUsageFeed(store),
            "portals": MockPortals(store), "comms": MockComms(store), "reporting": MockReporting(store)}

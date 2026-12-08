"""Agent 4 · CPQ and contract sync (CRM -> Tabs)."""
import calendar
import re

from ..core.agent import Agent, AgentCard

SCHEMA = {
    "type": "object",
    "properties": {
        "customer_name": {"type": "string"},
        "start_date": {"type": "string", "description": "YYYY-MM-DD"},
        "term_months": {"type": "integer"},
        "billing_frequency": {"type": "string", "enum": ["monthly", "quarterly", "annual"]},
        "payment_terms": {"type": "string"},
        "lines": {"type": "array", "items": {"type": "object", "properties": {
            "sku": {"type": "string"}, "qty": {"type": "number"},
            "unit_price": {"type": "number", "description": "Monthly price for subscriptions, price per unit for usage"}},
            "required": ["sku", "qty", "unit_price"]}},
        "special_terms": {"type": "string", "description": "Any non-standard terms, or 'none'"},
    },
    "required": ["customer_name", "start_date", "term_months", "billing_frequency", "lines", "special_terms"],
}
MONTHS = {"monthly": 1, "quarterly": 3, "annual": 12}


def parse_order_form(text: str) -> dict:
    """Deterministic parser for the standard order form layout (offline fallback)."""
    def field(label):
        m = re.search(rf"^{label}:\s*(.+)$", text, re.M | re.I)
        return m.group(1).strip() if m else ""

    lines = [{"sku": m.group(1).strip(), "qty": float(m.group(2)), "unit_price": float(m.group(3).replace(",", ""))}
             for m in re.finditer(r"^Line:\s*([\w-]+)\s*\|\s*Qty:\s*([\d.]+)\s*\|\s*Unit price:\s*([\d,.]+)", text, re.M)]
    return {"customer_name": field("Customer"), "start_date": field("Start date"),
            "term_months": int(field("Term \\(months\\)") or 0), "billing_frequency": field("Billing frequency").lower(),
            "payment_terms": field("Payment terms"), "lines": lines, "special_terms": field("Special terms") or "none"}


def end_date(start: str, months: int) -> str:
    y, m, d = map(int, start.split("-"))
    idx = y * 12 + m - 1 + months
    y2, m2 = idx // 12, idx % 12 + 1
    d2 = min(d, calendar.monthrange(y2, m2)[1])
    import datetime as dt
    return (dt.date(y2, m2, d2) - dt.timedelta(days=1)).isoformat()


class ContractSyncAgent(Agent):
    card = AgentCard(
        id=4, name="CPQ and contract sync", family="Contract-to-cash",
        purpose="Every closed-won deal becomes a correct Tabs customer, contract and set of billing terms, first time",
        trigger="Deal marked closed-won in the CRM, or a signed order form arrives",
        reads="CRM deal and signed order form, price book, Tabs customers, contracts, items, event types, billing terms",
        writes="Draft Tabs customer, contract, contract file and billing terms (never marked processed)",
        steps=["Read the signed order form (Claude extracts the terms)", "Compare it with the CRM deal and the price book",
               "Check discounts and non-standard terms against policy", "Map each SKU to a Tabs item and usage SKUs to event types",
               "Build the draft contract and billing terms (the signed contract governs)",
               "For contracts Tabs' own contract processing already read, verify its terms against the CRM instead"],
        approver="Billing specialist", default_tier=1,
        exceptions=["Signed contract missing", "Contract and CRM disagree", "Discount above policy", "Non-standard terms",
                    "SKU with no Tabs item (items cannot be created through the API)", "Usage SKU with no event type",
                    "Tabs-processed contract differs from the CRM"],
        evidence="Draft contract and terms, contract-vs-CRM comparison, approver and timestamp",
        kpis=["Contracts accepted without edits", "Days from signature to first invoice", "Billing errors traced to setup"],
        builds_on="Tabs contracts, billing terms and automated contract processing",
        discovery_questions=["How many new contracts and amendments a month?", "Which CRM, and where do signed contracts live?",
                             "Does the client use Tabs' contract processing on uploaded PDFs?",
                             "Which terms most often cause rework?"],
    )

    def execute(self):
        b = self.billing
        price_book = self.crm.price_book()
        items = {i["sku"]: i for i in b.items()}
        sku_of_item = {i["id"]: i["sku"] for i in b.items()}
        etypes = {e["metric"]: e for e in b.event_types()}
        sku_metric = self.setting("sku_event_types", {})
        max_disc = float(self.setting("max_discount_pct", 20))
        by_ext = {k["external_id"]: k for k in b.contracts() if k.get("external_id")}
        created = verified = 0
        for deal in self.crm.closed_won_deals():
            ref = deal["deal_id"]
            if ref in by_ext:
                verified += 1
                self._verify(deal, by_ext[ref], sku_of_item)
                continue
            text = self.crm.contract_text(deal["contract_ref"]) if deal.get("contract_ref") else ""
            if not text:
                self.flag("missing_contract", f"{deal['customer_name']}: closed-won with no signed contract on file", ref, "block")
                continue
            k = self.llm.extract("Extract the commercial terms from this signed order form.", text, SCHEMA,
                                 lambda: parse_order_form(text), "record_order_form")
            before = len(self.findings)
            crm_lines = {l["sku"]: l for l in deal["lines"]}
            k_lines = {l["sku"]: l for l in k["lines"]}
            for sku in sorted(set(crm_lines) | set(k_lines)):
                if sku not in price_book:
                    self.flag("unknown_product", f"{sku} is not in the price book", ref)
                if sku not in k_lines or sku not in crm_lines:
                    self.flag("line_mismatch", f"{sku} appears only in the {'contract' if sku in k_lines else 'CRM'}", ref)
                    continue
                kl, cl = k_lines[sku], crm_lines[sku]
                if abs(kl["unit_price"] - cl["unit_price"]) > 1e-9 or kl["qty"] != cl["qty"]:
                    self.flag("contract_crm_mismatch", f"{sku}: contract {kl['qty']:g} x {kl['unit_price']:,g} vs CRM "
                              f"{cl['qty']:g} x {cl['unit_price']:,g} (the contract governs)", ref)
                pb = price_book.get(sku)
                if pb and pb["unit"] != "usage" and pb["list_price"]:
                    disc = (1 - kl["unit_price"] / pb["list_price"]) * 100
                    if disc > max_disc + 1e-9:
                        self.flag("discount_above_policy", f"{sku} discount {disc:.1f}% exceeds policy {max_disc:.0f}%", ref)
            for f in ("start_date", "term_months", "billing_frequency"):
                if str(k.get(f)) != str(deal.get(f)):
                    self.flag("contract_crm_mismatch", f"{f}: contract {k.get(f)} vs CRM {deal.get(f)}", ref)
            if k.get("special_terms", "none").strip().lower() not in ("", "none"):
                self.flag("non_standard_terms", f"Non-standard term: {k['special_terms']}", ref)

            start, end = k["start_date"], end_date(k["start_date"], int(k["term_months"]))
            terms, blocked = [], False
            for l in k["lines"]:
                item = items.get(l["sku"])
                unit = price_book.get(l["sku"], {}).get("unit", "month")
                if not item:
                    blocked = True
                    self.flag("missing_item", f"{l['sku']} has no Tabs item; add it in the Tabs app or the ERP sync first "
                              f"(items cannot be created through the API)", ref, "block")
                    continue
                if unit == "usage":
                    et = etypes.get(sku_metric.get(l["sku"], ""))
                    if not et:
                        blocked = True
                        self.flag("missing_event_type", f"{l['sku']} is usage-priced but has no Tabs event type", ref, "block")
                        continue
                    terms.append({"item_id": item["id"], "billing_type": "unit", "event_type_id": et["id"], "price": l["unit_price"],
                                  "frequency": "monthly", "timing": "arrears", "service_start": start, "service_end": end})
                else:
                    freq = "one_time" if unit == "one-time" else k["billing_frequency"]
                    per = 1 if unit == "one-time" else MONTHS.get(freq, 1)
                    terms.append({"item_id": item["id"], "billing_type": "flat", "event_type_id": None,
                                  "price": round(l["qty"] * l["unit_price"] * per, 2), "frequency": freq, "timing": "advance",
                                  "service_start": start, "service_end": start if unit == "one-time" else end})
            if blocked:
                continue
            issues = len(self.findings) - before
            existing = b.find_customer(external_id=deal.get("account_id"), name=k["customer_name"])
            customer = existing or {"id": None, "name": k["customer_name"], "external_id": deal.get("account_id"),
                                    "email": deal.get("billing_email", "")}
            contract = {"name": f"{k['customer_name']} · {deal['contract_ref'][:-4]}", "external_id": ref,
                        "start_date": start, "end_date": end}
            monthly = sum(l["qty"] * l["unit_price"] for l in k["lines"] if price_book.get(l["sku"], {}).get("unit") == "month")
            self.propose("billing", "create_contract_draft",
                         {"customer": customer, "contract": contract, "billing_terms": terms, "file_name": deal["contract_ref"]},
                         f"Draft Tabs contract for {k['customer_name']} ({'existing' if existing else 'new'} customer, {len(terms)} billing "
                         f"term{'s' if len(terms) != 1 else ''})" + (f"; {issues} issue(s) to review" if issues else "; contract matches CRM and policy"),
                         confidence=0.97 if not issues else 0.6, amount=monthly * 12, ref=ref)
            created += 1
        self.report = {"contracts_drafted": created, "tabs_contracts_verified": verified}

    def _verify(self, deal, contract, sku_of_item):
        """Compare a contract that Tabs' own contract processing created with the CRM deal."""
        ref = deal["deal_id"]
        terms = self.billing.billing_terms(contract["id"])
        by_sku = {sku_of_item.get(t["item_id"], t["item_id"]): t for t in terms}
        before = len(self.findings)
        for l in deal["lines"]:
            t = by_sku.get(l["sku"])
            if not t:
                self.flag("tabs_contract_mismatch", f"{l['sku']} is in the CRM but not in the Tabs contract", ref)
                continue
            if t["billing_type"] == "unit":
                if abs(t["price"] - l["unit_price"]) > 1e-9:
                    self.flag("tabs_contract_mismatch", f"{l['sku']}: Tabs {t['price']} per unit vs CRM {l['unit_price']}", ref)
                continue
            monthly = t["price"] / MONTHS.get(t["frequency"], 1)
            if abs(monthly - l["qty"] * l["unit_price"]) > 0.005:
                self.flag("tabs_contract_mismatch", f"{l['sku']}: Tabs {monthly:,.2f} a month vs CRM {l['qty'] * l['unit_price']:,.2f}", ref)
            if t["frequency"] != deal["billing_frequency"]:
                self.flag("tabs_contract_mismatch", f"{l['sku']}: Tabs bills {t['frequency']}, CRM says {deal['billing_frequency']}", ref)
        if t_start := contract.get("start_date"):
            if t_start != deal["start_date"]:
                self.flag("tabs_contract_mismatch", f"Start date: Tabs {t_start} vs CRM {deal['start_date']}", ref)
        if len(self.findings) == before and contract["status"] == "draft":
            self.flag("ready_to_process", f"{deal['customer_name']}: Tabs contract matches the CRM; ready for a person to mark "
                      f"it processed in Tabs", ref, "info")

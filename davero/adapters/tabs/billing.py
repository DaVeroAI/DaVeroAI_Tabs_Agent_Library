"""Live Tabs adapter: implements BillingAdapter (base.py) on the Tabs External API and Usage Events API.

Documented endpoints are used as is. Endpoints that the Tabs reference names without a path
(revenue search, commitments list, contract usage, cash forecasting report, invoice PO update) and
request bodies the public guides only paraphrase (billing terms, credit memos) are kept in
config["tabs"]["paths"] and in the *_body() helpers, so they can be corrected in one place after the
sandbox check in tests/test_tabs_sandbox.py. See docs/TABS.md.

Tabs field names are read tolerantly (several candidate keys per field) and normalised to the record
shapes in base.py.
"""
from __future__ import annotations

import calendar
from pathlib import Path

from ..base import BillingAdapter
from .client import TabsAPIError, TabsClient, TabsUsageClient, tabs_filter

DEFAULT_PATHS = {
    # documented in the Tabs API reference
    "customers": "/v3/customers",
    "contracts": "/v3/contracts",
    "contract_file": "/v3/contracts/{contract_id}/file",
    "billing_terms": "/v3/contracts/{contract_id}/billing-terms",
    "contract_commitments": "/v3/contracts/{contract_id}/commitments",
    "items": "/v3/items",
    "event_types": "/v3/events/types",
    "invoices": "/v3/invoices",
    "payments": "/v3/payments",
    "credit_memos": "/v3/credit-memos",
    "credit_memo_applications": "/v3/credit-memos/{credit_memo_id}/applications",
    "renewals": "/v3/renewals",
    # named in the reference without a path: confirm in the sandbox (docs/TABS.md)
    "revenue": "/v3/revenue",
    "contract_usage": "/v3/contracts/{contract_id}/usage",
    "cash_forecast": "/v3/reports/cash-forecasting",
    "invoice_po": "/v3/customers/{customer_id}/invoices/{invoice_id}/po-number",
}

INVOICE_STATUS = {"DRAFT": "draft", "SENT": "sent", "OPEN": "sent", "ISSUED": "sent", "UNPAID": "sent", "OVERDUE": "sent",
                  "PARTIALLY_PAID": "partially_paid", "PARTIAL": "partially_paid", "PAID": "paid",
                  "VOID": "void", "VOIDED": "void", "WRITTEN_OFF": "void"}


def pick(d: dict, *keys, default=None):
    """First present, non-null value among candidate keys (dotted keys reach into nested dicts)."""
    for k in keys:
        cur = d
        for part in k.split("."):
            cur = cur.get(part) if isinstance(cur, dict) else None
            if cur is None:
                break
        if cur is not None:
            return cur
    return default


def num(v) -> float:
    if isinstance(v, dict):
        v = pick(v, "amount", "value", default=0)
    try:
        return float(v or 0)
    except (TypeError, ValueError):
        return 0.0


def day(v) -> str:
    return str(v)[:10] if v else ""


def month_bounds(m: str) -> tuple[str, str]:
    y, mo = map(int, m.split("-"))
    return f"{m}-01", f"{m}-{calendar.monthrange(y, mo)[1]:02d}"


def shift_month(m: str, n: int) -> str:
    y, mo = map(int, m.split("-"))
    idx = y * 12 + mo - 1 + n
    return f"{idx // 12}-{idx % 12 + 1:02d}"


class TabsBilling(BillingAdapter):
    platform = "Tabs"

    def __init__(self, client: TabsClient, cfg: dict, usage_client: TabsUsageClient | None = None):
        self.c = client
        self.cfg = cfg
        self.usage_client = usage_client
        self.paths = {**DEFAULT_PATHS, **cfg.get("paths", {})}
        self.cf = cfg.get("custom_fields", {})   # where portal settings and tags live on Tabs customers
        self._cache: dict = {}

    def _p(self, key, **kw) -> str:
        return self.paths[key].format(**kw)

    def _list(self, key, **params):
        return list(self.c.paginate(self._p(key), **params))

    def _cached(self, key, fn):
        if key not in self._cache:
            self._cache[key] = fn()
        return self._cache[key]

    # ---- normalisers ---------------------------------------------------------------
    def _custom(self, c: dict, name: str):
        fields = pick(c, "customFields", default=[]) or []
        if isinstance(fields, dict):
            return fields.get(name)
        for f in fields:
            if pick(f, "name", "key", "label") == name:
                return pick(f, "value", "values")
        return None

    def _customer(self, c: dict) -> dict:
        ext = pick(c, "externalIds", default=[]) or []
        portal_name = self._custom(c, self.cf.get("portal", "AP Portal"))
        po_req = str(self._custom(c, self.cf.get("po_required", "PO Required")) or "").lower() in ("true", "yes", "1")
        tags = self._custom(c, self.cf.get("tags", "Davero Tags")) or ""
        return {"id": pick(c, "id"), "name": pick(c, "name", "companyName", default=""),
                "external_id": pick(ext[0], "externalId", "id") if ext else pick(c, "externalId"),
                "email": pick(c, "billingContact.email", "email", default=""),
                "tags": [t.strip() for t in (tags if isinstance(tags, list) else str(tags).split(",")) if str(t).strip()],
                "owner": self._custom(c, self.cf.get("owner", "Account Owner")) or "",
                "portal": {"name": str(portal_name).lower(), "po_required": po_req} if portal_name else None}

    @staticmethod
    def _contract(k: dict) -> dict:
        ext = pick(k, "externalIds", default=[]) or []
        processed = pick(k, "isProcessed", "processed")
        status = "processed" if processed or str(pick(k, "status", default="")).upper() == "PROCESSED" else "draft"
        return {"id": pick(k, "id"), "customer_id": pick(k, "customerId", "customer.id"), "name": pick(k, "name", default=""),
                "external_id": pick(ext[0], "externalId", "id") if ext else pick(k, "externalId"),
                "status": status, "start_date": day(pick(k, "startDate", "serviceStartDate")),
                "end_date": day(pick(k, "endDate", "serviceEndDate"))}

    @staticmethod
    def _term(t: dict, contract_id: str) -> dict:
        btype = str(pick(t, "billingType", "type", default="")).upper()
        tiers = pick(t, "tiers", "priceTiers", default=[]) or []
        price = num(pick(t, "price", "amount", "unitPrice")) or (num(pick(tiers[0], "price", "amount")) if tiers else 0.0)
        return {"id": pick(t, "id"), "contract_id": contract_id, "item_id": pick(t, "itemId", "item.id"),
                "billing_type": "unit" if "UNIT" in btype or "USAGE" in btype else "flat",
                "event_type_id": pick(t, "eventTypeId", "eventType.id"), "price": price,
                "frequency": str(pick(t, "recurrence.frequency", "frequency", "billingFrequency", default="")).lower(),
                "service_start": day(pick(t, "serviceStartDate", "startDate")),
                "service_end": day(pick(t, "serviceEndDate", "endDate")),
                "timing": "arrears" if "ARREAR" in str(pick(t, "invoiceTiming", "timing", default="")).upper() else "advance"}

    @staticmethod
    def _invoice(i: dict) -> dict:
        status = INVOICE_STATUS.get(str(pick(i, "status", default="")).upper(), str(pick(i, "status", default="")).lower())
        issue = day(pick(i, "issueDate", "invoiceDate", "date"))
        return {"id": pick(i, "id"), "number": pick(i, "invoiceNumber", "number", default=""),
                "customer_id": pick(i, "customerId", "customer.id"), "contract_id": pick(i, "contractId"),
                "status": status, "issue_date": issue, "due_date": day(pick(i, "dueDate")),
                "total": num(pick(i, "total", "totalAmount", "amount")),
                "amount_due": num(pick(i, "amountDue", "balance", "remainingBalance", "amountRemaining")),
                "po_number": pick(i, "poNumber", "purchaseOrderNumber", default="") or "",
                "period": day(pick(i, "servicePeriodStart", "serviceStartDate", default=issue))[:7]}

    @staticmethod
    def _payment(p: dict) -> dict:
        return {"id": pick(p, "id"), "customer_id": pick(p, "customerId", "customer.id"),
                "invoice_id": pick(p, "invoiceId", "invoice.id"), "amount": num(pick(p, "amount", "total")),
                "date": day(pick(p, "paymentDate", "date", "createdAt")), "method": str(pick(p, "method", "type", default="")).lower()}

    # ---- reads ---------------------------------------------------------------------
    def customers(self):
        return self._cached("customers", lambda: [self._customer(c) for c in self._list("customers")])

    def find_customer(self, name=None, external_id=None):
        if external_id:
            hits = list(self.c.paginate(self._p("customers"), filter=tabs_filter(externalIds__externalId=("eq", external_id))))
            if hits:
                return self._customer(hits[0])
        if name:
            for c in self.c.paginate(self._p("customers"), filter=tabs_filter(name=("eq", name))):
                return self._customer(c)
        return None

    def contracts(self, customer_id=None):
        params = {"filter": tabs_filter(customerId=("eq", customer_id))} if customer_id else {}
        return [self._contract(k) for k in self._list("contracts", **params)]

    def billing_terms(self, contract_id=None):
        ids = [contract_id] if contract_id else [k["id"] for k in self.contracts()]
        out = []
        for cid in ids:
            body = self.c.get(self._p("billing_terms", contract_id=cid)) or []
            rows = body.get("data", body) if isinstance(body, dict) else body
            out += [self._term(t, cid) for t in rows]
        return out

    def items(self):
        return self._cached("items", lambda: [{"id": pick(i, "id"), "name": pick(i, "name", default=""),
                                               "sku": pick(i, "sku", "code", "externalId", "name", default="")}
                                              for i in self._list("items")])

    def event_types(self):
        def load():
            body = self.c.get(self._p("event_types")) or []
            rows = body.get("data", body) if isinstance(body, dict) else body
            metric_map = self.cfg.get("event_type_metrics", {})   # Tabs event type name -> client metric
            return [{"id": pick(e, "id"), "name": pick(e, "name", default=""),
                     "metric": metric_map.get(pick(e, "name", default=""), pick(e, "name", default=""))} for e in rows]
        return self._cached("event_types", load)

    def commitments(self):
        out = []
        for k in self.contracts():
            try:
                body = self.c.get(self._p("contract_commitments", contract_id=k["id"])) or []
            except TabsAPIError as e:
                if e.status == 404:
                    continue
                raise
            rows = body.get("data", body) if isinstance(body, dict) else body
            for m in rows:
                out.append({"id": pick(m, "id"), "contract_id": k["id"], "customer_id": k["customer_id"],
                            "amount": num(pick(m, "amount", "commitmentAmount", "total")),
                            "start_date": day(pick(m, "startDate", default=k["start_date"])),
                            "end_date": day(pick(m, "endDate", default=k["end_date"])),
                            "consumed": num(pick(m, "consumed", "consumedAmount", "usedAmount", "drawdown")),
                            "true_up": bool(pick(m, "trueUp", "isTrueUp", "trueUpEnabled", default=False)),
                            "prepaid": bool(pick(m, "prepaid", "isPrepaid", default=False))})
        return out

    def invoices(self, status=None):
        rows = [self._invoice(i) for i in self._list("invoices")]
        return [i for i in rows if status in (None, i["status"])]

    def payments(self):
        return [self._payment(p) for p in self._list("payments")]

    def revenue(self, start_month, end_month):
        body = self.c.get(self._p("revenue"), startMonth=start_month, endMonth=end_month) or []
        rows = body.get("data", body) if isinstance(body, dict) else body
        cat_map = self.cfg.get("revenue_categories", {})   # Tabs revenue category -> subscription | usage | services
        return [{"customer_id": pick(r, "customerId", "customer.id"), "month": str(pick(r, "month", "period", default=""))[:7],
                 "category": cat_map.get(pick(r, "category", "revenueCategory", default=""), "subscription"),
                 "amount": num(pick(r, "amount", "revenue", "total"))} for r in rows]

    def renewals(self):
        return [{"id": pick(r, "id"), "contract_id": pick(r, "contractId"), "customer_id": pick(r, "customerId"),
                 "end_date": day(pick(r, "endDate", "renewalDate")), "status": str(pick(r, "status", default="")).lower(),
                 "arr": num(pick(r, "arr", "amount", "value"))} for r in self._list("renewals")]

    def cash_forecast(self):
        body = self.c.get(self._p("cash_forecast")) or []
        rows = body.get("data", body) if isinstance(body, dict) else body
        return [{"month": str(pick(r, "month", "period", default=""))[:7], "expected": num(pick(r, "expected", "amount", "total"))}
                for r in rows]

    def usage_history(self, customer_id, event_type_id):
        period = self.cfg["_period"]
        months = [shift_month(period, -n) for n in (3, 2, 1)]
        totals = []
        ks = [k for k in self.contracts(customer_id)]
        for m in months:
            start, end = month_bounds(m)
            total = 0.0
            for k in ks:
                try:
                    body = self.c.get(self._p("contract_usage", contract_id=k["id"]), eventTypeId=event_type_id,
                                      startDate=start, endDate=end) or {}
                except TabsAPIError as e:
                    if e.status == 404:
                        continue
                    raise
                total += num(pick(body, "total", "value", "quantity", default=0)) if isinstance(body, dict) else \
                    sum(num(pick(r, "value", "quantity")) for r in body)
            totals.append(total)
        return totals if any(totals) else []

    # ---- writes ------------------------------------------------------------------------
    def customer_body(self, customer: dict) -> dict:
        body = {"name": customer["name"]}
        if customer.get("email"):
            body["billingContact"] = {"email": customer["email"]}
        if customer.get("external_id"):
            body["externalIds"] = [{"externalId": customer["external_id"], "source": self.cfg.get("external_source", "crm")}]
        return body

    def billing_term_body(self, t: dict) -> dict:
        """Confirm field names against the sandbox (docs/TABS.md)."""
        body = {"itemId": t["item_id"], "billingType": "UNIT" if t["billing_type"] == "unit" else "FLAT",
                "serviceStartDate": t["service_start"], "serviceEndDate": t["service_end"],
                "invoiceTiming": t.get("timing", "advance").upper(), "paymentTerms": t.get("payment_terms", "NET_30"),
                "recurrence": {"frequency": t["frequency"].upper()}, "tiers": [{"price": t["price"]}]}
        if t.get("event_type_id"):
            body["eventTypeId"] = t["event_type_id"]
        if t.get("name"):
            body["name"] = t["name"]
        return body

    def create_contract_draft(self, customer, contract, billing_terms, file_name=None):
        cust_id = customer.get("id") or (self.c.post(self._p("customers"), self.customer_body(customer)) or {}).get("id")
        body = {"name": contract["name"], "customerId": cust_id}
        if contract.get("external_id"):
            body["externalIds"] = [{"externalId": contract["external_id"], "source": self.cfg.get("external_source", "crm")}]
        k = self.c.post(self._p("contracts"), body) or {}
        kid = k.get("id")
        if file_name:
            folder = Path(self.cfg.get("contract_folder", "sample_data/contracts"))
            self.c.upload(self._p("contract_file", contract_id=kid), "file", file_name, (folder / file_name).read_bytes(),
                          mime="application/pdf" if file_name.lower().endswith(".pdf") else "text/plain")
        if not (file_name and self.cfg.get("use_tabs_contract_processing")):
            for t in billing_terms:
                self.c.post(self._p("billing_terms", contract_id=kid), self.billing_term_body(t))
        # Never POST /actions MARK_AS_PROCESSED: a person reviews and processes the contract in Tabs.
        self._cache.clear()

    def post_usage_events(self, events):
        if not self.usage_client:
            raise RuntimeError("Usage events need a TabsUsageClient (config tabs.usage_base_url)")
        results = {"posted": 0, "duplicate": 0}
        for e in events:
            results[self.usage_client.post_event(e)] += 1
        return results

    def create_true_up_draft(self, contract_id, commitment_id, item_id, amount, service_date, note):
        t = {"item_id": item_id, "billing_type": "flat", "service_start": service_date, "service_end": service_date,
             "timing": "arrears", "frequency": "one_time", "price": amount, "name": f"Commitment true-up {commitment_id}: {note}"[:120]}
        self.c.post(self._p("billing_terms", contract_id=contract_id), self.billing_term_body(t))

    def create_credit_memo(self, customer_id, invoice_id, amount, reason):
        memo = self.c.post(self._p("credit_memos"), {"customerId": customer_id, "amount": amount, "memo": reason}) or {}
        self.c.post(self._p("credit_memo_applications", credit_memo_id=memo.get("id")),
                    {"invoiceId": invoice_id, "amount": amount})

    def update_invoice_po(self, customer_id, invoice_id, po_number):
        self.c.put(self._p("invoice_po", customer_id=customer_id, invoice_id=invoice_id), {"poNumber": po_number})

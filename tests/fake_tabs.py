"""An in-memory stand-in for the Tabs External API (v3) and Usage Events API, shaped after the public docs.

It serves the same fictional company as the sandbox sample data, but in Tabs' own field names
(camelCase, payload/success/message envelope, page/limit/totalItems pagination, property:rule:value
filters, custom fields), so the live adapter can be tested end to end without a network or an API key.
Every request is recorded so tests can assert on paths, headers and bodies.
"""
import json
import re
from urllib.parse import parse_qs, urlparse

from tools import build_sample_data as sd

STATUS = {"draft": "DRAFT", "sent": "SENT", "partially_paid": "PARTIALLY_PAID", "paid": "PAID", "void": "VOID"}
CAT = {"subscription": "Subscription", "usage": "Usage", "services": "Professional services"}
MONTHS = ("2026-08", "2026-09", "2026-10")   # usage history months for period 2026-11


def tabs_shaped():
    cust = []
    for c in sd.customers():
        cf = [{"name": "Account Owner", "value": c["owner"]}, {"name": "Davero Tags", "value": ",".join(c["tags"])}]
        if c["portal"]:
            cf += [{"name": "AP Portal", "value": c["portal"]["name"].title()},
                   {"name": "PO Required", "value": str(c["portal"]["po_required"]).lower()}]
        cust.append({"id": c["id"], "name": c["name"], "externalIds": [{"externalId": c["external_id"], "source": "crm"}],
                     "billingContact": {"email": c["email"]}, "customFields": cf})
    contracts = [{"id": k["id"], "customerId": k["customer_id"], "name": k["name"], "isProcessed": k["status"] == "processed",
                  "externalIds": [{"externalId": k["external_id"]}] if k["external_id"] else [],
                  "startDate": k["start_date"], "endDate": k["end_date"]} for k in sd.contracts()]
    terms = {}
    for t in sd.billing_terms():
        terms.setdefault(t["contract_id"], []).append({
            "id": t["id"], "itemId": t["item_id"], "billingType": "UNIT" if t["billing_type"] == "unit" else "FLAT",
            "eventTypeId": t["event_type_id"], "tiers": [{"price": t["price"]}], "recurrence": {"frequency": t["frequency"].upper()},
            "serviceStartDate": t["service_start"], "serviceEndDate": t["service_end"], "invoiceTiming": t["timing"].upper()})
    commitments = {}
    for m in sd.COMMITMENTS:
        commitments.setdefault(m["contract_id"], []).append({
            "id": m["id"], "amount": m["amount"], "startDate": m["start_date"], "endDate": m["end_date"],
            "consumedAmount": m["consumed"], "trueUp": m["true_up"], "prepaid": m["prepaid"]})
    invoices = [{"id": i["id"], "invoiceNumber": i["number"], "customerId": i["customer_id"], "contractId": i["contract_id"],
                 "status": STATUS[i["status"]], "issueDate": i["issue_date"], "dueDate": i["due_date"], "total": i["total"],
                 "amountDue": i["amount_due"], "poNumber": i["po_number"], "servicePeriodStart": i["period"] + "-01"}
                for i in sd.INVOICES]
    payments = [{"id": p["id"], "customerId": p["customer_id"], "invoiceId": p["invoice_id"], "amount": p["amount"],
                 "paymentDate": p["date"], "method": p["method"].upper()} for p in sd.PAYMENTS]
    revenue = [{"customerId": r["customer_id"], "month": r["month"], "category": CAT[r["category"]], "amount": r["amount"]}
               for r in sd.revenue()]
    renewals = [{"id": r["id"], "contractId": r["contract_id"], "customerId": r["customer_id"], "endDate": r["end_date"],
                 "status": r["status"].upper(), "arr": r["arr"]} for r in sd.RENEWALS]
    usage = {}
    ks = {k["id"]: k["customer_id"] for k in sd.contracts()}
    for key, values in sd.USAGE_HISTORY.items():
        cid, evt = key.split("|")
        kid = next(k for k, c in ks.items() if c == cid)
        for m, v in zip(MONTHS, values):
            usage[(kid, evt, m)] = v
    return {"customers": cust, "contracts": contracts, "terms": terms, "commitments": commitments, "invoices": invoices,
            "payments": payments, "revenue": revenue, "renewals": renewals, "usage": usage,
            "items": [{"id": i["id"], "name": i["name"], "sku": i["sku"]} for i in sd.ITEMS],
            "event_types": [{"id": e["id"], "name": e["name"]} for e in sd.EVENT_TYPES],
            "cash_forecast": [{"month": "2026-12", "amount": 62000}, {"month": "2027-01", "amount": 71000},
                              {"month": "2027-02", "amount": 69000}],
            "credit_memos": [], "events": {}}


def match(record: dict, flt: str) -> bool:
    for cond in [c for c in (flt or "").split(",") if c]:
        prop, rule, value = cond.split(":", 2)
        value = value.strip('"')
        if prop == "externalIds.externalId":
            actual = [x.get("externalId") for x in record.get("externalIds", [])]
            ok = value in actual
        else:
            ok = str(record.get(prop)) == value
        if (rule == "eq" and not ok) or (rule == "neq" and ok):
            return False
    return True


class FakeTabs:
    """Callable transport: (method, url, headers, body, timeout) -> (status, headers, bytes)."""

    def __init__(self):
        self.d = tabs_shaped()
        self.requests: list[dict] = []
        self.fail_next: list[tuple] = []     # [(status, retry_after)] returned before handling the next request
        self.page_size = None                # force a server-side page size to exercise pagination
        self.seq = 0

    # helpers for tests
    def calls(self, method, path_prefix):
        return [r for r in self.requests if r["method"] == method and r["path"].startswith(path_prefix)]

    def _ok(self, payload, status=200):
        return status, {}, json.dumps({"payload": payload, "success": True, "message": "OK"}).encode()

    def _err(self, status, code, message):
        return status, {}, json.dumps({"payload": None, "success": False, "message": message,
                                       "error": {"code": code, "message": message}}).encode()

    def _page(self, rows, q):
        page, limit = int(q.get("page", 1)), int(q.get("limit", 50))
        if self.page_size:
            limit = self.page_size
        rows = [r for r in rows if match(r, q.get("filter", ""))]
        return self._ok({"data": rows[(page - 1) * limit: page * limit], "currentPage": page, "limit": limit,
                         "totalItems": len(rows)})

    def __call__(self, method, url, headers, body, timeout):
        u = urlparse(url)
        q = {k: v[0] for k, v in parse_qs(u.query).items()}
        ctype = headers.get("Content-Type", "")
        parsed = json.loads(body) if body and ctype.startswith("application/json") else body
        self.requests.append({"method": method, "host": u.netloc, "path": u.path, "query": q, "headers": headers, "body": parsed})
        if self.fail_next:
            status, retry_after = self.fail_next.pop(0)
            return status, ({"Retry-After": str(retry_after)} if retry_after is not None else {}), b""
        if headers.get("Authorization") != "test-key":
            return self._err(401, "UNAUTHORIZED", "Invalid API key")
        p, d = u.path, self.d

        # ---- usage events host ----
        if u.netloc.startswith("usage"):
            if method == "POST" and p == "/v1/events":
                key = parsed["idempotencyKey"]
                if key in d["events"]:
                    return self._err(400, "DUPLICATE_IDEMPOTENCY_KEY", "Duplicate idempotency key")
                d["events"][key] = parsed
                return self._ok({"events": [parsed]})
            return self._err(404, "NOT_FOUND", p)

        # ---- reads ----
        if method == "GET":
            simple = {"/v3/customers": "customers", "/v3/contracts": "contracts", "/v3/items": "items",
                      "/v3/invoices": "invoices", "/v3/payments": "payments", "/v3/renewals": "renewals",
                      "/v3/credit-memos": "credit_memos"}
            if p in simple:
                return self._page(d[simple[p]], q)
            if p == "/v3/events/types":
                return self._ok(d["event_types"])
            if p == "/v3/revenue":
                return self._ok([r for r in d["revenue"] if q["startMonth"] <= r["month"] <= q["endMonth"]])
            if p == "/v3/reports/cash-forecasting":
                return self._ok(d["cash_forecast"])
            m = re.fullmatch(r"/v3/contracts/([^/]+)/(billing-terms|commitments|usage)", p)
            if m:
                kid, what = m.groups()
                if what == "billing-terms":
                    return self._ok(d["terms"].get(kid, []))
                if what == "commitments":
                    return self._ok(d["commitments"].get(kid, []))
                return self._ok({"total": d["usage"].get((kid, q.get("eventTypeId"), q.get("startDate", "")[:7]), 0)})
            m = re.fullmatch(r"/v3/jobs/([^/]+)", p)
            if m:
                return self._ok({"id": m.group(1), "status": "SUCCESS"})
            return self._err(404, "NOT_FOUND", p)

        # ---- writes ----
        self.seq += 1
        new_id = lambda prefix: f"{prefix}_new{self.seq}"
        if method == "POST" and p == "/v3/customers":
            c = {**parsed, "id": new_id("cust"), "customFields": []}
            d["customers"].append(c)
            return self._ok(c, 201)
        if method == "POST" and p == "/v3/contracts":
            k = {**parsed, "id": new_id("con"), "isProcessed": False}
            d["contracts"].append(k)
            return self._ok(k, 201)
        m = re.fullmatch(r"/v3/contracts/([^/]+)/(file|billing-terms|actions)", p)
        if method == "POST" and m:
            kid, what = m.groups()
            if what == "file":
                assert ctype.startswith("multipart/form-data")
                return self._ok({"id": kid, "file": "uploaded"}, 201)
            if what == "billing-terms":
                t = {**parsed, "id": new_id("bt")}
                d["terms"].setdefault(kid, []).append(t)
                return self._ok(t, 201)
            return self._ok({"id": kid})
        if method == "POST" and p == "/v3/credit-memos":
            cm = {**parsed, "id": new_id("cm")}
            d["credit_memos"].append(cm)
            return self._ok(cm, 201)
        m = re.fullmatch(r"/v3/credit-memos/([^/]+)/applications", p)
        if method == "POST" and m:
            for i in d["invoices"]:
                if i["id"] == parsed["invoiceId"]:
                    i["amountDue"] = round(i["amountDue"] - parsed["amount"], 2)
                    if i["amountDue"] <= 0:
                        i["status"] = "PAID"
            return self._ok({"creditMemoId": m.group(1), **parsed}, 201)
        m = re.fullmatch(r"/v3/customers/([^/]+)/invoices/([^/]+)/po-number", p)
        if method == "PUT" and m:
            for i in d["invoices"]:
                if i["id"] == m.group(2):
                    i["poNumber"] = parsed["poNumber"]
            return self._ok({"id": m.group(2)})
        return self._err(404, "NOT_FOUND", p)

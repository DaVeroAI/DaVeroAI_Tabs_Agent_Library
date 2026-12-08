"""Builds the sandbox sample data: Northwind Metrics, a fictional usage-based SaaS company billing in Tabs.

Period under review: November 2026 (as of 5 December 2026). Every agent has edge cases planted in the
data, and tests/test_agents.py checks that each one is caught. All names and numbers are invented.

    python tools/build_sample_data.py      # writes sample_data/
"""
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "sample_data"


def customers():
    c = lambda i, name, tags=(), portal=None, owner="csm.alex": {
        "id": f"cust_{i:02d}", "name": name, "external_id": f"acct-{i:03d}", "email": f"ap@{name.split()[0].lower()}.example",
        "tags": list(tags), "owner": owner, "portal": portal}
    return [
        c(1, "Contoso Ltd", portal={"name": "coupa", "po_required": True}),
        c(2, "Fabrikam Inc"),
        c(3, "Globex Corp", owner="csm.priya"),
        c(4, "Initech"),
        c(5, "Umbrella Health", portal={"name": "ariba", "po_required": True}, owner="csm.priya"),
        c(6, "Stark Industries", tags=("strategic",)),
        c(7, "Soylent Co"),
        c(8, "Pied Piper", owner="csm.priya"),
    ]


ITEMS = [
    {"id": "itm_plat", "name": "Platform subscription", "sku": "PLAT"},
    {"id": "itm_seat", "name": "Seats", "sku": "SEAT"},
    {"id": "itm_api", "name": "API calls", "sku": "API-CALLS"},
    {"id": "itm_rows", "name": "Rows processed", "sku": "ROWS"},
    {"id": "itm_impl", "name": "Implementation", "sku": "IMPL"},
    {"id": "itm_trueup", "name": "Commitment true-up", "sku": "TRUEUP"},
]   # no DATA-EXPORT item: agent 4 must catch it (items cannot be created through the Tabs API)

EVENT_TYPES = [
    {"id": "evt_api", "name": "API calls", "metric": "api_calls"},
    {"id": "evt_rows", "name": "Rows processed", "metric": "rows_processed"},
]   # no gpu_minutes event type: agent 3 must catch it


def contracts():
    k = lambda i, cust, start, end, status="processed", ext=None: {
        "id": f"con_{i:02d}", "customer_id": cust, "name": f"Order form {i:02d}", "external_id": ext,
        "status": status, "start_date": start, "end_date": end}
    return [
        k(1, "cust_01", "2026-01-01", "2026-12-31"),
        k(2, "cust_02", "2026-01-01", "2026-12-31"),
        k(3, "cust_03", "2026-04-01", "2027-03-31"),
        k(4, "cust_04", "2026-01-16", "2027-01-15"),
        k(5, "cust_05", "2026-01-01", "2026-12-31"),
        k(6, "cust_06", "2026-07-01", "2027-06-30"),
        k(7, "cust_07", "2025-11-01", "2026-10-31"),
        k(8, "cust_08", "2026-11-01", "2027-10-31"),
        # Initech renewal: uploaded and read by Tabs' own contract processing, awaiting review (agent 4 verifies it)
        k(9, "cust_04", "2027-01-16", "2028-01-15", status="draft", ext="D-3005"),
    ]


def billing_terms():
    flat = lambda c, price, freq="monthly": {"id": f"bt_{c}_plat", "contract_id": f"con_{c}", "item_id": "itm_plat",
                                            "billing_type": "flat", "event_type_id": None, "price": price, "frequency": freq,
                                            "timing": "advance"}
    unit = lambda c, evt, price: {"id": f"bt_{c}_{evt}", "contract_id": f"con_{c}",
                                  "item_id": "itm_api" if evt == "evt_api" else "itm_rows", "billing_type": "unit",
                                  "event_type_id": evt, "price": price, "frequency": "monthly", "timing": "arrears"}
    terms = [flat("01", 9000), flat("02", 5000), flat("03", 6000), flat("04", 5000), flat("05", 6000), flat("06", 15000),
             flat("07", 2500), flat("08", 3000), flat("09", 5000, "monthly"),
             unit("02", "evt_api", 0.002), unit("03", "evt_rows", 0.0005), unit("04", "evt_api", 0.002),
             unit("06", "evt_api", 0.0015), unit("07", "evt_api", 0.002), unit("08", "evt_rows", 0.0005),
             unit("09", "evt_api", 0.002)]
    ks = {k["id"]: k for k in contracts()}
    for t in terms:
        t["service_start"], t["service_end"] = ks[t["contract_id"]]["start_date"], ks[t["contract_id"]]["end_date"]
    return terms


COMMITMENTS = [
    # overage, Tabs will not true-up -> agent 2 drafts a true-up
    {"id": "cm_02", "contract_id": "con_02", "customer_id": "cust_02", "amount": 120000, "start_date": "2026-01-01",
     "end_date": "2026-12-31", "consumed": 118000, "true_up": False, "prepaid": True},
    # large overage on a strategic account -> true-up needs a second approver
    {"id": "cm_06", "contract_id": "con_06", "customer_id": "cust_06", "amount": 60000, "start_date": "2026-07-01",
     "end_date": "2027-06-30", "consumed": 52000, "true_up": False, "prepaid": False},
    # under-consuming -> breakage risk, tell the CSM
    {"id": "cm_03", "contract_id": "con_03", "customer_id": "cust_03", "amount": 200000, "start_date": "2026-04-01",
     "end_date": "2027-03-31", "consumed": 60000, "true_up": False, "prepaid": True},
    # small overage, but Tabs trues up itself; ends within 60 days with the renewal still open
    {"id": "cm_04", "contract_id": "con_04", "customer_id": "cust_04", "amount": 50000, "start_date": "2026-01-16",
     "end_date": "2027-01-15", "consumed": 46000, "true_up": True, "prepaid": False},
    # on track, ends soon, renewal already signed -> nothing to do
    {"id": "cm_05", "contract_id": "con_05", "customer_id": "cust_05", "amount": 30000, "start_date": "2026-01-01",
     "end_date": "2026-12-31", "consumed": 27000, "true_up": False, "prepaid": True},
]

RENEWALS = [
    {"id": "ren_01", "contract_id": "con_01", "customer_id": "cust_01", "end_date": "2026-12-31", "status": "open", "arr": 108000},
    {"id": "ren_04", "contract_id": "con_04", "customer_id": "cust_04", "end_date": "2027-01-15", "status": "open", "arr": 60000},
    {"id": "ren_05", "contract_id": "con_05", "customer_id": "cust_05", "end_date": "2026-12-31", "status": "signed", "arr": 72000},
    {"id": "ren_06", "contract_id": "con_06", "customer_id": "cust_06", "end_date": "2027-06-30", "status": "open", "arr": 180000},
]


def revenue():
    rows = []
    add = lambda cust, cat, amounts: rows.extend(
        {"customer_id": cust, "month": m, "category": cat, "amount": a}
        for m, a in zip(("2026-09", "2026-10", "2026-11"), amounts) if a)
    add("cust_01", "subscription", (9000, 9000, 9000))
    add("cust_02", "subscription", (5000, 5000, 5000)); add("cust_02", "usage", (10000, 10400, 10200))
    add("cust_03", "subscription", (8000, 8000, 6000)); add("cust_03", "usage", (4000, 4000, 3900))   # contraction
    add("cust_04", "subscription", (4000, 4000, 5000)); add("cust_04", "usage", (2000, 2200, 2400))   # expansion
    add("cust_05", "subscription", (6000, 6000, 6000))
    add("cust_06", "subscription", (15000, 15000, 15000)); add("cust_06", "usage", (4500, 4650, 4950))
    add("cust_07", "subscription", (2500, 2500, 0))                                                   # churned
    add("cust_08", "subscription", (0, 0, 3000))                                                      # new
    add("cust_08", "services", (0, 0, 2500))                                                          # implementation: not ARR
    return rows


def inv(n, cust, status, issue, due, total, amount_due, po="", period=None, contract=None):
    return {"id": f"inv_{n}", "number": f"INV-{n}", "customer_id": cust, "contract_id": contract, "status": status,
            "issue_date": issue, "due_date": due, "total": total, "amount_due": amount_due, "po_number": po,
            "period": period or issue[:7]}


INVOICES = [
    inv(2950, "cust_06", "partially_paid", "2026-08-01", "2026-08-31", 19500, 15000),            # > 90 days past due
    inv(3001, "cust_01", "sent", "2026-12-01", "2026-12-31", 9000, 9000, po="PO-7781"),          # portal: submit
    inv(3002, "cust_01", "sent", "2026-11-01", "2026-12-01", 9000, 9000, po=""),                 # portal: PO missing
    inv(3003, "cust_05", "sent", "2026-11-01", "2026-12-01", 6000, 6000, po="PO-UH-55"),         # portal: rejected
    inv(3004, "cust_05", "sent", "2026-10-01", "2026-10-31", 6000, 6000, po="PO-UH-55"),         # portal: approved, unpaid
    inv(3005, "cust_02", "partially_paid", "2026-11-01", "2026-12-01", 15400, 25),               # short-paid by a bank fee
    inv(3006, "cust_03", "paid", "2026-11-01", "2026-12-01", 12000, 0, period="2026-10"),        # October usage: closed
    inv(3007, "cust_04", "paid", "2026-11-01", "2026-12-01", 6200, 0),
    inv(3008, "cust_08", "sent", "2026-11-01", "2026-12-01", 5500, 5500),
    inv(3009, "cust_06", "sent", "2026-11-01", "2026-12-01", 19800, 19800),
    inv(3010, "cust_03", "draft", "2026-11-20", "2026-12-20", 3900, 3900),                       # stale draft
]

PAYMENTS = [
    {"id": "pay_501", "customer_id": "cust_02", "invoice_id": "inv_3005", "amount": 15375, "date": "2026-11-28", "method": "wire"},
    {"id": "pay_502", "customer_id": "cust_04", "invoice_id": "inv_3007", "amount": 6200, "date": "2026-11-15", "method": "ach"},
    {"id": "pay_503", "customer_id": "cust_06", "invoice_id": "inv_2950", "amount": 4500, "date": "2026-09-15", "method": "wire"},
    {"id": "pay_505", "customer_id": "cust_03", "invoice_id": None, "amount": 9800, "date": "2026-11-30", "method": "wire"},  # unapplied
    {"id": "pay_506", "customer_id": "cust_03", "invoice_id": "inv_3006", "amount": 12000, "date": "2026-11-20", "method": "ach"},
]

USAGE_HISTORY = {   # monthly totals, Aug-Oct
    "cust_02|evt_api": [5000000, 5200000, 5100000],
    "cust_03|evt_rows": [8000000, 8000000, 7800000],
    "cust_04|evt_api": [1000000, 1100000, 1000000],
    "cust_06|evt_api": [3000000, 3100000, 3200000],
}

USAGE_FEED = [
    {"event_id": "E-1001", "account_id": "acct-002", "metric": "api_calls", "quantity": 2600000, "timestamp": "2026-11-10T08:00:00Z"},
    {"event_id": "E-1002", "account_id": "acct-002", "metric": "api_calls", "quantity": 2500000, "timestamp": "2026-11-20T08:00:00Z"},
    {"event_id": "E-1002", "account_id": "acct-002", "metric": "api_calls", "quantity": 2500000, "timestamp": "2026-11-20T08:00:00Z"},  # duplicate
    {"event_id": "E-1003", "account_id": "acct-004", "metric": "api_calls", "quantity": 2400000, "timestamp": "2026-11-12T08:00:00Z"},
    {"event_id": "E-1004", "account_id": "acct-004", "metric": "api_calls", "quantity": 1600000, "timestamp": "2026-11-25T08:00:00Z"},  # spike
    {"event_id": "E-1005", "account_id": "acct-003", "metric": "rows_processed", "quantity": 7800000, "timestamp": "2026-11-15T08:00:00Z"},
    {"event_id": "E-1006", "account_id": "acct-006", "metric": "api_calls", "quantity": 3300000, "timestamp": "2026-11-18T08:00:00Z"},
    {"event_id": "E-1007", "account_id": "acct-999", "metric": "api_calls", "quantity": 50000, "timestamp": "2026-11-18T08:00:00Z"},     # unknown customer
    {"event_id": "E-1008", "account_id": "acct-002", "metric": "gpu_minutes", "quantity": 1200, "timestamp": "2026-11-18T08:00:00Z"},   # unknown metric
    {"event_id": "E-1009", "account_id": "acct-007", "metric": "api_calls", "quantity": 200000, "timestamp": "2026-11-05T08:00:00Z"},   # contract ended
    {"event_id": "E-1010", "account_id": "acct-006", "metric": "api_calls", "quantity": -5000, "timestamp": "2026-11-21T08:00:00Z"},    # negative
    {"event_id": "E-1011", "account_id": "acct-003", "metric": "rows_processed", "quantity": 400000, "timestamp": "2026-10-28T08:00:00Z"},  # late
    {"event_id": "E-1012", "account_id": "acct-008", "metric": "rows_processed", "quantity": 1000000, "timestamp": "2026-11-22T08:00:00Z"},  # new customer
]

PORTAL_SUBMISSIONS = [
    {"invoice_id": "inv_3003", "portal": "ariba", "status": "rejected", "reason": "Invoice total exceeds remaining PO balance",
     "updated": "2026-11-04"},
    {"invoice_id": "inv_3004", "portal": "ariba", "status": "approved", "reason": "", "updated": "2026-10-10"},
]

PRICE_BOOK = {
    "PLAT": {"list_price": 8000, "unit": "month"},
    "SEAT": {"list_price": 50, "unit": "month"},
    "API-CALLS": {"list_price": 0.002, "unit": "usage"},
    "ROWS": {"list_price": 0.0005, "unit": "usage"},
    "DATA-EXPORT": {"list_price": 1500, "unit": "month"},
    "IMPL": {"list_price": 10000, "unit": "one-time"},
}


def deal(i, name, account, lines, stage="closed_won", contract=True, freq="monthly", start="2026-12-01", term=12):
    return {"deal_id": f"D-{i}", "customer_name": name, "account_id": account, "stage": stage, "owner": "ae.jordan",
            "contract_ref": f"OF-{i}.txt" if contract else "", "start_date": start, "term_months": term,
            "billing_frequency": freq, "lines": [{"sku": s, "qty": q, "unit_price": p} for s, q, p in lines]}


DEALS = [
    deal(3001, "Hooli Inc", "acct-010", [("PLAT", 1, 7000), ("API-CALLS", 1, 0.002)]),                       # clean
    deal(3002, "Wayne Analytics", "acct-011", [("PLAT", 1, 6000)]),                                            # contract says 5,000
    deal(3003, "Massive Dynamic", "acct-012", [("PLAT", 1, 8000), ("DATA-EXPORT", 1, 1500)]),                 # no Tabs item
    deal(3004, "Cyberdyne Systems", "acct-013", [("PLAT", 1, 8000)], contract=False),                         # no contract
    deal(3005, "Initech", "acct-004", [("PLAT", 1, 5000), ("API-CALLS", 1, 0.002)], freq="quarterly",
         start="2027-01-16"),                                                                                  # renewal: Tabs read it as monthly
    deal(3006, "Acme Robotics", "acct-014", [("PLAT", 1, 8000)], stage="negotiation"),                        # not closed-won
]


def order_form(d, overrides=None, special="none"):
    o = overrides or {}
    lines = "\n".join(f"Line: {l['sku']} | Qty: {l['qty']} | Unit price: {o.get(l['sku'], l['unit_price'])}" for l in d["lines"])
    return (f"ORDER FORM {d['contract_ref'][:-4]}\nCustomer: {d['customer_name']}\nStart date: {d['start_date']}\n"
            f"Term (months): {d['term_months']}\nBilling frequency: {d['billing_frequency']}\nPayment terms: Net 30\n"
            f"{lines}\nSpecial terms: {special}\nSigned: yes\n")


def main():
    OUT.mkdir(exist_ok=True)
    (OUT / "contracts").mkdir(exist_ok=True)
    tabs = {"merchant": {"id": "mer_northwind", "name": "Northwind Metrics"}, "customers": customers(), "items": ITEMS,
            "event_types": EVENT_TYPES, "contracts": contracts(), "billing_terms": billing_terms(),
            "commitments": COMMITMENTS, "renewals": RENEWALS, "revenue": revenue(), "invoices": INVOICES,
            "payments": PAYMENTS, "credit_memos": [], "usage_history": USAGE_HISTORY, "usage_posted": [],
            "cash_forecast": [{"month": "2026-12", "expected": 62000}, {"month": "2027-01", "expected": 71000},
                              {"month": "2027-02", "expected": 69000}]}
    files = {"tabs.json": tabs, "crm.json": {"deals": DEALS, "price_book": PRICE_BOOK},
             "usage_feed.json": {"events": USAGE_FEED}, "portals.json": {"submissions": PORTAL_SUBMISSIONS}}
    for name, data in files.items():
        (OUT / name).write_text(json.dumps(data, indent=1))
    by = {d["deal_id"]: d for d in DEALS}
    forms = {"OF-3001.txt": order_form(by["D-3001"]),
             "OF-3002.txt": order_form(by["D-3002"], {"PLAT": 5000},
                                       special="Customer may terminate for convenience with 30 days notice"),
             "OF-3003.txt": order_form(by["D-3003"]),
             "OF-3005.txt": order_form(by["D-3005"])}
    for name, text in forms.items():
        (OUT / "contracts" / name).write_text(text)
    print(f"Sample data written to {OUT}")


if __name__ == "__main__":
    main()

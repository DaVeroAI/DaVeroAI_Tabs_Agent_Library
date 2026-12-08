"""Agent 3 · Usage feed into Tabs."""
from ..adapters.tabs.client import idempotency_key
from ..core.agent import Agent, AgentCard


class UsageFeedAgent(Agent):
    card = AgentCard(
        id=3, name="Usage feed", family="Contract-to-cash",
        purpose="Every billable unit reaches Tabs once, on the right customer and meter, before the hourly invoice run",
        trigger="Usage lands in the client's warehouse (daily), and a final pass before month-end invoicing",
        reads="Client usage table, Tabs customers, event types, billing terms, invoices, usage history",
        writes="Usage events in Tabs (POST /v1/events, one idempotency key per source event)",
        steps=["Read the client's usage and remove duplicate source events",
               "Map each account to a Tabs customer and each metric to a Tabs event type",
               "Reject negative values; hold events no billing term covers or that fall in an invoiced period",
               "Compare each customer's month with its 3-month history and flag spikes and drops",
               "Post clean events with deterministic idempotency keys, so a re-run can never bill twice"],
        approver="Billing lead", default_tier=1,
        exceptions=["Duplicate source event", "Account not mapped to a Tabs customer", "Metric with no Tabs event type",
                    "Negative value", "No billing term covers the event date (would not bill)",
                    "Event in a month already invoiced", "Usage spike or drop", "New customer with no history"],
        evidence="Events posted with their idempotency keys, events held back and why, value by customer",
        kpis=["Unbilled usage recovered", "Credits issued for usage errors", "Hours from usage close to invoice"],
        builds_on="Tabs Usage Events API (de-duplication for 45 days, hourly invoice recalculation)",
        discovery_questions=["Where does usage come from (warehouse, product events, files) and how late can it arrive?",
                             "How does the client's account id map to the Tabs customer?",
                             "What happens today when usage arrives after the invoice has gone out?"],
        auto_actions={"post_usage_events"},
    )

    def execute(self):
        b = self.billing
        by_ext = {c["external_id"]: c for c in b.customers() if c.get("external_id")}
        etypes = {e["metric"]: e for e in b.event_types()}
        contracts = {k["id"]: k for k in b.contracts()}
        terms = [t for t in b.billing_terms() if t["billing_type"] == "unit"]
        closed = {(i["customer_id"], i["period"]) for i in b.invoices() if i["status"] in ("sent", "partially_paid", "paid")}
        spike = float(self.setting("usage_spike_ratio", 2.0))
        namespace = self.ctx.config.get("client", "client")
        seen, groups, held = set(), {}, 0
        events = self.usage.events(self.period)
        for e in events:
            ref = e["event_id"]
            if ref in seen:
                self.flag("duplicate_event", f"Source event {ref} appears more than once; sent once", ref, "info")
                continue
            seen.add(ref)
            cust = by_ext.get(e["account_id"])
            et = etypes.get(e["metric"])
            day = e["timestamp"][:10]
            if not cust:
                self.flag("unmapped_account", f"{e['quantity']:,} {e['metric']} for account {e['account_id']}, which maps to no Tabs customer", ref)
            elif not et:
                self.flag("unknown_metric", f"{cust['name']}: metric '{e['metric']}' has no Tabs event type", ref)
            elif e["quantity"] < 0:
                self.flag("negative_value", f"{cust['name']}: {e['quantity']:,} {e['metric']} is negative; corrections go through a credit memo", ref)
            else:
                term = next((t for t in terms if t["event_type_id"] == et["id"]
                             and contracts.get(t["contract_id"], {}).get("customer_id") == cust["id"]
                             and t["service_start"] <= day <= t["service_end"]), None)
                if not term:
                    self.flag("outside_service_period", f"{cust['name']}: {e['quantity']:,} {e['metric']} on {day} is not covered by "
                              f"any billing term, so Tabs would not bill it", ref)
                elif (cust["id"], day[:7]) in closed and day[:7] < self.period:
                    self.flag("late_event_closed_period", f"{cust['name']}: {e['quantity']:,} {e['metric']} dated {day} belongs to "
                              f"{day[:7]}, which is already invoiced; decide on a re-bill or next-invoice adjustment", ref)
                else:
                    g = groups.setdefault((cust["id"], et["id"]), {"customer": cust, "etype": et, "price": term["price"], "events": []})
                    g["events"].append({"customerId": cust["id"], "eventTypeId": et["id"], "datetime": e["timestamp"],
                                        "value": e["quantity"], "idempotencyKey": idempotency_key(namespace, ref),
                                        "metaData": {"source_event_id": ref}})
                    continue
            held += 1

        posted_value = 0.0
        for (cid, eid), g in sorted(groups.items()):
            units = sum(x["value"] for x in g["events"])
            value = round(units * g["price"], 2)
            hist = b.usage_history(cid, eid)
            avg = sum(hist) / len(hist) if hist else 0
            conf, note = 0.97, ""
            if not hist:
                conf, note = 0.85, "; new customer with no history"
                self.flag("no_history", f"{g['customer']['name']}: first month of {g['etype']['name']}, {units:,} units", cid, "info")
            elif units / avg > spike or units / avg < 1 / spike:
                conf, note = 0.6, f"; {units / avg:.1f}x the 3-month average"
                self.flag("usage_spike", f"{g['customer']['name']}: {units:,} {g['etype']['name']} vs 3-month average {avg:,.0f} "
                          f"({units / avg:.1f}x)", cid)
            posted_value += value
            self.propose("billing", "post_usage_events", {"events": g["events"]},
                         f"Send {len(g['events'])} {g['etype']['name']} event(s), {units:,} units (~${value:,.2f}) for "
                         f"{g['customer']['name']}{note}", confidence=conf, amount=value, ref=f"{g['customer']['name']} {g['etype']['name']}")
        self.report = {"source_events": len(events), "customers": len({k[0] for k in groups}), "events_held_back": held,
                       "usage_value": round(posted_value, 2)}

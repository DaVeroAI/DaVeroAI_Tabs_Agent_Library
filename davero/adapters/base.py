"""Adapter interfaces: the data model the five Tabs agents are written against.

Agents only ever call these methods. The mock adapters (mock.py) implement them on sample data so
every agent runs end to end offline; the live adapters (tabs/) implement them on the Tabs API.

Records are plain dicts with these normalised fields (the Tabs adapter maps Tabs' own field names):

  customer     id, name, external_id, email, tags[], owner, portal {name, po_required} | None
  contract     id, customer_id, name, external_id, status (draft | processed), start_date, end_date
  billing_term id, contract_id, item_id, billing_type (flat | unit), event_type_id, price, frequency,
               service_start, service_end, timing (advance | arrears)
  item         id, name, sku
  event_type   id, name, metric
  commitment   id, contract_id, customer_id, amount, start_date, end_date, consumed, true_up, prepaid
  invoice      id, number, customer_id, contract_id, status (draft | sent | partially_paid | paid | void),
               issue_date, due_date, total, amount_due, po_number, period (YYYY-MM service month)
  payment      id, customer_id, invoice_id | None, amount, date, method
  revenue row  customer_id, month (YYYY-MM), category (subscription | usage | services), amount
  renewal      id, contract_id, customer_id, end_date, status, arr
"""
from __future__ import annotations


class CRMAdapter:
    """Salesforce or HubSpot."""

    def closed_won_deals(self) -> list[dict]:
        """deal_id, customer_name, account_id, contract_ref, lines[{sku, qty, unit_price}], start_date,
        term_months, billing_frequency, stage, owner"""
        raise NotImplementedError

    def contract_text(self, ref: str) -> str: raise NotImplementedError
    def price_book(self) -> dict: raise NotImplementedError


class BillingAdapter:
    """Tabs."""
    platform = "Tabs"

    # ---- reads (the MCP connector exposes the same reads) ----------------------------
    def customers(self) -> list[dict]: raise NotImplementedError
    def find_customer(self, name: str | None = None, external_id: str | None = None) -> dict | None: raise NotImplementedError
    def contracts(self, customer_id: str | None = None) -> list[dict]: raise NotImplementedError
    def billing_terms(self, contract_id: str | None = None) -> list[dict]: raise NotImplementedError
    def items(self) -> list[dict]: raise NotImplementedError
    def event_types(self) -> list[dict]: raise NotImplementedError
    def commitments(self) -> list[dict]: raise NotImplementedError
    def invoices(self, status: str | None = None) -> list[dict]: raise NotImplementedError
    def payments(self) -> list[dict]: raise NotImplementedError
    def revenue(self, start_month: str, end_month: str) -> list[dict]: raise NotImplementedError
    def renewals(self) -> list[dict]: raise NotImplementedError
    def cash_forecast(self) -> list[dict]:
        """[{month, expected}]"""
        raise NotImplementedError

    def usage_history(self, customer_id: str, event_type_id: str) -> list[float]:
        """Monthly totals for the last three months, oldest first."""
        raise NotImplementedError

    # ---- writes (only ever called by the control plane, after approval or within tier-2 limits) ----
    def create_contract_draft(self, customer: dict, contract: dict, billing_terms: list[dict],
                              file_name: str | None = None) -> None:
        """Create the customer if new, then the contract, its file and billing terms. Never marks it processed."""
        raise NotImplementedError

    def post_usage_events(self, events: list[dict]) -> None:
        """events: [{customerId, eventTypeId, datetime, value, idempotencyKey, differentiator?, metaData?}]"""
        raise NotImplementedError

    def create_true_up_draft(self, contract_id: str, commitment_id: str, item_id: str, amount: float,
                             service_date: str, note: str) -> None: raise NotImplementedError
    def create_credit_memo(self, customer_id: str, invoice_id: str, amount: float, reason: str) -> None: raise NotImplementedError
    def update_invoice_po(self, customer_id: str, invoice_id: str, po_number: str) -> None: raise NotImplementedError


class UsageFeedAdapter:
    """The client's product usage data (warehouse table, event stream or file drop)."""

    def events(self, period: str) -> list[dict]:
        """event_id, account_id (the client's own customer key), metric, quantity, timestamp (ISO-8601)"""
        raise NotImplementedError


class PortalAdapter:
    """Customer AP portals: Coupa, SAP Ariba, Tungsten, Basware..."""

    def submissions(self) -> list[dict]:
        """invoice_id, portal, status (submitted | approved | rejected | paid), reason, updated"""
        raise NotImplementedError

    def submit_invoice(self, portal: str, customer_id: str, invoice_id: str, po_number: str) -> None: raise NotImplementedError


class CommsAdapter:
    """Slack and email."""

    def notify(self, channel: str, text: str) -> None: raise NotImplementedError
    def send_email(self, to: str, subject: str, body: str, ref: str = "") -> None: raise NotImplementedError


class ReportingAdapter:
    def publish_pack(self, period: str, path: str, recipients: list[str]) -> None: raise NotImplementedError

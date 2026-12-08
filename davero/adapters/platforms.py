"""Client systems around Tabs: skeletons to be completed per client engagement.

Each class implements an interface from base.py. Fill in the methods with the system's API (or its MCP
server / native integration), using the client's sandbox credentials first. Endpoints are deliberately not
guessed here: confirm them during discovery.

Credentials come from environment variables or a secrets manager, never from config files. Scope each
credential to the actions on the agent cards that use it (least privilege).
"""
from __future__ import annotations

from .base import CRMAdapter, PortalAdapter, UsageFeedAdapter


class _NotConnected:
    system = "unconnected"

    def _todo(self, method: str):
        raise NotImplementedError(
            f"{type(self).__name__}.{method} is not connected yet. Map it to the {self.system} API during "
            f"discovery, then run the agent's replay tests against the client's sandbox.")


class SalesforceCRM(_NotConnected, CRMAdapter):
    """Closed-won opportunities, products and the signed order form (Files / DocuSign). Agent 4."""
    system = "Salesforce"

    def closed_won_deals(self):
        self._todo("closed_won_deals")


class HubSpotCRM(_NotConnected, CRMAdapter):
    """Closed-won deals, line items and attachments. Agent 4."""
    system = "HubSpot"

    def closed_won_deals(self):
        self._todo("closed_won_deals")


class WarehouseUsageFeed(_NotConnected, UsageFeedAdapter):
    """Snowflake, BigQuery or Databricks usage table: one row per metered event. Agent 3."""
    system = "the client's data warehouse"

    def events(self, period):
        self._todo("events")


class CoupaPortal(_NotConnected, PortalAdapter):
    """Coupa Supplier Portal (cXML invoice or the supplier API). Agent 5."""
    system = "Coupa"

    def submit_invoice(self, portal, customer_id, invoice_id, po_number):
        self._todo("submit_invoice")


class AribaPortal(_NotConnected, PortalAdapter):
    """SAP Business Network (Ariba) supplier invoicing. Agent 5."""
    system = "SAP Ariba"

    def submit_invoice(self, portal, customer_id, invoice_id, po_number):
        self._todo("submit_invoice")

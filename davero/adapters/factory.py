"""Chooses mock or live adapters from the client config.

config["tabs"]["enabled"] = true switches billing to the live Tabs adapter (External API + Usage Events
API). Everything not connected yet (CRM, the client's usage warehouse, AP portals, Slack/email) stays on
the sandbox mocks until its adapter in platforms.py is completed for the client.
"""
from __future__ import annotations

from .mock import build_mock_adapters


def build_adapters(store: dict, config: dict, tabs_client=None, usage_client=None) -> dict:
    adapters = build_mock_adapters(store, config)
    tcfg = dict(config.get("tabs") or {})
    if not tcfg.get("enabled"):
        return adapters
    from .tabs import PROD_BASE_URL, PROD_USAGE_URL, TabsBilling, TabsClient, TabsUsageClient

    tcfg["_period"], tcfg["_as_of"] = config["period"], config["as_of"]
    if tcfg.get("environment", "sandbox") == "sandbox" and not (tabs_client or tcfg.get("base_url")):
        raise ValueError("Tabs sandbox host not set: ask the Tabs Implementation Manager for it and put it in "
                         "config tabs.base_url (and tabs.usage_base_url), or set tabs.environment to production")
    client = tabs_client or TabsClient(base_url=tcfg.get("base_url", PROD_BASE_URL))
    usage = usage_client or TabsUsageClient(base_url=tcfg.get("usage_base_url", PROD_USAGE_URL))
    adapters["billing"] = TabsBilling(client, tcfg, usage)
    adapters["_tabs_client"] = client
    return adapters

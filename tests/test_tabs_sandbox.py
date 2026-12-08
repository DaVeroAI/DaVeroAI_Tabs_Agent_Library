"""Live, read-only smoke tests against a Tabs sandbox.

Skipped unless TABS_API_KEY and TABS_BASE_URL are set (the sandbox host comes from the Tabs Implementation
Manager). They only call GET endpoints, so they are safe on a client's sandbox. Use them to confirm the
endpoint paths and field names listed under "Confirm in the sandbox" in docs/TABS.md.

    TABS_API_KEY=... TABS_BASE_URL=https://... python -m pytest tests/test_tabs_sandbox.py -v -s
"""
import os

import pytest

from davero.adapters.tabs import DEFAULT_PATHS, TabsAPIError, TabsBilling, TabsClient

pytestmark = pytest.mark.skipif(not (os.getenv("TABS_API_KEY") and os.getenv("TABS_BASE_URL")),
                                reason="TABS_API_KEY and TABS_BASE_URL not set")


@pytest.fixture(scope="module")
def client():
    return TabsClient(base_url=os.environ["TABS_BASE_URL"])


@pytest.mark.parametrize("path", ["/v3/customers", "/v3/contracts", "/v3/items", "/v3/invoices", "/v3/payments", "/v3/renewals"])
def test_documented_list_endpoints(client, path):
    page = client.get(path, page=1, limit=1)
    assert isinstance(page, dict) and "data" in page and "totalItems" in page, f"{path}: {page}"
    if page["data"]:
        print(path, "fields:", sorted(page["data"][0]))


@pytest.mark.parametrize("key", ["revenue", "cash_forecast"])
def test_undocumented_paths(client, key):
    """Prints what comes back so config tabs.paths can be corrected."""
    try:
        body = client.get(DEFAULT_PATHS[key])
        print(key, DEFAULT_PATHS[key], "->", str(body)[:300])
    except TabsAPIError as e:
        pytest.fail(f"{key}: {DEFAULT_PATHS[key]} -> {e}. Find the right path and set it in config tabs.paths.{key}")


def test_contract_children(client):
    k = next(iter(client.paginate("/v3/contracts", limit=1, max_pages=1)), None)
    if not k:
        pytest.skip("no contracts in the sandbox")
    for key in ("billing_terms", "contract_commitments", "contract_usage"):
        path = DEFAULT_PATHS[key].format(contract_id=k["id"])
        try:
            print(key, path, "->", str(client.get(path))[:300])
        except TabsAPIError as e:
            print(key, path, "->", e)


def test_normalised_records(client):
    t = TabsBilling(client, {"_period": "2026-11", "_as_of": "2026-12-05"})
    invoices = t.invoices()
    if invoices:
        i = invoices[0]
        assert i["status"] in ("draft", "sent", "partially_paid", "paid", "void"), f"unmapped status {i['status']}"
        print("invoice sample:", i)

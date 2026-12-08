"""Tabs adapter tests against the in-memory FakeTabs (no network, no API key needed)."""
import uuid

import pytest

from davero.adapters.tabs import TabsAPIError, TabsBilling, TabsClient, TabsUsageClient, idempotency_key, tabs_filter
from davero.agents import AGENTS
from davero.core.context import ROOT, Context, SandboxState, load_config
from davero.core.llm import LLM
from tests.fake_tabs import FakeTabs

CFG = {"enabled": True, "environment": "sandbox", "external_source": "salesforce",
       "contract_folder": str(ROOT / "sample_data" / "contracts"),
       "custom_fields": {"portal": "AP Portal", "po_required": "PO Required", "tags": "Davero Tags", "owner": "Account Owner"},
       "event_type_metrics": {"API calls": "api_calls", "Rows processed": "rows_processed"},
       "revenue_categories": {"Subscription": "subscription", "Usage": "usage", "Professional services": "services"},
       "_period": "2026-11", "_as_of": "2026-12-05"}
SANDBOX = "https://sandbox.example.tabs"
USAGE = "https://usage-sandbox.example.tabs"


@pytest.fixture
def fake():
    return FakeTabs()


@pytest.fixture
def client(fake):
    return TabsClient(api_key="test-key", base_url=SANDBOX, transport=fake, sleep=lambda s: None)


@pytest.fixture
def usage(fake):
    return TabsUsageClient(api_key="test-key", base_url=USAGE, transport=fake, sleep=lambda s: None)


@pytest.fixture
def tabs(client, usage):
    return TabsBilling(client, dict(CFG), usage)


# ---- client conventions ---------------------------------------------------------------------

def test_raw_api_key_header_and_envelope(client, fake):
    items = client.get("/v3/items")
    r = fake.requests[0]
    assert r["headers"]["Authorization"] == "test-key"          # no "Bearer" prefix
    assert r["host"] == "sandbox.example.tabs"
    assert {i["sku"] for i in items["data"]} >= {"PLAT", "API-CALLS"}   # payload unwrapped


def test_error_envelope_raises(fake):
    bad = TabsClient(api_key="wrong", base_url=SANDBOX, transport=fake, sleep=lambda s: None)
    with pytest.raises(TabsAPIError) as e:
        bad.get("/v3/items")
    assert e.value.status == 401 and e.value.error["code"] == "UNAUTHORIZED"


def test_pagination_page_limit_total(client, fake):
    fake.page_size = 3
    names = [c["name"] for c in client.paginate("/v3/customers", limit=3)]
    assert len(names) == 8 and len(fake.calls("GET", "/v3/customers")) == 3
    assert [r["query"]["page"] for r in fake.calls("GET", "/v3/customers")] == ["1", "2", "3"]


def test_filter_syntax():
    assert tabs_filter(customerId=("eq", "cust_1")) == "customerId:eq:cust_1"
    assert tabs_filter(status=("in", ["SENT", "PAID"])) == "status:in:SENT|PAID"
    assert tabs_filter(name=("eq", "Acme, Inc")) == 'name:eq:"Acme, Inc"'
    assert tabs_filter(externalIds__externalId=("eq", "acct-1")) == "externalIds.externalId:eq:acct-1"


def test_429_waits_for_retry_after(client, fake):
    slept = []
    client.sleep = slept.append
    fake.fail_next = [(429, 2)]
    client.get("/v3/items")
    assert 2.0 in slept and len(fake.calls("GET", "/v3/items")) == 2


def test_503_retried_on_get_but_not_on_post(client, fake):
    fake.fail_next = [(503, None)]
    client.get("/v3/items")
    assert len(fake.calls("GET", "/v3/items")) == 2
    fake.fail_next = [(503, None)]
    with pytest.raises(TabsAPIError):
        client.post("/v3/customers", {"name": "X"})          # might already exist: never blindly re-POSTed
    assert len(fake.calls("POST", "/v3/customers")) == 1


def test_throttle_ten_requests_a_second(fake):
    t = [0.0]
    slept = []

    def sleep(s):
        slept.append(s)
        t[0] += s
    c = TabsClient(api_key="test-key", base_url=SANDBOX, transport=fake, sleep=sleep, clock=lambda: t[0])
    for _ in range(3):
        c.get("/v3/items")
    assert len(slept) == 2 and all(abs(s - 0.1) < 1e-9 for s in slept)


def test_usage_event_idempotency(usage, fake):
    key = idempotency_key("Northwind", "E-1")
    assert key == idempotency_key("Northwind", "E-1") and uuid.UUID(key).version == 4
    ev = {"customerId": "cust_02", "eventTypeId": "evt_api", "datetime": "2026-11-10T08:00:00Z", "value": 5, "idempotencyKey": key}
    assert usage.post_event(ev) == "posted"
    assert usage.post_event(ev) == "duplicate"
    with pytest.raises(ValueError):
        usage.post_event({**ev, "idempotencyKey": None})


def test_usage_event_retried_on_503(usage, fake):
    fake.fail_next = [(503, None)]
    ev = {"customerId": "c", "eventTypeId": "evt_api", "datetime": "2026-11-10T08:00:00Z", "value": 1,
          "idempotencyKey": idempotency_key("x")}
    assert usage.post_event(ev) == "posted" and len(fake.calls("POST", "/v1/events")) == 2


# ---- normalisation --------------------------------------------------------------------------

def test_customer_portal_and_tags_from_custom_fields(tabs):
    c = {x["name"]: x for x in tabs.customers()}
    assert c["Contoso Ltd"]["portal"] == {"name": "coupa", "po_required": True}
    assert c["Stark Industries"]["tags"] == ["strategic"] and c["Fabrikam Inc"]["portal"] is None
    assert c["Fabrikam Inc"]["external_id"] == "acct-002"


def test_invoices_terms_and_commitments(tabs):
    inv = {i["number"]: i for i in tabs.invoices()}
    assert inv["INV-3005"]["status"] == "partially_paid" and inv["INV-3005"]["amount_due"] == 25
    assert inv["INV-3006"]["period"] == "2026-10"
    t = {x["id"]: x for x in tabs.billing_terms("con_02")}
    assert t["bt_02_evt_api"]["billing_type"] == "unit" and t["bt_02_evt_api"]["price"] == 0.002
    assert t["bt_02_plat"]["frequency"] == "monthly"
    m = {x["id"]: x for x in tabs.commitments()}
    assert m["cm_02"]["consumed"] == 118000 and m["cm_04"]["true_up"] is True
    assert tabs.usage_history("cust_04", "evt_api") == [1000000, 1100000, 1000000]


# ---- writes ---------------------------------------------------------------------------------

def test_create_contract_draft_never_marks_processed(tabs, fake):
    tabs.create_contract_draft({"id": None, "name": "Hooli Inc", "external_id": "acct-010", "email": "ap@hooli.example"},
                               {"name": "Hooli Inc · OF-3001", "external_id": "D-3001"},
                               [{"item_id": "itm_plat", "billing_type": "flat", "event_type_id": None, "price": 7000,
                                 "frequency": "monthly", "timing": "advance", "service_start": "2026-12-01",
                                 "service_end": "2027-11-30"}], file_name="OF-3001.txt")
    assert fake.calls("POST", "/v3/customers")[0]["body"]["externalIds"][0] == {"externalId": "acct-010", "source": "salesforce"}
    kid = fake.d["contracts"][-1]["id"]
    assert len(fake.calls("POST", f"/v3/contracts/{kid}/file")) == 1
    assert fake.calls("POST", f"/v3/contracts/{kid}/billing-terms")[0]["body"]["itemId"] == "itm_plat"
    assert not fake.calls("POST", f"/v3/contracts/{kid}/actions")


def test_tabs_contract_processing_skips_manual_terms(client, usage, fake):
    t = TabsBilling(client, {**CFG, "use_tabs_contract_processing": True}, usage)
    t.create_contract_draft({"id": "cust_01", "name": "Contoso Ltd"}, {"name": "Contoso renewal"},
                            [{"item_id": "itm_plat", "billing_type": "flat", "price": 9000, "frequency": "monthly",
                              "service_start": "2027-01-01", "service_end": "2027-12-31"}], file_name="OF-3001.txt")
    assert not fake.calls("POST", "/v3/customers") and not [r for r in fake.requests if r["path"].endswith("billing-terms")]


def test_credit_memo_is_created_then_applied(tabs, fake):
    tabs.create_credit_memo("cust_02", "inv_3005", 25, "bank fee")
    memo = fake.calls("POST", "/v3/credit-memos")[0]
    assert memo["body"] == {"customerId": "cust_02", "amount": 25, "memo": "bank fee"}
    app = [r for r in fake.requests if r["path"].endswith("/applications")][0]
    assert app["body"] == {"invoiceId": "inv_3005", "amount": 25}
    assert next(i for i in fake.d["invoices"] if i["id"] == "inv_3005")["status"] == "PAID"


# ---- the agents on the live adapter find what they find on the sandbox ----------------------

def live_ctx(tmp_path, fake):
    cfg = load_config(ROOT / "config" / "demo_client.json")
    cfg["output_dir"] = str(tmp_path)
    cfg["tabs"] = {k: v for k, v in CFG.items() if not k.startswith("_")}
    client = TabsClient(api_key="test-key", base_url=SANDBOX, transport=fake, sleep=lambda s: None)
    usage = TabsUsageClient(api_key="test-key", base_url=USAGE, transport=fake, sleep=lambda s: None)
    return Context(cfg, SandboxState.fresh(), LLM(offline=True), tabs_client=client, usage_client=usage)


def mock_ctx(tmp_path):
    cfg = load_config(ROOT / "config" / "demo_client.json")
    cfg["output_dir"] = str(tmp_path)
    return Context(cfg, SandboxState.fresh(), LLM(offline=True))


@pytest.mark.parametrize("n", [1, 2, 3, 4, 5])
def test_agents_find_the_same_on_live_tabs(n, tmp_path, fake):
    live = AGENTS[n](live_ctx(tmp_path / "live", fake)).run()
    mock = AGENTS[n](mock_ctx(tmp_path / "mock")).run()
    assert sorted(f.code for f in live.findings) == sorted(f.code for f in mock.findings)
    assert sorted((p.action, p.ref, p.status, round(p.amount, 2)) for p in live.proposals) == \
        sorted((p.action, p.ref, p.status, round(p.amount, 2)) for p in mock.proposals)


def test_usage_agent_posts_to_tabs_with_idempotency(tmp_path, fake):
    ctx = live_ctx(tmp_path, fake)
    AGENTS[3](ctx).run()
    assert len(fake.d["events"]) == 4                          # Fabrikam x2, Globex, Stark (auto-applied)
    AGENTS[3](ctx).run()                                       # re-run: Tabs rejects the duplicates
    assert len(fake.d["events"]) == 4


def test_sandbox_needs_a_host(tmp_path):
    cfg = load_config(ROOT / "config" / "demo_client.json")
    cfg["tabs"] = {"enabled": True, "environment": "sandbox"}
    with pytest.raises(ValueError, match="Implementation Manager"):
        Context(cfg, SandboxState.fresh(), LLM(offline=True))

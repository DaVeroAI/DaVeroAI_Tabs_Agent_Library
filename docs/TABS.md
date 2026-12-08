# Running the agents on Tabs

The library connects to Tabs through the **External API (v3)** and the **Usage Events API (beta)**. Switch it on per client (see `config/tabs_client.example.json`):

```json
"tabs": {"enabled": true, "environment": "sandbox", "base_url": "<sandbox host>", "usage_base_url": "<sandbox usage host>", ...}
```

Set `TABS_API_KEY`. Keys are created in the Tabs app under developer settings, one per Tabs entity. Sandbox access comes from the client's Tabs Implementation Manager. Move to production (`integrators.prod.api.tabsplatform.com`, `usage-events.prod.api.tabsplatform.com`) only after the replay tests pass on the client's data.

## What the connector does on every call

| Tabs convention | How the client handles it |
|---|---|
| API key in `Authorization`, no prefix | `Authorization: $TABS_API_KEY` |
| Envelope `payload / success / message`; errors `error {code, message, details}` | Unwraps `payload`; raises `TabsAPIError` with code and message |
| `page` / `limit` paging; `currentPage, limit, totalItems, data` | `paginate()` walks pages until `totalItems` |
| Filters `property:rule:value`, comma = AND, quotes for commas/spaces, `in` with pipes | `tabs_filter()` builder |
| 10 requests a second per merchant; 429 = back off | Client-side throttle at 10/s; waits for `Retry-After` or backs off with jitter |
| No documented idempotency on v3 writes | v3 POSTs are retried only on 429 (rejected before processing), never on 5xx |
| Async jobs | `wait_for_job()` polls `/v3/jobs/{id}` until `SUCCESS` or `FAILURE` |
| Usage events: one per POST, UUIDv4 `idempotencyKey` kept 45 days, 10,000/min, retry on 429, 503, network | `TabsUsageClient`; keys are derived from the client and source event id, so a re-run is de-duplicated by Tabs |

## Agent by agent

| # | Agent | Tabs endpoints | Notes |
|---|---|---|---|
| 1 | Reporting pack | revenue search, `GET /v3/invoices`, `GET /v3/payments`, `GET /v3/renewals`, cash forecasting report | Read-only. Can also run interactively through the MCP connector (`revenue_list`, `renewals_list`, `reports_cash_forecasting_get`). |
| 2 | Commitments and true-ups | `GET /v3/contracts`, `GET /v3/contracts/{id}/commitments`, `GET /v3/renewals`, `GET /v3/items`, `POST /v3/contracts/{id}/billing-terms` (one-time true-up) | If Tabs trues up a commitment itself, the agent only reports it. A true-up item must exist in Tabs (items cannot be created by API). |
| 3 | Usage feed | `GET /v3/customers`, `GET /v3/events/types`, `GET /v3/contracts/{id}/billing-terms`, `GET /v3/invoices`, contract usage, `POST /v1/events` | Usage only bills when a billing term's service period covers the event; Tabs recalculates usage invoices hourly. |
| 4 | CPQ and contract sync | `GET/POST /v3/customers`, `POST /v3/contracts`, `POST /v3/contracts/{id}/file`, `POST /v3/contracts/{id}/billing-terms`, `GET /v3/items` | Never calls `POST /v3/contracts/{id}/actions` (`MARK_AS_PROCESSED`): a person processes the contract in Tabs. With `use_tabs_contract_processing`, uploads the PDF and lets Tabs read it, then verifies what Tabs produced against the CRM. |
| 5 | AP portals and cash exceptions | `GET /v3/invoices`, `GET /v3/payments`, `POST /v3/credit-memos`, `POST /v3/credit-memos/{id}/applications`, invoice PO update | Portal submission goes through the portal adapter (Coupa, Ariba). Tabs collections stays the dunning engine. |

## The Tabs MCP connector

`https://integrators.prod.api.tabsplatform.com/mcp` exposes 26 read-only tools (customers, contracts, contract usage, billing term groups, performance obligations, invoices, payments, credit memos, items, products, revenue, commitments, renewals, cash forecasting), with OAuth sign-in and no API keys. Use it for discovery with a client, demos in Claude, and letting an Agent Builder explore a client's billing. The agents use the API: it has writes, a sandbox, predictable responses, and keeps every change inside DaveroAI's approval and audit trail.

## Set up in the client's Tabs before going live

1. Ask the Implementation Manager for a sandbox and an API key for it.
2. Add customer **custom fields** for `AP Portal`, `PO Required`, `Account Owner` and `Davero Tags` (names configurable in `tabs.custom_fields`).
3. Make sure a **true-up item** exists (SKU in `policy.true_up_sku`) and every SKU the client sells has an item; map usage SKUs to event types in `policy.sku_event_types`.
4. Map Tabs event type names to the client's metric names in `tabs.event_type_metrics`, and Tabs revenue categories in `tabs.revenue_categories`.
5. Decide whether contracts are keyed by the agent or read by Tabs' contract processing (`tabs.use_tabs_contract_processing`).

## Confirm in the sandbox (assumptions in the code)

Run `tests/test_tabs_sandbox.py` with a sandbox key and host, then adjust `tabs.paths` or the body helpers in `davero/adapters/tabs/billing.py`:

- **Paths not given in the reference:** revenue search (`/v3/revenue` assumed), contract usage (`/v3/contracts/{id}/usage`), cash forecasting report (`/v3/reports/cash-forecasting`), invoice PO update, and listing commitments (`GET` on `/v3/contracts/{id}/commitments`, where the guide documents the `POST`).
- **Request bodies paraphrased in the guides:** billing terms (billing type, item, event type, recurrence, service dates, invoice timing, payment terms, price tier) and credit memos.
- **Field names:** invoices (status values, amount due, PO number, service period), payments, commitments (consumed amount, true-up and prepaid flags) and renewals are read through tolerant pickers; the smoke test prints real samples.
- **Usage events:** the beta page lists a duplicate idempotency key as 400 and concurrent duplicates as 409; both are treated as already posted.

Tempo (Tabs' orchestration layer, in early access) is not public yet. When Tabs opens its agent APIs, these agents are designed to run under it: each one is already a bounded unit with a card, a trigger, approvals and an audit trail.

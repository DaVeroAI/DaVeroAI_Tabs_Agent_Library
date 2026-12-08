"""HTTP clients for the Tabs External API (v3) and the Tabs Usage Events API (beta).

Conventions, from https://docs.tabs.com/develop-with-api and the usage-based billing guides:
  - API key in the Authorization header, sent as is (no "Bearer" prefix). Keys are created in the
    Tabs app under developer settings and are scoped to one Tabs entity. A revoked key returns 401.
  - JSON bodies with Content-Type: application/json.
  - Envelope: {"payload": ..., "success": bool, "message": str}. Errors: success false, payload null,
    and error {code, message, details}.
  - Pagination: page (default 1) and limit (default 50); responses carry currentPage, limit,
    totalItems and a data array.
  - Filters: filter=property:rule:value, comma-separated (AND). Values with commas or spaces are
    double-quoted; in / nin take pipe-separated lists.
  - Rate limits: 10 requests a second per merchant (429 = back off). Usage events: 10,000 a minute.
  - Some operations return a job id: poll GET /v3/jobs/{id} until SUCCESS or FAILURE.
  - Usage events: one event per POST /v1/events, with a UUIDv4 idempotencyKey that Tabs keeps for
    45 days. Retry only on 429, 503 or network errors.

Production hosts are below. Tabs gives sandbox hosts on request through the Implementation Manager:
put them in config tabs.base_url and tabs.usage_base_url.

Standard library only. The transport is injectable so the adapters can be tested offline.
"""
from __future__ import annotations

import hashlib
import json
import os
import random
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid

PROD_BASE_URL = "https://integrators.prod.api.tabsplatform.com"
PROD_USAGE_URL = "https://usage-events.prod.api.tabsplatform.com"
MCP_URL = "https://integrators.prod.api.tabsplatform.com/mcp"   # read-only; OAuth; for people, not these agents

# Retrying a POST that the server may already have processed could create it twice: the v3 API has no
# documented idempotency key, so v3 POSTs are only retried on 429 (rejected before processing).
RETRY_ALWAYS = {429}
RETRY_SAFE_ONLY = {500, 502, 503, 504}


class TabsAPIError(Exception):
    def __init__(self, status: int, error: dict | None, method: str, path: str):
        self.status, self.error, self.method, self.path = status, error or {}, method, path
        super().__init__(f"Tabs API {method} {path} -> {status} {self.error.get('code', '')} "
                         f"{self.error.get('message', '')}".strip())


def tabs_filter(**conditions) -> str:
    """tabs_filter(customerId=("eq", "cust_1"), status=("in", ["SENT", "PAID"])) -> 'customerId:eq:cust_1,status:in:SENT|PAID'"""
    parts = []
    for prop, (rule, value) in conditions.items():
        prop = prop.replace("__", ".")   # externalIds__externalId -> externalIds.externalId
        if isinstance(value, (list, tuple, set)):
            value = "|".join(str(v) for v in value)
        value = str(value)
        if "," in value or " " in value:
            value = f'"{value}"'
        parts.append(f"{prop}:{rule}:{value}")
    return ",".join(parts)


def idempotency_key(*parts) -> str:
    """Deterministic UUIDv4-shaped key: the same source event always gets the same key, so a re-sent
    batch is de-duplicated by Tabs instead of billed twice."""
    digest = hashlib.sha256(json.dumps(parts, sort_keys=True, default=str).encode()).hexdigest()
    return str(uuid.UUID(digest[:32], version=4))


def urllib_transport(method: str, url: str, headers: dict, body: bytes | None, timeout: float):
    """Default transport. Returns (status, headers, body_bytes)."""
    req = urllib.request.Request(url, data=body, method=method, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, dict(r.headers), r.read()
    except urllib.error.HTTPError as e:
        return e.code, dict(e.headers or {}), e.read()


class _BaseClient:
    def __init__(self, api_key: str | None, base_url: str, transport=None, max_retries: int = 5,
                 timeout: float = 30.0, sleep=time.sleep, min_interval: float = 0.1, clock=time.monotonic):
        self.api_key = api_key or os.getenv("TABS_API_KEY")
        if not self.api_key:
            raise ValueError("Set TABS_API_KEY (Tabs app > Developers > API keys) or pass api_key")
        self.base_url = base_url.rstrip("/")
        self.transport = transport or urllib_transport
        self.max_retries, self.timeout, self.sleep, self.clock = max_retries, timeout, sleep, clock
        self.min_interval = min_interval   # 10 requests a second per merchant
        self._last = float("-inf")
        self.calls: list[dict] = []        # method, path, status: for the audit log

    def _throttle(self):
        wait = self.min_interval - (self.clock() - self._last)
        if wait > 0:
            self.sleep(wait)
        self._last = self.clock()

    @staticmethod
    def _backoff(attempt: int, headers: dict) -> float:
        retry_after = {k.lower(): v for k, v in (headers or {}).items()}.get("retry-after")
        if retry_after:
            try:
                return float(retry_after)
            except ValueError:
                pass
        return min(30.0, 0.5 * 2 ** attempt) + random.uniform(0, 0.25)

    def _send(self, method: str, path: str, params=None, body=None, raw=None, content_type=None, safe_to_retry=True):
        method = method.upper()
        query = {k: v for k, v in (params or {}).items() if v is not None}
        url = self.base_url + path + (("?" + urllib.parse.urlencode(query)) if query else "")
        headers = {"Authorization": self.api_key, "Accept": "application/json"}
        data = raw
        if body is not None:
            headers["Content-Type"] = "application/json"
            data = json.dumps(body).encode()
        elif content_type:
            headers["Content-Type"] = content_type
        retryable = RETRY_ALWAYS | (RETRY_SAFE_ONLY if safe_to_retry else set())
        attempt = 0
        while True:
            self._throttle()
            try:
                status, resp_headers, content = self.transport(method, url, headers, data, self.timeout)
            except OSError:
                if safe_to_retry and attempt < self.max_retries:
                    self.sleep(self._backoff(attempt, {}))
                    attempt += 1
                    continue
                raise
            self.calls.append({"method": method, "path": path, "status": status})
            if status in retryable and attempt < self.max_retries:
                self.sleep(self._backoff(attempt, resp_headers))
                attempt += 1
                continue
            try:
                doc = json.loads(content) if content else None
            except ValueError:
                doc = {"error": {"message": content[:200].decode(errors="replace")}}
            if 200 <= status < 300 and not (isinstance(doc, dict) and doc.get("success") is False):
                return doc
            err = (doc or {}).get("error") if isinstance(doc, dict) else None
            if not err and isinstance(doc, dict):
                err = {"message": doc.get("message", "")}
            raise TabsAPIError(status, err, method, path)


class TabsClient(_BaseClient):
    """Tabs External API (v3): customers, contracts, billing terms, invoices, payments, credit memos..."""

    def __init__(self, api_key: str | None = None, base_url: str = PROD_BASE_URL, **kw):
        super().__init__(api_key, base_url, **kw)

    def request(self, method, path, params=None, body=None, **kw):
        doc = self._send(method, path, params, body, safe_to_retry=method.upper() != "POST", **kw)
        if isinstance(doc, dict) and "payload" in doc:
            return doc["payload"]
        return doc

    def get(self, path, **params):
        return self.request("GET", path, params=params)

    def post(self, path, body):
        return self.request("POST", path, body=body)

    def patch(self, path, body):
        return self.request("PATCH", path, body=body)

    def put(self, path, body):
        return self.request("PUT", path, body=body)

    def upload(self, path: str, field: str, filename: str, content: bytes, mime: str = "application/pdf"):
        """multipart/form-data upload (e.g. POST /v3/contracts/{id}/file)."""
        boundary = "davero" + uuid.uuid4().hex
        raw = (f"--{boundary}\r\nContent-Disposition: form-data; name=\"{field}\"; filename=\"{filename}\"\r\n"
               f"Content-Type: {mime}\r\n\r\n").encode() + content + f"\r\n--{boundary}--\r\n".encode()
        doc = self._send("POST", path, raw=raw, content_type=f"multipart/form-data; boundary={boundary}", safe_to_retry=False)
        return doc.get("payload") if isinstance(doc, dict) and "payload" in doc else doc

    def paginate(self, path: str, limit: int = 50, max_pages: int = 1000, **params):
        """Yield every item of a list endpoint (page / limit / totalItems)."""
        page = 1
        for _ in range(max_pages):
            body = self.get(path, page=page, limit=limit, **params) or {}
            items = body.get("data", []) if isinstance(body, dict) else list(body)
            yield from items
            total = body.get("totalItems") if isinstance(body, dict) else None
            if not items or len(items) < limit or (total is not None and page * limit >= total):
                return
            page += 1
        raise RuntimeError(f"Pagination on {path} exceeded {max_pages} pages")

    def wait_for_job(self, job_id: str, poll_seconds: float = 2.0, max_polls: int = 150) -> dict:
        for _ in range(max_polls):
            job = self.get(f"/v3/jobs/{job_id}") or {}
            status = str(job.get("status", "")).upper()
            if status in ("SUCCESS", "FAILURE"):
                if status == "FAILURE":
                    raise TabsAPIError(200, {"code": "JOB_FAILED", "message": str(job)}, "GET", f"/v3/jobs/{job_id}")
                return job
            self.sleep(poll_seconds)
        raise TimeoutError(f"Tabs job {job_id} did not finish")


class TabsUsageClient(_BaseClient):
    """Tabs Usage Events API (beta): POST /v1/events, one event per request."""

    def __init__(self, api_key: str | None = None, base_url: str = PROD_USAGE_URL, **kw):
        kw.setdefault("min_interval", 0.006)   # 10,000 a minute
        super().__init__(api_key, base_url, **kw)

    def post_event(self, event: dict) -> str:
        """Returns 'posted' or 'duplicate'. Safe to retry: the idempotencyKey makes it at-most-once."""
        if not event.get("idempotencyKey"):
            raise ValueError("Every usage event needs an idempotencyKey")
        try:
            self._send("POST", "/v1/events", body=event, safe_to_retry=True)
            return "posted"
        except TabsAPIError as e:
            text = json.dumps(e.error).lower()
            if e.status == 409 or (e.status == 400 and ("idempot" in text or "duplicate" in text)):
                return "duplicate"
            raise

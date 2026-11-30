"""Async HTTP client for the upstream upstream REST services (GET + JSON only)."""

from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass
from typing import Any

import httpx

from ..settings import ProjectEnv
from .token import TokenError, TokenProvider, TokenRequest

log = logging.getLogger("api_wrapper.client")


@dataclass
class HttpResult:
    status: str  # "ok" | "not_found" | "failed"
    http_status: int | None = None
    data: Any = None
    attempts: int = 0
    latency_ms: int = 0
    error_code: str | None = None


class UpstreamClient:
    def __init__(
        self,
        base_url: str,
        *,
        auth: httpx.Auth | None = None,
        headers: dict[str, str] | None = None,
        params: dict[str, str] | None = None,
        timeout_s: float = 15.0,
        retries: int = 2,
        backoff_s: float = 0.2,
        verify: bool | str = True,
        max_concurrency: int = 8,
        transport: httpx.AsyncBaseTransport | None = None,
        token_env: ProjectEnv | None = None,
    ):
        self._client = httpx.AsyncClient(
            base_url=base_url,
            auth=auth,
            headers={"Accept": "application/json", **(headers or {})},
            params=params or None,
            timeout=timeout_s,
            verify=verify,
            transport=transport,
        )
        self._timeout_s = timeout_s
        self._retries = max(0, retries)
        self._backoff_s = backoff_s
        self._sem = asyncio.Semaphore(max(1, max_concurrency))
        # auth=token: log in first, cache the token, log in again when it expires or is rejected
        self._token = TokenProvider(token_env, self._send_token) if token_env is not None else None

    @property
    def token_logins(self) -> int:
        return self._token.fetch_count if self._token else 0

    async def _send_token(self, req: TokenRequest) -> httpx.Response:
        return await self._client.request(
            req.method, req.url, json=req.json_body, headers=req.headers,
            auth=httpx.BasicAuth(*req.basic) if req.basic else None, timeout=self._timeout_s,
        )

    async def aclose(self) -> None:
        await self._client.aclose()

    async def get_json(
        self,
        path: str,
        query: dict[str, str] | None = None,
        *,
        correlation_id: str | None = None,
        timeout_s: float | None = None,
    ) -> HttpResult:
        """GET with bounded retries on timeouts / connection errors / 5xx. 404 is a normal outcome."""
        base_headers = {"X-Correlation-ID": correlation_id} if correlation_id else {}
        t0 = time.perf_counter()
        attempts = 0
        refreshed = False
        last: HttpResult | None = None
        async with self._sem:
            while True:
                attempts += 1
                headers, params, token = dict(base_headers), dict(query or {}), None
                if self._token is not None:
                    try:
                        token = await self._token.get()
                    except TokenError as e:  # login failed: report it, do not hammer the API without a token
                        return self._done(HttpResult("failed", None, error_code=f"auth_{e.code}"), attempts, t0)
                    h, q = self._token.apply(token)
                    headers.update(h)
                    params.update(q)
                try:
                    resp = await self._client.get(
                        path, params=params or None, headers=headers, timeout=timeout_s or self._timeout_s
                    )
                except httpx.TimeoutException:
                    last = HttpResult("failed", None, error_code="timeout")
                except httpx.TransportError as e:
                    last = HttpResult("failed", None, error_code=f"connect_error:{type(e).__name__}")
                else:
                    sc = resp.status_code
                    if sc == 404:
                        return self._done(HttpResult("not_found", 404), attempts, t0)
                    if 200 <= sc < 300:
                        try:
                            data = resp.json()
                        except ValueError:
                            return self._done(HttpResult("failed", sc, error_code="invalid_json"), attempts, t0)
                        return self._done(HttpResult("ok", sc, data=data), attempts, t0)
                    if sc == 401 and self._token is not None and not refreshed:
                        # token expired or revoked: log in again ONCE and retry this call (not counted as a retry)
                        refreshed = True
                        attempts -= 1
                        try:
                            await self._token.refresh(token)
                        except TokenError as e:
                            return self._done(HttpResult("failed", 401, error_code=f"auth_{e.code}"), attempts + 1, t0)
                        continue
                    last = HttpResult("failed", sc, error_code=f"http_{sc}")
                    if sc < 500:  # 4xx will not get better by retrying
                        return self._done(last, attempts, t0)
                if attempts > self._retries:
                    return self._done(last, attempts, t0)
                await asyncio.sleep(self._backoff_s * (2 ** (attempts - 1)))

    @staticmethod
    def _done(res: HttpResult, attempts: int, t0: float) -> HttpResult:
        res.attempts = attempts
        res.latency_ms = int((time.perf_counter() - t0) * 1000)
        return res

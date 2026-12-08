"""Langfuse API calls for the usage harness, with rate-limit-aware retries.

Langfuse Cloud rate limits are per organization and shared by every throwaway
project, so the harness must stay light: it never calls the Metrics API (the
agents need that hourly budget), and it waits out short 429s instead of failing.
"""

from __future__ import annotations

import time

import httpx

MAX_WAIT_S = 90


class RateLimited(RuntimeError):
    pass


def request(c: httpx.Client, method: str, path: str, *, attempts: int = 6, **kwargs) -> httpx.Response:
    for attempt in range(attempts):
        r = c.request(method, path, **kwargs)
        if r.status_code == 429:
            wait = int(r.headers.get("Retry-After") or 5)
            if wait > MAX_WAIT_S:
                raise RateLimited(f"{method} {path}: Langfuse rate limit exhausted, retry after {wait}s")
            time.sleep(wait + 1)
            continue
        if r.status_code >= 500 and attempt < attempts - 1:
            time.sleep(3 * (attempt + 1))
            continue
        if r.status_code >= 300:
            raise RuntimeError(f"{method} {path} -> {r.status_code}: {r.text[:300]}")
        return r
    raise RuntimeError(f"{method} {path}: gave up after {attempts} attempts (last {r.status_code})")


def get_json(c: httpx.Client, path: str, **params):
    return request(c, "GET", path, params=params).json()


def paged(c: httpx.Client, path: str, *, limit: int, **params) -> list[dict]:
    """Follow cursor pagination (observations v2, scores v3)."""
    out, cursor = [], None
    while True:
        body = get_json(c, path, limit=limit, **params, **({"cursor": cursor} if cursor else {}))
        data = body.get("data") or []
        out.extend(data)
        meta = body.get("meta") or {}
        cursor = meta.get("cursor") or meta.get("nextCursor")
        if not cursor or not data:
            return out

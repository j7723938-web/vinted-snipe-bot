"""One shared `Limiter` instance. slowapi keeps its rate-limit buckets on the
instance itself, so every router that uses `@limiter.limit(...)` must import
*this* object rather than constructing a new `Limiter()` (which would track
its own separate, empty buckets and effectively disable the limit)."""

from __future__ import annotations

from slowapi import Limiter
from slowapi.util import get_remote_address
from starlette.requests import Request


def client_ip(request: Request) -> str:
    """Real client IP. Behind our nginx every request comes from the nginx
    container, so without this ONE scanner on the internet could use up the
    login limit for everybody. nginx overwrites X-Real-IP, so it can't be faked."""
    return request.headers.get("x-real-ip") or get_remote_address(request)


limiter = Limiter(key_func=client_ip)

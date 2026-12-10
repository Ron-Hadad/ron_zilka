"""Shared async HTTP client setup with retries for transient failures."""

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

import httpx
from tenacity import (
    AsyncRetrying,
    retry_if_exception_type,
    stop_after_attempt,
    wait_exponential_jitter,
)

from ron_zilka.config import Settings

RETRYABLE_STATUS_CODES = frozenset({429, 500, 502, 503, 504})


@dataclass(frozen=True)
class CachedResponse:
    etag: str | None
    body: str


class RetryableStatusError(Exception):
    def __init__(self, response: httpx.Response) -> None:
        super().__init__(f"HTTP {response.status_code} from {response.request.url}")
        self.response = response


def make_client(settings: Settings, **kwargs: Any) -> httpx.AsyncClient:
    headers = {"User-Agent": settings.user_agent, "Accept-Encoding": "gzip"}
    headers.update(kwargs.pop("headers", {}))
    return httpx.AsyncClient(
        timeout=settings.http_timeout_seconds,
        follow_redirects=True,
        headers=headers,
        **kwargs,
    )


async def get_with_retry(
    client: httpx.AsyncClient,
    url: str,
    *,
    params: Mapping[str, str | int | float] | None = None,
    headers: Mapping[str, str] | None = None,
    attempts: int = 4,
    timeout: float | None = None,
) -> httpx.Response:
    """GET with exponential backoff on network errors and 429/5xx responses."""
    request_timeout = httpx.USE_CLIENT_DEFAULT if timeout is None else httpx.Timeout(timeout)
    retrying = AsyncRetrying(
        stop=stop_after_attempt(attempts),
        wait=wait_exponential_jitter(initial=1, max=30),
        retry=retry_if_exception_type((httpx.TransportError, RetryableStatusError)),
        reraise=True,
    )
    async for attempt in retrying:
        with attempt:
            response = await client.get(
                url, params=params, headers=headers, timeout=request_timeout
            )
            if response.status_code in RETRYABLE_STATUS_CODES:
                raise RetryableStatusError(response)
            return response
    raise AssertionError("unreachable")  # pragma: no cover

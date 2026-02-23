from __future__ import annotations

import logging
import os

import httpx
from tenacity import (
    retry,
    retry_if_exception,
    stop_after_attempt,
    wait_exponential,
)

logger = logging.getLogger(__name__)


class HubSpotError(Exception):
    """Raised when a HubSpot API call returns a non-2xx status."""

    def __init__(self, status_code: int, message: str, body: dict | None = None) -> None:
        self.status_code = status_code
        self.message = message
        self.body = body or {}
        super().__init__(f"HubSpot API error {status_code}: {message}")


def _is_retryable(exc: BaseException) -> bool:
    """Only retry on rate-limit and server-side errors."""
    return isinstance(exc, HubSpotError) and exc.status_code in (429, 500, 502, 503, 504)


def _retry():
    return retry(
        stop=stop_after_attempt(4),
        wait=wait_exponential(multiplier=1, min=2, max=60),
        retry=retry_if_exception(_is_retryable),
        reraise=True,
    )


class HubSpotClient:
    BASE_URL = "https://api.hubapi.com"

    def __init__(self, api_key: str | None = None) -> None:
        key = api_key or os.environ.get("HUBSPOT_API_KEY")
        if not key:
            raise ValueError("HUBSPOT_API_KEY is not set")
        self._client = httpx.Client(
            base_url=self.BASE_URL,
            headers={
                "Authorization": f"Bearer {key}",
                "Content-Type": "application/json",
            },
            timeout=30.0,
        )

    def _parse(self, response: httpx.Response) -> dict:
        if response.status_code >= 400:
            try:
                body = response.json()
            except Exception:
                body = {"raw": response.text}
            msg = body.get("message") or body.get("error") or f"HTTP {response.status_code}"
            logger.error("HubSpot %d: %s | %s", response.status_code, msg, body)
            raise HubSpotError(response.status_code, msg, body)
        if response.status_code == 204:
            return {}
        return response.json()

    @_retry()
    def get(self, path: str, params: dict | None = None) -> dict:
        return self._parse(self._client.get(path, params=params or {}))

    @_retry()
    def post(self, path: str, body: dict | None = None) -> dict:
        return self._parse(self._client.post(path, json=body or {}))

    @_retry()
    def patch(self, path: str, body: dict | None = None) -> dict:
        return self._parse(self._client.patch(path, json=body or {}))

    @_retry()
    def put(self, path: str, body: dict | None = None) -> dict:
        return self._parse(self._client.put(path, json=body or {}))

    def close(self) -> None:
        self._client.close()

    def __enter__(self) -> HubSpotClient:
        return self

    def __exit__(self, *_) -> None:
        self.close()

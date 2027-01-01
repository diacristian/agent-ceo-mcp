"""Fetch and cache the agent-ceo service manifest (``/.well-known/agent.json``)."""

from __future__ import annotations

import time
from typing import Any

import httpx

from .config import Config


class ManifestError(RuntimeError):
    """Raised when the live service manifest cannot be fetched or parsed."""


class Manifest:
    """A cached, self-refreshing view of the live service manifest.

    The manifest is re-read from the gateway at most once per ``manifest_ttl``
    seconds, so the exposed tool set always reflects the currently running
    micro-services without hammering the gateway on every call.
    """

    def __init__(self, config: Config, client: httpx.Client | None = None) -> None:
        self._config = config
        self._client = client or httpx.Client(
            timeout=config.request_timeout, follow_redirects=True
        )
        self._cached: dict[str, Any] | None = None
        self._fetched_at = 0.0

    @property
    def url(self) -> str:
        return f"{self._config.gateway_url}{self._config.manifest_path}"

    def fetch(self, force: bool = False) -> dict[str, Any]:
        """Return the manifest, refreshing it when stale (or when ``force``).

        Falls back to the last good copy if a refresh fails, and raises
        :class:`ManifestError` only when there is nothing cached yet.
        """
        now = time.monotonic()
        fresh = self._cached is not None and (now - self._fetched_at) < self._config.manifest_ttl
        if fresh and not force:
            return self._cached  # type: ignore[return-value]

        try:
            response = self._client.get(self.url)
            response.raise_for_status()
            data = response.json()
        except (httpx.HTTPError, ValueError) as exc:
            if self._cached is not None:
                return self._cached
            raise ManifestError(f"Could not fetch manifest from {self.url}: {exc}") from exc

        if not isinstance(data, dict) or not isinstance(data.get("services"), list):
            raise ManifestError(f"Malformed manifest at {self.url}: missing 'services' list")

        self._cached = data
        self._fetched_at = now
        return data

    def services(self, force: bool = False) -> list[dict[str, Any]]:
        """Return the live service entries from the manifest."""
        raw = self.fetch(force=force).get("services", [])
        return [service for service in raw if isinstance(service, dict)]

    def payment(self) -> dict[str, Any]:
        """Return the manifest-level payment block (fallback for invoices)."""
        payment = self.fetch().get("payment", {})
        return payment if isinstance(payment, dict) else {}

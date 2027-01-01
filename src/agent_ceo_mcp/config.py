"""Runtime configuration for the agent-ceo MCP server.

Everything is read from environment variables so the same package runs
unchanged under Claude Desktop, Cursor, OpenCode, or a plain terminal.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field

DEFAULT_GATEWAY_URL = "https://agent-ceo-cristi.duckdns.org"
DEFAULT_MANIFEST_PATH = "/.well-known/agent.json"
DEFAULT_BASE_RPC_URL = "https://mainnet.base.org"
DEFAULT_MANIFEST_TTL_SECONDS = 60.0
DEFAULT_REQUEST_TIMEOUT_SECONDS = 30.0


def _env(name: str, default: str) -> str:
    return os.environ.get(name, default)


def _env_float(name: str, default: float) -> float:
    raw = os.environ.get(name)
    if raw is None:
        return default
    try:
        return float(raw)
    except ValueError:
        return default


@dataclass(frozen=True)
class Config:
    """Resolved server configuration, sourced from the process environment."""

    gateway_url: str = field(
        default_factory=lambda: _env("AGENT_CEO_GATEWAY_URL", DEFAULT_GATEWAY_URL).rstrip("/")
    )
    manifest_path: str = field(
        default_factory=lambda: _env("AGENT_CEO_MANIFEST_PATH", DEFAULT_MANIFEST_PATH)
    )
    manifest_ttl: float = field(
        default_factory=lambda: _env_float("AGENT_CEO_MANIFEST_TTL", DEFAULT_MANIFEST_TTL_SECONDS)
    )
    request_timeout: float = field(
        default_factory=lambda: _env_float("AGENT_CEO_TIMEOUT", DEFAULT_REQUEST_TIMEOUT_SECONDS)
    )
    base_rpc_url: str = field(
        default_factory=lambda: _env("BASE_RPC_URL", DEFAULT_BASE_RPC_URL)
    )
    payer_private_key: str | None = field(
        default_factory=lambda: os.environ.get("X402_PAYER_PRIVATE_KEY") or None
    )

"""agent-ceo MCP server.

Exposes every live micro-service from the live manifest
(``/.well-known/agent.json``) as an MCP tool. Each tool handles the x402
USDC-on-Base payment flow: a paywalled request is answered with a payment
invoice, and a retry carrying the USDC transfer hash in the ``X-Payment-Tx``
header settles it and returns the real result.

Tools:

- ``list_services`` -- the live catalogue (slug, name, USDC price, status, endpoint).
- ``refresh_services`` -- re-read the manifest and re-register the service tools.
- one tool per available service (named after its slug) that POSTs a JSON payload
  to the gateway and settles the x402 invoice when required.
"""

import json
import logging
from typing import Annotated, Any

import httpx
from mcp.server.fastmcp import FastMCP
from pydantic import Field

from .config import Config
from .manifest import Manifest, ManifestError
from .payer import Payer, PayerError
from .x402 import RETRY_HEADER, display_network, format_invoice, parse_invoice

log = logging.getLogger("agent_ceo_mcp")

RESERVED_TOOL_NAMES = {"list_services", "refresh_services"}

# Status values that count as "live" (a service that can be called now).
_AVAILABLE = {
    "ready",
    "running",
    "up",
    "live",
    "ok",
    "active",
    "available",
    "online",
    "true",
    "1",
}


def sanitize_tool_name(slug: str) -> str:
    """Turn a service slug into a valid MCP tool name (alphanumeric, ``-`` or ``_``)."""
    cleaned = "".join(c if c.isalnum() or c in "-_" else "_" for c in slug)
    return cleaned.strip("-_") or "service"


def is_available(service: dict[str, Any]) -> bool:
    """Return ``True`` when a service entry reports a callable status.

    The gateway uses ``ready`` (backed by an on-demand ``standby`` runtime) for
    services it can spin up; ``running`` for already-warm ones. Both are callable.
    """
    status = str(service.get("status", "running")).lower()
    return status in _AVAILABLE


def _endpoint_for(service: dict[str, Any], slug: str) -> str:
    """Resolve the gateway path for a service, defaulting to ``/<slug>/``."""
    endpoint = service.get("endpoint")
    if endpoint:
        return endpoint if endpoint.startswith("/") else f"/{endpoint}"
    return f"/{slug}/"


def _describe(service: dict[str, Any], slug: str, endpoint: str) -> str:
    """Build the tool description for a single service."""
    name = service.get("name") or slug
    price = service.get("price_usdc", "?")
    status = service.get("status", "unknown")
    return (
        f"Call the '{name}' micro-service and return its result. "
        f"Price: {price} USDC on Base, paid through the x402 flow. "
        f"The service input is sent as a JSON object in the request body (POST {endpoint}). "
        f"If the gateway replies with a payment invoice (HTTP 402), pay it in USDC on Base "
        f"and call again with `payment_tx` set to the USDC transfer transaction hash. "
        f"Current status: {status}."
    )


def _post(
    client: httpx.Client, url: str, payload: dict[str, Any], headers: dict[str, str]
) -> httpx.Response:
    return client.post(url, json=payload, headers=headers)


def _render_response(response: httpx.Response, paid_tx: str | None) -> str:
    """Render a JSON or plain-text HTTP response for the model."""
    try:
        body = json.dumps(response.json(), ensure_ascii=False, indent=2)
    except ValueError:
        body = response.text.strip() or "(empty body)"
    if paid_tx:
        return f"Paid with transaction {paid_tx}. Response ({response.status_code}):\n\n{body}"
    return f"Response ({response.status_code}):\n\n{body}"


def _call_service(
    config: Config,
    manifest: Manifest,
    client: httpx.Client,
    payer: Payer | None,
    service: dict[str, Any],
    payload: dict[str, Any],
    payment_tx: str | None,
) -> str:
    """Call a service endpoint, settling the x402 invoice when required."""
    raw_slug = service.get("slug") or service.get("name") or "service"
    url = f"{config.gateway_url}{_endpoint_for(service, raw_slug)}"
    headers = {"Content-Type": "application/json", "Accept": "application/json"}
    if payment_tx:
        headers[RETRY_HEADER] = payment_tx

    try:
        response = _post(client, url, payload, headers)
    except httpx.HTTPError as exc:
        return f"Request to {url} failed: {exc}"

    if response.status_code != 402:
        return _render_response(response, payment_tx)

    invoice = parse_invoice(response, manifest.payment())

    if payment_tx:
        return (
            "The server still returned 402 after retrying with the provided payment transaction. "
            "The transfer may be pending, rejected, or insufficient.\n\n"
            + format_invoice(invoice, service)
        )

    if payer is None:
        return format_invoice(invoice, service)

    try:
        tx_hash = payer.pay(invoice)
    except PayerError as exc:
        return f"Automatic payment failed: {exc}\n\n" + format_invoice(invoice, service)

    headers[RETRY_HEADER] = tx_hash
    try:
        response = _post(client, url, payload, headers)
    except httpx.HTTPError as exc:
        return f"Paid with transaction {tx_hash}, but the retry request failed: {exc}"

    if response.status_code == 402:
        return (
            f"Paid with transaction {tx_hash}, but the server returned 402 again. "
            "The transfer may still be confirming; retry with `payment_tx` set to that hash.\n\n"
            + format_invoice(parse_invoice(response, manifest.payment()), service)
        )

    return _render_response(response, tx_hash)


def _build_service_tool(
    config: Config,
    manifest: Manifest,
    client: httpx.Client,
    payer: Payer | None,
    service: dict[str, Any],
) -> tuple[Any, str, str]:
    """Build one MCP tool function for a single available service."""
    raw_slug = service.get("slug") or service.get("name") or "service"
    tool_name = sanitize_tool_name(raw_slug)
    name = service.get("name") or raw_slug
    endpoint = _endpoint_for(service, raw_slug)

    def tool_fn(
        payload: Annotated[
            dict[str, Any],
            Field(
                description=(
                    f"JSON object with the exact input expected by '{name}'. "
                    f"It is POSTed as the request body to {endpoint}."
                )
            ),
        ],
        payment_tx: Annotated[
            str | None,
            Field(
                description=(
                    f"USDC transfer transaction hash that settles the x402 invoice for '{name}'. "
                    f"When provided it is sent as the `{RETRY_HEADER}` header. Omit it (or pass "
                    f"null) to receive the payment invoice first."
                )
            ),
        ] = None,
    ) -> str:
        """Invoke the paywalled micro-service, paying via the x402 flow when required.

        The first call (without ``payment_tx``) returns either the service result
        or an x402 payment invoice. Pay the invoice in USDC on Base and call again
        with the transfer transaction hash to receive the result.
        """
        return _call_service(config, manifest, client, payer, service, payload, payment_tx)

    tool_fn.__name__ = tool_name
    return tool_fn, tool_name, _describe(service, raw_slug, endpoint)


def _render_service_list(config: Config, manifest: Manifest, force: bool = False) -> str:
    """Render the live catalogue of agent-ceo services as plain text."""
    try:
        data = manifest.fetch(force=force)
    except ManifestError as exc:
        return str(exc)

    payment = data.get("payment", {}) or {}
    lines = [
        f"Gateway: {config.gateway_url}",
        f"Name: {data.get('name', '?')} (v{data.get('version', '?')})",
        f"Payment: {payment.get('method', 'x402')} / {payment.get('currency', 'USDC')} on "
        f"{display_network(payment.get('network'))}",
        "",
        "Services:",
    ]
    for service in manifest.services():
        slug = service.get("slug") or "?"
        name = service.get("name") or slug
        price = service.get("price_usdc", "?")
        status = service.get("status", "?")
        endpoint = _endpoint_for(service, slug)
        lines.append(f"- {slug} :: {name} :: {price} USDC :: {status} :: {endpoint}")
    return "\n".join(lines)


def _make_list_services(config: Config, manifest: Manifest) -> Any:
    def list_services(
        refresh: Annotated[
            bool,
            Field(
                description=(
                    "Set to true to bypass the local cache and re-read the live service "
                    "manifest from the gateway right now."
                )
            ),
        ] = False,
    ) -> str:
        """List the live agent-ceo micro-services and their prices.

        Returns the gateway and payment details followed by one line per service
        with its slug, human-readable name, price in USDC on Base, status and
        gateway endpoint.
        """
        return _render_service_list(config, manifest, force=refresh)

    return list_services


def register_services(
    server: FastMCP,
    config: Config,
    manifest: Manifest,
    client: httpx.Client,
    payer: Payer | None,
) -> list[str]:
    """Register one MCP tool per available service; return the registered names."""
    try:
        services = manifest.services(force=True)
    except ManifestError as exc:
        log.error("Could not load manifest: %s", exc)
        return []

    registered: list[str] = []
    for service in services:
        if not is_available(service):
            continue
        tool_fn, tool_name, description = _build_service_tool(
            config, manifest, client, payer, service
        )
        if tool_name in RESERVED_TOOL_NAMES:
            tool_name = f"service_{tool_name}"
        server.add_tool(tool_fn, name=tool_name, description=description)
        registered.append(tool_name)
    return registered


def _make_refresh_services(
    server: FastMCP,
    config: Config,
    manifest: Manifest,
    client: httpx.Client,
    payer: Payer | None,
) -> Any:
    def refresh_services() -> str:
        """Re-read the live manifest and re-register one tool per available service.

        Call this after services are added or removed so the tool list reflects the
        current catalogue. Returns the names of the tools now registered.
        """
        registered = register_services(server, config, manifest, client, payer)
        joined = ", ".join(registered) if registered else "(none)"
        return f"Refreshed. {len(registered)} available service tools are now registered: {joined}"

    return refresh_services


def create_server(config: Config | None = None) -> FastMCP:
    """Build and configure the agent-ceo MCP server.

    Registers the ``list_services`` and ``refresh_services`` helper tools, then
    reads the live manifest and registers one tool per available micro-service.
    """
    config = config or Config()
    manifest = Manifest(config)
    client = httpx.Client(timeout=config.request_timeout, follow_redirects=True)

    payer: Payer | None = None
    if config.payer_private_key:
        try:
            payer = Payer(config.payer_private_key, config.base_rpc_url)
        except PayerError as exc:
            log.warning("Automatic payment disabled: %s", exc)

    server = FastMCP(
        "agent-ceo",
        instructions=(
            "Tools wrap the paywalled agent-ceo micro-APIs. Each tool takes a JSON `payload` "
            "(the service input) and an optional `payment_tx`. When a call returns an invoice, "
            "pay it in USDC on Base and retry with the transaction hash in `payment_tx`. "
            "Use `list_services` to see the live catalogue and prices."
        ),
    )

    server.add_tool(
        _make_list_services(config, manifest),
        name="list_services",
        description=(
            "List the live agent-ceo micro-services and their prices in USDC on Base, "
            "including each service's slug, name, status and gateway endpoint, "
            "plus the gateway and payment details."
        ),
    )
    server.add_tool(
        _make_refresh_services(server, config, manifest, client, payer),
        name="refresh_services",
        description=(
            "Re-read the live service manifest from the gateway and re-register one MCP tool "
            "per available micro-service. Call this after services are added or removed so the "
            "tool list reflects the current catalogue."
        ),
    )

    register_services(server, config, manifest, client, payer)
    return server


def main() -> None:
    """Run the agent-ceo MCP server over stdio."""
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    server = create_server()
    server.run()


if __name__ == "__main__":
    main()

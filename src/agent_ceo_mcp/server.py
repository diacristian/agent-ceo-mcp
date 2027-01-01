"""agent-ceo MCP server.

Exposes every running micro-service from the live manifest
(``/.well-known/agent.json``) as an MCP tool, each of which handles the x402
USDC-on-Base payment flow via the ``X-Payment-Tx`` retry header.
"""

from __future__ import annotations

import json
import logging
from typing import Any

import httpx
from mcp.server.fastmcp import FastMCP

from .config import Config
from .manifest import Manifest, ManifestError
from .payer import Payer, PayerError
from .x402 import RETRY_HEADER, display_network, format_invoice, parse_invoice

log = logging.getLogger("agent_ceo_mcp")

RESERVED_TOOL_NAMES = {"list_services", "refresh_services"}

# Status values that count as "live" (a runnable service).
_RUNNING = {"running", "up", "live", "ok", "active", "true", "1"}


def sanitize_tool_name(slug: str) -> str:
    """Turn a service slug into a valid MCP tool name."""
    cleaned = "".join(c if c.isalnum() or c in "-_" else "_" for c in slug)
    return cleaned.strip("-_") or "service"


def is_running(service: dict[str, Any]) -> bool:
    status = str(service.get("status", "running")).lower()
    return status in _RUNNING


def _endpoint_for(service: dict[str, Any], slug: str) -> str:
    endpoint = service.get("endpoint")
    if endpoint:
        return endpoint if endpoint.startswith("/") else f"/{endpoint}"
    return f"/{slug}/"


def _describe(service: dict[str, Any], slug: str, endpoint: str) -> str:
    name = service.get("name") or slug
    price = service.get("price_usdc", "?")
    status = service.get("status", "unknown")
    return (
        f"{name}. Price: {price} USDC on Base (paid via x402). "
        f"Status: {status}. "
        f"Send the service input as a JSON object in `payload`; it is POSTed to {endpoint}. "
        f"If the response is a payment invoice, pay it in USDC on Base and retry with the "
        f"transaction hash in `payment_tx`."
    )


def _post(client: httpx.Client, url: str, payload: dict[str, Any], headers: dict[str, str]) -> httpx.Response:
    return client.post(url, json=payload, headers=headers)


def _render_response(response: httpx.Response, paid_tx: str | None) -> str:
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
    raw_slug = service.get("slug") or service.get("name") or "service"
    tool_name = sanitize_tool_name(raw_slug)
    name = service.get("name") or raw_slug
    endpoint = _endpoint_for(service, raw_slug)

    def tool_fn(payload: dict, payment_tx: str | None = None) -> str:
        return _call_service(config, manifest, client, payer, service, payload, payment_tx)

    tool_fn.__name__ = tool_name
    tool_fn.__doc__ = f"{name} — {service.get('price_usdc', '?')} USDC on Base."
    return tool_fn, tool_name, _describe(service, raw_slug, endpoint)


def _render_service_list(config: Config, manifest: Manifest, force: bool = False) -> str:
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
    def list_services(refresh: bool = False) -> str:
        return _render_service_list(config, manifest, force=refresh)

    list_services.__name__ = "list_services"
    return list_services


def register_services(
    server: FastMCP,
    config: Config,
    manifest: Manifest,
    client: httpx.Client,
    payer: Payer | None,
) -> list[str]:
    """Register one MCP tool per running service; return the registered names."""
    try:
        services = manifest.services(force=True)
    except ManifestError as exc:
        log.error("Could not load manifest: %s", exc)
        return []

    registered: list[str] = []
    for service in services:
        if not is_running(service):
            continue
        tool_fn, tool_name, description = _build_service_tool(config, manifest, client, payer, service)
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
        registered = register_services(server, config, manifest, client, payer)
        joined = ", ".join(registered) if registered else "(none)"
        return f"Refreshed. {len(registered)} running service tools are now registered: {joined}"

    refresh_services.__name__ = "refresh_services"
    return refresh_services


def create_server(config: Config | None = None) -> FastMCP:
    """Build and configure the agent-ceo MCP server."""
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
        description="List the live agent-ceo micro-services (slug, name, price in USDC, status, endpoint).",
    )
    server.add_tool(
        _make_refresh_services(server, config, manifest, client, payer),
        name="refresh_services",
        description="Re-read the live manifest from the gateway and re-register one MCP tool per running service.",
    )

    register_services(server, config, manifest, client, payer)
    return server


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    server = create_server()
    server.run()


if __name__ == "__main__":
    main()

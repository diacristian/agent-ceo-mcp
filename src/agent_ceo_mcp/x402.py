"""x402 payment-flow helpers: issue invoices and retry with ``X-Payment-Tx``."""

from __future__ import annotations

import json
from typing import Any

import httpx

RETRY_HEADER = "X-Payment-Tx"


def _header(response: httpx.Response, name: str) -> str | None:
    return response.headers.get(name)


def _first(*values: Any) -> Any:
    for value in values:
        if value not in (None, ""):
            return value
    return None


def parse_invoice(response: httpx.Response, fallback: dict[str, Any] | None = None) -> dict[str, Any]:
    """Normalise a ``402 Payment Required`` response into a payment invoice.

    The gateway reports the amount, currency, network and recipient both as
    response headers (``X-Payment-*``) and in the JSON body. Headers win; the
    manifest-level ``payment`` block is the final fallback.
    """
    fallback = fallback or {}
    try:
        body = response.json()
    except ValueError:
        body = {}
    if not isinstance(body, dict):
        body = {}

    amount_raw = _first(
        _header(response, "X-Payment-Amount"),
        body.get("amount_usdc"),
        fallback.get("amount_usdc"),
    )
    try:
        amount = float(amount_raw) if amount_raw is not None else 0.0
    except (TypeError, ValueError):
        amount = 0.0

    return {
        "recipient": _first(
            _header(response, "X-Payment-Address"),
            body.get("recipient"),
            fallback.get("recipient"),
        ),
        "amount_usdc": amount,
        "currency": _first(
            _header(response, "X-Payment-Currency"),
            body.get("currency"),
            fallback.get("currency"),
            "USDC",
        ),
        "network": _first(
            _header(response, "X-Payment-Network"),
            body.get("network"),
            fallback.get("network"),
            "base",
        ),
        "token_contract": _first(body.get("token_contract"), fallback.get("token_contract")),
        "message": body.get("message") or "",
        "retry_header": _first(
            body.get("retry_with_header"), fallback.get("retry_header"), RETRY_HEADER
        ),
    }


def _format_amount(value: Any) -> str:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return str(value)
    if number == int(number):
        return str(int(number))
    return format(number, ".10f").rstrip("0").rstrip(".")


def display_network(value: Any) -> str:
    """Render a network id for display (``base`` -> ``Base``)."""
    return str(value or "base").capitalize()


def format_invoice(invoice: dict[str, Any], service: dict[str, Any]) -> str:
    """Render a human-readable invoice for the agent to present to the user."""
    lines = [
        "Payment required (x402).",
        "",
        f"Service: {service.get('name') or service.get('slug', 'unknown')}",
        f"Price: {_format_amount(invoice['amount_usdc'])} {invoice['currency']} on "
        f"{display_network(invoice['network'])}",
        f"Recipient: {invoice['recipient']}",
    ]
    if invoice.get("token_contract"):
        lines.append(f"Token contract: {invoice['token_contract']}")
    lines += [
        "",
        "To continue:",
        f"1. Send exactly {_format_amount(invoice['amount_usdc'])} {invoice['currency']} on "
        f"{display_network(invoice['network'])} to the recipient address.",
        "2. Copy the transaction hash of that transfer.",
        "3. Call this tool again with the same `payload` and set `payment_tx` to the hash.",
    ]
    if invoice.get("message"):
        lines += ["", f"Server says: {invoice['message']}"]
    return "\n".join(lines)

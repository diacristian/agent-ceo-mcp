"""Optional on-chain USDC payment for the x402 flow.

Auto-payment is only active when ``X402_PAYER_PRIVATE_KEY`` is set. It requires
the optional ``[pay]`` extra (``web3`` + ``eth-account``); without it the server
still works and simply returns invoices for the user to pay manually.
"""

from __future__ import annotations

from typing import Any

USDC_TRANSFER_ABI: list[dict[str, Any]] = [
    {
        "type": "function",
        "name": "transfer",
        "stateMutability": "nonpayable",
        "inputs": [
            {"name": "to", "type": "address"},
            {"name": "value", "type": "uint256"},
        ],
        "outputs": [{"name": "", "type": "bool"}],
    }
]

USDC_DECIMALS = 6
USDC_BASE_CONTRACT = "0x833589fCD6eDb6E08f4c7C32D4f71b54bdA02913"


class PayerError(RuntimeError):
    """Raised when an invoice cannot be paid automatically."""


class Payer:
    """Signs and broadcasts a USDC ``transfer`` on Base from an EOA private key."""

    def __init__(self, private_key: str, rpc_url: str, token_contract: str | None = None) -> None:
        try:
            from eth_account import Account
            from web3 import Web3
        except ImportError as exc:
            raise PayerError(
                "Automatic payment needs the optional `pay` extra. Install it with "
                "`pip install 'agent-ceo-mcp[pay]'` (or `uv pip install 'agent-ceo-mcp[pay]'`)."
            ) from exc

        self._web3 = Web3(Web3.HTTPProvider(rpc_url))
        if not self._web3.is_connected():
            raise PayerError(f"Could not connect to the Base RPC at {rpc_url}")
        self._account = Account.from_key(private_key)
        self._token_contract = Web3.to_checksum_address(token_contract or USDC_BASE_CONTRACT)

    @property
    def address(self) -> str:
        return self._account.address

    def pay(self, invoice: dict[str, Any]) -> str:
        """Pay ``invoice`` and return the USDC transfer transaction hash."""
        amount = float(invoice["amount_usdc"])
        units = int(round(amount * 10**USDC_DECIMALS))
        if units <= 0:
            raise PayerError(f"Invalid invoice amount: {amount}")

        recipient = self._web3.to_checksum_address(invoice["recipient"])
        contract = self._web3.eth.contract(address=self._token_contract, abi=USDC_TRANSFER_ABI)
        account_address = self._account.address

        transaction = contract.functions.transfer(recipient, units).build_transaction(
            {
                "from": account_address,
                "chainId": self._web3.eth.chain_id,
                "nonce": self._web3.eth.get_transaction_count(account_address),
            }
        )

        try:
            transaction["gas"] = int(self._web3.eth.estimate_gas(transaction) * 1.25)
        except Exception:
            transaction["gas"] = 200_000

        self._apply_fees(transaction)

        signed = self._web3.eth.account.sign_transaction(transaction, self._account.key)
        tx_hash = self._web3.eth.send_raw_transaction(signed.raw_transaction)
        return tx_hash.hex()

    def _apply_fees(self, transaction: dict[str, Any]) -> None:
        try:
            block = self._web3.eth.get_block("latest")
            base_fee = block.get("baseFeePerGas", self._web3.eth.gas_price)
            priority = self._web3.eth.max_priority_fee
            transaction["maxFeePerGas"] = int(base_fee * 1.2 + priority)
            transaction["maxPriorityFeePerGas"] = priority
        except Exception:
            transaction["gasPrice"] = self._web3.eth.gas_price

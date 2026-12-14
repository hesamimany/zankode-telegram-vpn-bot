"""Tron adapter: Tronscan discovery feed + TronGrid transaction receipts.

Two APIs, each used only for what it actually returns:

* **Discovery** — Tronscan ``/api/token_trc20/transfers``. It is the only
  public feed that carries a per-transfer ``block`` number, which the watcher's
  block-range scan needs. TronGrid's
  ``/v1/accounts/{address}/transactions/trc20`` no longer returns ``block`` or
  ``event_index`` (verified against Nile *and* mainnet), so reading a block
  number out of it defaults to 0 and silently drops every transfer — a paid
  invoice that never settles, with nothing raised.
* **Event index** — TronGrid ``wallet/gettransactioninfobyid``. Tron exposes no
  ``event_index`` anywhere, and two transfers to the same address inside one
  transaction are two distinct payments. The authoritative index is the
  position of the matching log in the transaction's ``log`` array, which is
  exactly the ``logIndex`` semantics the ``UNIQUE (chain, tx_id, log_index)``
  constraint depends on. Inventing ``0`` would collapse them into one credit.

Attribution is exact, never approximate: base58 addresses are decoded to their
20-byte form and compared against ``topics[2]`` of the receipt log, and the log
payload must equal the discovered amount. A same-amount transfer to a different
address in the same transaction cannot be mistaken for this one.

Receipts are cached per transaction for the life of the adapter, because the
watcher re-scans the confirmation window on every pass.

Reorg handling: a Tron receipt carries no canonical block hash, so
``block_hash`` is left empty and ``supports_reorg_check`` stays ``False``.
Settlement relies on the confirmation window instead (19 blocks, ~1 minute,
which is the exchange norm for TRC20).
"""

from __future__ import annotations

import time

import httpx
from bip_utils import Base58Decoder

from ..config import ChainSpec
from .base import ChainAdapter, ChainError, Transfer
from .evm import TRANSFER_TOPIC

_PAGE_LIMIT = 200
_MAX_PAGES = 10
_RECEIPT_CACHE_MAX = 2048

_TRON_ADDR_PREFIX = 0x41
_TRON_ADDR_CHECKSUM = 4

# Tronscan rate-limits anonymous callers at 3 requests/second and suspends the
# caller on breach (observed: HTTP 429, "allowed_rps(3)", suspended 5-120s). The
# adapter issues one feed request per address per page, so a pool of addresses
# can trip it. A single 429 must not abort the whole pass — but the retry has to
# stay bounded, or a suspended caller spins against the limiter.
_FEED_RETRIES = 2
_FEED_BACKOFF_SECONDS = (1.0, 3.0)


def _base58_to_hex20(address: str) -> str:
    """Decode a Tron base58 address to its 20-byte EVM-style hex form."""
    try:
        raw = bytes(Base58Decoder.Decode(address))
    except Exception as exc:  # every decode failure means the same thing
        raise ChainError(f"tron: not a base58 address: {address!r}") from exc
    body = raw[:-_TRON_ADDR_CHECKSUM]
    if len(body) != 21 or body[0] != _TRON_ADDR_PREFIX:
        raise ChainError(f"tron: not a Tron address: {address!r}")
    return body[1:].hex()


def _pad(hex20: str) -> str:
    return "0" * 24 + hex20.lower()


def _hex_norm(value: object) -> str:
    """Lowercase hex without a 0x prefix.

    TronGrid returns log topics and the log address *without* ``0x``, while
    ``TRANSFER_TOPIC`` and every EVM-style fixture carry it. Comparing the raw
    strings silently matches nothing, which is how a receipt with a correct log
    looks like a receipt with no log at all.
    """
    return str(value).lower().removeprefix("0x")


class TronAdapter(ChainAdapter):
    def __init__(
        self,
        spec: ChainSpec,
        rpc_url: str,
        api_key: str | None = None,
        *,
        timeout: float = 20.0,
        transport: httpx.BaseTransport | None = None,
        api_base: str = "https://apilist.tronscanapi.com",
        api_key_feed: str | None = None,
    ) -> None:
        super().__init__(spec, rpc_url, api_key)
        self.api_base = api_base.rstrip("/")
        grid_headers = {"accept": "application/json"}
        if api_key:
            grid_headers["TRON-PRO-API-KEY"] = api_key
        self._client = httpx.Client(timeout=timeout, headers=grid_headers, transport=transport)
        # Two different providers, two different keys. Sending one to the other
        # would leak the credential to a third party.
        feed_headers = {"accept": "application/json"}
        if api_key_feed:
            feed_headers["TRON-PRO-API-KEY"] = api_key_feed
        self._feed = httpx.Client(timeout=timeout, headers=feed_headers, transport=transport)
        self._receipts: dict[str, dict[str, object]] = {}

    # -- transport ---------------------------------------------------------
    def _get(self, path: str, params: dict[str, str | int] | None = None) -> dict[str, object]:
        """TronGrid GET. Raises ``ChainError``; never returns a guessed body."""
        try:
            resp = self._client.get(f"{self.rpc_url}{path}", params=params or {})
        except httpx.HTTPError as exc:
            raise ChainError(f"tron: transport failure: {exc}") from exc
        if resp.status_code != 200:
            raise ChainError(f"tron: HTTP {resp.status_code}: {resp.text[:200]}")
        body = resp.json()
        if not isinstance(body, dict):
            raise ChainError("tron: unexpected response shape")
        return body

    def _feed_get(self, path: str, params: dict[str, str | int]) -> dict[str, object]:
        last = ""
        for attempt in range(_FEED_RETRIES + 1):
            try:
                resp = self._feed.get(f"{self.api_base}{path}", params=params)
            except httpx.HTTPError as exc:
                raise ChainError(f"tron: transfer feed transport failure: {exc}") from exc

            if resp.status_code == 429:
                last = resp.text[:200]
                if attempt >= _FEED_RETRIES:
                    break
                # Honour the server's own advice when it gives any, capped so a
                # long suspension does not block the watcher's whole loop.
                delay = _FEED_BACKOFF_SECONDS[min(attempt, len(_FEED_BACKOFF_SECONDS) - 1)]
                retry_after = resp.headers.get("retry-after")
                if retry_after and retry_after.isdigit():
                    delay = min(float(retry_after), 5.0)
                time.sleep(delay)
                continue

            if resp.status_code != 200:
                raise ChainError(f"tron: transfer feed HTTP {resp.status_code}: {resp.text[:200]}")
            body = resp.json()
            if not isinstance(body, dict):
                raise ChainError("tron: transfer feed returned an unexpected shape")
            return body

        raise ChainError(
            f"tron: transfer feed rate-limited after {_FEED_RETRIES + 1} attempts "
            f"(HTTP 429: {last}). Set PAYMENTS_TRONSCAN_API_KEY, or reduce the "
            "number of pool addresses scanned per pass."
        )

    # -- ChainAdapter ------------------------------------------------------
    def latest_block(self) -> int:
        body = self._get("/wallet/getnowblock")
        header = body.get("block_header") or {}
        raw = header.get("raw_data") or {}
        number = raw.get("number")
        if not isinstance(number, int):
            raise ChainError("tron: could not read head block number")
        return number

    def receipt(self, tx_id: str) -> dict[str, object]:
        """Transaction receipt, cached. Raises if the node does not know it."""
        cached = self._receipts.get(tx_id)
        if cached is not None:
            return cached
        try:
            resp = self._client.post(
                f"{self.rpc_url}/wallet/gettransactioninfobyid", json={"value": tx_id}
            )
        except httpx.HTTPError as exc:
            raise ChainError(f"tron: receipt transport failure for {tx_id}: {exc}") from exc
        if resp.status_code != 200:
            raise ChainError(f"tron: receipt HTTP {resp.status_code} for {tx_id}")
        body = resp.json()
        if not isinstance(body, dict) or not body.get("blockNumber"):
            raise ChainError(f"tron: no receipt for {tx_id}; cannot determine its log index")
        if len(self._receipts) >= _RECEIPT_CACHE_MAX:
            for stale in list(self._receipts)[: _RECEIPT_CACHE_MAX // 2]:
                del self._receipts[stale]
        self._receipts[tx_id] = body
        return body

    def locate_event(self, tx_id: str, to_hex20: str, amount_atoms: int) -> tuple[int, int]:
        """Return ``(log_index, block_number)`` for the matching TRC20 transfer log."""
        receipt = self.receipt(tx_id)
        result = receipt.get("receipt") or {}
        if isinstance(result, dict) and str(result.get("result", "SUCCESS")) != "SUCCESS":
            raise ChainError(f"tron: transaction {tx_id} did not succeed: {result.get('result')}")
        logs = receipt.get("log") or []
        if not isinstance(logs, list):
            raise ChainError(f"tron: receipt for {tx_id} has no log array")
        block = receipt.get("blockNumber")
        if not isinstance(block, int):
            raise ChainError(f"tron: receipt for {tx_id} has no block number")
        wanted = _pad(to_hex20)
        for index, entry in enumerate(logs):
            if not isinstance(entry, dict):
                continue
            topics = entry.get("topics") or []
            if len(topics) < 3 or _hex_norm(topics[0]) != _hex_norm(TRANSFER_TOPIC):
                continue
            if _hex_norm(topics[2]) != wanted:
                continue
            try:
                value = int(str(entry.get("data", "0x0")), 16)
            except ValueError:
                continue
            if value != amount_atoms:
                continue
            return index, block
        raise ChainError(
            f"tron: transaction {tx_id} has no TRC20 log of {amount_atoms} atoms to "
            f"{to_hex20}; refusing to invent a log index"
        )

    def fetch_transfers(
        self, addresses: list[str], from_block: int, to_block: int
    ) -> list[Transfer]:
        if not addresses:
            return []
        if to_block < from_block:
            return []
        head = self.latest_block()
        contract = self.spec.contract
        out: list[Transfer] = []

        for address in addresses:
            to_hex = _base58_to_hex20(address)
            start = 0
            for _ in range(_MAX_PAGES):
                body = self._feed_get(
                    "/api/token_trc20/transfers",
                    {
                        "limit": _PAGE_LIMIT,
                        "start": start,
                        "sort": "-timestamp",
                        "count": "false",
                        "relatedAddress": address,
                        "contract_address": contract,
                    },
                )
                rows = body.get("token_transfers")
                if not isinstance(rows, list):
                    raise ChainError("tron: transfer feed returned no token_transfers array")
                if not rows:
                    break

                reached_history = False
                for row in rows:
                    block = row.get("block")
                    if not isinstance(block, int) or block <= 0:
                        # The bug this adapter was rewritten for: a missing
                        # block number used to default to 0, satisfy the
                        # `block <= from_block` filter, and vanish silently.
                        raise ChainError(
                            f"tron: transfer {row.get('transaction_id')} carries no block "
                            "number; refusing to drop it silently"
                        )
                    if block <= from_block:
                        reached_history = True
                        continue
                    if block > to_block:
                        continue
                    if str(row.get("to_address", "")) != address:
                        continue  # relatedAddress also returns outgoing transfers
                    if str(row.get("contract_address", "")) != contract:
                        continue  # a look-alike token is not money
                    if row.get("revert") is True:
                        continue
                    if str(row.get("contractRet") or "SUCCESS") != "SUCCESS":
                        continue
                    try:
                        amount = int(row.get("quant") or 0)
                    except (TypeError, ValueError):
                        raise ChainError(
                            f"tron: transfer {row.get('transaction_id')} has a non-numeric "
                            f"amount: {row.get('quant')!r}"
                        ) from None
                    if amount <= 0:
                        continue

                    tx_id = str(row.get("transaction_id", ""))
                    log_index, receipt_block = self.locate_event(tx_id, to_hex, amount)
                    if receipt_block != block:
                        raise ChainError(
                            f"tron: {tx_id} sits at block {block} in the feed but "
                            f"{receipt_block} in its receipt"
                        )
                    out.append(
                        Transfer(
                            chain=self.chain,
                            tx_id=tx_id,
                            log_index=log_index,
                            from_address=str(row.get("from_address", "")),
                            to_address=address,
                            amount_atoms=amount,
                            block_number=block,
                            block_hash="",
                            confirmations=max(0, head - block + 1),
                        )
                    )
                if reached_history or len(rows) < _PAGE_LIMIT:
                    break
                start += len(rows)
            else:
                raise ChainError(
                    f"tron: more than {_MAX_PAGES * _PAGE_LIMIT} transfers for {address} "
                    f"after block {from_block}; refusing to truncate the scan"
                )

        return out

    def native_balance(self, address: str) -> int:
        body = self._get(f"/v1/accounts/{address}")
        rows = body.get("data") or []
        if not isinstance(rows, list) or not rows:
            return 0
        return int(rows[0].get("balance", 0) or 0)

    def close(self) -> None:
        self._client.close()
        self._feed.close()


__all__ = ["TronAdapter"]

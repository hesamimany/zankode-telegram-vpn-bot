"""EVM adapter: JSON-RPC ``eth_getLogs`` against the canonical USDT contract.

Only ``Transfer`` events where ``topic2 == the invoice address`` are returned,
which keeps the result set proportional to your own invoices rather than to
global USDT traffic.

Public RPCs are not interchangeable about ``eth_getLogs``. Three behaviours are
observed on free endpoints and all three must be survivable:

* a hard block-range cap, including contradictory ones (one endpoint advertises
  50 blocks, others reject a 1000-block request with ``-32005 limit exceeded``);
* a result-count cap that *tells you the range to retry*
  (``query exceeds max results 20000, retry with the range A-B``);
* endpoints that answer a wide range but drop the connection instead of
  replying at all.

So the adapter starts at ``max_block_range``, honours a retry hint when the node
offers one, and otherwise halves the range on ``-32005`` (and once on a timeout)
down to a floor. Anything else is raised: a watcher that swallows an RPC error
concludes nobody paid.
"""

from __future__ import annotations

import re

import httpx

from ..config import ChainSpec
from .base import ChainAdapter, ChainError, Transfer

# keccak256("Transfer(address,address,uint256)")
TRANSFER_TOPIC = "0xddf252ad1be2c89b69c2b068fc378daa952ba7f163c4a11628f55a4df523b3ef"

# Endpoints disagree about how wide an eth_getLogs range may be. Below this the
# watcher cannot keep up with any real chain, so stop shrinking and fail loudly.
MIN_BLOCK_RANGE = 10

# Errors that actually mean "that range was too wide" across providers.
_RANGE_ERROR_CODES = {-32005, -32062}
_RANGE_ERROR_HINTS = ("limit exceeded", "limited to", "too many", "range")

# "query exceeds max results 20000, retry with the range 139224875-139225153"
_RETRY_RANGE_RE = re.compile(r"range\s+(\d+)\s*-\s*(\d+)", re.IGNORECASE)


class _RangeTooWide(Exception):
    """Internal: the node rejected the range. Carries its advice, if any."""

    def __init__(self, message: str, suggested_span: int | None = None) -> None:
        super().__init__(message)
        self.suggested_span = suggested_span


def _pad_address(address: str) -> str:
    return "0x" + "0" * 24 + address.lower().removeprefix("0x")


def _hex_to_int(value: str) -> int:
    if not value or value == "0x":
        return 0
    return int(value, 16)


def _classify_rpc_error(error: object) -> _RangeTooWide | ChainError:
    """Translate a JSON-RPC error object into either 'narrow the range' or fatal."""
    code: int | None = None
    message = ""
    if isinstance(error, dict):
        raw_code = error.get("code")
        code = raw_code if isinstance(raw_code, int) else None
        message = str(error.get("message", ""))
    else:
        message = str(error)

    lowered = message.lower()
    looks_ranged = code in _RANGE_ERROR_CODES or any(h in lowered for h in _RANGE_ERROR_HINTS)
    if not looks_ranged:
        return ChainError(message)

    match = _RETRY_RANGE_RE.search(message)
    if match:
        low, high = int(match.group(1)), int(match.group(2))
        if high >= low:
            return _RangeTooWide(message, suggested_span=high - low + 1)
    return _RangeTooWide(message)


class EvmAdapter(ChainAdapter):
    def __init__(
        self,
        spec: ChainSpec,
        rpc_url: str,
        api_key: str | None = None,
        *,
        timeout: float = 20.0,
        max_block_range: int | None = None,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        super().__init__(spec, rpc_url, api_key)
        self._client = httpx.Client(
            timeout=timeout,
            headers={"content-type": "application/json"},
            transport=transport,
        )
        # Default comes from the registry: endpoints differ per chain and a
        # single global width is either rejected outright or needlessly slow.
        self._max_block_range = max_block_range or spec.max_block_range
        self._rpc_id = 0

    @property
    def max_block_range(self) -> int:
        return self._max_block_range

    # -- transport ---------------------------------------------------------
    def _rpc(self, method: str, params: list[object]) -> object:
        self._rpc_id += 1
        payload = {"jsonrpc": "2.0", "id": self._rpc_id, "method": method, "params": params}
        try:
            resp = self._client.post(self.rpc_url, json=payload)
        except httpx.HTTPError as exc:
            raise ChainError(f"{self.chain}: RPC transport failure: {exc}") from exc
        if resp.status_code != 200:
            raise ChainError(f"{self.chain}: RPC HTTP {resp.status_code}: {resp.text[:200]}")
        body = resp.json()
        if "error" in body:
            classified = _classify_rpc_error(body["error"])
            if isinstance(classified, _RangeTooWide):
                raise classified
            raise ChainError(f"{self.chain}: RPC error: {body['error']}")
        return body.get("result")

    def _get_logs(self, from_block: int, to_block: int, addresses: list[str]) -> list[object]:
        """``eth_getLogs`` over ``(from_block, to_block]``, narrowing if refused.

        A refused range is not an error condition worth crashing on — but an
        infinite retry at the same width is worse, because the watcher silently
        stops advancing. Shrink to a floor, then raise with the endpoint named.
        """
        topics = [TRANSFER_TOPIC, None, [_pad_address(a) for a in addresses]]
        span = self._max_block_range
        cursor = from_block
        collected: list[object] = []
        last_reason = ""
        transport_narrowed = False

        while cursor < to_block:
            chunk_end = min(cursor + span, to_block)
            try:
                logs = self._rpc(
                    "eth_getLogs",
                    [
                        {
                            "address": self.spec.contract,
                            "fromBlock": hex(cursor + 1),
                            "toBlock": hex(chunk_end),
                            "topics": topics,
                        }
                    ],
                )
            except _RangeTooWide as exc:
                last_reason = str(exc)
                # A node that names the range it will accept is the cheapest
                # source of truth; otherwise halve.
                candidate = exc.suggested_span or span // 2
                candidate = max(MIN_BLOCK_RANGE, min(candidate, span - 1 or MIN_BLOCK_RANGE))
                if candidate >= span:
                    candidate = max(MIN_BLOCK_RANGE, span // 2)
                if span <= MIN_BLOCK_RANGE:
                    raise ChainError(
                        f"{self.chain}: {self.rpc_url} refuses eth_getLogs even at "
                        f"{MIN_BLOCK_RANGE} blocks ({last_reason}). Use an authenticated "
                        "RPC endpoint; a watcher that cannot scan cannot settle invoices."
                    ) from None
                span = candidate
                continue
            except ChainError as exc:
                # A provider that drops the connection instead of replying is
                # indistinguishable from a too-wide query; narrow once, then
                # let the error surface (a DNS failure must not retry forever).
                if (
                    "transport failure" in str(exc)
                    and span > MIN_BLOCK_RANGE
                    and not transport_narrowed
                ):
                    transport_narrowed = True
                    span = max(MIN_BLOCK_RANGE, span // 2)
                    continue
                raise

            if not isinstance(logs, list):
                raise ChainError(f"{self.chain}: unexpected eth_getLogs payload")
            collected.extend(logs)
            cursor = chunk_end
        return collected

    # -- ChainAdapter ------------------------------------------------------
    def latest_block(self) -> int:
        return _hex_to_int(str(self._rpc("eth_blockNumber", [])))

    def chain_id(self) -> int:
        """EIP-155 chain id. Used to prove an endpoint is the network you meant."""
        return _hex_to_int(str(self._rpc("eth_chainId", [])))

    def token_decimals(self) -> int:
        """``decimals()`` read off the configured token contract."""
        result = self._rpc("eth_call", [{"to": self.spec.contract, "data": "0x313ce567"}, "latest"])
        if not isinstance(result, str) or not result.startswith("0x"):
            raise ChainError(f"{self.chain}: decimals() returned {result!r}")
        return _hex_to_int(result)

    def block_hash(self, block_number: int) -> str:
        result = self._rpc("eth_getBlockByNumber", [hex(block_number), False])
        if not isinstance(result, dict):
            raise ChainError(f"{self.chain}: block {block_number} unavailable")
        return str(result.get("hash", ""))

    def fetch_transfers(
        self, addresses: list[str], from_block: int, to_block: int
    ) -> list[Transfer]:
        if not addresses:
            return []
        if to_block < from_block:
            return []

        head = self.latest_block()
        wanted = {a.lower() for a in addresses}
        out: list[Transfer] = []

        for entry in self._get_logs(from_block, to_block, addresses):
            if not isinstance(entry, dict):
                continue
            topics = entry.get("topics") or []
            if len(topics) < 3:
                continue
            to_addr = "0x" + str(topics[2])[-40:]
            if to_addr.lower() not in wanted:
                continue
            amount = _hex_to_int(str(entry.get("data", "0x0")))
            if amount <= 0:
                continue
            block_number = _hex_to_int(str(entry.get("blockNumber", "0x0")))
            out.append(
                Transfer(
                    chain=self.chain,
                    tx_id=str(entry.get("transactionHash", "")),
                    log_index=_hex_to_int(str(entry.get("logIndex", "0x0"))),
                    from_address="0x" + str(topics[1])[-40:],
                    to_address=to_addr,
                    amount_atoms=amount,
                    block_number=block_number,
                    block_hash=str(entry.get("blockHash", "")),
                    confirmations=max(0, head - block_number + 1),
                )
            )
        return out

    def native_balance(self, address: str) -> int:
        return _hex_to_int(str(self._rpc("eth_getBalance", [address, "latest"])))

    def close(self) -> None:
        self._client.close()

    @property
    def supports_reorg_check(self) -> bool:
        return True


__all__ = ["TRANSFER_TOPIC", "EvmAdapter"]

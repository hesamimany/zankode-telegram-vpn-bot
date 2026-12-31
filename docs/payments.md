# Payments

Two ways to pay, one admin section (**🏦 پرداختها** in the panel):

> Why the destination card is frozen at order creation: see
> [ADR 0002](adr/0002-destination-card-frozen-at-order-create.md).

| Method | Money lands in | Credited by |
|---|---|---|
| Card-to-card | one of your bank cards | an admin approving the receipt |
| Crypto (USDT) | an address derived from your own xpub | the chain watcher, automatically |

Both share the same rule: **the bot never trusts the buyer for proof of payment.**
Card payments wait for a human; crypto payments wait for the chain.

---

## 1. Card-to-card

### The card list

**پنل → 🏦 پرداختها → 🏦 کارتهای پرداخت**

- **➕ افزودن کارت** — send `شماره کارت | نام صاحب کارت | بانک`. The bank is
  optional; it is filled from the card's BIN when omitted.
- Tapping a card opens it: edit holder / bank / note, **✅ فعال کردن**, **🔀 افزودن به چرخش**, **🗑 حذف**.
- **Random card rotation**: any number of cards can be added to the shuffle pool
  (`payment_cards.in_shuffle`). While the pool has at least one card, every new
  order shows a random member of that pool and freezes it on the order exactly
  like the active card. With an empty pool the single active card is used, so
  a shop that never turns this on behaves as before. Non-pool cards are never
  picked even if they are active.
- Exactly **one** card is active. That is enforced by a partial unique index
  (`payment_cards(is_active) WHERE is_active = 1`), not by convention, so no bug
  can produce two "active" cards and an ambiguous invoice.
- The card **number is immutable**. Changing a number in place would silently
  redirect every order that has not been paid yet; add a new card and activate
  it instead.
- Deleting the active card promotes the oldest remaining card. Deleting the last
  card leaves the shop with no card, and the invoice screen says so instead of
  showing a placeholder.

Validation: 16 digits after normalising Persian/Arabic digits, spaces, dashes
and dots, plus the Luhn checksum. A card with an unknown BIN is still accepted —
the bank name is a display nicety, not a validity rule.

### The payer-card step

A card-to-card invoice is **not shown** until the buyer sends the number of the
card **they will pay from**:

```
ثبت سفارش  →  «شماره کارتی که با آن پرداخت میکنید را ارسال کنید»  →  فاکتور
```

Why: a shop with three open orders of the same amount cannot tell which transfer
belongs to which order from the receipt photo alone. With the payer's card on the
order, an admin matches the incoming transfer to the right order.

- The number is stored once (`orders.payer_card`); a later message cannot
  overwrite the card the buyer already committed to.
- The buyer sees it masked (`6037 99** **** 2233`); the admin receipt screen
  shows it in full.
- Every entry point enforces the step: the purchase flow, the order screen's
  «ادامه پرداخت», and «ارسال فیش» all route through the same check.

### Frozen destination card

`create_order` writes `card_id`, `card_number_snapshot` and
`card_holder_snapshot` onto the order. Switching the active card, changing the
shuffle pool, editing the holder, or deleting the card afterwards **does not
change what an open order tells the buyer to pay**. Orders created before this
feature fall back to the currently active card when rendering.

### Paying from the wallet

The invoice screen always offers **⚡ پرداخت از کیف پول** on an open order and
shows the wallet balance next to the payable amount; the payer-card step offers
the same button so a wallet-only buyer never has to enter a card number. A
wallet payment is atomic (deduct balance, write `wallet_transactions`, approve
the order, deliver) and needs no payer card. Pressing it with a short balance
refuses and names the exact shortfall instead of hiding the option.

Card number rendering: the four-digit groups are wrapped in an LTR isolate
placed **outside** the `<code>` tag, so the groups read left-to-right inside the
Persian message while tapping the code still copies clean digits (no invisible
U+2066).

### Upgrading an existing shop

The old single card lived in the `card_number` / `card_holder` settings. On
startup `ensure_legacy_card()` imports it as the first (active) card, once, and
the legacy settings are kept in step whenever the active card changes. Nothing
to do by hand.

---

## 2. Crypto (USDT)

### Architecture

```
buyer ──> bot ──> payments-core (PyPI) ──> invoice + deposit address
                      │
   background task ───┴─> chain RPC (read-only, xpub only)
                      │
                      └─> invoice paid ──> order approved ──> delivery
```

`payments-core` is a **published package**, installed from PyPI — not a copy in
this repo. Address derivation, confirmation counting and exactly-once crediting
are the code that loses money when two versions disagree, so there is one
published implementation and the bot consumes it:

```
payments-core>=0.1.0,<0.2
```

Upgrade deliberately (read its changelog, run this bot's suite), never by
floating to the latest major. A test asserts no `zankode/payments/core` directory
reappears, because a vendored fork silently drifts.

The package keeps its own SQLAlchemy database, on the bot's own Postgres in the
`payments` database — same server and credentials, so there is one store to back
up. `PAYMENTS_DB_URL` overrides it; on a SQLite bot (local runs, tests) it falls
back to `payments.db` next to `config_shop.db`. The bot only reads invoice status
from it, so the watcher can be moved to a separate host later without touching the
bot.

**The database itself is created at startup.** `payments_core` creates its *tables*,
never the database, so a clean server used to log `database "payments" does not
exist` and leave crypto disabled. `crypto.ensure_ledger_database()` (called from
`app.py` before the crypto summary) connects to the ledger DSN, and when the server
answers "does not exist" it connects to the same server's `postgres` maintenance
database and runs `CREATE DATABASE "<name>" OWNER "<bot role>"`. Requirements and
behaviour:

- the bot's Postgres role needs `CREATEDB` (`ALTER ROLE zankode CREATEDB;` — done
  once per cluster), otherwise startup logs the exact `CREATE DATABASE` statement
  to run by hand instead of failing silently;
- it is a no-op when the database is already reachable, so restarts and clean
  redeploys are safe;
- the name comes from the DSN and is validated against `[A-Za-z0-9_]{1,60}` before
  it is interpolated into DDL; anything else is refused with a log line;
- a SQLite ledger is a file, so the check returns immediately.

Note that a *new* Postgres container (a fresh Dokploy service, not just a new bot
image) starts with only its `POSTGRES_DB`; the first bot startup after that creates
the ledger database on its own.

What the core guarantees, and what the tests prove:

| Guarantee | Mechanism |
|---|---|
| a payment is credited at most once | `UNIQUE (chain, tx_id, log_index)` + `ON CONFLICT DO NOTHING` |
| nothing is credited before confirmation | chain-specific confirmation window (Tron 19, BSC 25, Polygon 64, Ethereum 12) |
| a reorged payment is un-credited | block-hash re-verification, credit recomputed from surviving events |
| two invoices never share an address | row-locked address lease |
| dust cannot settle an invoice | `min_credit_atoms` floor (1 USDT) |
| a look-alike token is not money | contract address compared against the registry |
| the bots cannot spend | only xpubs are loaded; no signing code in the package |

### Environment

Only **xpubs** (watch-only) go in the environment. Never an xprv — a private key
on the bot host puts spendable funds behind a Telegram webhook.

Generate them on your own machine, offline, with the helper (it prints only the
public values and writes the 24-word seed to a file at mode 600):

```bash
python -m scripts.crypto_wallet_setup --out ~/zankode-seed.txt --addresses 5
```

- Use a **dedicated** seed for the shop, not your personal wallet's.
- Back the seed file up offline. It is the only thing that can move funds out of
  the invoice addresses; the bot never needs it and must never receive it.
- The printed Tron addresses are the pool: fund each with ~1.5 TRX so it can
  send, then seed the same count in the panel.

Then create `.env` from `.env.example` (`cp .env.example .env`) and fill it in.
It is gitignored and excluded from the image; production values belong in the
orchestrator's env (Dokploy), not in the repo.

```bash
# mainnet (real money) | testnet (worthless tokens on a public test chain).
# Selects the whole per-chain registry: contracts, endpoints and confirmations.
PAYMENTS_NETWORK=mainnet

# Tron (TRC20) — account-level xpub at m/44'/195'/0'
PAYMENTS_TRON_XPUB=xpub6...

# EVM chains — account-level xpub at m/44'/60'/0'
PAYMENTS_EVM_XPUB_BSC=xpub6...
PAYMENTS_EVM_XPUB_POLYGON=xpub6...
PAYMENTS_EVM_XPUB_ETHEREUM=xpub6...

# Optional: your own RPC / TronGrid key (network-aware public defaults ship)
PAYMENTS_RPC_BSC=
PAYMENTS_RPC_POLYGON=
PAYMENTS_RPC_ETHEREUM=
PAYMENTS_TRONGRID=
PAYMENTS_TRONGRID_API_KEY=
# Tronscan rate-limits anonymous callers at 3 rps; a pool of addresses trips it.
PAYMENTS_TRONSCAN_API_KEY=

# Testnets with no canonical USDT (Sepolia, Amoy) need a contract address.
# PAYMENTS_CONTRACT_POLYGON=0x...
# PAYMENTS_CONTRACT_ETHEREUM=0x...

# Optional: override the ledger DSN. Unset -> the bot's own Postgres, database
# "payments". Needs `payments-core[postgres]` (already in requirements.txt).
# PAYMENTS_DB_URL=postgresql+psycopg://user:pass@host:5432/payments
```

A chain is only offered when it is **both** toggled on in the panel **and** has
an xpub **and** has a token contract. The panel shows which of those is missing:
«انتخاب شده، اما xpub تنظیم نشده ⚠️» / «… قرارداد توکن تنظیم نشده ⚠️».

Every invoice records the network it was created on, so flipping
`PAYMENTS_NETWORK` never re-points an open mainnet invoice at a test token. On a
testnet build the invoice screen says **🧪 TESTNET** so nobody mistakes a test
payment for a real one.

### Panel settings

**پنل → 🏦 پرداختها → 💠 پرداخت با ارز دیجیتال**

| Setting | Default | Meaning |
|---|---|---|
| وضعیت (enabled) | off | master switch; while off, no crypto button is shown |
| نرخ هر تتر | unset | Toman per USDT. **0 disables the flow** — the bot never guesses a rate |
| مهلت پرداخت | 30 min | invoice TTL (5–240) |
| شبکهها | Tron | per-chain toggle; a chain also needs its xpub |
| استخر آدرس | — | seed pre-derived (Tron: pre-activated) addresses, and see free/assigned counts |

**🔄 دریافت نرخ خودکار** asks a public exchange (Wallex, then Nobitex) for the
USDT/Toman price. It is a convenience, not a dependency: if the feed is down the
message says so and the stored rate is untouched.

### Amounts

```
USDT = ceil(Toman / rate, 2 decimals)
```

Rounding **up** means the shop never asks for less than the listed price. The
core's underpay tolerance (50 bps) then absorbs exchange skimming, while a
materially short payment still does not settle the invoice.

### Tron needs a pre-activated pool

A fresh Tron address cannot **send** until it holds TRX, and receiving USDT does
not activate it. So Tron invoices come from a pool you seed in advance
(~1.1 TRX per address, paid by the first funder):

**💠 پرداخت با ارز دیجیتال → 📦 ساخت آدرس Tron (TRON (TRC20))** → count → done.

When the pool is exhausted the bot refuses to create an invoice with a clear
message instead of handing out an address that cannot be swept. EVM chains
derive a fresh address per invoice for free.

### Settlement

A background task (`crypto-watch`, every 20 s) runs one watcher pass over the
enabled chains and then settles orders:

| Chain state | Order |
|---|---|
| `paid` / `overpaid` | approved, service delivered, buyer notified |
| `paid` but the order is no longer open | **not** auto-credited; an admin is alerted with chain + amount |
| `pending` / `partial` | unchanged, buyer can press «🔄 بررسی پرداخت کریپتو» |
| `expired` | invoice closed, buyer told once, can pick another method |
| `expired_paid` | paid after the deadline — manual review, never auto-credited |

Approval is atomic on the order status, so a duplicated watcher pass cannot
deliver twice.

### Withdrawal — manual by design, and the bot helps with the two hard parts

There is **no automatic sweep**, and there cannot be: the package ships no
signing code, so a compromised bot host cannot move a single atom. Withdrawal is
an operator action. `tests/test_crypto_withdrawal.py` asserts that nothing in the
bot glue references the sweeper, so an auto-sweep cannot be wired in by accident.

**🏦 پرداختها → 💠 پرداخت با ارز دیجیتال → 🏦 آدرس برداشت**

Per enabled chain:

- **🏦 مقصد …** — set the withdrawal destination. The address is checksum
  validated (Tron base58check, EVM EIP-55 when mixed case), because one wrong
  character sends the money to an address nobody controls. A rejected address
  keeps the prompt open for a retry. Changing it later is the same button.
- **📋 آدرسهای …** — the deposit addresses themselves, copyable, with their
  state. **🩺 بررسی موجودی** reads each *used* address's USDT and native balance
  so you know where the money is and which addresses still need gas.

Then, from your own wallet: send gas (≈1.5 TRX per Tron address, a little BNB per
BEP20 address), send the USDT out, and repeat.

Two things this screen deliberately does not do:

- It never shows a failed balance read as `0`. An address whose read failed is
  marked «موجودی نامشخص» — a false zero is how money gets left behind.
- It does not check `free` pool addresses. They have never been shown to a
  buyer, so they cannot hold anything, and TronGrid's per-address endpoint
  rate-limits hard (three rapid calls return HTTP 429, measured).

### TronGrid rate limits

The `/v1/accounts/{address}` endpoint used for balances is throttled per second.
Measured on this key: three back-to-back requests return **HTTP 429**, while
1.2 s apart all succeed. The client therefore paces reads (`TRON_READ_INTERVAL`),
retries a 429 with a real backoff, and honours `Retry-After` up to 5 s. Always
send `PAYMENTS_TRONGRID_API_KEY` — anonymous limits are far tighter.

### Before taking real money

1. Run the test suites: `python -m unittest discover -s tests`.
2. Set `PAYMENTS_NETWORK=testnet`, configure the testnet xpub/RPC (Tron Nile and
   BSC testnet ship a canonical test USDT; Sepolia and Amoy need
   `PAYMENTS_CONTRACT_*`), seed a few addresses and create one invoice from a
   test bot. The invoice screen must say 🧪 TESTNET.
3. Send a small testnet amount and watch the order flip to approved.
4. Switch back to `PAYMENTS_NETWORK=mainnet` (or drop the variable), then a
   first real payment of 1–2 USDT, reconciled by hand on the explorer.
5. Keep the sweeper off this host: `payments_core.sweeper._broadcast` raises by
   design. Consolidation belongs on a machine that holds the xprv.

### Upgrading payments-core

Python 3.11+ is required (`datetime.UTC`). The image runs 3.12 and CI tests 3.11
and 3.12.

```bash
pip install -U 'payments-core>=0.1.0,<0.2'
python -m unittest discover -s tests
```

The glue in `crypto.py` touches `Settings.chains()`, `spec_for()`,
`create_invoice()`, `to_view()`, `seed_pool()` and `Watcher.poll_chain()` — that
is the surface that has to keep compiling. Two upstream changes already broke it
once and are now covered by tests:

- thresholds moved from atoms to whole USDT (`min_credit_usdt`), and the old
  `PAYMENTS_MIN_CREDIT_ATOMS` is **rejected** rather than ignored;
- `ChainSpec.native_decimals` is separate from `decimals`, so a gas balance must
  be formatted with the former.

### Known limits

- The rate is a **manual** number. If the market moves and nobody updates it,
  invoices are priced at the old rate — check it when you check prices.
- A public RPC can disappear or start refusing `eth_getLogs`; the panel's chain
  toggles let you disable that chain without redeploying, and the watcher logs
  the error rather than reporting "no payments".
- Nothing here is a hosted processor: funds sit on the invoice addresses until
  you sweep them.
- **TLS is verified, including for the rate feed.** On a host behind a
  TLS-inspecting proxy, OpenSSL can reject the interception certificate
  (`certificate verify failed: Missing Authority Key Identifier`) and the rate
  refresh reports that as an error without touching the stored rate. Point
  `SSL_CERT_FILE` at a bundle that includes the proxy's root certificate; never
  disable verification for a money endpoint.

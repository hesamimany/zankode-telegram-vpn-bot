# Codes and the wheel of fortune

Two growth features that both pay money out of the shop, so both are one
transaction per payout and both leave an audit row behind.

## Coupon kinds

`coupons.kind` has three values, and the two redemption paths refuse each
other's codes on purpose:

| kind | what it does | redeemed from | guards |
|---|---|---|---|
| `percent` | percentage off one order | order screen (`u:coupon:<order>`) | `max_discount` caps the value, `min_amount` sets a floor |
| `fixed` | fixed Toman off one order | order screen (`u:coupon:<order>`) | capped at the order's base amount |
| `wallet` | bonus code: credits the wallet | **کیف پول → 🎁 ثبت کد هدیه** (`u:bonus`) | use cap mandatory, value bounded to 1,000–5,000,000 Toman |

Every kind shares: `is_active`, an optional `expires_at`, `max_uses` with
`used_count`, one use per user (`UNIQUE(coupon_id, user_id)`), and an optional
`owner_user_id` for a code issued to one person (wheel prizes use it).

### Scope (product-specific codes)

`coupons.scope_type` / `scope_id` pin an order-discount code to one target:

| `scope_type` | valid on | `scope_id` |
|---|---|---|
| `all` (default) | every order | `0` |
| `product` | every plan under that product | `products.id` |
| `category` | every plan whose product is in that category | `plan_categories.id` |
| `plan` | exactly one plan variant | `plans.id` |

Existing codes default to `all`, so nothing changes for them. `apply_coupon()`
checks the order's `plan_id` against the scope inside the same transaction and
refuses a mismatch with «این کد فقط برای … است». Wallet bonus codes have no
order, so creating one with a non-`all` scope is refused.

Admin guided creation asks for the scope right after the kind (general /
product / category / plan, with a picker when a target is needed); the pipe
forms accept an optional trailing scope token such as `product:3`,
`category:2` or `plan:5` (`all` or empty = general). The coupon list marks a
scoped code with 🧩 and its page shows the resolved scope name.

`create_coupon()` in `zankode/storage.py` is the only writer, so the guided
admin flow, the pipe form and the wheel cannot create a code the redemption
path would have to reject.

### Redemption

`redeem_bonus_code(uid, code)` runs `BEGIN IMMEDIATE`, then in one transaction:
validates the code, writes `users.wallet_balance`, appends a
`wallet_transactions` row (`tx_type = bonus_code`, `reference_type = coupon`),
inserts `coupon_uses` with `order_id = 0` (a redemption with no order behind it),
and bumps `used_count`. The wallet write happens on the same connection because
`change_wallet()` opens its own connection and `BEGIN IMMEDIATE`, which would
nest and read a stale balance.

## Wheel of fortune

Off by default (`wheel_enabled = 0`): a wheel that credits wallets has to be
switched on deliberately.

| setting | meaning |
|---|---|
| `wheel_enabled` | `1`/`0` — also controls whether the menu shows **🎡 گردونه شانس** |
| `wheel_cost` | Toman charged per spin from the wallet, `0` = free |
| `wheel_cooldown_hours` | minimum gap between two spins of one user, `0` = none |
| `wheel_prizes` | JSON array: `{"label", "kind": wallet/coupon/none, "value", "weight"}` |

`zankode/wheel.py` normalises that table (2–8 sectors, weights positive,
`wallet` value positive, `coupon` value 1–100) and falls back to
`DEFAULT_PRIZES` when the stored value is unusable, so a broken setting can
never make the wheel pay something the owner did not configure.

`spin_wheel(uid)` also runs one transaction: cooldown check, entry fee
(`wheel_cost` ledger row), weighted draw, prize (`wheel_prize` ledger row, or a
personal one-use `WHEEL-XXXXXX` code valid 7 days), then a `wheel_spins` row
with the sector, prize and cost. `wheel_stats()` reports spins, players,
payouts and the fees collected.

Sector weights are odds, not sector sizes: the wheel is drawn with equal
sectors and the captioned legend states each sector's real chance.

### Rendering

Pillow draws the wheel (numbers on sectors, pointer at the top, prize legend in
the caption) as an animated GIF that spins and settles with the winning sector
under the pointer. Without Pillow the spin still works and the result arrives as
text — media is decoration, never the payout.
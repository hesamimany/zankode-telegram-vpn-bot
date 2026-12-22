# General products and plan categories

The shop is no longer VPN-only. It is a two-level catalog:

- **Product** (`products`): what is being sold — a VPN service, a license, an
  account, or any other service. Has a title, description, a display-only
  `kind`, a category, active/inactive state and sort order.
- **Plan / variant** (`plans`): one sellable offer under a product — price,
  duration, delivery mode, expiry/renewal rules and capacity.

Users browse **category → product → plan → buy**. Each plan keeps its own
price and delivery behavior, so one product can have several durations/tiers.

## Kinds (display-only)

`PLAN_KINDS` in `zankode/config.py`:

| key | label |
|---|---|
| `vpn` | سرویس VPN / کانفیگ |
| `license` | لایسنس |
| `account` | اکانت |
| `service` | سرویس |
| `other` | سایر |

`kind` only drives labels/icons and hides VPN-only spec lines (traffic, IP
limit) for non-VPN products. Delivery behavior comes from the plan's
`provision_mode`.

## Delivery modes (`plans.provision_mode`)

| mode | behavior |
|---|---|
| `xui` | Auto-provisions one 3X-UI client (unchanged). |
| `inventory` | Pops a config from `inventory` when `auto_delivery` is on; otherwise admin hand-off. |
| `manual` | **No stock, no auto-delivery.** After payment approval the order shows up as an admin delivery card; the admin sends the payload by text or file. Never draws from or alerts on inventory. |

Admin plan page cycles the mode with **🚚 حالت تحویل**.

## Manual delivery payloads

`orders` stores either/both:

- `delivered_config` — text (config, license key, credentials, instructions)
- `delivered_file_id` + `delivered_file_type` (`photo` | `document`) — a file
  the admin sent

`stage_delivery_payload()` binds the first payload to the order *before*
sending, and retries resend exactly that payload (`u:config` re-fetches it,
gift redemption delivers it, recovery retries it). Long captions are sent as
a follow-up protected message after the file.

## Expiry and renewal

- `plans.no_expiry = 1` — orders for this plan never get `expires_at`; expiry
  warnings are skipped and UI shows «بدون انقضا ♾». Snapshotted onto the order
  as `orders.no_expiry_snapshot`.
- `plans.allow_renew = 0` — hides renewal buttons/CTAs and rejects `u:renew`
  / `u:renewfast` for that plan's orders. Default is `1` (existing behavior).

## Categories

`plan_categories` (title, sort_order, is_active). Admin: **📦 محصولات →
🗂 دسته‌بندی‌ها** — add, rename, reorder (⬆️/⬇️), toggle, delete (products are
detached, not deleted). Users see only categories that contain an active
product with an active plan; products without a category appear under
**سایر**.

## Migration

On startup `init_db()` runs `_backfill_products()`: every existing plan without
a `product_id` gets one product carrying its old title/description, so old
plans keep working and still display their original title. Plans inserted
directly with no product (legacy code/tests) still appear in the shop as
top-level buttons and keep working.

## Files

- Schema/migration/CRUD: `zankode/storage.py`
- Admin screens: `zankode/handlers/admin_views.py`, callbacks in `admin.py`
- Text-entry actions: `zankode/handlers/messages.py`
- User catalog + renewal gating: `zankode/handlers/user.py`, `zankode/ui.py`
- Delivery paths: `zankode/services.py`
- Tests: `tests/test_general_products.py`, `tests/test_postgres_backend.py`

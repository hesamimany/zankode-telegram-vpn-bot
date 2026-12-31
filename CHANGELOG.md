# Changelog

## 2.2.15 — 2026-12-31

### Fixed
- **`/start` no longer shows the language picker and then the home page.** The picker now *replaces* the home screen and `u:setlang:<code>` edits that same message into the menu in the chosen language. Already-started accounts that never picked a language (every row created before 2.2.12) silently default to the shop language (`ui_language`, fa) instead of being asked again; only brand-new accounts get the prompt, and `/lang` reopens it on demand.
### Changed
- **Ticket thread localized for customers** (`ticket.*`, `ticket_prio.*`, `btn.*` keys): transcript header, subject/priority line, rating line, empty state, hint line, message sender labels (You/Support/photo/attachment) and thread buttons follow the customer's language (`ticket_transcript_text(t, msgs, uid=…)`, `ticket_thread_kb(t, uid)`, `ticket_message_line(..., uid=…)`, `ticket_priority_text(t, uid)`). Admin transcript view stays Persian.
- **Monolith sweep, slice 6**: order flag helpers (`order_provision_mode` … `order_has_no_expiry`) moved to `features/order_flags.py`, re-exported from `storage`; `order_xui_traffic_gb` annotated `-> float` (it returns a float).

## 2.2.14 — 2026-12-31

### Changed
- **Support hub localized** (`support.*`, `ticket_cat.*`, `ticket_status.*`, `btn.*` keys): the support header, open-ticket summary, category picker, hub buttons and ticket category/status labels follow the customer's language (`ui.ticket_category_text(t, uid)`, `ui.ticket_status_text(t, uid)`, `ticket_category_kb(uid)`, `support_hub_kb(t, unread, uid)`).
- **Monolith sweep, slice 5**: admin analytics queries (`segment_user_ids`, `segment_rows`, `notification_counts`, `fraud_candidates`, `dashboard_metrics`, `daily_revenue`) moved to `features/analytics_store.py`, re-exported from `storage`.

## 2.2.13 — 2026-12-31

### Changed
- **Orders list localized** (`orders.*`, `status.*` keys + `ui.status_label(status, uid)`): the "my orders" header, empty state, per-order rows ("#id • plan • status") and every order status label follow the customer's language.
- **Monolith sweep, slice 4**: admin work-card alerts (`record_admin_alert`, `unresolved_admin_alerts`, `mark_admin_alerts_resolved`, `admin_alert_resolution`) moved to `features/admin_alerts_store.py`, re-exported from `storage`.

## 2.2.12 — 2026-12-31

### Added
- **Language picker on first start**: a customer (or admin) with no chosen language gets a فارسی/English prompt before the home screen; `u:setlang:<code>` stores it and opens the menu. Default stays the shop language (`ui_language`, fa). The Telegram-locale auto-detection added in 2.2.2 is removed — nothing is guessed from the client anymore.
- **⚙️ پروفایل و تنظیمات in the main menu** for everyone (users and admins); the account screen keeps its button too. `/lang` re-opens the language picker.
### Changed
- **Services screen localized** (`services.*` keys): title, empty state, summary line, per-service tail ("تا date" / "delivered") and gift entries follow the customer's language; Persian text otherwise unchanged.

## 2.2.11 — 2026-12-31

### Added
- **Customer profile & settings screen** (`u:settings`, migration v13 `users.reminders_enabled`): one page with the customer's own data (name, username, id, join date, wallet balance, order and active-service counts, language, reminder state), a 🔔 reminder switch that gates expiry reminders, the expiry grace notice, win-back messages and the trial follow-up, and a 📦 JSON export of the customer's own data (profile, orders, wallet transactions, trial claim — no panel identifiers). Entry point added to the account screen.
### Changed
- **Monolith sweep, slice 3**: sales reports (`sales_report`, `today_report_text`, `rolling_report_text`, `month_report_text`) moved to `features/report_store.py`, re-exported from `storage`.
- **Wallet screen and transaction labels localized** (`wallet.*`, `tx.*` keys): `u:wallet` text/buttons and `ui.tx_label(tx_type, uid)` follow the customer's language.

## 2.2.10 — 2026-12-31

### Changed
- **Monolith sweep, slice 2**: plans/products/categories persistence moves to `features/catalog_store.py` (storage.py is now 4297 lines, down from 5015 before the sweep); every name stays re-exported from `storage`.
- **Home screen and main menu follow the customer's language** (`home.*` + more `btn.*` keys, fa/en): `home_text()`, `main_kb(uid)` and `_test_button_title(uid)` now use `t_user`, with the Persian output unchanged. The test button carries the localized "Free test — <category>" label.

## 2.2.9 — 2026-12-31

### Changed
- **♻️ Link reset now rotates the subscription URL too**: besides a new UUID, the panel client gets a fresh `sub_id`, so `/sub/<old>` stops resolving (revoking a leaked link) instead of serving the new UUID. `xui_services.sub_id` is updated, `orders.delivered_config` is rewritten when it held the old subscription URL (so 📡 لینک اشتراک and the QR show the new link immediately), and the confirmation tells the customer their old link is dead and to re-add the new one.

## 2.2.8 — 2026-12-31

### Fixed
- **3X-UI client update payload, final field**: only `allowedIPs` is a `[]string`; `forwardedPorts` is a plain string on the update struct (`cannot unmarshal array into ... forwardedPorts of type string`). 2.2.7 had converted both — reverted the second. Verified against the live panel: an idempotent re-stamp of order #44 now succeeds and reads back the same comment.

## 2.2.7 — 2026-12-31

### Fixed
- **3X-UI client update payload, second half**: `allowedIPs` / `forwardedPorts` come back from GET as strings while the update endpoint expects `[]string` (`cannot unmarshal string into ... clientPayloadWithHwid.allowedIPs of type []string`). `update_client()` now normalises both, so link reset / renewal / alias re-stamp complete on this panel build.

## 2.2.6 — 2026-12-31

### Fixed
- **3X-UI client edits failed on panels that return the row `id` as a number**: `XUIClient.update_client()` now sends `id` as a string, matching the Go payload (`cannot unmarshal number into ... clientPayloadWithHwid.id of type string`). This broke the customer link reset (`u:svcreset`) and would have broken renewal/alias re-stamps on such a panel.
- **`/start` no longer auto-detects the language for admin accounts**: the owner and admins follow the shop-wide `ui_language` (and the release digest language) unless they pick a language from 🌐 زبان, so an English Telegram client no longer switches the owner to English.
- Link-reset failures now log the panel error instead of returning silently.

## 2.2.5 — 2026-12-31

### Changed
- **Monolith sweep, slice 1** (`refactor`): wallet/top-up persistence →
  `features/wallet_store.py`, VIP tiers + gift codes → `features/gift_store.py`,
  broadcast recipients + job queue → `features/broadcast_store.py`, staged
  actions/undo/batch → `features/admin_state_store.py`, and the canonical 3X-UI
  comment helpers → `features/xui_identity.py`. Every name stays re-exported from
  `storage` / `services`, so call sites and tests are unchanged (storage.py
  −485 lines, services.py −97 lines).
- **Account screen is translated** (`account.*` / `btn.*` keys in the `fa` and
  `en` catalogs): `account_text()` and `account_kb(uid)` follow the customer's
  own language; the Persian text is byte-identical to before.

### Fixed
- `features/wheel_store.py` no longer imports the unused `change_wallet`, which
  made a direct `wallet_store` import fail with a circular import.
- Broadcast recipients read the owner id through `storage` again, so an owner set
  after import (or patched by tests) is still excluded from global sends.

## 2.2.4 — 2026-12-31

### Added
- **Provisioning outbox** (`features/provision_queue.py`, table `provision_queue`): a paid 3X-UI order whose panel call failed is queued and retried by the operations loop with exponential backoff (2/5/15/60/240/720 min, 6 attempts); the owner is alerted when the last attempt fails, the order stays approved for manual delivery.
- **Daily panel/DB reconciliation report** (`features/reconcile.py`): every live service is checked against 3X-UI once a day; missing clients are summarised to the owner, a panel error aborts the pass and a clean day stays silent.
- **Owner alerts for unhealthy conditions** (`features/owner_alerts.py`): stale operations-loop heartbeat, a spike of handled errors (`owner_alert_error_spike`) and a failed scheduled backup each raise one owner message per day.
- **Monthly restore drill** (`features/restore_drill.py`): the newest backup is restored into a scratch SQLite file, checksum verified and core tables counted against the live DB, then the scratch copies are removed and the owner gets the result.
- **Global new-user flood guard** (`features/flood_guard.py`): `flood_new_user_per_min` (0 = off) caps first-contact `/start` per minute; over the limit unknown accounts get a retry message, admins/existing users are untouched and the owner is alerted at most every 10 minutes.
- **Prometheus `/metrics`** on the optional portal HTTP server (orders by status, revenue today, active services, handled errors, backup/heartbeat age); `PORTAL_METRICS_TOKEN` guards it when set.
- **Win-back messages** (`features/winback.py`, `winback_enabled` off by default): staged nudges days after expiry (`winback_stages`), one per stage per customer, skipped after any purchase, each with a personal one-use percent coupon.
- **Trial follow-up** (`features/trial_followup.py`): one coupon message a few days after a free test ends (`trial_followup_percent` = 0 disables), never after a purchase.
- **Loyalty extras** (`loyalty_expire_days`, `loyalty_streak_reward`, both off by default): points expiry with an idempotent ledger marker and a daily check-in streak stored in `loyalty_streaks` (migration v11).
- **One-tap top-up for the missing wallet amount** on the order payment screen (shortfall rounded up to 5,000 Toman, never below `wallet_min_topup`).
- **Per-user monthly invoice CSV** (Jalali month picker from the account screen).
- **Share-sheet button for campaign promo links** in the admin campaign list.

### Changed
- **Stale crypto rate guard** (`crypto_rate_max_age_hours`, default 24, 0 disables): a priced Toman rate older than the window blocks new crypto invoices with a clear message and alerts the owner once a day to re-enter it; a rate with no recorded timestamp is left alone.
- **Ticket assignment is first-claim-wins**: `a:tassign` refuses a ticket another admin already holds and names who has it; unclaimed open tickets older than an hour carry a `⏳ Nh` badge in the inbox.
- **New tickets are intent-tagged** from the first message (پرداخت/اتصال/سفارش/فنی); an agent's own tag is never overwritten.
- **Admin coupon list/detail show an expiry countdown** (`۳ روز مانده` / `۵ ساعت مانده` / `منقضی`).
- Wallet top-up duplicate receipts now write the same `duplicate_receipt_blocked` / `duplicate_receipt_race_blocked` audit rows as orders.
- A screen-navigation test now asserts every top-level user screen keeps a way back.

## 2.2.3 — 2026-12-31

### Added
- **Subscription link + QR screen** (`u:sublink` / `u:subqr`): the order and live-service screens open a copyable subscription link with a QR photo (falls back to text when `qrcode` is missing), for completed non-gift orders that actually have a subscription URL.
- **Customer-initiated link reset** (`u:svcreset`): new panel UUID for one service, canonical comment re-stamped, audited; one reset per service per 24 h, blocked while the customer has an open ticket, panel failure leaves the old credential.
- **Traffic usage bar** on the live service screen (`ui.usage_bar`).
- **Expiry grace window** (`expiry_grace_hours`): an expired service stays connected for the configured hours (panel `expiryTime` extended, one notice, stage `grace`) before the normal expiry notice; new lifecycle setting prompt.
- **Install wizard** (`u:install`): text-only per-platform connection guide with optional admin overrides (`install_guide_android|ios|windows`).

### Changed
- Release digest is now sent per admin in their own language: Persian bullets from `features/release_notes_fa.py` when the recipient's language is `fa` (`users.language`, else `ui_language`), English otherwise; bullets are HTML-escaped.

## 2.2.2 — 2026-12-31

### Added
- **Release digest for the owner and admins after an update** (`zankode/features/release_notes.py`): on boot, when `zankode.__version__` differs from `settings.last_notified_version` (or the value is still empty), the owner and every admin holding `panel.view` receive the `CHANGELOG.md` bullets for that version (max 10, markdown stripped). An unchanged version sends nothing, and if Telegram is unreachable the stored value is left alone so the next boot retries. `CHANGELOG.md` is now copied into the Docker image.

### Quality
- `pyright` gate for `zankode/features` and `zankode/i18n.py` (new CI job) plus the 19 real type findings it surfaced fixed.
- `ruff` E/F pass over `zankode/features` and `tests` (F401/F403/F405/E501 ignored for the wildcard re-export convention), 11 findings fixed.
- Dependabot for `pip` and `github-actions`.
- Standing invariants recorded as ADRs under `docs/adr/` (binary GB units, frozen destination card, no panel wording to customers, feature-module layout).

## Unreleased

### Added
- **Reliability and maintainability pass (schema migrations, typed settings, splits, CI).**
  - Versioned schema migrations (`zankode/migrations.py`, `schema_migrations` table) replace one-off startup upgrades; fresh and existing SQLite/Postgres databases both converge idempotently, and a failed migration is recorded.
  - Typed settings schema (`zankode/settings_schema.py`): every constrained key declares its kind/bounds/choices; admin prompts reject invalid values (`strict=True`) while the storage write path clamps legacy callers so old behavior is preserved.
  - Heavy DB work runs off the event loop via `run_in_thread` (backups, CSV exports, reports, dashboard refresh, broadcast recipient queries).
  - Monoliths split without breaking imports: ticket persistence → `features/ticket_store.py`, coupons → `features/coupon_store.py`, wheel storage → `features/wheel_store.py`, ticket reply/SLA → `features/ticket_service.py`, backup delivery → `features/backup_service.py`; new admin screens live in `handlers/admin_panels.py` + `handlers/admin_extras.py`, and all new features live under `zankode/features/`.
  - `zankode/i18n.py` centralizes message catalog lookup (`fa`/`en` via `ui_language`) and number/date/percent formatting.
  - CI now runs `ruff` correctness checks, coverage with a floor, a PostgreSQL 16 parity job, and an advisory `pip-audit` job.
- **Expiry reminders at 7/3/1 days** (`expiry_reminder_days`, configurable): each stage fires once per service, records `expiry_remind_stage`, and the warning/expiry keyboards include one-tap renewal (plus fast wallet renewal when the balance covers the plan).
- **Auto-renew from wallet** (per service, `u:autorenew:` / `orders.auto_renew`): the operations loop renews services expiring within `auto_renew_hours` when the wallet covers the plan, moves the flag on inventory renewals, retries every 6 hours, and warns once about a shortfall. Controlled by `auto_renew_enabled`.
- **Traffic usage alerts and extra quota add-ons**: one warning at `usage_alert_percent` (default 80%) and one at 100%, deduplicated in `usage_alerts`; users can buy extra GB from the wallet (`quota_addon_price_per_gb` / `quota_addon_options`) which calls the 3X-UI API, records a `quota_addons` row, resets alerts, and refunds the wallet if the panel call fails.
- **Campaign promo deep links** (`/start camp_<code>` or `promo_<code>`): first visit attributes the user, issues a personal one-use coupon (`campaign_attributions`), and orders carry `campaign_id`/`campaign_code`; the admin screen reports visits, conversions and revenue per campaign and enforces the redemption cap.
- **Customer analytics dashboard** (`a:analytics`): LTV, ARPU, AOV, funnel, cohort retention, renewal rate, churn rate and top rejection reasons over 7/30/90-day windows.
- **Support quality dashboard, canned-answer manager and ticket tags**: per-agent replies/assignments/closures and average first-response time, monthly CSAT trend and rating distribution (`a:supportq`); add/delete canned replies from the panel (`a:tquick`); tag tickets with presets or a custom tag (`a:ttag`).
- **Loyalty points and cashback** (`loyalty_enabled`, off by default): completed orders earn points at `loyalty_points_per_1000` scaled by tier (bronze ×1 / silver ×1.25 / gold ×1.5), idempotent per order, redeemable to the wallet above `loyalty_min_redeem` at `loyalty_point_toman` per point; users get a points screen from the wallet.
- **Signed expiring config portal**: completed text-config services can mint an HMAC-signed, expiring browser link (`/p/<token>?s=<sig>`) rendered by an optional stdlib HTTP server (`PORTAL_ENABLED=1` or `portal_base_url`), with `PORTAL_SECRET` and `portal_token_ttl_hours`.
- **Scheduled encrypted backups + restore tooling**: `backup_schedule_hours`, `backup_retention`, `backup_encrypt` (Fernet + PBKDF2, `BACKUP_PASSPHRASE`), checksum recorded in `backup_runs`, archives pruned by retention, and `scripts/restore_backup.py` verifies SHA-256 and restores SQLite archives.
- **Observability**: heartbeat file written by the operations loop, `python -m zankode.health` Docker HEALTHCHECK, correlation ids in logs, and an admin **🩺 وضعیت سیستم** screen showing DB/migrations, heartbeat age, last backup, 3X-UI and crypto status.
- `a:lifeset` / `a:loyalty` / `a:backupset` / `a:portalset` admin settings screens for the new knobs.
- `tests/test_new_features.py` (29 tests: migrations, settings validation, i18n, expiry stages, auto-renew, usage/quota, campaigns, analytics, support quality, loyalty, portal, backups, observability, offloading, split re-exports) and `tests/test_admin_roles.py` now scans every handler module for unmapped callbacks.
- **Reset free-test accounts for all users**: the admin test page has a
  **♻️ بازنشانی تست همه کاربران** button (confirm step `a:set:testresetok`) that
  clears every `test_claims` row, the `test_reviews` queue and the per-user
  `test_review_required` manual-review flag, so all users can claim a free test
  again; delivered inventory configs are not recycled and reused 3x-ui test
  clients get their traffic reset on the next claim. The page shows the claim
  count.
- **Free test bound to a product category + landing page**: the admin test page
  gained a **🗂 دسته محصول تست** picker (`test_category_id`, `0` = unbound). The
  main-menu button now carries only the category name (`اکانت تست — <دسته>`);
  pressing it opens a landing page (`u:test`) showing the category, its active
  products/plans (title, description, price, duration, quota) and the test
  quota/duration, with **🎁 دریافت اکانت تست** (`u:testclaim`) issuing the test
  and a shortcut to the category's plans. The test-traffic prompt now spells out
  binary units (1 GB = 1024 MB) and MB input (`100M` for 100 MB).
- **Product-specific discount codes** (`coupons.scope_type` / `scope_id`):
  codes can now be scoped to a category (`category`), a product (`product`), or
  a single plan variant (`plan`); existing codes stay general (`all`). The
  guided admin flow asks for the scope right after the kind and offers pickers
  for products/categories/plans; the pipe/quick and bulk text forms accept an
  optional trailing scope token (`product:3`, `category:2`, `plan:5`). Applying
  a scoped code to a different product/plan is refused with the target named
  («این کد فقط برای … است»), wallet bonus codes reject a non-general scope, and
  the coupon list marks scoped codes with 🧩.
- **Wallet payment is now always visible on the payment page**: the invoice
  screen (and the payer-card step) always shows **⚡ پرداخت از کیف پول** with
  the wallet balance, instead of hiding the button when the balance is short;
  pressing it with insufficient funds names the exact shortfall. Wallet payment
  works without a payer card, for rejected orders too, and clears the pending
  step after success.
- **Random card rotation for card-to-card destinations**: each payment card has
  a **🔀 افزودن به چرخش** toggle (`payment_cards.in_shuffle`); when the pool is
  non-empty every new order freezes a random card from it, and an empty pool
  falls back to the single active card. The admin card list marks shuffled cards
  with 🔀 and the payments hub reports how many cards are in rotation.
- **Fixed reversed card number groups in RTL messages**: card numbers are
  now wrapped in an LTR isolate placed outside the `<code>` entity, so
  `6037 9911 5544 2233` reads in order while tapping still copies clean digits.
- **Bulk coupon/bonus-code creation with random codes**: **🎟 کدها → ⚡ ساخت گروهی** takes `تعداد | طول | نوع | مقدار | سقف | روز | پیشوند` (e.g. `20 | 8-12 | percent | 15 | 10 | 7 | ZK`), generates 1–200 unique codes in one transaction with per-code random length, optional prefix, and the same validation rules as single creation (percent/fixed/wallet). Codes are printed in copyable chunks with a link back to the coupon list.
- **Remaining quota and time on admin views**: the admin order page now shows used/total traffic, remaining volume and remaining days/hours (or «بدون انقضا ♾» / «منقضی شده»), and the admin user profile lists the user's purchased services with the same remaining quota + time summary.
- **Broadcast (پیام همگانی / هدفمند) rebuilt on one persistent engine.** Sending a message now shows a confirmation card (recipients count, «✅ ارسال», «🧪 تست به خودم», «❌ انصراف») instead of blasting immediately; jobs live in `broadcast_jobs` and resume from the persisted cursor after a restart; progress message has a «⏹ توقف ارسال» button; final report separates ✅ sent, ⛔ blocked/deleted (flagged `is_blocked=1`, skipped in future blasts) and ❌ other failures; global blasts exclude admin accounts. See `docs/broadcast.md`.
- `tests/test_broadcast.py` (job classification + dead-chat flagging, cancel midway, resume from cursor, confirm/test/cancel/stop flow) and a Postgres job-parity test.
- **General products and plan categories**: the shop now has a two-level catalog — `products` (title, description, display `kind`: VPN/license/account/service/other, category) and `plans` as sellable variants under them. Existing plans are backfilled one product each on startup and keep working untouched. Users browse **دسته‌بندی → محصول → پلن → خرید**; non-VPN kinds hide the VPN traffic/IP lines. See `docs/general-products.md`.
- New plan delivery mode **`manual`** (`provision_mode` cycle: xui → inventory → manual): no stock, no inbound/XUI fields, no low-stock alerts; every approved order goes to the admin delivery card. Admins can deliver **text or a photo/document file** (`orders.delivered_file_id` / `delivered_file_type`, staged first-wins via `stage_delivery_payload`, resent by retry, `u:config` and gift redemption).
- Per-plan flags **`no_expiry`** (never sets `expires_at`, skips expiry notices, snapshotted as `orders.no_expiry_snapshot`) and **`allow_renew`** (hides/rejects renewal when off; default on).
- Admin **🗂 دسته‌بندی‌ها** CRUD (add, rename, reorder, toggle, delete-detach) and **🧩 محصولات** screens (kind, category, variants, archive), wired into `CAP_PLANS`.
- `tests/test_general_products.py` (catalog/migration, category/product CRUD, manual mode skipping stock, document delivery, no-expiry/renew, user catalog flow, admin screens) and a Postgres parity test in `tests/test_postgres_backend.py`.
- Admin **work cards now resolve for everyone**. A receipt, wallet top-up, ticket message or manual-delivery request is fanned out as one message per admin; the delivery is recorded in `admin_alerts` (`kind`, `entity_id`, `admin_id`, `chat_id`, `message_id`), and any resolution strips the keyboard from **every** copy and sends one line — verdict + `name • HH:MM` — to the other admins. A press on an already-handled card answers "قبلاً بررسی شده … 👤 Admin • 14:32" instead of a bare refusal, so nobody re-answers the same customer or re-approves the same payment. See `docs/admin-alerts.md`.
- The **first admin to answer a ticket is assigned to it** (`tickets.assigned_to` was never set before), so the ticket header names one owner instead of everyone assuming somebody else is on it. A later reply from another admin does not steal it.
- `tests/test_admin_alerts.py` covers the fan-out record, the resolve (keyboards stripped, only the other admin notified, idempotent), the stale answer, a second admin pressing ✅ on a resolved receipt and the ticket auto-assign; `tests/test_postgres_backend.py` covers the Postgres `RETURNING id` insert and the resolved-row count.
- The referral **commission percentage is frozen per referral**: the rate in force when a friend joined is stored on that referral row, so raising or lowering the setting only affects later joins (older referrals keep their rate for life). Existing rows are backfilled with the rate in force at migration, and every payout records the rate it used.
- A configurable **invite ceiling** (`referral_max_invites`, 0 = unlimited) caps how many invited friends one referrer is paid for; invites beyond it are still recorded and still earn the buyer their bonus, and the referrer is told once why that purchase paid nothing.
- Referral **milestone rewards** are back, wired to the wallet-era program: every `referral_milestone_invites` invited friends **or** every `referral_milestone_buys` paying invitees unlocks one personal discount coupon (`referral_milestone_percent`, one use, owner-bound, 30 days). The referral screen shows live progress, a claim button appears when a milestone is ready, **🏆 جایزه‌های من** lists issued codes, and the referrer is nudged when a friend joins or a payout moves the bar.
- The referral program is operator-configurable in **⚙️ تنظیمات → 🎁 برنامه دعوت دوستان**: on/off, commission percent, invite ceiling, buyer-bonus cap and percentage, both milestone targets, reward percent, plus a report of total commissions, buyer bonuses, referrer/invitee counts, the rates currently locked in and the top referrers (same `settings` capability, so it stays with the owner).
- The buyer's first-purchase bonus is now `min(cap, percent × purchase)`, so a cheap plan can never pay out more than it costs; the default (`100%`) keeps the previous flat bonus. It is the buyer's bonus, so it is paid even when their referrer is blocked or out of invite slots.
- A referral **confirmation for the invitee** ("دعوت ثبت شد …") and a "a friend joined with your link" note for the inviter, so both sides see the link worked.
- `tests/test_referral.py`: 36 tests covering registration (one referrer per user, first link wins), the rate frozen at join time, the invite ceiling, per-order idempotency, the one-time buyer bonus, blocked-referrer handling, milestone unlock on each track, double-claim refusal, the rate backfill migration, the handler screens and the admin summary.
- Wallet **bonus codes**: a third coupon kind (`wallet`) that credits the wallet instead of discounting an order. Users redeem one from **کیف پول → 🎁 ثبت کد هدیه**; redemption is one transaction that writes the balance, a `wallet_transactions` row (`bonus_code`) and a `coupon_uses` row, so a code can never pay twice and every credit is auditable. A bonus code requires a use cap and is bounded to 1,000–5,000,000 Toman, and the two flows refuse each other's codes.
- Coupon limits that did not exist before: `expires_at` (a code can die), `min_amount` (minimum order value) and `max_discount` (cap on a percentage code), plus `owner_user_id` for a code issued to one person. Existing coupons keep working with every limit empty.
- Guided coupon creation in **🎟 تخفیف → ➕ ساخت کد**: pick the type (درصدی / مبلغ ثابت / هدیه نقدی) and answer one prompt per field, with per-kind validation; the pipe form survives as **⌨️ فرم سریع متنی** and now accepts `| days | min_amount | max_discount`. The list shows kind, remaining capacity and dead codes, paginates, and each code's page shows redemptions plus the discount it has actually paid out.
- **🎡 گردونه شانس** (wheel of fortune), owner-configured and off by default: a draw with weighted sectors, an optional wallet entry fee, and a cooldown per user. Prizes are wallet credit, a personal one-use discount code, or nothing; every spin is charged, drawn, paid and recorded in one transaction (`wheel_spins`), and the admin screen reports spins, players, payouts and the fees collected.
- The wheel is rendered as an image: an animated GIF that spins and settles with the winning sector under the pointer (numbers on sectors, prize legend in the caption), falling back to a static PNG or plain text when Pillow is unavailable.
- The home header is now one status card rendered by `ui.home_text()` for both `/start` and the 🏠 home button: brand, wallet balance, active services, orders in flight, and an open-ticket line only when there are unread replies. The ASCII frame, the greeting sentence and the instruction line are gone, and the admin `welcome_text` appears once, only on a first-time `/start`.
- One colour pattern for every button, enforced from a single resolver (`_premium_style_for_button`): `primary` for navigation and browsing (and always for بازگشت / منوی اصلی), `success` for money-in and confirmations, `danger` only for irreversible actions. A call site can no longer override it, which turned the 44 red navigation buttons blue in one go and made the admin panel's منوی کاربر match the user's.
- Card-to-card payments are now a managed section instead of two flat settings: a `payment_cards` table with add / edit / delete / activate, **🏦 پرداختها → 🏦 کارتهای پرداخت** in the admin panel, and exactly one active card enforced by a partial unique index. Deleting the active card promotes the oldest remaining one, and an upgraded shop imports its old `card_number` setting as the first card automatically.
- Buyers now send **their own card number** as the first step of a card-to-card payment, before the invoice is shown. The number is validated (16 digits + Luhn) and stored on the order, so an admin can match an incoming transfer instead of guessing between two receipts of the same amount. The invoice screen shows the card masked (BIN + last four); the receipt review screen shows it in full.
- Orders freeze the destination card they displayed (`card_id` / `card_number_snapshot` / `card_holder_snapshot`), so switching the active card or editing the card list cannot redirect a payment someone already made.
- Crypto (USDT) payments on Tron, BNB Smart Chain, Polygon and Ethereum, built on the published `payments-core` package (installed from PyPI, not vendored): per-invoice deposit addresses derived from an xpub, a background chain watcher, exactly-once crediting and confirmation gating. Buyers choose **💠 پرداخت با ارز دیجیتال**, pick a network, and get the exact amount, address and deadline; a chain-confirmed payment approves and delivers the order automatically.
- `PAYMENTS_NETWORK=testnet` selects the core's whole testnet registry (Tron Nile, BSC testnet, Sepolia, Amoy), so the pipeline can be exercised end to end with worthless tokens before real money. Every invoice records the network it was created on, a testnet invoice is labelled **🧪 TESTNET** on the buyer's screen, and a chain without a token contract is never offered.
- Admin **💠 پرداخت با ارز دیجیتال** screen: enable/disable, Toman-per-USDT rate (manual entry plus a one-click refresh from a public exchange feed), invoice deadline, per-network toggles, and address-pool seeding with live pool counts. Gated by a new `payments.manage` capability (owner + admin, not support).
- **🏦 آدرس برداشت** screen: a withdrawal destination per chain, checksum-validated (Tron base58check, EVM EIP-55) and re-editable at any time, plus the copyable list of deposit addresses with their state and an on-demand balance read (USDT + native) for the addresses that have actually been used. Withdrawal itself stays manual — the bot holds no signing key, and a test asserts nothing in the bot glue touches the sweeper.
- BEP20 (BNB Smart Chain) USDT is verified end to end before being offered: `chain_id=56` and `decimals()=18` are read off the live chain (a 6-vs-18 slip misprices every invoice by 12 orders of magnitude) and the pricing path is asserted at the atom level.
- `docs/payments.md` documents both flows, the environment variables for xpubs/RPC, the address-pool requirement on Tron, and the testnet ladder before taking real money.
- `scripts/install-payments-env.sh` appends the payment variables to the production env file idempotently: backs up first, drops any previous `PAYMENTS_*` lines, refuses a block missing a required key or a host without the file, then forces the service so the container re-reads it.
- The bot logs an error at startup when the invoice database is outside the container's `/data` volume — otherwise every redeploy deletes the invoices while orders still reference them, and a new invoice can re-lease an address that already holds money.
- `scripts/crypto_wallet_setup.py` generates a dedicated 24-word seed offline and prints only the watch-only xpubs plus the deposit addresses to pre-fund. It refuses to overwrite an existing seed (a silent replacement would orphan every funded address) and never prints the seed itself; derivation is delegated to `payments_core.keys` so there is one implementation of it.
- Three-tier admin roles (`owner` / `admin` / `support`) stored in a new `admins` table, with promotion and revocation from the user profile (**🛡 تعیین نقش مدیریتی**) and an owner-only **🛡 مدیران** roster. `ADMIN_USER_ID` stays the immutable owner; granted roles take effect immediately and are revoked on the next callback.
- One capability gate for the whole `a:` namespace plus a matching keyboard filter, so a support user sees and can press only customer-ops screens (receipts, tickets, wallet top-ups, user lookup); sales figures, pricing, broadcast, exports, settings, 3X-UI and backups stay with admin/owner.
- Admin work items fan out by capability (`notify_admins`) instead of always landing in the owner's chat: receipts, ticket media, manual-delivery prompts and low-stock alerts reach every role that can act on them, and staged text-entry prompts are delivered to the admin who started the flow.
- Per-plan sales capacity (`stock_limit`, admin **📦 ظرفیت فروش**) for auto 3X-UI plans and inventory plans alike; `0` keeps a plan unlimited. A slot is taken by each non-cancelled order, released when the order is rejected/cancelled or its service expires, renewals never consume a slot, and a full plan stays listed but cannot be purchased.
- Bulk inbound update per plan: **🛰 اعمال گروهی Inbound روی کاربران پلن** re-applies one inbound set to every live 3X-UI client of the plan (attach missing, detach previous), updates the local mapping, and updates the plan default for future purchases.
- Support tickets are now a persisted two-way conversation instead of one forwarded message: a `ticket_messages` table keeps the whole transcript (user, support, internal notes), `tickets` gained `category` / `priority` / `assigned_to` / unread counters / `first_response_at` / `ack_at` / `escalated_at` / `nudged_at` / `closed_by` / `rating`, and existing databases are upgraded in place on SQLite and PostgreSQL.
- The user side reads the ticket back as a transcript digest (**📄 مشاهده گفتگو**) and stays inside the conversation after each message — the `support` action is no longer cleared on send, so follow-ups need no menu walk. Closing, reopening and a 1–5 star rating with an optional comment are inline.
- The admin ticket inbox sorts unread tickets first, adds a closed-archive tab, category filters, search by ticket number / user id / name / username, a per-ticket transcript with internal notes, one-tap canned replies, "assign to me", and close/reopen that keeps the history.
- Immersion without inventing a UI Telegram does not have: unread badges on **پشتیبانی** and **🎫 تیکت‌ها**, a 👀 reaction plus a one-time "دیده شد" note when support first opens a ticket, and an **↩️ ادامه گفتگو** button attached to every reply.
- Ticket SLA jobs in the operations loop: unanswered tickets escalate to every holder of `tickets.reply` once (`ticket_sla_minutes`, default 30), quiet threads nudge the user (`ticket_nudge_days`, default 3), idle tickets auto-close with a rating prompt (`ticket_autoclose_days`, default 7). `0` disables each.
- Ticket wording that signals an outage or a payment problem (قطعی، وصل نمی، شارژ نشد، …) raises the ticket to **فوری** once, so it does not queue behind a pricing question.
- `docs/tickets.md` documents the ticket tables, both flows, the SLA settings and the permission mapping.
- **Admin UI: live counters, work inbox, smarter paging, dashboard, undo and batch.**
  - The admin main menu buttons show live pending counts (`🧾 فیش‌ها`, `💳 کیف پول‌ها`, `🎫 تیکت‌ها`, `🚨 ضدتقلب`) and a **📥 کارهای امروز** inbox (`a:inbox`) with pending receipts and inline ✅ approve (reusing the work-card alert resolution so other admins' cards retire) plus ❌ routing to the existing reject-reason flow.
  - A shared pager (`صفحه X از Y`, ⬅️/بعدی plus a numeric jump row for up to 9 pages) is used across orders, wallet top-ups, buyers, buyer orders, test reviews, tickets, coupons, segments, fraud users, delivery histories, stock/test items and the inbox. Wallet top-up approve/reject now carry the page they came from and return to it.
  - Order lists gain sort (newest / oldest / amount) and a recency window (all / 7 / 30 days) encoded in the callback, and richer rows (status badge + amount).
  - The sales dashboard renders 7/30-day revenue as text sparklines (`▁▂▃▄▅▆▇█`), has a **🟢 زنده** auto-refresh toggle backed by a background task (`dashboard_watch_loop`) that stops when the admin navigates away, plus 📈 reports / 📤 CSV export buttons; the report picker adds ۷ روز اخیر، ۳۰ روز اخیر and ماه قبل.
  - Block/unblock (`a:ublock:` → `a:ublockok:`) and role revoke (`a:arevoke:` → `a:arevokeok:`) now ask for confirmation first.
  - Reversible actions (order reject, block toggle, role grant/revoke) can be undone from **↩️ بازگردانی** (`a:undo`) within 5 minutes, per admin.
  - Pending receipts can be multi-selected (`a:batch`) and approved or rejected together with one reason (`a:batchdo:`).
- **Customer-named services + Telegram identity in the 3X-UI panel.** Services can be
  given a short alias (≤32 chars, `orders.service_alias` on the root order so renewals
  and gifts inherit it): **✏️ نام سرویس / 🗑 حذف نام سرویس** on the order page
  (`u:svcname:` / `u:svcnameclr:`, staged as the `service_alias` text action), shown on
  the «سرویس‌های من» buttons, the order page and the admin order/user views. Every
  panel stamp (create, renew, alias change, test client) now renders one canonical
  comment via `services.xui_client_comment()` — `brand | svc #root | alias | plan |
  tg <id> @username <name>` (≤250 chars, identity always kept) — so renewals no longer
  overwrite the comment with a bare `Zankode renewal #N`, and `tgId` stays the owner's
  Telegram id. Renaming re-stamps the panel client best-effort. Migration v9 adds the
  column; `tests/test_service_alias.py` covers the flow.

### Fixed
- **Ticket-answered admin notification no longer repeats the actor line.** `send_ticket_reply` passed the actor (`👤 name • HH:MM`) as `extra`, while `resolve_admin_alerts` already prints it, so other admins saw the same line twice. The note now carries the ticket's user (name + id), category/priority and a short reply excerpt instead.
- **Discount/bonus codes keep the case the admin typed.** `create_coupon` (and the guided flow's code step) silently upper-cased the input, so `offMiXed10` was stored as `OFFMIXED10`; the code column and redemption lookups are already `COLLATE NOCASE`, so the upper-casing was only cosmetic and now only spaces are stripped. Randomly generated codes and the wheel/referral prefixes remain uppercase as before.
- **«پرداخت از کیف پول» with a short balance gave no feedback.** The callback router answers every press once to stop the spinner, and Telegram rejects a second `answerCallbackQuery`, so the handler's refusal alert was silently dropped — from the user's side the button did nothing. `services.answer()` now falls back to a short `reply_text` when a second answer is rejected, and the wallet-payment refusal also re-renders the current screen with «⚠️ موجودی کیف پول کافی نیست؛ کمبود: …» so the press always produces visible feedback.
- **Every button visible in the admin panel now opens for the role that sees it.** The delivered-test-accounts history (`a:testdeliveries:` / `a:testdeliveryitem:`) was accidentally resolving to the owner-only `a:test` settings prefix, so admins/support got «دسترسی ندارید»; both now belong to `CAP_PANEL`. As a permanent guarantee, every keyboard rendered through `edit()` (and the photo order card) is filtered by the viewer's role (`filter_admin_keyboard`), so a role can never be shown a button it cannot press; the capability-map test now scans every UI/handler file, not only `admin.py`.
- **Low-stock alerts no longer fire for XUI, manual, or disabled plans.** `check_low_stock` treated every non-manual plan as inventory, so an active XUI plan (e.g. «سرویس حجمی اقتصادی ۱ ماهه — ۲۰ گیگ») with zero config stock alerted forever; a disabled plan or a plan under a disabled product could also alert through the direct delivery/stock paths. Alerts now require an active inventory-mode plan with an active product; `notification_counts.low_plans` applies the same rule.
- **Admin text edits return to the page the button came from.** Saving a plan field, product/category edit, stock add, ticket reply/note, card/crypto/settings edit, coupon/wheel/referral setting or XUI client change now re-renders that screen instead of dumping the admin back to the main panel (`return_to_screen` in `messages.py`).
- **Broadcast ended with a false «⚠️ خطای موقت»**: the old `broadcast()` referenced an undefined `aid` when sending the final panel button, so the error handler fired *after* the summary was already edited. The engine is replaced by the persistent job above; no undefined variable and no post-summary crash.
- **Dynamic plan/product edits were denied even for the owner**: `plan_edit_<field>` (and `product_edit_*`) were not in the action capability map, so every text edit on a plan ended in «⛔ دسترسی ندارید» (visible as `admin_deny action:plan_edit_stock_limit` in `audit`). `roles.can_action` now maps those prefixes to `CAP_PLANS`; the owner and admin pass, support still does not.
- **Owner/admin using the user panel**: (1) the callback router's forced-join gate did not exempt admins, so an owner who is not a member of the force-join channel had user-side buttons (including back buttons) intercepted by the join prompt — now admins bypass it like `access_ok` already did; (2) user-side pending actions (receipt, wallet top-up, coupon, gift code, payer card, ticket comment) were intercepted by the admin action gate and answered «دسترسی ندارید» — they now fall through to the user flow; (3) pressing any admin button or re-entering the user panel clears a stale pending text prompt, so back navigation can no longer leave an old edit prompt armed.
- The crypto ledger **database is created at startup** when the server does not have it. `payments_core` creates its tables inside an existing database and nothing created the database itself, so a clean server logged `database "payments" does not exist` on every pass and crypto stayed off. `crypto.ensure_ledger_database()` checks the ledger DSN, and on "does not exist" runs `CREATE DATABASE "<name>" OWNER "<bot role>"` against the same server's maintenance database — idempotent, name-validated, and it logs the exact SQL to run by hand when the role lacks `CREATEDB`. Covers new clusters as well as a fresh Postgres container. `docs/payments.md` documents it; tests cover the no-op, the name guard, the "no database name" case and the real create on Postgres.
- Admin alerts from background jobs never arrived: `notify.py` resolved its target with `getattr(context_or_bot, "bot", …)`, and PTB 22 exposes `Bot.bot` as the bot's own **User**, so ticket-SLA escalation died every loop with `User.send_message() got multiple values for argument 'parse_mode'`. A real `Bot` is now recognised first (`notify.bot_of`), the same pattern in the ticket reply path (`services.py`) uses it too, and a regression test covers a bare Bot and a context.
- Referral screens and the milestone claim button did nothing on a **PostgreSQL** deployment: `referral_locked_rates` grouped by `COALESCE(rate_percent, ?)`, and PostgreSQL rejects a bound parameter inside the grouping expression (`column must appear in the GROUP BY clause`). The rows are grouped in Python now, and `tests/test_postgres_backend.py` covers the screen render, the locked-rate listing and a frozen-rate payout so a SQLite-only suite can no longer hide it.
- The crypto invoice ledger now lives in the bot's own Postgres (`payments` database) instead of a separate SQLite file: same server and credentials, so there is one store to operate. The admin backup now includes it under `payments/` in the archive, and a ledger it cannot read is reported inside the archive instead of being silently skipped. `PAYMENTS_DB_URL` still overrides; a SQLite bot keeps the old side-by-side file for local runs.
- Card inserts go through the backend-neutral `RETURNING id` helper. On PostgreSQL `cursor.lastrowid` is `None`, so the legacy-card import at startup crashed the bot before polling began.
- Wallet top-up screens and the settings page read the active card from the card table instead of the legacy `card_number` setting, so they can no longer show a card the panel does not list.
- The settings screen no longer offers a free-text "card number" / "card holder" field: card changes go through the card section, which keeps one source of truth and a full edit history in `audit`.
- A crypto payment that lands on an order cancelled in the meantime is escalated to an admin with the chain and amount instead of being dropped by the settlement pass.
- A blocked admin no longer keeps panel access: the block check now runs before the admin namespace instead of after it.
- CSV exports, order receipts and delivery notifications go to the admin who requested them instead of the owner's chat.
- Background events (XUI provisioning failures, delivery persistence, bulk inbound updates) record the real actor or `NULL` in `audit` instead of attributing the action to the owner.
- Buyer-facing screens no longer mention 3X-UI or expose the internal `zk_<uid>_<order>` client identifier.
- When no subscription template is configured, delivered panel links have their profile name rewritten to the shop name instead of the panel client email.

### Testing
- `tests/test_bonus_codes.py` covers mixed-case code preservation (stored verbatim, still resolved case-insensitively).
- `tests/test_payment_cards.py` covers card validation (Persian digits, Luhn, BIN), CRUD, the single-active-card invariant, promotion on delete, the legacy-setting import, the frozen per-order card snapshot and the set-once payer card.
- `tests/test_crypto_payments.py` covers Toman→USDT conversion (including round-up and a missing rate), invoice binding, address uniqueness, settlement at most once, the confirmation window, the dust floor, expiry notification and escalation of a payment on a cancelled order.
- `tests/test_crypto_withdrawal.py` covers address validation for both chains (checksum enforced, wrong chain refused), the per-chain withdrawal setting, BEP20's 18-decimal atom count including a value past int64, balance-response mapping, the rule that a failed read is reported instead of shown as zero, and the guard that no auto-sweep is wired in.
- `tests/test_crypto_payments.py` also guards the package boundary: no vendored core directory may reappear, imports must resolve outside the repo, thresholds are read as whole USDT, and both the legacy atom setting and a seed pasted into an xpub field are rejected.
- New suites cover plan capacity accounting and the user-facing leakage of panel identifiers.
- `tests/test_admin_roles.py` covers the capability map (including a guard that every `a:` callback literal in `handlers/admin.py` resolves to a capability), role storage and owner immutability, the gate for all three roles, menu/gate agreement, and notification fan-out.
- `tests/test_admin_inbox.py`, `tests/test_admin_paging.py`, `tests/test_admin_dashboard.py` and `tests/test_admin_undo_batch.py` cover the admin inbox + menu badges, the shared pager + order sort/range + page-preserving wallet actions, dashboard sparklines/report ranges/live-toggle loop, and confirm dialogs + undo + batch approve/reject.

## 2.2.1 — 2026-08-18

### Reliability & Correctness
- Service validity now starts on actual delivery/activation instead of order creation.
- Gift validity starts when the recipient redeems the Gift Code; 3X-UI gift clients are provisioned for the recipient at redemption time.
- Orders freeze a technical provisioning snapshot (mode, inbound IDs, quota, and IP limit) so later plan edits cannot change an already-created order.
- 3X-UI renewals now keep one canonical service root instead of appearing as duplicate active services.
- Inventory renewals are modeled as new delivered credentials rather than falsely extending the old credential.
- Existing v2.2.0 XUI renewal rows are migrated into a single canonical service mapping.
- 3X-UI create/renew retries reconcile remote state first and use deterministic exact expiry targets to avoid duplicate clients and double renewal after crashes.
- Renewal recovery detects an already-applied remote target before replaying traffic reset.
- Inventory/XUI credentials are durably staged before Telegram delivery, preventing a sent credential from returning to available stock after a crash.
- Failed credential delivery is retried from the exact staged credential, with bounded automatic retries and an admin alert after repeated failures.
- Expiry notifications, active-service counts, customer segments, and XUI dashboard metrics use canonical service ownership/root state.
- Redeemed XUI gifts expose live service status to the recipient.

### Operations & UX
- Broadcasts run as guarded background tasks so large sends do not block the admin interaction handler and overlapping broadcasts cannot run simultaneously.
- Tehran time now uses the server timezone directly; order creation no longer depends on an external time website.
- 3X-UI configuration text correctly treats the subscription URL template as optional.
- Application shutdown now cancels and awaits the background operations task cleanly.
- Secret redaction in logs also covers 3X-UI API tokens and legacy passwords.
- Runtime database ignore rules now cover custom `.db`, `.sqlite`, and `.sqlite3` filenames.

### Testing
- 29 automated tests cover database migrations, activation timing, plan snapshots, inventory/XUI renewal semantics, gift ownership, staged delivery recovery, XUI create/read/status/renew/reset/delete flows, crash-window reconciliation, admin purchase views, and notification reliability.
- Full Python source compilation and SQLite integrity checks pass in the local validation environment.

## 2.2.0 — 2026-08-17

### Added
- Direct 3X-UI Clients API adapter with modern API-token authentication and optional legacy mode.
- Per-plan provisioning mode: internal Inventory or direct 3X-UI.
- Per-plan 3X-UI inbound IDs, traffic quota and IP limit.
- Automatic remote client creation after order approval.
- Remote renewal of the existing client with expiry/quota/IP updates and traffic reset.
- Live service status for users: enabled state, usage, remaining quota, expiry and IP limit.
- Admin 3X-UI Center with health check and local XUI service metrics.
- Admin sync/retry/delete controls for XUI orders.
- Local `Order ↔ User ↔ 3X-UI Client` mapping for idempotent provisioning and crash-safe retries.
- Fallback delivery using panel-generated client links when no public subscription URL template is configured.
- 3X-UI service metrics in the main admin sales dashboard.
- `docs/3xui-setup.md` production setup guide.
- Dedicated automated XUI tests covering add/read-back, traffic status, link fallback, renewal/reset and Telegram-delivery retry safety.

### Reliability / Compatibility
- Modern client creation follows the typed Clients API model and lets 3X-UI generate protocol-specific credentials.
- Remote state is read back immediately after creation before local delivery proceeds.
- A remote client is never recreated merely because Telegram credential delivery failed.
- Existing v2.1 Inventory plans continue to work without requiring 3X-UI configuration.
- Existing databases are migrated in place with new plan fields and the `xui_services` table.

### Testing
- 16 automated tests pass in the local mocked/stubbed test environment.
- Full source compilation passes.
- All Zankode Python modules import successfully under the Telegram test stub.

## 2.1.0 — 2026-08-17

### Added
- Direct buyer-to-purchase visibility in the admin order list.
- Recent completed purchases in each admin user profile.
- One-click access to the full completed-purchase history of a user.
- Buyer identity (`user_id`, `username`, `full_name`) in order CSV exports.
- Protected text-file delivery for long VPN configurations.
- Re-download path for long delivered configurations.
- Startup recovery for crash-interrupted gift redemptions.
- Automated tests for purchase mapping, admin views, delivery reliability, alerts, migrations, and gift recovery.

### Fixed
- Renamed project/package branding from the previous name to **Zankode VPN**.
- SQLite connections used through `with db()` are now actually closed after commit/rollback.
- Failed low-stock notifications are retried instead of being permanently suppressed.
- Expiry notification flags are written only after successful Telegram delivery.
- Premium Emoji changes now update the live runtime configuration immediately.
- Maintenance/background operations start even if optional Telegram startup calls fail.
- Low-stock threshold now correctly accepts `0`.
- Long configurations are no longer split across multiple credential messages.
- Gift-code entropy increased for newly generated gift codes.
- CSV formula-injection risk reduced for user-controlled exported cells.

### Compatibility
- Existing `config_shop.db` files are preserved and migrated in place.
- The old default shop-name value is recognized only for migration to `Zankode VPN`; custom shop names are not overwritten.

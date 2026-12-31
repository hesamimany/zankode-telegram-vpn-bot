# Zankode bot — improvement roadmap (31 selected options + release notifier)

> **For Hermes:** implement phase-by-phase, one task at a time, branch per task group
> (`feat/<slug>`), merge `--no-ff` into `main` only after the SQLite **and** Postgres suites are green.

**Goal:** ship the 31 chosen improvements in an order where each task lands on infrastructure that already exists, so nothing is written twice.

**Architecture:** new behaviour lives in `zankode/features/*` (repo convention). Settings go through `config.DEFAULTS` + `settings_schema.SCHEMA`. Schema changes go through one `MIGRATIONS` entry in `zankode/migrations.py`. Admin callbacks need a `CAPABILITY_PREFIXES` entry in `zankode/roles.py` or `tests/test_admin_roles.py` fails.

**Run the suites (no local venv exists; use the published image):**

```bash
S=~/scratch/refrepo
rsync -a --exclude .git --exclude .env --exclude '__pycache__' --exclude '*.db' \
  ~/Project/Telegram/zankode-telegram-vpn-bot/ $S/
docker run --rm --user 0 -v $S:/repo ghcr.io/hesamimany/zankode-telegram-vpn-bot:latest \
  sh -c "cd /repo && rm -f config_shop.db*; python -m unittest discover -s tests"
docker run -d --rm --name zkpg -e POSTGRES_PASSWORD=zk -e POSTGRES_USER=zk \
  -e POSTGRES_DB=zk_test -p 55432:5432 postgres:16-alpine
docker run --rm --network host --user 0 -v $S:/repo \
  -e TEST_POSTGRES_DSN=postgresql://zk:zk@127.0.0.1:55432/zk_test \
  ghcr.io/hesamimany/zankode-telegram-vpn-bot:latest \
  sh -c "cd /repo && python -m unittest tests.test_postgres_backend"
```

**Baseline (measured, not assumed):** `main` @ `3ac14c3`, working tree clean, 346 test methods, CI already runs `ruff check`, coverage floor **35**, a `postgres:16` parity job and advisory `pip-audit` (`.github/workflows/ci.yml`).

---

## Already shipped — removed from scope (verified in repo)

Checked before planning; do **not** rebuild these.

| Option | Why it is already done | Evidence |
|---|---|---|
| C6.2 (partial) | `ruff check zankode tests scripts` + advisory `pip-audit` already in CI | `.github/workflows/ci.yml` `lint`, `audit` jobs; `pyproject.toml [tool.ruff]` |
| C6.3 (partial) | `coverage run … && coverage report --fail-under=35`, `postgres:16` parity job, 3.11/3.12 matrix | `.github/workflows/ci.yml` `test`, `postgres` jobs |
| C2.2 (partial) | Duplicate-receipt guard exists: `duplicate_receipt_blocked` / `duplicate_receipt_race_blocked` audit rows, admin counter | `zankode/handlers/messages.py:120,144`; `zankode/handlers/admin.py:349-355`; `zankode/storage.py:766` |
| C2.4 (partial) | Top-up presets (50k/100k/200k/500k + custom) already on `u:wtopupmenu` | `zankode/handlers/user.py:267-305` |
| C2.8 (partial) | Admin CSV exports: users, orders, deliveries, inventory, wallet | `zankode/handlers/admin.py:528-541`; `zankode/handlers/admin_views.py:279-311` |
| C3.7 (partial) | `coupons.expires_at` column + `expires_at <= now()` check exist | `zankode/storage.py:271`; `zankode/features/coupon_store.py:211-212` |
| C4.3 (partial) | User-facing live service screen already shows usage/remaining/expiry/IP | `zankode/handlers/user.py:1213-1275` (`u:xui:<oid>`) |
| C6.5 (partial) | `CORRELATION_ID` contextvar + id in log lines already exist | `zankode/config.py:559` |
| C1.1 (partial) | Subscription URL is the primary delivered credential (`delivery_credential` → `subscription_url`) | `zankode/xui.py:254-303`; `docs/3xui-setup.md:54,95` |

Remaining scope for those is narrowed in the task list below (each task says exactly what is still missing).

---

## Locked choices (defaults; change before Phase 3 if wrong)

| Concept | Persian label | Identifier |
|---|---|---|
| Subscription link button | `📡 لینک اشتراک` | `u:sublink:<oid>` |
| Subscription QR | `🔳 QR اشتراک` | `u:subqr:<oid>` |
| Reset link/device | `♻️ بازنشانی لینک` (confirm `u:svcresetok:<oid>`) | `u:svcreset:<oid>` |
| Install wizard | `📲 راهنمای اتصال` | `u:install` |
| Usage bar | inline, no new callback | — |
| Invoice export | `🧾 صورتحساب` | `u:invoice` |
| Win-back / trial nudge | automatic, opt-out by purchase | ops-loop job |
| Share button | `📤 اشتراکگذاری` | `u:share` |
| Release notifier owner alert | `🚀 نسخه جدید نصب شد` | `notify_admins(kind="release")` |
| Settings search | `🔍 جستجوی تنظیمات` | `a:sfind` / `a:sfindq` |

---

## Phase order and why (dependency edges)

```
P0 guard rails ──► P1 release notifier ──► P2 foundations ──► P3 delivery/self-service
                                                     ├──────► P4 billing
                                                     ├──────► P5 growth
                                                     ├──────► P6 support/admin UX
                                                     └──────► P7 ops & observability
```

- **P1 first:** every later phase deploys through `main`; the notifier then announces each one, so it pays for itself immediately.
- **P2 before P3–P7:** every later task adds settings keys (needs `SCHEMA` + admin prompt pattern), user-facing strings (needs `t()`), and log lines (needs the JSON formatter). Doing these after would rewrite each later task.
- **P4/P5/P6 only depend on P2**, so they may run in any order.
- **C6.1 last:** all new code is already written inside `zankode/features/*` by convention, so the final monolith sweep moves only legacy code — nothing gets moved twice.
- **C5.1 last of P7:** it consumes the error counters (P2.1) and the jobs added in P7.1–P7.5.

---

# Phase 0 — Guard rails (no product behaviour change)

### Task 0.1 — Baseline branch and suites
**Files:** none (git only).
**Steps:** `git fetch origin && git checkout -b feat/improvement-roadmap`; run both suites above; record counts (346 SQLite test methods, Postgres class count).
**Done:** both suites green on the unmodified tree; numbers written into the first commit message.

### Task 0.2 — C6.2: type gate for new modules + dependency automation
**Files:** `.github/workflows/ci.yml`, `pyproject.toml`, `.github/dependabot.yml` (new), `requirements-dev.txt` (new, optional).
**What is still missing:** CI has `ruff` (only `E9,F63,F82`) and advisory `pip-audit`; there is **no type check**, and no Dependabot.
**Steps:**
1. Add `pyright` (or `mypy`) job limited to `zankode/features zankode/i18n.py` — the modules with type hints. `zankode/config.py`, `storage.py`, `services.py`, `handlers/*` stay excluded (wildcard imports).
2. Add `.github/dependabot.yml`: `pip` weekly for `requirements.txt`, `github-actions` weekly.
3. Raise `ruff` selection one notch (`E`,`F` minus wildcard-noise codes) but **only** for `zankode/features` and `tests` via a `per-file-ignores`/`extend-select` block, so legacy files do not gain thousands of warnings.
**Verify:** `ruff check zankode tests scripts` on the image; a deliberately broken type in `features/loyalty.py` fails the new job.
**Commit:** `ci(quality): type gate for feature modules, dependabot, wider ruff on new code`

### Task 0.3 — C6.3: raise the coverage floor to the measured value
**Files:** `zankode/.github/workflows/ci.yml` (`--fail-under`).
**What is still missing:** floor is 35; measure the real number locally first (`coverage report` on the image) and set the floor to measured−1 (rounded down). Keep the Postgres parity job as-is (already present).
**Verify:** the `test` job passes on `main` with the new floor.
**Commit:** `ci(coverage): pin the floor to the measured baseline`

### Task 0.4 — C6.6: ADRs for decisions already made
**Files:** `docs/adr/0001-binary-gb-units.md`, `0002-destination-card-frozen-at-order-create.md`, `0003-credentials-never-in-panel-words.md`, `0004-new-features-live-in-features-dir.md`, `docs/adr/README.md`.
**Why:** the rules live in the skill/CHANGELOG only; a new contributor re-litigates them.
**Verify:** links from `docs/database.md` / `docs/payments.md` resolve; no code change.
**Commit:** `docs(adr): record standing product invariants`

---

# Phase 1 — U1: release notifier for owner and admins

**Design (what "proper checking" means here):** notify only when the running `__version__` differs from `settings.last_notified_version`; parse `CHANGELOG.md` for the newest block; never crash boot; never double-send; never spam on first install.

### Task 1.1 — Changelog parser
**Files:** `zankode/features/release_notes.py` (new), `tests/test_release_notes.py` (new).
**API:** `current_version() -> str` (from `zankode/__init__.py`), `parse_sections(text) -> dict[str, dict[str, list[str]]]`, `notes_for(version) -> list[str]`.
**Rules:** `## Unreleased` counts as the current dev version; strip markdown bold/backticks; cap bullets to 10 with `… و N مورد دیگر`; return `[]` on any parse error rather than raising.
**Verify (TDD):** test file with 3 versions → only the requested section; bold/backtick stripping; unknown version → `[]`; `Unreleased` present → picked; truncated/garbage text → `[]`, no exception.
**Commit:** `feat(release-notes): parse CHANGELOG sections for a given version`

### Task 1.2 — Ship the file into the image and send once per version
**Files:** `Dockerfile`, `zankode/features/release_notes.py`, `zankode/config.py` (`DEFAULTS`), `zankode/settings_schema.py`, `zankode/app.py` (`post_init`), `tests/test_release_notes.py`.
**Steps:**
1. `Dockerfile`: `COPY CHANGELOG.md ./` next to `COPY main.py .` (image currently ships no changelog).
2. `DEFAULTS` + `SCHEMA`: `last_notified_version` (string, ≤ 40 chars, default `""`).
3. `notify_release(bot)` in `features/release_notes.py`: read `settings.last_notified_version`;
   - equal to `current_version()` → return 0;
   - empty (fresh install) → store current version, return 0 (no announcement);
   - else → build message from `notes_for(version)` (fallback: `نسخه <v> نصب شد.`) and send through `notify_admins(kind="release", ...)`; on success `set_setting("last_notified_version", version)` and `audit(0, "release_notified", version)`; on any exception log and **keep the old value** so the next boot retries.
4. Call it from `post_init` **after** the maintenance task starts, wrapped in its own `try/except` (same pattern as `schedule_unfinished_broadcasts` at `app.py:134`).
**Verify:** unit tests — no-op when unchanged; silent on first install; sends exactly one message per version across two calls; Telegram failure leaves `last_notified_version` untouched and does not raise; `notify_admins` called with `kind="release"`.
**Commit:** `feat(release-notes): notify owner and admins once per new version`

### Task 1.3 — Live check
**Files:** `CHANGELOG.md` (bump `zankode/__init__.py` to `2.2.2` in the same commit).
**Verify:** after deploy, `gh run list` shows CI/publish/deploy green; the owner chat received the digest; a second restart sends nothing (grep `docker logs` for the notify line once).
**Commit:** `chore(release): 2.2.2`

---

# Phase 2 — Shared foundations

### Task 2.1 — C6.5: structured log formatter
**Files:** `zankode/config.py` (`setup_logging` area), `tests/test_logging.py` (new).
**What is still missing:** correlation ids exist (`config.py:559`) but lines are plain text.
**Steps:** add a formatter that emits `json.dumps({ts, level, logger, msg, cid, extra})` when `LOG_FORMAT=json` (env), human format otherwise; include `CORRELATION_ID.get()` in both. Add a module counter `record_error(exc)` used later by C5.1.
**Verify:** unit tests for both formats, cid present, non-serialisable `extra` handled.
**Commit:** `feat(observability): JSON log formatter and error counter`

### Task 2.2 — C4.1: i18n wiring + per-user language
**Files:** `zankode/migrations.py` (new migration: `users.language TEXT`), `zankode/storage.py` (`set_user_language` / read), `zankode/i18n.py` (`t()` already exists), `zankode/handlers/commands.py` (`/start`: auto-pick from `update.effective_user.language_code` when the row is empty), `zankode/handlers/user.py` (a `🌐 زبان` toggle `u:lang`, `u:lang:<fa|en>`), `zankode/roles.py` / `messages.py` (`USER_ACTION_NAMES`), `tests/test_i18n_wiring.py` (new).
**Why now:** every later task writes user strings; doing this after would touch them twice. `i18n.py` currently has **zero** runtime callers.
**Scope guard:** convert only **new** screens (P3–P6) to `t()`. Legacy text conversion is Task 7.8, so the diff here stays small.
**Verify:** `/start` from an `en-US` client yields English on new screens; `u:lang` toggles and persists; missing key falls back `fa` → key; `test_admin_roles` still passes (new `u:` prefix is user-side).
**Commit:** `feat(i18n): per-user language and t() wiring`

### Task 2.3 — C6.4: settings search + export/import
**Files:** `zankode/features/settings_admin.py` (new), `zankode/handlers/admin_panels.py` (screen), `zankode/roles.py` (`a:sfind*` → `CAP_SETTINGS`), `tests/test_settings_admin.py` (new).
**What is still missing:** settings screens are per-feature pages; no search, no export/import.
**Steps:** `search(query)` over `DEFAULTS ∪ SCHEMA` (label from the Persian screen text, key, value) → list ≤ 10 hits with a button to the owning screen; `export()` → JSON of non-secret keys; `import(json)` → validate through `settings_schema` (clamp/refuse) then write. Secrets (tokens, passphrases, card numbers) excluded from export.
**Verify:** unit tests — search finds `test_xui_traffic_gb`; export excludes `card_number`/`*passphrase*`; import of an out-of-range value is clamped/refused per schema; round-trip idempotent.
**Commit:** `feat(settings): searchable settings screen with import/export`

---

# Phase 3 — Service delivery & self-service

### Task 3.1 — C1.2: QR rendering helper
**Files:** `requirements.txt` (`qrcode>=7.4`), `zankode/features/qr.py` (new), `tests/test_qr.py` (new).
**Steps:** `qr_png(payload: str) -> bytes` using `qrcode` + Pillow (Pillow already required, `requirements.txt:12`); `qr_photo(bot, chat_id, payload, caption, reply_markup)`; raise `ValueError` on empty payload.
**Verify:** PNG signature + non-trivial size, decodable (`pyzbar` not required: assert via `qrcode` re-generate size equality), empty payload raises.
**Commit:** `feat(qr): render subscription payloads as QR PNG`

### Task 3.2 — C1.1: subscription link screen + QR button
**Files:** `zankode/handlers/user.py` (`u:sublink:` / `u:subqr:`), `zankode/ui.py` (shared block), `tests/test_service_screens.py` (new).
**What is still missing:** the URL is inside `orders.delivered_config`; there is no dedicated button and `subscription_url` has zero handler call-sites.
**Steps:** reuse `delivered_config` when it starts with `http` → else compute `xui.subscription_url(sub_id, email)` from `xui_services`; render the block with `ui.ltr()`/`<code>` per the RTL rule; add **📡 لینک اشتراک** (text screen) and **🔳 QR اشتراک** (photo via Task 3.1) buttons on `u:order:<oid>` and `u:xui:<oid>` when the order is completed and not a gift. Gift recipients (`is_gift=1`) get their own screen's link only.
**Verify:** handler test for a completed XUI order (sub link shown once, no panel wording, no `zk_` identifier), gift order is refused, template-unset fallback falls back to `config_text`, non-XUI/manual orders show no button.
**Commit:** `feat(service): subscription link screen with QR`

### Task 3.3 — C4.3: usage progress bar on the live screen
**Files:** `zankode/ui.py` (`service_usage_block`), `zankode/handlers/user.py` (`u:xui:`), tests.
**What is still missing:** numbers are shown, no visual bar.
**Steps:** add `usage_bar(used, total, width=10)` in `ui.py` (`▓`/`░`) used by `service_usage_block`; keep the numeric line unchanged (existing tests read it).
**Verify:** 0 %, 55 %, 100 %, unlimited (total=0) cases; no division by zero.
**Commit:** `feat(service): usage bar on live service screen`

### Task 3.4 — C1.3: self-service reset link / device
**Files:** `zankode/features/service_reset.py` (new), `zankode/handlers/user.py`, `zankode/xui.py` (add `reset_client_uuid`), `tests/test_service_reset.py` (new).
**Steps:** `u:svcreset:<oid>` → confirm screen (`u:svcresetok:`) → new UUID via `xui.update_client(email, uuid=...)` → re-stamp the canonical comment through `services.xui_client_comment` (never a one-off string) → audit `svc_reset` with old/new UUID prefix → notify. Cooldown `rate_limit(context, uid, "svcreset", 600)` and a per-service 24 h limit via the `audit` table count (no new table). Block while a ticket on that order is open.
**Verify:** success path calls `update_client`, comment re-stamped, audit row written; second press inside 24 h refused with a visible re-render; panel error leaves DB untouched and tells the user to retry.
**Commit:** `feat(service): customer-initiated link reset with cooldown`

### Task 3.5 — C1.6: expiry grace window
**Files:** `zankode/config.py` (`expiry_grace_hours`, default `0`), `zankode/settings_schema.py`, `zankode/features/auto_renew.py` or the expiry job in `zankode/services.py` (the loop that disables/deletes expired clients), `zankode/ui.py` (status text), tests.
**Steps:** if `expiry_grace_hours > 0`, do not delete/disable at expiry; instead mark the order "grace" (derive from `expires_at` + `expiry_grace_hours > now`, no new column), show «منقضی — مهلت تمدید» and keep the renew button; after the window the existing path runs unchanged.
**Verify:** grace=0 → behaviour identical to today (regression test on the existing expiry test); grace=6 → a service 2 h past expiry is not deleted, a client 7 h past is; reminder/usage jobs do not double-fire inside grace.
**Commit:** `feat(expiry): configurable grace window before service cut-off`

### Task 3.6 — C4.2: install wizard
**Files:** `zankode/features/install_guide.py` (new, text-only per platform), `zankode/handlers/user.py` (`u:install`, `u:install:<platform>`), `zankode/config.py`/`settings_schema.py` (optional `install_guide_android|ios|windows` overrides, default built-in text), tests.
**Steps:** three static pages (Android: v2rayNG/Hiddify, iOS: Streisand/Shadowrocket, Windows: v2rayN) with steps + «📥 دریافت لینک اشتراک» shortcut; no screenshots to store (keeps the diff text-only, respects Telegram text limits).
**Verify:** each platform page renders, back path returns to the source screen (`return_to_screen`-style), text < 3500 chars.
**Commit:** `feat(ux): per-platform install guide screen`

---

# Phase 4 — Billing

### Task 4.1 — C2.2 (remainder): cover the wallet top-up receipt path
**Files:** `zankode/handlers/messages.py` (top-up receipt branch), `zankode/storage.py`, tests.
**What is still missing:** the guard exists for **order** receipts (`messages.py:120,144`); verify whether the wallet top-up receipt upload path passes through the same check and extend it there if it does not.
**Steps:** first write a failing test that uploads the same `file_unique_id` to a top-up twice; if the second is accepted, extract the shared check and call it from both paths.
**Verify:** duplicate top-up receipt rejected with the same audit action names; legit re-upload of a *different* file still accepted.
**Commit:** `fix(payments): block duplicate wallet top-up receipts`

### Task 4.2 — C2.3: crypto rate freshness
**Files:** `zankode/payments/crypto.py` (rate read), `zankode/services.py` (`crypto_watch_loop` at `:479`), `zankode/config.py`/`settings_schema.py` (`crypto_rate_max_age_hours`, default `12`), tests.
**What is still missing:** `crypto_rate_updated_at` is written only when an admin re-enters the price (`handlers/messages.py:1386`); nothing refreshes or checks it.
**Steps:** in `crypto_watch_loop`, if `crypto_enabled=1` and the stored rate is older than `crypto_rate_max_age_hours` → one owner alert per day (dedupe via a settings timestamp) and refuse new invoices with a clear message instead of quoting a stale price.
**Verify:** stale rate → alert once, invoice refused; fresh rate → unchanged; `crypto_enabled=0` → silent.
**Commit:** `feat(crypto): stale-rate guard and owner alert`

### Task 4.3 — C2.4 (remainder): top up the exact shortfall
**Files:** `zankode/handlers/user.py` (`u:walletpay:` shortfall branch, `u:wtopupmenu`), tests.
**What is still missing:** presets exist; there is no one-tap "top up the missing amount".
**Steps:** where `u:walletpay` reports `کمبود`, add a button `➕ شارژ <missing> هزار` → `u:wtopup:<rounded_missing>` (round up to the nearest 5 000, min `wallet_min_topup`); reuse the existing top-up flow untouched.
**Verify:** shortfall 42 000 → button 45 000 and pre-filled card/amount text; shortfall below minimum → minimum.
**Commit:** `feat(wallet): top up the exact shortfall from the payment screen`

### Task 4.4 — C2.8 (remainder): per-user invoice export
**Files:** `zankode/features/invoices.py` (new), `zankode/handlers/user.py` (`u:invoice`, `u:invoice:<year-month>`), `zankode/handlers/admin_views.py` (reuse `_csv_safe`/`_csv_row` helpers), tests.
**What is still missing:** CSV export is admin-only (`handlers/admin.py:528`).
**Steps:** build a user-scoped CSV (orders + wallet rows, no panel identifiers) in `run_in_thread`, send as a document; default to the current Jalali month.
**Verify:** file contains only the requesting user's rows; empty month returns an empty file with headers, not an error; CSV formula injection still escaped via `_csv_safe`.
**Commit:** `feat(billing): per-user monthly invoice export`

---

# Phase 5 — Growth

### Task 5.1 — C3.1: automated win-back
**Files:** `zankode/features/winback.py` (new), `zankode/services.py` (`operations_watch_loop` at `:423`), `zankode/config.py`/`settings_schema.py` (`winback_enabled=0`, `winback_stages="3,10"`, `winback_coupon_percent=10`), tests.
**Steps:** for users whose last completed order expired ≥ N days ago (reuse `lost_customer_days` / the analytics query), skip if they bought since, skip if already messaged at that stage (`audit` rows are the dedupe store — no new table), skip admins, send once per stage with a one-use coupon issued through `coupon_store`. Cap per run (e.g. 50 sends) and respect the existing block-flag (`users.is_blocked`).
**Verify:** stage fires once ever; purchase before stage 2 skips it; blocked user marked and skipped; `winback_enabled=0` → zero sends.
**Commit:** `feat(growth): staged win-back messages with one-use coupons`

### Task 5.2 — C3.2: trial → paid follow-up
**Files:** `zankode/features/testaccounts.py` (or `features/trial_followup.py`), `zankode/services.py` (ops loop), `config.py`/`settings_schema.py` (`trial_followup_days=2`, `trial_followup_percent=10`), tests.
**Steps:** for `test_claims` rows older than `test_xui_days + trial_followup_days` with no completed order since, send one message with the trial's own usage percentage and a one-use discount; dedupe by `audit` row `trial_followup:<uid>`.
**Verify:** fires once; skipped after purchase; skipped when the test is inventory-mode and unsupported → no crash; text localised via `t()`.
**Commit:** `feat(growth): trial follow-up with usage-based nudge`

### Task 5.3 — C3.4: native share button
**Files:** `zankode/handlers/user.py` (`u:share`), tests.
**Steps:** `InlineKeyboardButton("📤 اشتراکگذاری", url=...)` using `https://t.me/share/url?url=<ref link>&text=<persian blurb>`; the campaign deep link stays the payload.
**Verify:** URL properly quoted; button present on the referral screen and the campaign screen; no new callback prefix needed (URL button).
**Commit:** `feat(growth): one-tap share for referral and campaign links`

### Task 5.4 — C3.5: loyalty points expiry + check-in streak
**Files:** `zankode/features/loyalty.py`, `zankode/migrations.py` (`loyalty_accounts.last_seen_at` / reuse `updated_at` — add column only if missing), `config.py`/`settings_schema.py` (`loyalty_expire_days=0` off, `loyalty_streak_reward=0` off), tests.
**Steps:** expiry runs in the ops loop only when `loyalty_expire_days > 0`; streak = consecutive days with any user action, reward points once per day through the existing ledger path.
**Verify:** expiry never fires when the setting is 0 (existing loyalty tests unaffected); streak rewards idempotent per day; gold/silver multipliers still applied once.
**Commit:** `feat(loyalty): optional points expiry and daily streak reward`

### Task 5.5 — C3.7 (remainder): flash-sale presentation
**Files:** `zankode/features/coupon_store.py` (list/display), `zankode/handlers/admin_views.py` (coupon detail), `zankode/ui.py`, tests.
**What is still missing:** `expires_at` is enforced, but nothing *shows* a countdown and an expired code stays listed as active.
**Steps:** show «⏳ N روز مانده» / «منقضی» in the admin coupon list and the user coupon screen; auto-set `is_active=0` when expired (display-time filter only — no destructive job).
**Verify:** expired code renders as منقضی and is refused at `apply_coupon` (already true); a live code shows days left; no SQL change needed.
**Commit:** `feat(coupons): countdown and expiry labelling`

---

# Phase 6 — Support & admin UX

### Task 6.1 — C4.4: ticket intent auto-tagging
**Files:** `zankode/features/support_quality.py`, `zankode/features/ticket_store.py` (create path), tests.
**Steps:** keyword table (payment/receipt, service down, app/install, renewal) → sets the existing tag field at creation and pre-selects the matching canned reply for the admin; never overwrites a tag an agent set.
**Verify:** each intent sample maps correctly; unknown text → no tag; agent-set tag preserved on re-tag.
**Commit:** `feat(support): keyword intent tagging on new tickets`

### Task 6.2 — C4.5: inbox SLA badges + claim
**Files:** `zankode/features/ticket_store.py` (`assigned_to` exists), `zankode/handlers/admin.py` (ticket list render), `zankode/roles.py` (new `a:tclaim:` prefix → `CAP_TICKETS`), tests.
**Steps:** show `⏳ <age>` when unassigned > 1 h; `a:tclaim:<id>` assigns the presser if still unassigned (atomic `UPDATE … WHERE assigned_to IS NULL`) and edits every alert copy through `resolve_admin_alerts`-style fan-out; stale presses get `stale_alert_text()`.
**Verify:** two admins pressing simultaneously → exactly one claim; already-assigned press shows the who/when line; role coverage test passes.
**Commit:** `feat(support): SLA age badges and atomic ticket claim`

### Task 6.3 — C4.6: dead-end sweep
**Files:** `zankode/handlers/user.py`, `zankode/handlers/admin.py`, `zankode/handlers/admin_views.py`, `tests/test_ptb_contract.py`-style assertions.
**Steps:** add a test that intersects every literal `callback_data` with the keyboard it is rendered in and asserts each screen's keyboard has at least one navigation button (`u:home`/`a:panel`/back); fix what the test finds; ensure refusal paths re-render the screen with the warning instead of only calling `answer` (the double-`answer` drop is documented in the repo).
**Verify:** the new test passes; spot-check 5 refusal paths in a router-level test (`router.callbacks` with a fresh `bot_data`).
**Commit:** `fix(ux): guarantee a way out of every screen and visible refusals`

---

# Phase 7 — Ops, reliability & codebase

### Task 7.1 — C5.2: provisioning outbox
**Files:** `zankode/migrations.py` (`provision_queue` table), `zankode/features/provision_queue.py` (new), `zankode/services.py` (fulfilment path + ops loop), `zankode/handlers/admin.py` (stuck-orders screen), tests.
**Steps:** on a fulfilment failure (3x-ui down/HTTP error) enqueue `(order_id, attempts, next_attempt_at, last_error)`; ops loop retries with exponential backoff (2, 5, 15, 60 min; max 6) and stops on success; after max attempts → owner alert; admin button `a:pqv` lists stuck rows with a manual retry. Success path never enqueues (no extra write on the happy path).
**Verify:** panel failure → row queued, order stays `APPROVED`/waiting, user sees «در حال آمادهسازی»; retry success delivers exactly once; duplicate delivery impossible (existing dedupe on `xui_services` upsert).
**Commit:** `feat(provisioning): retry outbox for panel failures`

### Task 7.2 — C5.3: fleet reconcile report
**Files:** `zankode/features/reconcile.py` (new), `zankode/services.py` (daily hook), tests.
**Steps:** one pass comparing `xui_services` (enabled, non-expired) against the panel client list; report DB-only (missing on panel) and panel-only (`zk_*` clients without a row); send one summary to owner; never deletes — offers an admin button per row (`a:recfix:<id>`) that re-provisions.
**Verify:** fake panel missing one client → reported once per day; empty drift → no message; panel unreachable → skip + log, no partial report.
**Commit:** `feat(ops): daily panel/DB reconciliation report`

### Task 7.3 — C5.4: restore drill
**Files:** `scripts/restore_drill.py` (new, wraps `scripts/restore_backup.py`), `zankode/services.py` (or a CI workflow `restore-drill.yml`), `tests/test_restore_drill.py`.
**Steps:** monthly job restores the latest archive into a scratch SQLite file in the scratch dir, compares `SELECT COUNT(*)` of `orders/users/xui_services/settings` against the live DB, deletes the scratch DB, and sends the owner a pass/fail line with the checksum. Also run it in CI on a synthetic archive.
**Verify:** drill passes on a fresh backup and fails loudly on a corrupted archive (flip a byte, checksum mismatch).
**Commit:** `feat(backup): automated restore drill with row-count proof`

### Task 7.4 — C5.5: flood / raid guard
**Files:** `zankode/ui.py` (`rate_limit`), `zankode/handlers/router.py`, `zankode/config.py`/`settings_schema.py` (`flood_new_user_per_min=0` off, `maintenance` already exists), tests.
**Steps:** global bucket counting first-time `/start` per minute; over the threshold, new users get a hold message ("چند لحظه صبر کنید") instead of the menu; admins and existing users unaffected; owner gets one alert per spike.
**Verify:** threshold 0 → no change (default off); over threshold blocks new user only; one alert per spike window.
**Commit:** `feat(guard): global new-user flood throttle`

### Task 7.5 — C5.6: metrics endpoint
**Files:** `zankode/features/portal.py` (existing stdlib HTTP server), `tests/test_metrics.py`.
**Steps:** serve `GET /metrics` in Prometheus text format: orders by status, revenue today, active services, queue depth (7.1), reconcile drift count (7.2), error counter (2.1), panel latency sample. No auth on `/metrics` only when `PORTAL_METRICS_TOKEN` is unset → then it requires `?token=`.
**Verify:** endpoint returns parseable text; disabled when `PORTAL_ENABLED=0` (default); token gate works.
**Commit:** `feat(observability): Prometheus metrics on the portal server`

### Task 7.6 — C5.1: owner alerting
**Files:** `zankode/features/observability.py`, `zankode/services.py` (ops loop), `zankode/notify.py`, tests.
**Steps:** owner alerts (dedupe 1/day via settings timestamps) for: stale heartbeat, error counter spike (2.1), backup failure, provisioning queue exhausted (7.1), reconcile drift (7.2), crypto stale rate (4.2 — already wired, keep one implementation).
**Verify:** each condition fires once per day, no alert when healthy, `maintenance=1` does not silence ops alerts; alert send failure never raises.
**Commit:** `feat(observability): owner alerts for unhealthy conditions`

### Task 7.7 — C6.1: monolith sweep (last)
**Files:** `zankode/storage.py` (4998 lines) → `zankode/features/*_store.py`; `zankode/services.py` (1470 lines) → `zankode/features/*.py`; tests unchanged (re-exports keep imports working).
**What is still missing:** 3 of 13 feature modules were extracted; the rest of storage/services is still monolithic.
**Scope guard:** keep the proven `from .features.x import *` re-export pattern so every existing import keeps working; **do not split `handlers/*`** — the test suite patches `handlers.admin` / `handlers.admin_views` module attributes, so moving handlers breaks tests for no user value.
**Steps:** one slice per commit (`orders`, `payments`, `panel`, `reports`); run both suites after each slice; no behaviour change.
**Verify:** diff is moves only; `git diff --stat` shows no logic edits; both suites green; no new ruff findings in moved code.
**Commit (×4):** `refactor(storage): extract <domain> store`

### Task 7.8 — C4.1 batch 2: convert legacy screens
**Files:** `zankode/handlers/user.py`, `zankode/handlers/admin.py`, `zankode/handlers/admin_views.py`, `zankode/messages.py`.
**Steps:** convert the remaining hardcoded Persian strings to `t()` keys screen-by-screen, one commit per screen family; `fa` text byte-identical so existing string assertions in tests keep passing.
**Verify:** a test asserts every `t()` key used exists in the `fa` catalog; existing Persian assertions unchanged; `en` catalog carries the same key set.
**Commit (×N):** `i18n(user): route <screen> strings through t()`

---

## Files likely to change (by area)

| Area | Files |
|---|---|
| CI / tooling | `.github/workflows/ci.yml`, `.github/dependabot.yml`, `pyproject.toml`, `Dockerfile`, `requirements.txt` |
| Core infra | `zankode/config.py`, `zankode/settings_schema.py`, `zankode/migrations.py`, `zankode/roles.py`, `zankode/notify.py`, `zankode/ui.py`, `zankode/i18n.py`, `zankode/app.py`, `zankode/services.py` |
| New features | `zankode/features/{release_notes,qr,service_reset,install_guide,settings_admin,invoices,winback,trial_followup,provision_queue,reconcile}.py` |
| Screens | `zankode/handlers/{user,admin,admin_views,admin_panels,commands,messages}.py` |
| Docs | `docs/adr/*`, `CHANGELOG.md`, `docs/{payments,test-and-management,3xui-setup}.md` |

## Settings keys added (each needs `DEFAULTS` + `SCHEMA`)

`last_notified_version`, `expiry_grace_hours`, `crypto_rate_max_age_hours`, `winback_enabled`, `winback_stages`, `winback_coupon_percent`, `trial_followup_days`, `trial_followup_percent`, `loyalty_expire_days`, `loyalty_streak_reward`, `flood_new_user_per_min`, `install_guide_android|ios|windows`.

## Migrations added

- `users.language` (Task 2.2)
- `provision_queue` table (Task 7.1)
- `loyalty_accounts.last_seen_at` only if the current column set lacks a daily marker (Task 5.4)

## Validation gates (every task)

1. Task-level unit tests added in the same commit (TDD: fail → pass).
2. SQLite suite green in the published image (`--user 0`, `rm -f config_shop.db*`).
3. Postgres parity suite green whenever schema or SQL changed.
4. `tests/test_admin_roles.py` green (new `a:` prefixes registered in `CAPABILITY_PREFIXES`).
5. `ruff check` clean; no new findings in touched files.
6. Phase end: `git merge --no-ff` into `main`, push, confirm CI + Publish image + Deploy green, and grep the live container for one new symbol before reporting.

## Risks / open questions

1. **`handlers/*` splitting is excluded (C6.1)** — the test suite patches `handlers.admin` / `handlers.admin_views` attributes; splitting would rewrite the test harness for no user-visible gain.
2. **Legacy i18n conversion (Task 7.8) is the largest diff in the plan** and is deliberately last; if it stalls, everything before it still ships value.
3. **Win-back / trial / flood jobs all ride the single ops loop** — add per-job inner `try/except` and keep each job's work bounded (≤ 50 rows) so one slow job cannot stall the others.
4. **QR needs a new dependency** (`qrcode`); Pillow is already present. If the image build must stay dependency-free, drop Task 3.1/3.2's QR button and keep only the text link.
5. **`crypto_rate_max_age_hours` changes behaviour for existing installs** — consider default `0` (warn only) instead of `12` (refuse invoices) to avoid silently blocking a paid feature after deploy.
6. **Release notifier on first install stays silent** by design; if the owner wants the current version announced on first boot too, flip one branch in `notify_release`.
7. **No time estimates** — the plan is ordered by dependency, not by schedule.

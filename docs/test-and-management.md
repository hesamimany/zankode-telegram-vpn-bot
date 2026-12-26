# Test accounts and 3x-ui client management

Two admin features added on top of the upstream bot.

## Configurable test account

Upstream hands out a pre-uploaded config from `test_inventory`, so the "50MB"
in its label is only a label — nothing enforces it. This adds a mode switch
that mirrors how paid plans already work.

**⚙️ تنظیمات فروشگاه → 🧪 اکانت تست**

| Setting | Values | Meaning |
|---|---|---|
| `test_enabled` | on/off | master switch |
| `test_mode` | `inventory` / `xui` | delivery method |
| `test_xui_inbound_ids` | `2,3` | inbounds used in `xui` mode |
| `test_xui_traffic_gb` | number or `500M`, `0` = unlimited | real quota |
| `test_xui_days` | number or `12h`, > 0 | real expiry |
| `test_xui_ip_limit` | integer, `0` = no limit | concurrent IPs |
| `test_category_id` | category id, `0` = unbound | product category the test belongs to |

- **`inventory`** (default) keeps upstream behaviour: pop a config from stock.
- **`xui`** creates a real client via the Clients API (`test-<telegram_id>`),
  so a 1 GB test is genuinely capped at 1 GB. Quota enforcement is the panel's
  job — see the 3x-ui operations notes on `restartXrayOnClientDepleted`.

The one-per-Telegram-ID rule is unchanged and applies to both modes
(`test_claims`). In `xui` mode the claim row also records `client_email`,
`sub_id` and `mode`, added by migration so existing databases upgrade cleanly.

The user-facing button label carries only the bound category, e.g.
`اکانت تست — سرور آلمان` (or plain `اکانت تست` when unbound). Quota and
duration live on the landing page: pressing the button opens `u:test` with the
category, its active products/plans (title, description, price, duration,
quota) and the test quota/duration, plus **🎁 دریافت اکانت تست** (`u:testclaim`)
which is what actually issues the test. The **🗂 دسته محصول تست** picker
(`a:set:testcat`, `a:set:testcat:<id|0>`) in the admin test page sets
`test_category_id`.

**♻️ بازنشانی تست همه کاربران** (`a:set:testreset` → confirm `a:set:testresetok`)
wipes every row of `test_claims` and `test_reviews` and clears
`users.test_review_required` / `test_review_reason`, so every user can claim a
free test again (`reset_all_test_claims()`). Inventory configs already handed
out stay out of stock, and 3x-ui test clients stay on the panel — `issue_test`
resets the reused `test-<uid>` client's traffic so the new claim starts with the
full quota. The admin page shows the current claim count.


## 3x-ui client management

**🔌 مرکز 3X-UI → 👥 مدیریت کلاینتها**

Upstream only shows API health. This adds a real browser over the paged Clients
API:

- paged list (8 per page) with enabled/disabled dot, used/quota and expiry
- per-client detail: status, usage, remaining, expiry, IP limit, inbound ids,
  sub id, comment
- actions: enable/disable, change quota (GB), extend expiry (days), reset
  traffic, delete (with confirmation)
- **➕ کلاینت جدید** creates a client from one line:
  `email, حجمGB, روز, IP, inboundIDs` → `ali-01, 30, 30, 2, 2,3`

Implementation notes:

- `zankode/xuimanage.py` holds the panel-facing helpers; all actions go through
  `XUIClient`'s existing methods so there is one place that talks to the panel.
- `zankode/handlers/xuiactions.py` holds the screens.
- **Callback data is limited to 64 bytes**, so client emails are addressed with
  a short sha1 token held in memory; a lost token only costs a re-list. Never
  embed an arbitrary email in `callback_data`.

## Tests

`tests/test_testaccounts_and_management.py` covers mode selection, setting
parsing, readiness gating for both modes, the 3x-ui provisioning path (asserting
the real byte quota is passed), the failure path, client row mapping and paging,
and the 64-byte callback limit.


## Fractions and units

Quotas and durations accept decimals and unit suffixes, so a 12-hour / 500 MB
test is expressible directly:

| Input | Meaning | Displays as |
|---|---|---|
| `500M`, `500MB` | 500 MB (0.48828125 GB) | `500 MB` |
| `0.5` | 0.5 GB | `512 MB` |
| `2`, `2G` | 2 GB | `2 GB` |
| `12h` | 0.5 days | `12 ساعت` |
| `0.5` (days) | 12 hours | `12 ساعت` |
| `6h` | 0.25 days | `6 ساعت` |

Units are binary throughout (1 GB = 1024 MB), matching the panel — which is why
`0.5` GB reads back as `512 MB` while `500M` reads back as `500 MB`.

`parse_size_gb()` / `parse_days()` do the parsing; `fmt_gb()` / `fmt_days()` do
the display. Settings are stored with `%.10g` so a suffixed entry round-trips
exactly (a plain `%g` lost 269 bytes on 500 MB).

Storage note: `plans.duration_days`, `plans.xui_traffic_gb` and the matching
order snapshot columns are declared INTEGER, but SQLite's type affinity keeps
non-integral values as REAL, so fractions persist without a schema change.
`tests/test_decimals.py::SqliteAffinityTests` asserts this.

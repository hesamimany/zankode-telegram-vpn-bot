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
| `test_xui_traffic_gb` | integer, `0` = unlimited | real quota |
| `test_xui_days` | integer ≥ 1 | real expiry |
| `test_xui_ip_limit` | integer, `0` = no limit | concurrent IPs |

- **`inventory`** (default) keeps upstream behaviour: pop a config from stock.
- **`xui`** creates a real client via the Clients API (`test-<telegram_id>`),
  so a 1 GB test is genuinely capped at 1 GB. Quota enforcement is the panel's
  job — see the 3x-ui operations notes on `restartXrayOnClientDepleted`.

The one-per-Telegram-ID rule is unchanged and applies to both modes
(`test_claims`). In `xui` mode the claim row also records `client_email`,
`sub_id` and `mode`, added by migration so existing databases upgrade cleanly.

The user-facing button label reflects the active mode, e.g.
`اکانت تست (1 GB • 1 روز)`.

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

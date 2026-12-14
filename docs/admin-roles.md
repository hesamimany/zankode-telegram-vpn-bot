# Admin roles

The bot has three admin roles. `ADMIN_USER_ID` in `.env` is the **owner** and is
not stored in the database, so a bad row can never lock the owner out. Everyone
else is a row in the `admins` table, granted from the panel.

| Role | Scope |
|---|---|
| `owner` | `ADMIN_USER_ID` only. Grants/revokes roles, shop settings, forced-join, Premium emoji, 3X-UI center, backups, admin roster. |
| `admin` | Everything operational: receipts, orders, plans/pricing, stock, coupons, users, wallets, tickets, broadcast, exports, sales reports, anti-fraud. No settings, 3X-UI, backup or role management. |
| `support` | Customer ops only: receipt approve/reject, order lookup and delivery, tickets, wallet top-ups, user profile and notes, test-review approvals. No pricing, stock, coupons, broadcast, exports, revenue reports, settings, 3X-UI or backup. |

## Promoting a user

1. Open the panel → **👥 کاربران** → find the user (ID, `@username` or name).
2. In the profile press **🛡 تعیین نقش مدیریتی**.
3. Choose **🎧 ارتقا به پشتیبان** or **🛡 ارتقا به مدیر**; **🚫 سلب دسترسی** removes it.

The button only exists for the owner. Every grant and revoke writes
`admin_grant` / `admin_revoke` to the `audit` table, and every denied callback
writes `admin_deny` with the capability it wanted.

**🛡 مدیران** (panel → 🧰 ابزارهای بیشتر → 🛡 مدیران) lists every active role.

## How enforcement works

- `handlers/router.py` resolves each `a:` callback to a capability through
  `roles.capability_for` and checks it once, before dispatch. An **unmapped**
  prefix is denied rather than allowed, so a new branch cannot leak access.
- The same predicate filters the admin keyboards (`ui._visible_rows`), so the
  menu never offers a button the gate would reject.
- Staged text-entry actions are checked again in `admin_action`, so a role
  revoked mid-flow cannot finish a privileged write.
- `role_of()` is cached for 30 seconds and invalidated on every grant/revoke, so
  a change takes effect on the next callback — no restart.

`tests/test_admin_roles.py` fails if a callback branch is added to
`handlers/admin.py` without a capability entry. Map the new prefix in
`roles.CAPABILITY_PREFIXES` and give it to the roles that should have it in
`roles.ROLE_CAPABILITIES`.

## Notifications

`notify.notify_admins(context_or_bot, capability, text, reply_markup=None)`
sends to the owner plus every granted role holding that capability. Use it
instead of `send_message(ADMIN_USER_ID, ...)` for anything an admin has to act
on (receipts, tickets, manual delivery, low stock). Alerts that only the owner
should see — daily/monthly reports, 3X-UI failures, backup errors — keep sending
to `ADMIN_USER_ID`.

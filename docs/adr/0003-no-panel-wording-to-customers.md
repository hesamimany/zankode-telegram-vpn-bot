# ADR 0003 — Customers never see panel terminology or internal client ids

## Context

The bot is a shop, not a control panel. Earlier screens leaked words like
"inbound", "3X-UI" and internal identifiers such as the `zk_...` client email.
Customers found them confusing and they made support harder, because the user
and the admin were describing the same service with different words.

## Decision

- Delivered credentials are the subscription URL from
  `XUIClient.subscription_url()` / `delivery_credential()`; the panel-generated
  protocol links are only a fallback when no subscription template is set, and
  their profile remark is rewritten to the shop name.
- Every panel stamp (create, renew, rename, test client) goes through
  `services.xui_client_comment(root_id, owner_uid)` — one canonical comment
  format, ≤ 250 chars, identity preserved. No one-off comment strings on
  provisioning paths.
- Order/status screens report service state ("فعال", "منقضی", "مصرف") without
  panel wording and without the internal `zk_...` client identifier.

## Consequences

- Diagnostics that need the internal client id must happen on the admin side
  (`xuimanage.py`), not on customer screens.
- A renewal that rewrites the comment must preserve the service line — losing it
  is a regression, not a cosmetic issue.
- `tests/test_user_facing_leak.py` guards this rule; new customer-facing screens
  must keep it green.

See `docs/3xui-setup.md`.

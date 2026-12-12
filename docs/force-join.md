# Forced channel join

Adds an optional gate that requires users to be a member of a Telegram channel
before they can use the shop.

## Behaviour

- **Off by default.** Both `force_join_enabled` and `force_join_channel` are
  empty/`0` until an admin configures them, so existing deployments are
  unaffected.
- Admins always bypass the gate.
- The gate runs **last** in `access_ok()` — after the private-chat check,
  blocklist and maintenance mode — so it never masks those messages.
- Non-members get a prompt with a **join** button and an **I joined** button.
  Pressing "I joined" performs a fresh (uncached) membership check and either
  lets them in or repeats the prompt.
- The "I joined" callback is exempted from the gate in `handlers/router.py`;
  without that exemption a non-member could never reach the button.

## Failure behaviour

The membership lookup **fails open** on any Telegram API error (bot removed
from the channel, channel deleted, network blip). Locking every customer out
because the bot lost admin rights is worse than briefly allowing access. A
warning is logged so the operator can notice.

## Configuration

Admin panel → **⚙️ تنظیمات فروشگاه**:

| Button | Setting | Notes |
|---|---|---|
| 📣 عضویت اجباری | `force_join_enabled` | toggle |
| 🔗 کانال | `force_join_channel` | `@name`, `name`, `t.me/name`, `https://t.me/name`, or a numeric `-100…` id |

Accepted forms are normalised by `forcejoin.parse_channel()`. On save the
channel is probed with `getChat`, so a typo is rejected immediately.

**The bot must be an administrator of the channel**, otherwise Telegram
returns `chat not found` for the membership lookup. For a private channel this
is mandatory; a public channel also needs the bot to at least be able to read
membership, which admin rights guarantee.

## Caching

`getChatMember` is one API call per gated interaction, and `access_ok()` runs on
every handler — so results are cached per user for
`FORCE_JOIN_CACHE_SECONDS` (60 s, `config.py`). Pressing "I joined" bypasses the
cache, and changing the channel setting clears it entirely.

## Tests

`tests/test_forcejoin.py` covers channel parsing, member-state mapping, the
fail-open path, cache behaviour and the admin bypass.

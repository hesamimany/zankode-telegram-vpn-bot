# Forced channel join

Adds an optional gate that requires users to be a member of one or more
Telegram channels before they can use the shop.

Membership of **every** configured channel is required — not any one of them.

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

Admin panel → **⚙️ تنظیمات فروشگاه → 📣 عضویت اجباری** (a dedicated page; all
force-join controls live there):

| Button | Setting | Notes |
|---|---|---|
| 📣 عضویت اجباری | `force_join_enabled` | toggle |
| 🔗 کانال‌ها | `force_join_channel` | one or more entries separated by `,` `;` or newline; each may be `@name`, `name`, `t.me/name`, a link, or a numeric `-100…` id (max 10) |
| 🩺 بررسی کانال‌ها | — | runs the health check below |
| ✅/⛔ روشن/خاموش | `force_join_enabled` | same toggle, on the feature page |

Accepted forms are normalised by `forcejoin.parse_channel()`. On save the
channel is probed with `getChat`, so a typo is rejected immediately.

**The bot must be an administrator of every channel**, otherwise Telegram
returns `chat not found` for the membership lookup. For a private channel this
is mandatory; a public channel also needs the bot to at least be able to read
membership, which admin rights guarantee.

## Real-time leave detection

The bot is an administrator in each gated channel, so Telegram delivers
`chat_member` updates. `forcejoin.on_chat_member_update()` consumes them and
drops the cached result for that user the moment they join or leave — so a user
who leaves is blocked on their next action, not after the cache TTL.

This requires two things, both wired in `app.py`:

- `allowed_updates` includes `"chat_member"`;
- a `ChatMemberHandler(..., ChatMemberHandler.CHAT_MEMBER)` is registered.

Without the bot being an admin in the channel Telegram sends no events, and the
cache TTL (60 s) is the only thing that catches a departure. The health check
below tells you whether the bot is admin.

## Channel health check

**⚙️ تنظیمات فروشگاه → 🩺 بررسی کانال‌ها** reports, per channel:

- whether the channel resolves at all (`getChat`), with its title;
- whether the bot is a member, and its exact status
  (`creator` / `administrator` / `member` / `left` / `kicked`);
- whether that status is admin — the only status that makes membership lookups
  reliable for private channels.

The report ends with a pass/fail line, and has a **🔄 بررسی مجدد** button so you
can fix a channel in Telegram and re-run without leaving the bot.

Use it before enabling the gate: with `force_join_enabled=1` and a channel the
bot cannot inspect, every lookup fails open and the gate silently blocks nobody.

## Multi-channel behaviour

- The setting holds a list; `forcejoin.force_join_channels()` splits on comma,
  semicolon or newline, normalises each entry with `parse_channel()`,
  de-duplicates and caps at 10.
- `is_member()` requires **all** channels; it stops at the first non-member.
- `missing_channels()` returns exactly the ones the user still needs, so the
  prompt only lists what is actually missing.
- A channel the bot cannot inspect (deleted, bot not admin) is skipped rather
  than treated as "not joined" — that keeps a single misconfigured channel from
  locking everyone out, and the health check is what surfaces it.

## Caching

`getChatMember` is one API call per gated interaction, and `access_ok()` runs on
every handler — so results are cached per user for
`FORCE_JOIN_CACHE_SECONDS` (60 s, `config.py`). Pressing "I joined" bypasses the
cache, and changing the channel setting clears it entirely.

## Tests

`tests/test_forcejoin.py` covers channel parsing (single and multi), the
all-channels-required semantics, member-state mapping, the fail-open path,
cache behaviour, the admin bypass, and the `validate_channels()` report.

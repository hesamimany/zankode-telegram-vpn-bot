# Support tickets

A ticket is a **conversation**, not a single forwarded message. Every inbound
and outbound message is stored in `ticket_messages`, so the user and the support
team read the same thread back on any device, hours later. This replaced a flow
where one message was copied to the admins, the staged action was cleared, and
the user had to walk the menu again for every follow-up.

## Data model

| table | purpose |
|---|---|
| `tickets` | one row per conversation: `status` (`open`/`closed`), `category`, `priority`, `assigned_to`, unread counters, `first_response_at`, `ack_at`, `escalated_at`, `nudged_at`, `closed_by`, `rating`, `rating_comment` |
| `ticket_messages` | the transcript: `direction` (`in` = user, `out` = support, `note` = internal), `kind` (`text`/`photo`), `body`, `file_id`, `tg_message_id`, `seen_at` |

One open ticket per user. `create_ticket()` returns the existing open one, and a
first-contact ticket adopts the category the user picks.

`direction = 'note'` rows are internal: they are hidden from every user-facing
render (`ticket_messages(..., include_notes=False)` is the default).

## User flow

1. **پشتیبانی** (`u:support`) — if a ticket is open, shows the hub with unread
   count; otherwise a category picker (`u:tnew:<category>`).
2. A new ticket stages the `support` action and stays staged after each message,
   so follow-ups are just more messages — no re-navigation (`u:tsend:<ticket>`).
3. **📄 مشاهده گفتگو** (`u:ticket:<id>`) renders the last messages as a
   transcript digest. Bot API has no threaded view; the digest plus the keyboard
   is the thread.
4. Closing (`u:tclose:<id>`) asks for a 1–5 star rating with an optional comment
   (`u:trate:<id>:<n>`, `u:tcomment:<id>`); reopening (`u:treopen:<id>`) keeps
   the whole history.

## Admin flow

`a:tickets:<page>` (open) / `a:tclosed:<page>` (archive), category chips
(`a:tcat:<status>:<category|all>:<page>`), search by ticket number, user id, name
or username (`a:tsearch`). Unread tickets sort first and are marked 🔴.

The ticket screen (`a:ticket:<id>`) shows the transcript (notes included),
`✍️ پاسخ`, `⚡ پاسخ سریع`, `🙋 اختصاص به من`, `🔒 یادداشت داخلی`, close/reopen and
the user's profile. Opening a ticket with unread messages clears the counter,
reacts 👀 on the user's last message and sends a one-time "دیده شد" note.

Canned replies come from the `ticket_quick_replies` setting
(`label::body||label::body`), falling back to the built-in set.

## Operations

`process_ticket_sla()` runs from `operations_watch_loop` every
`OPERATIONS_CHECK_SECONDS`:

| setting | default | effect |
|---|---|---|
| `ticket_sla_minutes` | 30 | ping every admin holding `tickets.reply` for a ticket with no first answer; once per ticket (`escalated_at`) |
| `ticket_nudge_days` | 3 | nudge the user when the ball is in their court and the thread went quiet (`nudged_at`) |
| `ticket_autoclose_days` | 7 | close an idle ticket and offer the rating keyboard |

`0` disables any of them. `ticket_stats()` feeds the inbox header: open,
unanswered, average first response, average resolution and CSAT.

## Permissions

Every new callback is mapped to `tickets.reply` in `zankode/roles.py`, so the
`support` role keeps working the queue without gaining anything else;
`tests/test_admin_roles.py` fails if a new `a:` branch is left unmapped.

## Tests

`tests/test_tickets.py` covers the storage contract, the transcript rendering,
the user/admin handlers end to end, the SLA jobs and the capability map.
`tests/test_postgres_backend.py` runs the same schema on PostgreSQL; the ticket
columns are added to existing databases with `ensure_column`, verified against a
real Postgres instance.
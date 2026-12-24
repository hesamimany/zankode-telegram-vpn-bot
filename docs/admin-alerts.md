# Admin work cards

A **work card** is a message that asks an admin to do something: a payment receipt
to approve, a wallet top-up to check, a support message to answer, or a paid order
that needs a manual config. The bot fans the card out as **one message per admin**
who holds the capability, so every copy is an independent Telegram message.

That fan-out is why the table below exists. Editing a resolved card used to touch
only the presser's own copy: everybody else kept a live ✅ button, and pressing it
answered with a bare "قبلاً بررسی شده" — no who, no when. Two admins could answer
the same customer.

## Data model

| table | purpose |
|---|---|
| `admin_alerts` | one row per delivered copy: `kind` (`receipt`, `topup`, `deliver`, `ticket`), `entity_id` (order / top-up / ticket id), `admin_id`, `chat_id`, `message_id`, `has_photo`, `created_at`, `resolved_at`, `resolved_by` |
| index | `idx_admin_alerts_target(kind, entity_id, resolved_at)` — the resolve lookup runs on every action |

Rows are written by the fan-out helpers, only when the caller passes
`kind` + `entity_id`:

```python
await notify_admins_photo(
    context, CAP_RECEIPTS, file_id, caption, reply_markup=kb,
    kind="receipt", entity_id=oid,
)
```

A plain alert (low stock, daily report, crypto payment) passes neither and records
nothing — it has no resolution to track.

## Resolving

```python
await resolve_admin_alerts(
    context, "receipt", oid,
    actor=q.from_user.id,
    verdict=f"سفارش #{oid} تأیید شد",
)
```

It:

1. loads the unresolved copies for `(kind, entity_id)`;
2. removes each copy's inline keyboard (`edit_message_reply_markup(None)`), so a
   stale ✅ cannot be pressed again — a deleted or >48 h message just fails and the
   row still retires;
3. marks the rows resolved with the actor and timestamp;
4. sends **one** short line — the verdict plus `name • HH:MM` — to every admin
   except the actor, who already knows. The optional `extra` block adds context
   lines under the actor line (amount for a top-up, reason for a rejection,
   buyer/category/reply excerpt for a ticket answer); it must never repeat the
   actor line.

A second call returns 0 and sends nothing, so double presses and re-delivery
retries are harmless.

`stale_alert_text(kind, entity_id)` reads the first resolution back, which is what
a press on an already-handled card answers with:

```
این مورد قبلاً بررسی شده است.
👤 Admin 901 • 14:32
```

## Who resolves what

| action | kind | resolves |
|---|---|---|
| ✅ approve a receipt (`a:approve:`) | `receipt` | yes — "تأیید شد" |
| ❌ reject a receipt (`a:rej:`) | `receipt` | yes — with the reason |
| ✅/❌ wallet top-up (`a:wapprove:` / `a:wreject:`) | `topup` | yes |
| first support answer (`send_ticket_reply`) | `ticket` | yes — and assigns the ticket |
| close a ticket (`a:tclose:`) | `ticket` | yes |
| manual config delivered (`deliver` action) | `deliver` | yes |

Stale presses on `a:approve:`, `a:reject:` and `a:wapprove:` answer with
`stale_alert_text`, so the second admin learns who handled it instead of guessing.

## Ticket ownership

The ticket table already had `assigned_to`; it was never set. Whoever answers a
ticket first is assigned to it (`send_ticket_reply` → `assign_ticket`), so the
ticket header names one owner instead of everyone assuming someone else is on it.
A later reply from another admin does not steal it: assignment only happens while
`assigned_to` is empty.

## Limits worth knowing

- The card **body** is not rewritten: Telegram cannot hand back a message's old
  text, so the caption/text stays as it was and only the keyboard and the follow-up
  line change. A count of resolutions is visible in `admin_alerts`, not on the card.
- `tickets.unread_admin` is still a single integer, not per-admin. The card edit
  and the assignment are what tell admins apart today.
- A card whose message was deleted by the admin is still recorded and resolved; it
  just cannot be edited.

## Tests

`tests/test_admin_alerts.py` covers the per-admin recording, that a plain alert
records nothing, the resolve (keyboards stripped, only the other admin told,
idempotent), the stale answer, a second admin pressing ✅ on a resolved receipt, and
the ticket auto-assign. `tests/test_postgres_backend.py` covers the `RETURNING id`
insert and the resolved-row count on Postgres.
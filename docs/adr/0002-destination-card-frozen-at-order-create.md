# ADR 0002 — Payment destination card is frozen when the order is created

## Context

Admins can keep several destination cards active and shuffle them per order
(`payment_cards.in_shuffle`). If the destination were chosen while rendering an
order screen, re-rendering the same order (a refresh, a second admin opening it,
a retry after an error) could silently show a different account to pay, and the
customer might transfer money to a card that no longer matches their order.

## Decision

- `payments.cards.destination_card_for_order()` picks the destination **once**,
  inside `storage.create_order()`.
- The choice is snapshotted on the order row as `card_id`,
  `card_number_snapshot`, `card_holder_snapshot`.
- Every screen, receipt check and audit line reads the snapshot, never the live
  card pool.
- Shuffle changes only affect orders created after the change.

## Consequences

- Editing or deactivating a card does not retroactively change existing orders;
  to correct a wrong card the admin edits the order, not the card pool.
- Card rotation must be done before customers are told to pay — the pool is read
  at order creation, not at payment time.
- New `payment_cards` columns need both the `CREATE TABLE` in
  `storage.init_db` and an `ensure_column` migration (existing databases).

See `docs/payments.md`.

# Architecture Decision Records

Short records of decisions that are easy to re-litigate because the code alone
does not explain *why*. Read the relevant one before "fixing" the behaviour it
describes — several of them look like bugs on purpose.

| ADR | Decision |
|---|---|
| [0001](0001-binary-gb-units.md) | Quota units are binary (1 GB = 1024 MB) everywhere |
| [0002](0002-destination-card-frozen-at-order-create.md) | Payment destination card is frozen when the order is created |
| [0003](0003-no-panel-wording-to-customers.md) | Customers never see panel terminology or internal client ids |
| [0004](0004-new-features-live-in-features-dir.md) | New features live in `zankode/features/`, split by `*_store` extractions |

Format: context, decision, consequences. Add a new numbered file when a choice
will otherwise be re-argued (money, identity, delivery, schema ownership);
do not add one for ordinary refactors.

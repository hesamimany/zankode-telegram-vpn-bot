# ADR 0001 — Quota units are binary (1 GB = 1024 MB)

## Context

Plan and test quotas are entered by the admin and displayed to customers, and
the same numbers are sent to 3X-UI as `totalGB`. 3X-UI divides bytes by 1024,
so a decimal GB would render differently in the panel than in the bot (a
"100 MB" plan would show as 95.37 MB), and every printed plan label would drift
from what the customer actually gets.

## Decision

- Quota is binary throughout: 1 GB = 1024 MB = `1024 ** 3` bytes.
- `test_xui_traffic_gb` / `xui_traffic_gb` store GB as a float and are expanded
  with `1024 ** 3`.
- `parse_size_gb()` accepts `M`/`MB`/`G`/`GB`/`T`; `0` means unlimited; stored
  values persist as `%.10g` so fractions round-trip (e.g. `100M` = 100 MiB).
- `fmt_gb()` rounds for display; the panel's own number is the source of truth.

## Consequences

- A stored legacy `0.1` keeps meaning 102.4 MiB. Fixing the wording does not
  rewrite it — the admin must re-enter the quota (`100M`) to change the value.
- Converting the bot to decimal GB is a breaking change for every existing plan
  label and is explicitly rejected.
- Mismatches are fixed in the admin prompt text (state 1 GB = 1024 MB and give a
  `100M` example), never in the converter.

See `docs/test-and-management.md`.

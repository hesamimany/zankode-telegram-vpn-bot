# ADR 0004 — New features live in `zankode/features/`

## Context

`storage.py`, `services.py` and the handler modules grew into monoliths
(thousands of lines) that every change had to touch, which made merges painful
and review diffs unreadable. Splitting them in one go is high risk, so the
codebase moved to incremental extraction: new code goes into a feature module,
and old code is moved out of the monoliths in slices.

## Decision

- Every new feature is a module under `zankode/features/`, re-exported at the
  bottom of `storage.py` / `services.py` with `from .features.x import *` so
  existing imports keep working.
- Persistence extracted from the storage monolith keeps the `*_store.py` suffix
  (`ticket_store.py`, `coupon_store.py`, `wheel_store.py`); behaviour extracted
  from services keeps its own name (`ticket_service.py`, `backup_service.py`).
- New admin screens go to `handlers/admin_panels.py` or `handlers/admin_extras.py`.
- Handler modules (`handlers/user.py`, `handlers/admin*.py`) are **not** split:
  the test suite patches module attributes on them, so moving them breaks the
  harness without any customer-visible gain.

## Consequences

- A new settings key needs two declarations: `DEFAULTS` in `config.py` **and**
  `SCHEMA` in `settings_schema.py`.
- A new admin callback prefix needs an entry in `CAPABILITY_PREFIXES` in
  `roles.py`, or `tests/test_admin_roles.py` fails and the button is denied at
  runtime.
- `zankode/features` is the only tree covered by the pyright gate and by the
  wider ruff rule set — a reason to keep new code there.

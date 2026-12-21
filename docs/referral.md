# Referral program

A user is referred by **exactly one** person: whoever's link they first joined
the bot with. A click on someone else's link later changes nothing, and
`referrals` is keyed on `referred_user_id`, so the database enforces it too.

## Data model

| table | purpose |
|---|---|
| `referrals` | one row per invited user: `referrer_user_id`, `joined_at`, `qualified_at` (set when the invitee's first paid order completes), and `rate_percent` — **the commission rate frozen at join time** |
| `referral_commissions` | one row per paid order: `purchase_amount`, `commission_amount`, `buyer_bonus_amount`, `rate_percent` (the rate the payout used), `created_at`. The primary key is `order_id`, so an order can never pay twice |
| `referral_rewards` | milestone coupons issued to a referrer: `milestone`, `coupon_code`, `used_at`. `UNIQUE(owner_user_id, milestone)` makes a milestone unclaimable twice |

Everything is paid into the wallet (`users.wallet_balance`) with a matching
`wallet_transactions` row (`referral_commission` / `referral_welcome_bonus`), so
the ledger and the balance cannot disagree. The bot has no user-facing
withdrawal, so commissions can only be spent on services.

## The rate is frozen per referral

`referral_commission_percent` is read **once**, when the friend joins, and stored
on that referral row. Changing the setting afterwards only affects later joins:

| when | rate in force | referral pays |
|---|---|---|
| Ali joined in March | 10% | 10% of every order Ali's friend makes, forever |
| rate dropped to 2% in April | — | March's referral still pays 10% |
| Reza joined in April | 2% | 2% |

Referrals created before this column existed were backfilled at startup with the
rate in force at that moment (`init_db()` → `UPDATE referrals SET
rate_percent=? WHERE rate_percent IS NULL`); there is no history to recover, so
that is the only honest answer available.

## Payout

`apply_referral_wallet_rewards(order_id)` runs inside one `BEGIN IMMEDIATE`
transaction and is idempotent per order:

1. the order must be `completed` with `final_amount > 0`;
2. the buyer must have a referral row, and that row's `rate_percent` (falling
   back to the live setting when NULL) is applied: `commission = final_amount ×
   rate // 100`;
3. the **buyer bonus** is paid once, on their first completed paid order:
   `min(referral_buyer_bonus, final_amount × referral_buyer_bonus_percent //
   100)`. The default percentage is `100`, which reproduces the old flat bonus;
4. `referrals.qualified_at` is stamped so milestone purchase counts move.

A payout is skipped — but the buyer still gets their bonus — when the referrer is
blocked or has used up their invite ceiling. Both cases are reported in the
returned payload as `capped = "blocked" | "invite_cap"` and audited.

## Invite ceiling

`referral_max_invites` (0 = unlimited) caps how many invited friends one referrer
is paid for. The invites are ordered by `joined_at` (then `referred_user_id` for
ties) and only the first N earn commission. The move is deliberately about
*invites*, not money: beyond the ceiling the friend is still attributed, still
qualifies for the buyer bonus, and the referrer is told once that the ceiling was
reached. Raising the ceiling later starts paying the invites that were over it.

## Milestone rewards

Every `referral_milestone_invites` invites **or** every `referral_milestone_buys`
paying invitees unlocks one reward; thresholds are cumulative, so milestone 3
needs three times the base target. A track set to `0` is off.

`claim_referral_reward()` re-counts inside its transaction (two taps must not
issue two codes) and creates a personal coupon: `kind='percent'` at
`referral_milestone_percent`, `max_uses=1`, `owner_user_id` set, valid for
`REFERRAL_REWARD_VALID_DAYS` (30). Because the coupon is owner-bound and the
redemption path checks `owner_user_id`, a code cannot be given away or reused.

## Settings

All of it lives on the `settings` table and is edited in **⚙️ تنظیمات → 🎁
برنامه دعوت دوستان** (owner-only: `settings` capability, which also guards the
wheel because both pay wallet value).

| key | default | meaning |
|---|---|---|
| `referral_enabled` | `1` | master switch; off = no commission and no bonus |
| `referral_commission_percent` | `10` | rate frozen onto **new** referrals |
| `referral_max_invites` | `0` | paid invites per referrer; 0 = unlimited |
| `referral_buyer_bonus` | `10000` | cap on the buyer's first-purchase bonus |
| `referral_buyer_bonus_percent` | `100` | bonus = this percent of the purchase, capped above |
| `referral_milestone_enabled` | `1` | milestone coupons on/off |
| `referral_milestone_invites` | `10` | invites per milestone (0 = track off) |
| `referral_milestone_buys` | `3` | paying invitees per milestone (0 = track off) |
| `referral_milestone_percent` | `10` | discount percent of the milestone coupon |

The admin screen also reports total commissions, buyer bonuses, referrer and
invitee counts, the invite rates currently locked in, and the top five referrers.

## User messaging

- **`/ref` and 🎁 دعوت دوستان** render the same screen (`ui.referral_text`): the
  live rate, the frozen-rate note, the referrer's locked-rate groups, invite
  ceiling progress, wallet stats, milestone progress and the personal link.
- The invitee gets a one-time "دعوت ثبت شد" confirmation with the bonus amount.
- The referrer is nudged when a friend joins and when a payout moves milestone
  progress — including the reason when an order paid nothing.

## Tests

`tests/test_referral.py` covers registration (first link wins, second referrer
refused), the frozen rate, the invite ceiling and its buyer-bonus exception,
per-order idempotency, the one-time bonus, blocked referrers, milestone unlock on
each track, double-claim refusal, the rate backfill migration, the handler
screens and the admin settings flow.
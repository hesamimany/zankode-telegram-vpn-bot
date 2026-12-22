# Broadcast (پیام همگانی / پیام هدفمند)

One engine for both global and targeted messages, persisted in `broadcast_jobs`.

## Flow

1. Admin opens **📢 پیام همگانی** (or **🎯 پیام هدفمند → segment**) and sends a
   message (text, photo, video, file).
2. The bot sends a **confirmation card** with recipient count and three buttons:
   - **✅ ارسال به گیرندگان** — starts the job
   - **🧪 ارسال تست به خودم** — copies the message to the admin chat only
   - **❌ انصراف** — drops the pending payload
   Nothing is sent until the admin confirms. Pending payloads expire after 30
   minutes and are stored per admin in `settings` (`broadcast_pending_<uid>`).
3. On confirm a row in `broadcast_jobs` is created with the recipient snapshot
   (`recipients` JSON, `cursor`, counters, status `running`) and the engine
   starts in the background.
4. Progress message (with a **⏹ توقف ارسال** button) is edited as the job goes;
   the final edit reports:
   - ✅ successful
   - ⛔ blocked/deleted chats (flagged `users.is_blocked=1` so later blasts
     skip them; flagged after every 20 or at the end)
   - ❌ other failures (transient/network, `BadRequest` that is not a dead chat)
5. If the bot restarts mid-job, `post_init` resumes every `running` /
   `cancelling` job from its persisted cursor (`schedule_unfinished_broadcasts`).

## Delivery classification

`deliver_broadcast_copy()` returns one of:

| result | meaning | counted as |
|---|---|---|
| `ok` | Telegram accepted the copy | sent |
| `dead` | `Forbidden` or a dead-chat `BadRequest` (chat not found, user deactivated, bot blocked…) | blocked + `is_blocked=1` |
| `bad` | other `BadRequest` (e.g. message can't be copied) | failed |
| `flood` | `RetryAfter` persisted through all attempts | failed |
| `transient` | network / Telegram error persisted through all attempts | failed |

`RetryAfter` waits the requested time (capped at 60s) and retries the same user.
Pacing is one copy per `BROADCAST_DELAY_SECONDS` (0.05s ≈ 20 msg/s) with a
single global lock so two jobs never run at once.

## Recipients

- **همگانی**: every `users.is_blocked=0` account **except** admin accounts
  (`ADMIN_USER_ID` and active `admins` rows).
- **هدفمند**: `segment_user_ids(segment)` — buyers, no-purchase, active,
  expiring3, vip, loyal, lost, suspicious, `plan_<id>`.

## Pieces

- Storage: `broadcast_jobs` table + helpers in `zankode/storage.py`
- Engine / preview helpers: `zankode/handlers/admin_views.py`
- Text-entry hooks + confirm cards: `zankode/handlers/messages.py`
- Confirm / stop callbacks: `zankode/handlers/admin.py` (`a:bcsend`,
  `a:bctest`, `a:bccancel`, `a:bcstop:<id>`) under `CAP_BROADCAST`
- Resume on startup: `zankode/app.py` → `schedule_unfinished_broadcasts`
- Tests: `tests/test_broadcast.py`, `tests/test_postgres_backend.py`

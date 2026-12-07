# WhatsApp Lead Flow / BizChat API — Product Requirements Document

## Original Problem Statement
Build a WhatsApp platform for bulk messaging, AI reminders, lead qualification chatbot, contact management, and admin tools. The chatbot uses trigger-based flows to collect lead data through sequential questions. Runs on a resource-constrained self-hosted server (2 cores / 3GB RAM), so everything must be memory- and payload-safe.

## Core Features (Implemented)
- **Bulk WhatsApp Messaging** — concurrent sending with connection pooling, 429 handling, adaptive batch delay
- **AI-powered Reminder Bot** via WhatsApp
- **Lead Qualification Chatbot** — trigger keywords, sequential questions, WhatsApp notifications
- **Universal Webhook** per user (`/api/webhook/{user_id}`) — Chatbot → Reminder Bot routing
- **Contact Management** with birthday/anniversary automation
- **Indiamart Webhook** integration
- **Admin Panel** — user feature gating, "Login As" impersonation, retry failed messages, tiered daily limits
- **Read/Delivery receipts + button-click tracking** on campaigns
- **Drip campaigns** (messages/day + start time), mandatory campaign name, template reference field
- **Chunked campaign creation** (`init` → `recipients` chunks → `start`) for 30k+ recipient lists
- **Campaign chain splitting** — >3000 recipients auto-split into "Day X/Y" (drip) or "Part X/Y" (normal) campaigns linked by `chainId`, parts auto-start one after another
- **Hybrid media storage** — Emergent Object Storage when `EMERGENT_LLM_KEY` exists, otherwise local disk `backend/uploads/`
- **Phone normalization** — libphonenumber-js on the frontend, invalid numbers dropped, country dial-code prefixing

## Architecture
- **Backend**: FastAPI + MongoDB (Motor) + httpx connection pooling
- **Frontend**: React + Shadcn UI
- **3rd Party**: BizChat API (WhatsApp), OpenAI GPT, Emergent Object Storage

## Key API Endpoints
- `POST /api/messages/send` — create + start a campaign (`campaignName` required)
- `POST /api/messages/campaigns/init` → `/{id}/recipients` (chunks) → `/{id}/start` — large lists
- `POST /api/messages/campaigns/{id}/retry-failed`
- `POST /api/users/refresh-daily-usage` — admin: recompute dailyUsage for all users
- `POST /api/users/{user_id}/refresh-daily-usage` — admin or self
- `GET/PUT /api/chatbot/settings`, `GET/POST/PUT/DELETE /api/chatbot/flows`, `GET /api/chatbot/leads`
- `POST /api/upload/media` — object storage or local fallback
- `POST /api/webhook/{user_id}` — incoming messages + delivery/read statuses

## Changelog (recent)
- **June 2026 — Four reported bugs fixed (verified, iteration_12.json 100% backend + frontend)**:
  1. **Template fields are single-line**: Field 1–5 on Send Messages and in the My Templates dialog are now `Input`s with `sanitizeTemplateField()` (`frontend/src/utils/templateText.js`) — Enter is blocked and pasted newlines/tabs become spaces, because Meta rejects line breaks inside template variables.
  2. **Daily-usage accounting**: `_process_campaign_impl` charged `update_last_activity` with the campaign's **cumulative** `sentCount` on every run, so each drip window / resume / retry re-charged everything already sent (day 2 of a 2,000/day campaign instantly exceeded the limit and stopped). Now a per-run `run_sent_delta` is charged. A non-drip campaign larger than the remaining quota sends the partial amount and is auto-**SCHEDULED** at the next reset (previously it was left PAUSED forever with no resume). Cancelling a running campaign now actually stops the worker (the loop only checked PAUSED) and charges only what went out. Retry-failed clears `completedAt`/`error`. Tests: `backend/tests/test_usage_accounting.py` (4 cases).
  3. **Mixed-country phone numbers**: `normalize_phone_number` now uses the `phonenumbers` library — selected country is applied only to local/national numbers, so `971501234567`, `447911123456`, `15551234567` keep their own country code instead of becoming `+91971…`. Test: `backend/tests/test_phone_normalization.py` (13 cases).
  4. **"Resend Failed (N)" button** added to Campaign Details (shown when `failedCount > 0` and the campaign isn't running), plus a scheduled-status note and NaN-safe percentages.
- **June 2026 — Daily Usage accuracy (P0 fixed)**: `recalculate_daily_usage()` in `utils/daily_limit.py` recomputes `dailyUsage` from each recipient's actual `sentAt` inside the current 24h window (aggregation with `$filter`, no `$unwind`), instead of the old `campaign.createdAt >= lastResetDateTime` filter which ignored campaigns created on earlier days and resumed/retried today. Failed messages have no `sentAt`, so quota is auto-refunded. `update_last_activity()` no longer slides `lastResetDateTime` forward on every send (it only seeds it when missing), so the 24h window actually expires. Admin Dashboard gained a "Refresh Daily Usage" header button + a "Used Today" column with a per-row refresh icon. Tests: `backend/tests/test_dailyusage_backfill.py` (5/5) and `backend/tests/test_refresh_daily_usage.py` (10/10); admin UI verified by the testing agent (iteration_11.json, 100% backend + frontend).
- **Aug/June 2026 — Campaign chain splitting**: >3000 recipients split into linked campaigns named "(Day X/Y)" or "(Part X/Y)"; Campaign Details shows chain membership. Test: `backend/tests/test_campaign_chain.py`.
- **Large-campaign fix**: chunked create flow (1,000-row chunks) — 30k recipients upload in ~5s; draft campaigns hidden from lists.
- **Upload storage auto-detection** + local disk fallback for the self-hosted server. Test: `backend/tests/test_upload_fallback.py`.
- **Phone validation** restored on the active send flow (`utils/phoneValidator.js`, 245-country picker, "Re-check with +NN").
- **Drip campaigns / campaign name / template reference** — see `test_drip_campaign.py`, `test_drip_and_campaign_name.py`.
- Earlier: self-healing campaign workers + watchdog, wamid extraction fix, tiered daily limits (`dailyLimit == -1` = unlimited), BizChat template auto-fetch.

## Backlog
- P1: Indiamart Pull API — fetch existing/historical leads
- P2: Voice call reminders
- P3: Nightly auto-refresh of daily usage (3 AM IST via scheduler) — endpoint now exists, just needs the cron
- P3: Chatbot analytics dashboard (conversion rates, drop-off points)
- P3: "Test Flow" chatbot simulator in the dashboard
- P3: Monthly cleanup of unused uploaded media
- P3 (noted by review): `refresh-daily-usage` for all users is sequential and capped at 1000 users — paginate if the user base grows

## Test Credentials
See `/app/memory/test_credentials.md` (qaadmin@example.com / Admin@12345, qatest@example.com / Test@12345).

## 2026-06 — Bulk-send reliability overhaul (backend only)
- routes/messages.py: global asyncio.Semaphore (BIZCHAT_MAX_CONCURRENT, default 5) across all campaigns/users; shared httpx.AsyncClient (closed on shutdown in server.py); BIZCHAT_BATCH_PAUSE (default 0.5s)
- Fake-200 detection (result=failed/error → permanent FAILED with BizChat message); retryable = 429/5xx/network; permanent = other 4xx
- Batch backoff 3/6/9…≤30s; 3 retry rounds (5s×round); leftovers marked FAILED
- wamid extraction (top-level / data / data.messages[0].id); one sample success response logged
- Counts recalculated from recipients at every save (threshold every 25 processed); payload excludes internal fields
- Test: backend/tests/test_bulk_send_concurrency.py (MOCK BizChat server, 2 concurrent campaigns) — ALL PASSED; diff in memory/bulk_send_refactor.diff
- 2026-06 review fixes: results written to MongoDB after EVERY batch (messageId first, then conditional SENT only if still pending — never downgrades delivered/read); sentCount/failedCount/pendingCount via $inc deltas (no in-memory recompute); 403 retryable; confirmed uvicorn --workers 1. Test extended with real /api/webhook delivered callbacks 1s after send + forced race — ALL PASSED. Diff: memory/bulk_send_review_fixes.diff
- 2026-06 webhook status fixes: full raw webhook body logging for 24h after process start ([webhook-raw]/[webhook-status] log tags); unmatched statuses queued in `pending_statuses` {wamid,status,error,receivedAt} (24h cleanup) and applied by the worker right after messageId save; failed status recognised even with body/text error (saved to recipients.error); delivered/read/failed counts via conditional $set + $inc (no snapshot recompute). Tests: backend/tests/test_webhook_status.py + test_bulk_send_concurrency.py — ALL PASSED. Diff: memory/webhook_status_fixes.diff
- 2026-06: pending_statuses.receivedAt now a real datetime with TTL index (expireAfterSeconds=86400); per-queue delete_many cleanup removed.
- 2026-06: Up to 15 template variables. My Templates: 5 boxes + "Add variable" (max 15) + remove-last; auto-detects {{n}} count from BizChat template list (GET /api/templates) when name matches; card shows "N variables" badge. Saved templates store field6..field15. Send page shows extra boxes when a loaded saved template uses them and sends field_6..15 only when filled. Backend _build_payload forwards field_1..field_15. Tested: iteration_13 (backend 100%, Send page shrink bug fixed + verified by screenshot).
- 2026-06: "Rename file to each contact's name" switch (document_name_from_contact) on Send page + My Templates (document media only, OFF by default). At send time _build_payload sets header_document_name = sanitised contact name + original extension; no name -> original filename. Works in single-shot and chunked flows (sendDefaults). Tested iteration_14: 100% backend/frontend.
- 2026-06: Contact groups overhaul. Contacts now have groupIds[] (startup migration from single groupId). Import dialog (components/contacts/ImportContactsDialog.jsx): pick/create target group, country for local numbers, optional Country Code column, chunked 1000/request; existing numbers just get the group added. Send page "Contact Groups" tab (GroupPicker) loads one/many groups via POST /api/contacts/groups/recipients — each number once, groups untouched. Phone rules: numbers with +/00 keep their own code (never re-coded; invalid ones rejected on import), local numbers get chosen country; frontend keeps E.164 "+" in recipients (raw kept for Re-check). Contacts search escapes regex. Tested iterations 15-17.
- 2026-06: Deleting a group deletes contacts that are ONLY in that group; contacts also in other groups stay (group removed). Confirm shows counts via GET /api/contacts/groups/{id}/delete-preview. New "Delete numbers without group" button (GET /api/contacts/ungrouped/count, DELETE /api/contacts/ungrouped; ungrouped = no existing group id). Tested iteration_18 (100%).
- 2026-06: Contact "company" field (form, list badge, search, import column "Company Name"/"Company"/"Business Name"). Import dialog shows sample headers + "Download sample Excel" (contacts_sample.xlsx). Re-importing an existing number updates its name/company from the new file (blank cells keep saved values; last row wins within a file); response field `updated`. Tested iteration_19 (100%).
- 2026-06: Duplicate handling. Contacts import de-dupes rows in the preview (same number in any format counts once, later non-blank values win; backend merges the same way). Manual add/edit of an already-saved number -> 409. Excel parsing keeps blank cells (defval '') so columns are detected even when row 1 has blanks (contacts import + Send page). Send page Excel/Text input now auto-removes duplicate numbers (processRecipients). Tested iterations 20-21 + screenshot.

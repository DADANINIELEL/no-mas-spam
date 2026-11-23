# Telegram Spam Bot Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Build a small aiogram 3 bot that uses Jev to identify spam in Telegram groups and bans a qualifying user in every group where the bot is active.

**Architecture:** One aiogram long-polling process receives group messages and `my_chat_member` updates. Small services separate configuration, SQLite repositories, Jev classification, message processing, and per-group moderation; SQLite stores counts and resumable moderation attempts.

**Tech Stack:** Python, aiogram 3, aiosqlite, aiohttp, python-dotenv; pytest, pytest-asyncio, aioresponses.

**Spec:** `docs/superpowers/specs/2026-09-29-telegram-spam-bot-design.md`

## Global Constraints

- Bot stack: Python with aiogram 3.
- Persistence: SQLite in a persistent directory.
- Initial operation: one bot process using long polling.
- OpenCode Zen Jev endpoint default: `https://opencode.ai/zen/v1/systemone`; configurable with `JEV_ENDPOINT`.
- Jev model default: `jev-1.14`; configurable with `JEV_MODEL`.
- Default number of successful analyses per user: `3`, configurable with `CLASSIFY_FIRST_N`.
- Default spam cutoff: strictly greater than `0.90`, configurable with `SPAM_THRESHOLD`.
- Count only new non-empty text/caption messages from non-bot, non-admin users in groups/supergroups; the user counter is shared across groups.
- Jev failures are fail-open and do not consume a successful-analysis slot.
- Never persist/log message text, captions, or authorization secrets.
- On spam detection, attempt `banChatMember(chat_id, user_id, revoke_messages=True)` in every active group and report the per-group outcome when message sending is permitted.
- `revoke_messages=True` cannot revoke messages older than Telegram's supported recent-history window (up to 48 hours).

## Review Focus

- Jev response contains a missing answer, non-number, boolean, NaN, infinity, or probability outside `[0, 1]`; reject safely and do not consume an analysis slot.
- Telegram cannot confirm the sender's membership/admin status; skip classification instead of risking a false positive against an admin.
- Concurrent first messages from one user arrive in different groups; serialize the user flow so the configured analysis limit and ban operation are not duplicated.
- Ban and notice operations partially fail across groups; persist each outcome and resume only pending work after restart.
- The sender is already absent/banned in a target group, or bot membership changes during a moderation sweep; record the actual result without preventing attempts in the other groups.

---

## File Map

Create the following focused modules:

- `pyproject.toml` — package metadata, runtime/test dependencies, pytest configuration.
- `.gitignore` — Python artifacts, `.env`, SQLite files, virtual environments.
- `.env.example` — names and safe defaults for all settings; no real credentials.
- `README.md` — setup, BotFather/admin rights, persistent database path, run/test commands, privacy and Telegram deletion limitation.
- `src/telegram_spam_bot/__init__.py` — package marker.
- `src/telegram_spam_bot/config.py` — immutable settings and environment validation.
- `src/telegram_spam_bot/db.py` — SQLite connection lifecycle, pragmas, and schema initialization.
- `src/telegram_spam_bot/repositories/groups.py` — group membership and active-group queries.
- `src/telegram_spam_bot/repositories/users.py` — global counters and spam-detection state.
- `src/telegram_spam_bot/repositories/moderation.py` — per-user/per-group ban and notice statuses.
- `src/telegram_spam_bot/services/prompts.py` — stable Jev anti-spam instructions.
- `src/telegram_spam_bot/services/jev.py` — asynchronous OpenCode Zen request and response validation.
- `src/telegram_spam_bot/services/moderation.py` — ban/notice fan-out and recovery of pending attempts.
- `src/telegram_spam_bot/services/message_processor.py` — user lock, counter, Jev threshold, and moderation orchestration.
- `src/telegram_spam_bot/handlers/membership.py` — `my_chat_member` state updates.
- `src/telegram_spam_bot/handlers/messages.py` — message filtering, sender role check, and processor call.
- `src/telegram_spam_bot/main.py` — construct dependencies, register handlers, recover pending work, start polling, and close resources.
- `tests/conftest.py` — temporary database and reusable fakes.
- `tests/unit/test_config.py` — configuration defaults and validation.
- `tests/unit/test_repositories.py` — SQLite persistence and membership/counter behavior.
- `tests/unit/test_jev.py` — Jev request shape, response parsing, and failures.
- `tests/unit/test_message_processor.py` — user message limit, threshold, and concurrency.
- `tests/unit/test_moderation.py` — all-group fan-out, notices, partial failure, and recovery.
- `tests/unit/test_handlers.py` — message eligibility and membership updates.
- `tests/integration/test_application_flow.py` — composed flow using fake Jev and Telegram API.

Use one test per observable behavior where practical. Never use live Telegram credentials or a live Zen key in automated tests.

## Task 1: Bootstrap the package and configuration

**Files:**
- Create: `pyproject.toml`, `.gitignore`, `.env.example`
- Create: `src/telegram_spam_bot/__init__.py`, `src/telegram_spam_bot/config.py`
- Test: `tests/unit/test_config.py`

**Interfaces:**
- Produces `Settings.from_env() -> Settings` with fields `bot_token`, `opencode_api_key`, `jev_endpoint`, `jev_model`, `db_path`, `classify_first_n`, `spam_threshold`, `jev_timeout_seconds`, and `log_level`.
- Invalid or missing required settings raise `ValueError` naming the setting but never printing its value.

- [ ] **Step 1: Write configuration tests first**

```python
def test_defaults_and_required_secrets(monkeypatch, tmp_path):
    monkeypatch.setenv("BOT_TOKEN", "123:test")
    monkeypatch.setenv("OPENCODE_API_KEY", "zen-test")
    monkeypatch.setenv("DB_PATH", str(tmp_path / "state" / "bot.sqlite3"))

    settings = Settings.from_env()

    assert settings.jev_endpoint == "https://opencode.ai/zen/v1/systemone"
    assert settings.jev_model == "jev-1.14"
    assert settings.classify_first_n == 3
    assert settings.spam_threshold == 0.90


def test_rejects_out_of_range_threshold(monkeypatch):
    monkeypatch.setenv("BOT_TOKEN", "123:test")
    monkeypatch.setenv("OPENCODE_API_KEY", "zen-test")
    monkeypatch.setenv("SPAM_THRESHOLD", "1.1")
    with pytest.raises(ValueError, match="SPAM_THRESHOLD"):
        Settings.from_env()
```

- [ ] **Step 2: Run the focused tests and confirm they fail**

Run: `python -m pytest tests/unit/test_config.py -q`
Expected: collection or assertion failure because `Settings` is not implemented.

- [ ] **Step 3: Implement settings and package metadata**

Set `requires-python = ">=3.11"` and add `aiogram>=3,<4`, `aiosqlite`, `aiohttp`, and `python-dotenv` as runtime dependencies; add `pytest`, `pytest-asyncio`, and `aioresponses` as test dependencies. `Settings.from_env()` reads names from the spec, applies documented defaults, validates required secrets, positive timeout/count, probability in `[0, 1]`, and an HTTPS Jev endpoint. Add `.env` and SQLite/bytecode files to `.gitignore`; put only placeholder values in `.env.example`, including `DB_PATH=./data/bot.sqlite3`.

- [ ] **Step 4: Run configuration tests**

Run: `python -m pytest tests/unit/test_config.py -q`
Expected: PASS, including missing-secret, invalid-threshold, non-positive count/timeout, and non-HTTPS endpoint cases.

- [ ] **Step 5: Record a task checkpoint**

If this workspace has been initialized as a Git repository by the project owner, commit the task as `feat: scaffold telegram spam bot configuration`. Otherwise, do not initialize Git without approval; continue with the files in place.

## Task 2: Implement SQLite schema and repositories

**Files:**
- Create: `src/telegram_spam_bot/db.py`
- Create: `src/telegram_spam_bot/repositories/__init__.py`
- Create: `src/telegram_spam_bot/repositories/groups.py`
- Create: `src/telegram_spam_bot/repositories/users.py`
- Create: `src/telegram_spam_bot/repositories/moderation.py`
- Test: `tests/conftest.py`, `tests/unit/test_repositories.py`

**Interfaces:**
- `async def open_database(path: Path) -> aiosqlite.Connection` creates the parent directory, enables foreign keys, WAL, and a bounded busy timeout, initializes schema, and returns the open connection.
- `GroupRepository.upsert_observed(chat_id, title, chat_type)`, `set_membership(chat_id, title, chat_type, status, is_member)`, and `list_active() -> list[Group]`.
- `UserRepository.record_eligible_message(user_id) -> UserCounters`, `record_analysis(user_id, spam_probability) -> UserCounters`, `mark_spam_detected(user_id, spam_probability)`, and `get(user_id) -> UserCounters | None`.
- `ModerationRepository.seed_attempts(user_id, groups)`, `set_ban_status(user_id, chat_id, status, error=None)`, `set_notice_status(user_id, chat_id, status, error=None)`, and `list_pending() -> list[ModerationAttempt]`.

- [ ] **Step 1: Write repository tests against a temporary SQLite file**

```python
@pytest.mark.asyncio
async def test_user_counts_are_global_and_survive_reopen(database):
    users = UserRepository(database)
    await users.record_eligible_message(42)
    await users.record_analysis(42, 0.12)

    saved = await users.get(42)
    assert saved.eligible_message_count == 1
    assert saved.successful_analysis_count == 1


@pytest.mark.asyncio
async def test_pending_attempts_are_unique_per_user_and_group(database, groups):
    moderation = ModerationRepository(database)
    await moderation.seed_attempts(42, groups)
    await moderation.seed_attempts(42, groups)
    assert len(await moderation.list_pending()) == len(groups)
```

- [ ] **Step 2: Run the repository tests and confirm they fail**

Run: `python -m pytest tests/unit/test_repositories.py -q`
Expected: failure because the connection, repositories, and schema do not exist.

- [ ] **Step 3: Create schema and transactional repository methods**

Create the `groups`, `users`, and `moderation_attempts` tables from the approved spec. Use a composite primary key for moderation attempts, nullable group titles, UTC timestamps, and constrained status values. Use `ban_status` values `pending`, `banned`, `permissions_insufficient`, `retryable_error`, and `terminal_error`; use `notice_status` values `pending`, `sent`, and `failed`. `list_pending()` returns rows with a pending/retryable ban or a pending/failed notice, so a notice can still be attempted after a permanent ban failure without retrying that ban. Upserts must not reactivate an explicitly inactive group merely because an unrelated row is read. Keep counter increments and detection writes transactional; do not store message content.

- [ ] **Step 4: Test membership and recovery state transitions**

Add cases proving `member`/`administrator` activate a group, `restricted` activates only when `is_member=True`, `left`/`kicked` deactivate it, inactive groups are omitted by `list_active()`, and persisted pending attempts remain readable after closing/reopening SQLite.

- [ ] **Step 5: Run the repository suite**

Run: `python -m pytest tests/unit/test_repositories.py -q`
Expected: PASS with no external services.

- [ ] **Step 6: Record a task checkpoint**

If Git is initialized with owner approval, commit as `feat: add sqlite repositories for groups and users`; otherwise leave the checkpoint uncommitted.

## Task 3: Add the Jev System One client

**Files:**
- Create: `src/telegram_spam_bot/services/__init__.py`
- Create: `src/telegram_spam_bot/services/prompts.py`
- Create: `src/telegram_spam_bot/services/jev.py`
- Test: `tests/unit/test_jev.py`

**Interfaces:**
- `JevClient(session: aiohttp.ClientSession, settings: Settings)` owns no session lifecycle.
- `async def classify(text: str) -> float` returns the `answers["is_spam"]["noul"]` number or raises a sanitized `JevError` without including message text or secrets.

- [ ] **Step 1: Write HTTP contract and response validation tests**

Test the POST target from `JEV_ENDPOINT`, Bearer header, JSON `model`, `state`, and `questions.is_spam.type == "noul"`. Mock a documented response such as:

```json
{"model":"jev-1.14","answers":{"is_spam":{"type":"noul","noul":0.97}},"usage":{"input_tokens":10,"output_tokens":1}}
```

Assert that `classify("texto") == 0.97`. Add parameterized invalid responses for missing answer, missing `noul`, booleans, strings, NaN/infinity, values below zero or above one, non-JSON body, and HTTP 401. Test that network errors, HTTP 429, and HTTP 5xx get one bounded retry, while malformed JSON/schema and non-retryable 4xx do not retry.

- [ ] **Step 2: Run the Jev tests and confirm they fail**

Run: `python -m pytest tests/unit/test_jev.py -q`
Expected: import/attribute failures because `JevClient` is not implemented.

- [ ] **Step 3: Implement prompt and client**

Put the approved Spanish prompt in `prompts.py` as `SPAM_QUESTION`. Send only the incoming text/caption as `state`; send no IDs, usernames, group metadata, or logs containing payloads. Read `answers["is_spam"]["noul"]`, explicitly reject `bool` even though it subclasses `int`, require a finite number from `0` through `1`, and convert HTTP/JSON/schema failures into sanitized `JevError` values. Retry at most once after 0.5 seconds for network errors, 429, and 5xx; do not retry authentication/other 4xx or invalid response schemas. Inject the sleep function in tests so retry coverage does not wait in real time.

- [ ] **Step 4: Run Jev client tests**

Run: `python -m pytest tests/unit/test_jev.py -q`
Expected: PASS; assert error messages do not contain sample message text or API keys.

- [ ] **Step 5: Record a task checkpoint**

If Git is initialized with owner approval, commit as `feat: integrate Jev spam classification`; otherwise leave the checkpoint uncommitted.

## Task 4: Add per-group moderation and resumable outcomes

**Files:**
- Create: `src/telegram_spam_bot/services/moderation.py`
- Test: `tests/unit/test_moderation.py`

**Interfaces:**
- `ModerationService(bot: TelegramBotProtocol, groups: GroupRepository, users: UserRepository, attempts: ModerationRepository)`.
- `async def ban_everywhere(user_id: int, spam_probability: float) -> None` marks the global detection, seeds one attempt per currently active group, then processes attempts.
- `async def resume_pending() -> None` retries only attempts in retryable/pending states and skips groups no longer active.
- The bot protocol exposes `ban_chat_member(chat_id, user_id, revoke_messages=True)` and `send_message(chat_id, text)`.

- [ ] **Step 1: Write fan-out tests with a fake bot**

Assert all active group IDs get one ban call with `revoke_messages=True`, inactive groups get none, and each attempted group gets a Spanish notice describing success or permission failure. Model the fake's permission error separately from a network/server error. Verify a notice-send failure updates its own status without interrupting other groups.

Also simulate Telegram returning a non-permission `BadRequest` for a target that is no longer bannable/present; persist that group result and assert the moderation loop still attempts all remaining groups. This test covers the race between message receipt and moderation.

- [ ] **Step 2: Run moderation tests and confirm they fail**

Run: `python -m pytest tests/unit/test_moderation.py -q`
Expected: import/attribute failures because `ModerationService` is absent.

- [ ] **Step 3: Implement sequential, bounded fan-out**

Seed persisted attempts before external calls. For each active group, call aiogram's `bot.ban_chat_member(chat_id=..., user_id=..., revoke_messages=True)`. Record successful bans as `banned`, missing-rights failures as `permissions_insufficient`, transient network/429/5xx failures as `retryable_error`, and non-retryable request errors (including a target no longer bannable) as `terminal_error`. Attempt a notice in every group where sending is possible; use neutral text and a numeric-user deep link rather than copying the spam content. Retry transient Telegram errors once and leave unresolved outcomes pending for startup recovery; do not retry permission or terminal errors indefinitely. If ban status is already terminal, still process a pending notice but do not repeat the ban call.

- [ ] **Step 4: Test restart recovery and non-duplication after recorded success**

Set up successful, permission-denied, and pending attempts in SQLite; call `resume_pending()` and assert only pending retryable rows receive calls. Assert already-recorded notice successes are not sent again. Test a target group becoming inactive before recovery and assert it is skipped.

- [ ] **Step 5: Run moderation tests**

Run: `python -m pytest tests/unit/test_moderation.py -q`
Expected: PASS without Telegram network calls.

- [ ] **Step 6: Record a task checkpoint**

If Git is initialized with owner approval, commit as `feat: moderate spam users across active groups`; otherwise leave the checkpoint uncommitted.

## Task 5: Implement the message processing policy

**Files:**
- Create: `src/telegram_spam_bot/services/message_processor.py`
- Test: `tests/unit/test_message_processor.py`

**Interfaces:**
- `MessageProcessor(users, groups, classifier, moderation, settings)`.
- `async def process(chat_id: int, chat_type: str, title: str | None, user_id: int, text: str) -> ProcessResult` assumes handler-level type, sender, and admin validation has passed.
- `ProcessResult` reports `ignored_limit`, `classified`, `jevs_error`, `not_spam`, or `spam_detected` plus the probability when available.

- [ ] **Step 1: Write tests for first-N semantics and strict cutoff**

Cover: first `N` valid classifications use a single user counter across two chat IDs; `noul == 0.90` does not ban; `noul == 0.901` calls `ban_everywhere`; after `CLASSIFY_FIRST_N` valid classifications no further Jev call occurs; a Jev failure does not increment `successful_analysis_count` and the next eligible message retries.

- [ ] **Step 2: Run processor tests and confirm they fail**

Run: `python -m pytest tests/unit/test_message_processor.py -q`
Expected: import/attribute failures because the processor is absent.

- [ ] **Step 3: Implement per-user serialization and orchestration**

Create an in-process lock pool keyed by `user_id`; under the lock, skip users with `spam_detected_at`, upsert the observed group, increment eligible count, and check the completed-analysis limit. Call Jev without storing the text. Only a validated probability increments `successful_analysis_count`. Compare using `probability > settings.spam_threshold`; on Jev errors, return `jevs_error`, log only error type/status, and do not moderate.

- [ ] **Step 4: Test cross-group concurrency and privacy behavior**

Run concurrent `process()` calls for the same user in different groups and assert no more than `CLASSIFY_FIRST_N` Jev calls and at most one global moderation trigger. Assert the database and captured logs do not contain the supplied message text. Run calls for distinct users concurrently and assert they do not share a lock.

- [ ] **Step 5: Run the processor tests**

Run: `python -m pytest tests/unit/test_message_processor.py -q`
Expected: PASS with fake repositories, classifier, and moderation service.

- [ ] **Step 6: Record a task checkpoint**

If Git is initialized with owner approval, commit as `feat: process users' first messages for spam`; otherwise leave the checkpoint uncommitted.

## Task 6: Connect aiogram updates and application lifecycle

**Files:**
- Create: `src/telegram_spam_bot/handlers/__init__.py`
- Create: `src/telegram_spam_bot/handlers/membership.py`
- Create: `src/telegram_spam_bot/handlers/messages.py`
- Create: `src/telegram_spam_bot/main.py`
- Test: `tests/unit/test_handlers.py`

**Interfaces:**
- `register_membership_handlers(router, groups)` handles `my_chat_member` and persists membership status.
- `register_message_handlers(router, bot, processor)` handles only group/supergroup `message` updates.
- `async def main() -> None` loads dotenv, validates settings, creates SQLite/HTTP resources, builds aiogram `Bot`/`Dispatcher`, resumes pending moderation, polls, and closes all resources in `finally`.

- [ ] **Step 1: Write handler tests for eligible message filtering**

Test that text and caption messages from humans in groups/supergroups reach the processor; private chats, channels, `sender_chat`/anonymous posts, missing `from_user`, empty content, service messages, media without captions, and bot senders do not. Mock `get_chat_member`: creator/administrator must be ignored; ordinary member must reach processor; a Telegram lookup error must safely skip classification.

- [ ] **Step 2: Write membership update tests**

Feed `my_chat_member` transitions for `member`, `administrator`, `restricted(is_member=True)`, `restricted(is_member=False)`, `left`, and `kicked`; assert correct group upsert and `is_active` state.

- [ ] **Step 3: Run handler tests and confirm they fail**

Run: `python -m pytest tests/unit/test_handlers.py -q`
Expected: import/attribute failures because handlers do not exist.

- [ ] **Step 4: Implement handlers and app lifecycle**

In the message handler derive content as `message.text or message.caption`; require chat type `group` or `supergroup`, `from_user`, and non-empty content. Exclude `from_user.is_bot`; call `get_chat_member` to exclude creator/admin and skip on lookup errors. Keep payload logs out. Configure polling to receive `message` and `my_chat_member`; initialize every HTTP session and SQLite connection once and close both on shutdown.

- [ ] **Step 5: Run handler tests**

Run: `python -m pytest tests/unit/test_handlers.py -q`
Expected: PASS, including the unavailable membership-check case.

- [ ] **Step 6: Record a task checkpoint**

If Git is initialized with owner approval, commit as `feat: wire telegram updates and polling lifecycle`; otherwise leave the checkpoint uncommitted.

## Task 7: Verify the composed flow and document operation

**Files:**
- Create: `tests/integration/test_application_flow.py`
- Create: `README.md`
- Modify: `.env.example` if a setting was added during implementation.

**Interfaces:**
- Integration tests compose the real repositories, `MessageProcessor`, and `ModerationService` with a temporary SQLite file, fake Jev client, and fake Telegram bot.
- README documents the required environment and admin rights without exposing credentials.

- [ ] **Step 1: Write an end-to-end acceptance test**

Use two active groups and one inactive group. Send a normal user three eligible messages through the processor; return a non-spam value for the first two and `0.97` for the third. Assert global counts equal three, no content is in SQLite, both active groups are banned with `revoke_messages=True` and notified, the inactive group is untouched, and a fourth message does not call Jev again.

- [ ] **Step 2: Test failure-path composition**

Make Jev time out for one message and return `0.97` for the next valid attempt. Make one group's ban call fail for permissions and another group's notice send fail. Assert no ban is caused by the timeout, the timeout does not consume a successful-analysis slot, remaining groups are still attempted, and each outcome is persisted independently.

- [ ] **Step 3: Run all tests**

Run: `python -m pytest -q`
Expected: all unit and integration tests pass; no test makes a live network request.

- [ ] **Step 4: Document setup and perform static review**

README steps: create a bot with BotFather; add it as admin with ban/restrict-members rights and permission to send group notices; set required environment variables; use a persistent writable `DB_PATH`; install with `python -m pip install -e .`; run `python -m telegram_spam_bot.main`; run `python -m pytest -q`. Explain that failed Jev checks fail open, text/captions are sent to Zen, only IDs/counters/outcomes persist, and Telegram revocation does not reach older messages beyond its supported window.

- [ ] **Step 5: Perform an opt-in staging smoke test**

Only after the owner supplies the credentials through environment variables, add the bot to a test group (never production first), confirm a `my_chat_member` row, check rights, send ordinary sample messages, and verify no user is banned unless a controlled test classifier returns above the threshold. Do not put real keys or group content in logs or this plan.

- [ ] **Step 6: Final checkpoint**

Run `python -m pytest -q` once more and inspect the diff for secrets, message-text logging, unexpected database files, and accidental changes outside this file map. If Git is initialized with owner approval, commit as `test: verify telegram spam moderation flow`; otherwise leave files uncommitted.

## Execution Notes

- Do not call Telegram or Jev during unit tests; use `aioresponses` and fakes.
- `ban_chat_member` may already have taken effect if the process crashes before SQLite records its result. Recovery is best-effort and uses persisted per-group state; exactly-once delivery across Telegram and SQLite cannot be guaranteed.
- Do not assume multiple bot instances are safe with this SQLite and in-memory lock design.
- Current workspace was not a Git repository when this plan was written. Do not run `git init`, create a worktree, or commit until the owner chooses how to manage version control.

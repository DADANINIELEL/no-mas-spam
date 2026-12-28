# Telegram group spam moderation bot

This bot evaluates eligible messages in Telegram groups with OpenCode Zen's Jev
classifier. When a user's spam probability is strictly above the configured
threshold and the message is not an `anuncio_academia` advertisement, it
attempts to ban that user in every active group where the bot is present.
Academy and course advertisements above the threshold are exempt.

The bot is aimed at Spanish-language groups: its classifier prompts, static
blacklist terms, and Telegram replies are in Spanish. The Jev prompt still
instructs the model not to mark a message as spam merely for being in another
language.

## Requirements and setup

- Python 3.11 or newer.
- A Telegram bot created with [@BotFather](https://t.me/BotFather).
- An OpenCode Zen API key with access to the configured Jev model.

1. Create the bot with BotFather and keep its token private.
2. Add the bot to each group as an administrator. Grant it permission to ban or
   restrict members and to send group messages, so it can moderate users and
   report each group's outcome. The bot tracks groups from its membership
   updates and observed group messages.
3. Install [uv](https://docs.astral.sh/uv/getting-started/installation/) and sync
   the project dependencies:

   ```sh
   uv sync --extra test
   ```

4. Set the required environment variables `BOT_TOKEN` and `OPENCODE_API_KEY`.
   For local development, they can go in a `.env` file in the project root;
   `.env` is git-ignored. In deployment, use the platform's secret manager or
   environment configuration instead. Never commit real credentials.
5. Set `DB_PATH` to a writable location on persistent storage. The default is
   `./data/bot.sqlite3`; the bot creates the parent directory, but the storage
   must survive restarts. Use one running bot instance with this SQLite setup.
6. Start long polling:

   ```sh
   uv run python -m telegram_spam_bot.main
   ```

7. Run the tests:

   ```sh
   uv run --extra test pytest -q
   ```

## Deploy with Dokploy

This bot uses Telegram long polling, so it does not need an exposed HTTP port or
a GitHub Actions workflow. Dokploy can build the included `Dockerfile` and
redeploy it when GitHub notifies Dokploy of a push:

1. In Dokploy, create an **Application** from your GitHub repository and select
   the branch you want to deploy.
2. Set the build type to **Dockerfile** and the Dockerfile path to `Dockerfile`.
   Enable automatic deployments for the repository/branch so Dokploy deploys
   on each push.
3. Add `BOT_TOKEN` and `OPENCODE_API_KEY` as environment variables in the
   application settings. Add any optional settings there too; do not commit
   secrets or deploy a `.env` file.
4. Add persistent storage mounted at `/data` in the container. The image sets
   `DB_PATH=/data/bot.sqlite3`; keep this path on the persistent volume and make
   it writable by the container (the image runs as root).
5. Deploy the application. No port mapping is needed. Run a single replica with
   this SQLite setup; multiple bot instances are not supported.

After setup, pushing to the selected branch triggers a new image build and
deployment through Dokploy's GitHub integration/webhook.

### Configuration

| Variable | Required | Default / meaning |
| --- | --- | --- |
| `BOT_TOKEN` | Yes | Telegram bot token from BotFather. |
| `OPENCODE_API_KEY` | Yes | OpenCode Zen API key. |
| `JEV_ENDPOINT` | No | `https://opencode.ai/zen/v1/systemone` (must use HTTPS). |
| `JEV_MODEL` | No | `jev-1.14`. |
| `JEV_FALLBACK_MODEL` | No | Unset. Model used when `JEV_MODEL` fails transiently. |
| `JEV_MIN_INTERVAL_SECONDS` | No | `5`; minimum seconds between Jev requests. `0` disables the pacing. |
| `DB_PATH` | No | `./data/bot.sqlite3`; use persistent, writable storage. |
| `CLASSIFY_FIRST_N` | No | `3` successful analyses per user, globally across groups. Messages matching the static blacklist still reach Jev after this budget is spent. |
| `SPAM_THRESHOLD` | No | `0.90`; default ban threshold for `no_spam` and `otro`. |
| `SPAM_THRESHOLD_ESTAFA` | No | `0.50`; ban threshold applied to `spam_estafa`. |
| `SPAM_THRESHOLD_PUBLICIDAD` | No | `0.70`; ban threshold applied to `spam_publicidad`. |
| `JEV_TIMEOUT_SECONDS` | No | `30` seconds. |
| `LOG_LEVEL` | No | `INFO`. |
| `DANIEL` | No | Unset. A Telegram user ID allowed to DM the bot for on-demand classification results and to run `/check` in any group (`DANIEL` is only the variable's name; the value is a numeric Telegram user ID). |

OpenCode Zen applies a request rate limit per API key and answers with HTTP
429 once it is exceeded. The bot handles that in two ways. It paces its own
requests: `JEV_MIN_INTERVAL_SECONDS` sets the minimum delay between the start
of two Jev requests, so a burst of messages from different users is queued
instead of sent at once. When a request still fails with a rate limit, a
server error, or a network error, the client continues with the model named in
`JEV_FALLBACK_MODEL` when it is set and different from `JEV_MODEL`; a
`Retry-After` header, when the endpoint sends one, replaces the retry delay.
An invalid response is never retried with another model, and a non-transient
status such as 401 is never retried at all. The recommended cheap setup is
`JEV_MODEL=jev-1.13-free` together with `JEV_FALLBACK_MODEL=jev-1.14`, so a
rate-limited free model does not let a spam message through unmoderated.

Only non-empty text messages and captions from eligible human non-admin group
members are classified. Each message is classified with two Jev questions: a
spam probability (`is_spam`) and a category among `no_spam`, `anuncio_academia`,
`spam_estafa`, `spam_publicidad`, and `otro`. The `is_spam` question carries
explicit criteria that treat guaranteed-return testimonials, trading/investment
referrals, unsolicited recruitment, and group-migration announcements that
also invite members to join (or give a link/contact for) another group or
channel as spam, so scam and member-poaching patterns are scored higher.
Migration announcements without an invitation, link, or contact to the new
destination, and plain invite links without those signals, are not spam on
their own; migration announcements with an invitation/link/contact fall under
`spam_publicidad`. A ban is attempted only when `is_spam` is strictly above the
threshold that applies to its category (`spam_estafa` 0.50, `spam_publicidad`
0.70, otherwise `SPAM_THRESHOLD`) **and** the category is not `anuncio_academia`,
so legitimate academy and course advertisements (computer science, public-exam
prep, languages) are treated as valid. That case is reported with the
`exempt_ad` status. A Jev failure is fail-open: the message is not banned for
that failure, and the failed call does not use one of the user's successful
analysis slots. Once spam is detected, later messages do not trigger further
classification for that user.

For automatic group moderation and `/check`, the text sent to both filters
combines the message body/caption with hidden hyperlink destinations (`text_link`
entities, appended as `[Enlace: <url>]`) and inline keyboard buttons that carry
a URL (`url` or `login_url`, appended as `[Botón: <label> -> <url>]`). Callback
buttons without URLs are ignored, and URLs already present in the body are not
repeated. Messages that only carry URL buttons are also reviewable.

A static, AI-free keyword filter runs before the `CLASSIFY_FIRST_N` budget check
(`BLACKLIST_TERMS` and `matches_blacklist` in
`src/telegram_spam_bot/services/blacklist.py`). It checks **every** eligible
group message regardless of how many analyses the user has already had, using
case- and accent-insensitive whole-word/phrase matching (plus literal `t.me/+`)
and folding common Cyrillic lookalike letters into Latin (`а`→`a`, `е`→`e`,
`с`→`c`, `р`→`p`, etc.) to resist homoglyph obfuscation. Terms cover positive
spam detections: scam/investment lures, referral/opaque invites,
group-migration announcements (including `se muda` and button call-to-action
phrases like `pulsa el botón` / `botón de abajo`), and phishing/prize bait. The
Jev spam criteria likewise treat inviting members to tap an access button on a
migration/move/closure announcement as the invitation half of the pattern.
The blacklist never bans by itself: a match only lets the message bypass
`ignored_limit` so Jev still reviews it after the user's first N analyses. Such
messages are deleted and moderated only when Jev confirms them as actionable
spam under the normal per-category thresholds; clean, academy, or Jev-error
outcomes leave them unmoderated. Non-matching messages after the budget are
ignored as before. Matched words and message bodies are never logged or stored.

As an optional diagnostics aid, the user ID in `DANIEL` can send private
messages to the bot and receive a `Spam` verdict (`sí`/`no`), the category, the
Jev probability, and the configured threshold. The `Spam` verdict reflects the
full ban policy: it is `sí` only when the probability is strictly above the
threshold and the category is not `anuncio_academia`. That private path is
read-only: it does not change counters, persist anything about the message, or
attempt bans. Other private chats are ignored, and the feature is inactive when
`DANIEL` is unset or empty.

## The `/check` command

Group administrators, the group owner, and the user ID in `DANIEL` can review
one specific message on demand by replying to it with `/check` inside a group
or supergroup. The command has no effect outside a group. Anyone else running
it in a group gets `No tienes permiso para usar /check en este grupo.`

The reviewed message goes through the same pipeline as any other new group
message, so the outcome is the one the bot would have reached on its own:

- The user's global `CLASSIFY_FIRST_N` budget is respected unless the message
  matches the static blacklist. When the user already has that many successful
  analyses and the message does not match the blacklist, the reply says that
  the user already has several messages and the message is not classified.
- The threshold that applies to the Jev category of the message decides whether
  it is spam, and `anuncio_academia` messages stay exempt.
- A spam message is deleted from that group and the user is banned in every
  active group where the bot is present, with the same per-group notice as the
  automatic path. If the user was already marked as spam earlier, the bot does
  not ban again: it only tries to delete the message.

The reply reports the `Spam` verdict, the category, the Jev probability, and
the threshold that was applied:

```
Spam: sí
Categoría: spam_estafa
Probabilidad: 0.9700
Umbral: 0.50
Mensaje borrado y veto aplicado en los grupos activos.
```

When there is no verdict report, the reply explains why: `Responde a un mensaje
con /check para revisarlo.` (`/check` is not a reply), `No se pueden revisar
mensajes de bots.` (target author is a bot), `El mensaje no tiene texto para
revisar.` (nothing to analyze), `El usuario ya tiene varios mensajes
analizados; no se comprueba.` (budget spent without a blacklist match), or `No
se pudo clasificar el mensaje (error técnico).` (Jev failure). For a user
already marked as spam, the note is instead `El usuario ya estaba marcado como
spam. Mensaje borrado.` or `El usuario ya estaba marcado como spam. No se pudo
borrar el mensaje.`, and for an exempt academy advertisement the verdict line
is `no (exento: anuncio_academia)`.

Text that is not `/check` is still classified as usual, and the message that
carries the command is never classified as user content.

## Privacy and moderation behavior

The text or caption being classified is sent to the configured Jev endpoint,
along with any hidden `text_link` URLs and inline button labels/URLs extracted
from that message (for group and `/check` paths). It is sent without Telegram
user IDs, group IDs, or group names. Review the current OpenCode Zen and
provider privacy/retention terms before enabling the bot in a group, and
inform group members that message content is processed by an external service.

The bot does not persist or log message bodies, captions, button labels/URLs,
or authorization secrets. SQLite stores operational metadata needed for moderation: Telegram
user/group IDs, group registration metadata, global message/analysis counters,
the numeric spam probability, the normalized spam category, and per-group
ban/notice outcomes and safe error codes. Keep the database and its backups
access-controlled. Logs contain
analysis outcomes, the normalized category, Telegram chat/user IDs, HTTP status
codes, and technical error categories — never message bodies, captions, or
response content.

At startup the bot probes Jev once with a fixed, non-user text and logs whether
the connection and credentials work. Each Jev call also logs its HTTP status or
connection error and the model that served it, including when the fallback
model takes over, so connectivity and rate limiting can be verified from the
logs at any time.

Telegram polling is resilient to transient network failures. aiogram already
retries its own `getUpdates` loop, but the first `getMe` call made when polling
starts lets a connection error escape. Instead of letting the process die, the
bot retries polling with a backoff that doubles from 1 second up to 30 and
resets after a session that ran for at least 30 seconds.

When a probability is strictly above the threshold and the category is not
`anuncio_academia`, the bot deletes the message that triggered the detection
and attempts
`banChatMember(chat_id, user_id, revoke_messages=True)` for every active group
and sends a separate outcome notice in each group where sending is permitted.
Deleting the triggering message requires the "Delete messages" administrator
right; if the deletion fails for lack of that right, the bot posts a warning
in the group asking administrators to grant it.
`revoke_messages=True` only revokes the removed user's access to
messages sent before the ban and never removes the spam for the rest of the
group. Ban and notice results are recorded independently; Telegram calls and
SQLite cannot provide exactly-once delivery if the process stops mid-operation.

## License

Copyright (C) 2026 Daniel Altea Carmona.

This program is free software: you can redistribute it and/or modify it under
the terms of the GNU Affero General Public License as published by the Free
Software Foundation, either version 3 of the License, or (at your option) any
later version.

This program is distributed in the hope that it will be useful, but WITHOUT
ANY WARRANTY; without even the implied warranty of MERCHANTABILITY or FITNESS
FOR A PARTICULAR PURPOSE. See the GNU Affero General Public License for more
details.

You should have received a copy of the license along with this program; it is
in [LICENSE](LICENSE). If not, see <https://www.gnu.org/licenses/>.

Because the bot is operated as a network service, section 13 of the license
applies: if you run a modified version, you must offer its users access to the
corresponding source of your version.

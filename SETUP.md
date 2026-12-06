# Setup

This is the credential and deployment guide. The bot stays in dry-run mode until
you finish it. Nothing in this repository is deployed or live.

## 1. Local prerequisites

- Python 3.12
- FFmpeg and ffprobe on PATH (`ffmpeg -version`)
- A bold font; on Windows `C:/Windows/Fonts/arialbd.ttf` is picked up
  automatically, in Docker the image sets `FONT_PATH` for you

```bash
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements-dev.txt
copy .env.example .env
python -m app.cli selftest
python -m app.cli smoke-render
```

If those two commands pass, the local render path works. `doctor` will still
complain about missing credentials until you add them.

## 2. Supabase

1. Create a project at supabase.com.
2. Open SQL Editor, paste `supabase/schema.sql`, run it once.
3. Copy Project URL into `SUPABASE_URL`.
4. Copy the service-role key into `SUPABASE_SERVICE_ROLE_KEY`. This key bypasses
   RLS, so keep it server side only. The anon key will not work.
5. Run `python -m app.cli validate-db`. Every table and RPC must show OK.

The schema creates the `affiliate-videos` storage bucket as public. Instagram
fetches the Reel from a public URL, so this is required. The bucket only holds
rendered MP4s.

## 3. Product feed

Set one of:

- `PRODUCT_FEED_URL` with an https endpoint that returns JSON or CSV
- `PRODUCT_FEED_FILE` with a local path

Use `PRODUCT_FEED_BEARER_TOKEN` if the endpoint needs a bearer token. The feed
contract is in `docs/FEED.md`. Required per product: `external_id`, `title`,
`url`, `affiliate_url`, at least one `image_url`, and `price`.

Rows without a valid affiliate URL are rejected, not repaired. Never let a feed
contain invented links.

## 4. YouTube

1. In Google Cloud Console create a project and enable the YouTube Data API v3.
2. Configure the OAuth consent screen (External, test users if unverified).
3. Create OAuth client credentials of type Desktop app.
4. Generate a refresh token with the `youtube.upload` and `youtube.readonly`
   scopes. The quickest path is the Google OAuth playground: authorize those two
   scopes, exchange the code, and keep the refresh token.
5. Set `YOUTUBE_CLIENT_ID`, `YOUTUBE_CLIENT_SECRET`, `YOUTUBE_REFRESH_TOKEN`.

Quota: an upload costs about 1600 units. The default daily quota of 10,000 units
covers roughly six uploads, so three slots fit with room for the reconciliation
reads.

## 5. Instagram

1. Convert the Instagram account to a professional account and link it to a
   Facebook Page.
2. Create a Meta app, add the Instagram Graph API product.
3. Grant `instagram_basic`, `instagram_content_publish`, `pages_show_list` and
   `business_management` to get a long-lived user token.
4. Find the Instagram business user id (`GET /me/accounts`, then the
   `instagram_business_account` field).
5. Set `META_ACCESS_TOKEN`, `META_IG_USER_ID`, and `META_GRAPH_API_VERSION` to a
   version that is currently supported, for example `v23.0`. An empty or expired
   version is treated as a configuration error.

Reels publishing needs the public MP4 from Supabase Storage. The worker checks
that the URL is fetchable before creating a container.

## 6. Voiceover

1. Create an ElevenLabs account and copy the API key into
   `ELEVENLABS_API_KEY`.
2. Pick a voice (Voice Library, copy its id) into `ELEVENLABS_VOICE_ID`.
3. Add one or two backups to `ELEVENLABS_FALLBACK_VOICE_IDS`, comma separated.

Set `TTS_PROVIDER=elevenlabs` for live runs. If all voices fail, the slot skips
and the report says so. `ALLOW_SILENT_VIDEO=true` is the only way to publish
without a voiceover, and it is off by default.

## 7. Telegram

1. Message @BotFather, create a bot, copy the token.
2. Send the bot a message, then read `getUpdates` to find your chat id, or add
   the bot to a group and use the negative group id.
3. Set `TELEGRAM_BOT_TOKEN` and `TELEGRAM_CHAT_ID`.

The report arrives at `REPORT_TIME` and covers all slots, per-platform status,
any warnings, and the day's tracked views where the APIs return them.

## 8. Render

1. Push this repository to GitHub.
2. In Render choose New, Blueprint, and point it at the repo. `render.yaml`
   creates a `type: worker` service from the Dockerfile.
3. Open the service environment and fill every secret marked `sync: false`.
4. Deploy, open the logs, and look for `Scheduler started`.
5. Run a one-off shell command in the Render dashboard:
   `python -m app.cli doctor --connect`.
6. Fix everything it reports. Only then set `DRY_RUN=false` and redeploy.

The Docker image installs ffmpeg and DejaVu fonts, runs as a non-root user, and
writes renders to `/tmp/affiliate-bot`. Render restarts the worker if it exits;
job locks and the `jobs` table make that safe.

## 9. Going live safely

1. Keep `DRY_RUN=true` for one full day and read the Telegram report. It shows
   what would have been published.
2. Set `DRY_RUN=false` with `YOUTUBE_PRIVACY_STATUS=unlisted` for the first real
   run if you want a manual check.
3. Verify the links, the disclosure and the 15 second duration on the platform.
4. Switch privacy to `public`.
5. Confirm the next morning's report shows both platforms published.

## Troubleshooting

| Symptom | Likely cause |
| --- | --- |
| Slots skip with "no product feed configured" | `PRODUCT_FEED_URL` or `PRODUCT_FEED_FILE` is empty |
| Slots skip with "cooldown" | Every feed product was used in the last 30 days |
| Slots skip with "voiceover is required" | `TTS_PROVIDER=disabled` and `ALLOW_SILENT_VIDEO` is false |
| Slot skipped with "sample data cannot be published live" | The feed is the bundled sample file |
| Instagram fails with a public URL error | Supabase bucket missing, private, or not reachable |
| YouTube rejects the upload | Expired refresh token or quota exhausted |
| Report never arrives | Telegram token or chat id wrong; check the logs for `Telegram send failed` |
| Two slots run at once | Should not happen; check that `DATABASE_MODE=supabase` |

## Secrets

- Secrets belong in Render environment variables or a local `.env` that is
  gitignored.
- Logs redact known key values, bearer tokens and `access_token=` parameters.
- If a key leaks, rotate it in the provider and update Render. The bot reads the
  new value on the next deploy or restart.

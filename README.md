# Meesho affiliate bot

A background worker that picks one product per slot from an authorized affiliate
feed, renders a 15 second vertical video, publishes it to YouTube Shorts and
Instagram Reels, and sends a daily Telegram report. It runs on Render, stores
state in Supabase, and does not need your PC to stay on.

Status: the code is complete and tested locally, but nothing has been deployed
or published from this repository yet. `DRY_RUN` is on by default, so the worker
will render and record runs without posting until you configure credentials and
turn it off.

## What it does

Three slots per day, Asia/Kolkata by default:

| Slot | Default time | Output |
| --- | --- | --- |
| morning | 08:00 | one 15s video to YouTube Shorts and Instagram Reels |
| afternoon | 13:00 | same |
| evening | 19:30 | same |
| report | 21:00 | Telegram summary for the day |

Every time is an environment variable, so the schedule can move without a code
change. A slot has a catch-up window (90 minutes by default) so a slow start or
a restart still runs that slot. After the window closes, the slot is skipped and
the report says why.

Each run produces exactly one MP4: 1080x1920, 30 fps, 15.0 seconds, H.264 with
AAC audio. The same file is uploaded to both platforms.

## What it will not do

- It will not invent products, prices, ratings, reviews, discounts, demand,
  trends or affiliate links. Unknown signals stay unknown and are marked as such
  in the selection log.
- It will not post an affiliate link that is not a real https URL from an
  allowed domain.
- It will not publish the same product twice within 30 days, or twice in one
  day. The cooldown is enforced in Postgres, not in memory.
- It will not publish at all without a voiceover unless you explicitly set
  `ALLOW_SILENT_VIDEO=true`.
- It will not use browser automation or private endpoints. Only the YouTube Data
  API and the Instagram Graph API are called.
- It will not claim a post exists. Platforms are tracked separately and a crash
  is reconciled by an upload marker before any retry.

## Product feed

There is no public self-serve Meesho affiliate API that can be verified. This bot
reads a feed you are authorized to use, over HTTPS or from a local file, in JSON
or CSV. Affiliate URLs pass through untouched. See `docs/FEED.md` for the exact
schema and field aliases. Without a feed, each slot skips and the Telegram report
says the feed is missing.

The bundled `data/sample_products.json` is sample data for local dry runs. Every
row is marked as sample and is refused for live publishing.

## Quick start

```bash
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements-dev.txt
copy .env.example .env
python -m app.cli selftest
python -m app.cli smoke-render
python -m app.cli doctor
```

`selftest` proves ranking, duplicate blocking and caption compliance without any
network calls. `smoke-render` produces a real 15 second MP4 from sample data with
a synthetic audio track.

## Commands

```bash
python -m app.cli doctor                 # full preflight, exit code 1 on blockers
python -m app.cli doctor --connect       # also check the Supabase schema
python -m app.cli validate-db            # tables and RPCs only
python -m app.cli feed                   # show what the feed returns
python -m app.cli preview --slot morning # rank products, no render, no publish
python -m app.cli run-slot --slot morning
python -m app.cli report --date 2026-12-06
python -m app.cli run-scheduler          # the long-running process Render starts
```

## Deployment

1. Create a Supabase project and run `supabase/schema.sql` in the SQL editor.
2. Create the YouTube OAuth client and store a refresh token with the
   `youtube.upload` and `youtube.readonly` scopes.
3. Create a Meta app with an Instagram business account, then generate a
   long-lived token with `instagram_basic` and `instagram_content_publish`.
4. Create a `type: worker` service on Render from this repository. `render.yaml`
   declares it. Fill the secrets marked `sync: false` in the dashboard.
5. Run `doctor` on the deployed service and read the logs.
6. Only then set `DRY_RUN=false`.

`SETUP.md` walks through each step, including where to get each credential.

## Layout

```
app/
  cli.py          commands
  worker.py       scheduler loop and job locking
  pipeline.py     one slot end to end
  research.py     eligibility gates and slot scoring
  content.py      scripts, captions, claim checks
  feed.py         authorized feed ingestion
  tts.py          ElevenLabs with fallback voices
  video.py        FFmpeg renderer
  repository.py   Supabase and in-memory stores
  publish.py      per-platform orchestration
  publishers/     YouTube and Instagram adapters
  reporting.py    daily Telegram report
  validation.py   preflight checks
supabase/schema.sql  tables, indexes, RLS and atomic RPCs
data/sample_products.json  sample feed, dry run only
tests/           offline test suite
```

## Known limits

- YouTube upload quota is 1600 units per video, about six uploads a day on the
  default quota. Three slots fit; more slots will need a quota increase.
- Instagram requires a public video URL, so Supabase Storage must be reachable
  from Meta. The bucket is public by design; only rendered videos live there.
- One worker is enough. Running two is safe because job rows are locked in
  Postgres, but neither is faster for a single slot.
- Metrics for the report come from the official APIs and can be a day behind.

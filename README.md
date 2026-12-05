# Affiliate Bot

Cloud automation for demand-aware affiliate product Shorts/Reels.

## Planned daily flow
- 08:00, 13:00, 19:30 Asia/Kolkata: product research and one video per slot.
- Exactly one 15-second, 9:16 MP4 per selected product.
- The same MP4 is reused for YouTube Shorts and Instagram Reels.
- 21:00: Telegram report.

## Account-specific prerequisites
This repository is the application scaffold. Live posting requires:
1. An authorized Meesho/affiliate product feed that returns valid tracked affiliate links. Meesho public product-search/affiliate API access has not been confirmed for this account; no private endpoint scraping or fake links are used.
2. Supabase project and database schema from `supabase/schema.sql`.
3. YouTube OAuth credentials with upload permission.
4. Meta Instagram professional account and approved Graph API publishing permissions.
5. Telegram bot token/chat ID for reports.
6. Render Background Worker environment variables.

## Product feed
Set `PRODUCT_FEED_URL` to an authorized JSON feed. Each item must match the schema in `app/models.py` and include `external_id`, `title`, `url`, `affiliate_url`, `image_urls`, `price`, `available`, `demand_score`, and `trend_score`.

Demand/trend values must come from a real data source. The bot does not invent search volume or sales counts.

## Deploy
1. Create Supabase and run `supabase/schema.sql`.
2. Deploy this repository to Render as a Docker Background Worker.
3. Copy `.env.example` values into Render environment settings.
4. Keep `DRY_RUN=true` while testing.
5. Configure authorized feed and platform credentials.
6. Set `DRY_RUN=false` only after confirming a test publish.

## Local
```bash
pip install -r requirements.txt
cp .env.example .env
python -m app.main
```

Health endpoint: `GET /health`

## Guardrails
- Product duplicate cooldown and minimum quality thresholds.
- No posting if product/affiliate URL is missing.
- No unsupported claims, fake discounts, or misleading product demonstrations.
- Only official platform APIs; respect publishing permissions and rate limits.
- Affiliate disclosure is included in caption.
- FFmpeg job uses CPU and exits after rendering; no GPU is kept running.

## Status
Core scheduling, feed validation, scoring, DB logging, video render and report scaffold are included. Live publishing depends on configured provider credentials and completing the platform adapter setup. The repository cannot be fully live-connected without those account-specific secrets and feed access.

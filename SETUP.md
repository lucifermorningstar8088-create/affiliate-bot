# Setup checklist

## 1. Supabase
- Create project.
- Run `supabase/schema.sql` in SQL Editor.
- Keep the service-role key only in Render secrets. Never put it in GitHub frontend code.
- Confirm Storage bucket `affiliate-videos` exists and is public. Meta needs a publicly accessible video URL during Reel processing.

## 2. Product and affiliate feed
- Use an approved Meesho/affiliate catalog or feed integration.
- Set `PRODUCT_FEED_URL` and optional bearer token.
- Feed must include real demand/trend fields from a permitted source, and an affiliate URL created by the official affiliate platform.
- The bot rejects products without enough rating/review/demand information.

## 3. YouTube
- Create a Google Cloud project and enable YouTube Data API v3.
- Configure OAuth consent and an OAuth client.
- Authorize the target channel with YouTube upload scope and obtain a refresh token.
- Set `YOUTUBE_CLIENT_ID`, `YOUTUBE_CLIENT_SECRET`, `YOUTUBE_REFRESH_TOKEN`.
- Check channel eligibility and YouTube API quota before live mode.

## 4. Instagram
- Use an Instagram professional account connected to a Facebook Page.
- Create/authorize a Meta app with the required Instagram content publishing permissions.
- Obtain a valid long-lived access token and Instagram user ID.
- Set `META_ACCESS_TOKEN`, `META_IG_USER_ID`, and a currently supported `META_GRAPH_API_VERSION`.
- Verify the account can publish Reels through the Graph API.

## 5. Voice and video
- Set `TTS_PROVIDER=elevenlabs`, API key and voice ID.
- Use a voice and music track you have rights to use.
- Keep the generated output at exactly 15 seconds and 1080x1920.
- The current base renderer uses product image, title, CTA and ElevenLabs narration. Add licensed background music only if a rights-cleared track is configured.

## 6. Telegram
- Create a bot through Telegram's official BotFather.
- Add it to the destination chat/channel and grant posting permission.
- Set `TELEGRAM_BOT_TOKEN` and `TELEGRAM_CHAT_ID`.

## 7. Render
- Create a Background Worker from this repo.
- Docker runtime uses `Dockerfile`.
- Add all secrets from `.env.example` to Render environment variables.
- Start with `DRY_RUN=true`; review logs and test rendered video.
- Change to `DRY_RUN=false` only after all integrations are confirmed.

## 8. First live test
1. Use one product with a valid feed image and approved affiliate URL.
2. Run a single slot manually through logs or a one-time test environment.
3. Confirm video, voice, affiliate disclosure, link, and both platform posts.
4. Verify links and analytics from each platform.
5. Then allow the three daily scheduled runs.

Do not share OAuth refresh tokens, Meta tokens, Supabase service-role keys, or Telegram bot tokens in chat or commit them to Git.

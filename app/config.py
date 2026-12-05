from pydantic_settings import BaseSettings, SettingsConfigDict

class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")
    app_env: str = "development"
    port: int = 10000
    timezone: str = "Asia/Kolkata"
    dry_run: bool = True
    supabase_url: str = ""
    supabase_service_role_key: str = ""
    product_feed_url: str = ""
    product_feed_bearer_token: str = ""
    affiliate_disclosure: str = "Affiliate link: I may earn a commission at no extra cost to you."
    morning_time: str = "08:00"
    noon_time: str = "13:00"
    evening_time: str = "19:30"
    report_time: str = "21:00"
    ffmpeg_bin: str = "ffmpeg"
    video_output_dir: str = "/tmp/affiliate-bot"
    video_width: int = 1080
    video_height: int = 1920
    video_fps: int = 30
    video_duration_seconds: int = 15
    tts_provider: str = "disabled"
    elevenlabs_api_key: str = ""
    elevenlabs_voice_id: str = ""
    telegram_bot_token: str = ""
    telegram_chat_id: str = ""
    youtube_client_id: str = ""
    youtube_client_secret: str = ""
    youtube_refresh_token: str = ""
    meta_access_token: str = ""
    meta_ig_user_id: str = ""
    meta_graph_api_version: str = "vXX.X"
    video_storage_bucket: str = "affiliate-videos"
    min_product_score: float = 55
    min_rating: float = 3.8
    min_reviews: int = 20
    product_cooldown_days: int = 30

settings = Settings()

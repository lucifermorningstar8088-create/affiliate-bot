import httpx
from app.config import settings

async def send_report(text: str):
    if not settings.telegram_bot_token or not settings.telegram_chat_id:
        return {"status": "skipped", "reason": "Telegram credentials missing"}
    url = f"https://api.telegram.org/bot{settings.telegram_bot_token}/sendMessage"
    async with httpx.AsyncClient(timeout=20) as client:
        r = await client.post(url, json={"chat_id": settings.telegram_chat_id, "text": text})
        r.raise_for_status()
        return r.json()

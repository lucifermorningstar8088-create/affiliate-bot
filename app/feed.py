import httpx
from app.config import settings
from app.models import Product

async def fetch_products() -> list[Product]:
    if not settings.product_feed_url:
        raise RuntimeError("PRODUCT_FEED_URL is not configured. Add an authorized catalog/affiliate feed.")
    headers = {}
    if settings.product_feed_bearer_token:
        headers["Authorization"] = f"Bearer {settings.product_feed_bearer_token}"
    async with httpx.AsyncClient(timeout=30) as client:
        response = await client.get(settings.product_feed_url, headers=headers)
        response.raise_for_status()
        payload = response.json()
    if not isinstance(payload, list):
        raise ValueError("Product feed must return a JSON array.")
    products = []
    for item in payload:
        try:
            products.append(Product.model_validate(item))
        except Exception:
            # Bad feed rows are skipped, not published.
            continue
    return products

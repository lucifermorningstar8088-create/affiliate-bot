from app.models import Product

def make_script(product: Product, slot: str) -> str:
    title = product.title.strip()
    # Short, fact-grounded copy. Avoid claims not present in product data.
    return f"Daily life mein kaam aane wala {title}. Iske product details aur current price check karo. Link description mein hai."

def make_caption(product: Product, disclosure: str) -> str:
    return f"{product.title}\nProduct details and current price: {product.affiliate_url}\n{disclosure}\n\n#productfinds #shopping #shorts #reels"

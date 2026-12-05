from app.models import Product

def make_script(product: Product, slot: str) -> str:
    title = product.title.strip()
    detail = " ".join((product.description or "").split())[:110].rstrip()
    hooks = {
        "morning": "Subah ki routine ke liye ek useful product find.",
        "noon": "Lunch break mein dekho, ye product tumhare kaam aa sakta hai.",
        "evening": "Shaam ki shopping discovery, ek practical everyday product.",
    }
    hook = hooks.get(slot, "Ek useful product discovery.")
    detail_line = f" Iski khaas baat: {detail}." if detail else ""
    return f"{hook} {title}.{detail_line} Current price aur product details ke liye link caption mein hai."

def make_caption(product: Product, disclosure: str) -> str:
    return f"{product.title}\nCurrent price and product details: {product.affiliate_url}\n{disclosure}\n\n#productfinds #shopping #shorts #reels"

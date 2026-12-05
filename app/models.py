from pydantic import BaseModel, Field, HttpUrl
from typing import Optional

class Product(BaseModel):
    external_id: str
    title: str
    url: HttpUrl
    affiliate_url: HttpUrl
    image_urls: list[HttpUrl] = Field(min_length=1)
    price: float = Field(gt=0)
    currency: str = "INR"
    rating: Optional[float] = None
    review_count: int = 0
    category: str = "general"
    available: bool = True
    demand_score: float = 0.0
    trend_score: float = 0.0
    description: str = ""

class CandidateScore(BaseModel):
    product: Product
    score: float
    time_slot: str
    reasons: list[str] = []

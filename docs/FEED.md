# Feed contract

The bot reads products from a feed you are authorized to use. It accepts JSON or
CSV over HTTPS (`PRODUCT_FEED_URL`) or from a local file (`PRODUCT_FEED_FILE`).
Format detection is automatic; set `PRODUCT_FEED_FORMAT=json|csv` to force it.

The feed is the only source of product facts. If a field is missing, the bot
records it as unknown. It never guesses a price, rating, review count, discount,
demand score or affiliate link.

## JSON

Either a top-level list, or an object with a `products` or `items` list.

```json
{
  "products": [
    {
      "external_id": "sku-123",
      "title": "Stainless Steel Water Bottle 1 Litre",
      "url": "https://www.meesho.com/bottle/p/sku-123",
      "affiliate_url": "https://www.meesho.com/bottle/p/sku-123?utm_source=affiliate&aff_id=42",
      "image_urls": [
        "https://cdn.example.com/sku-123-1.jpg",
        "https://cdn.example.com/sku-123-2.jpg"
      ],
      "price": 349,
      "currency": "INR",
      "rating": 4.2,
      "review_count": 1250,
      "category": "home-kitchen",
      "tags": ["bottle", "hydration", "kitchen"],
      "description": "Insulated steel bottle with a leak proof lid.",
      "available": true,
      "demand_score": null,
      "trend_score": null,
      "competition_score": null,
      "commission_rate": null,
      "signal_sources": {},
      "source": "authorized_feed"
    }
  ]
}
```

## CSV

Header row required. Comma separated. Quote fields that contain commas.

```csv
external_id,title,url,affiliate_url,image_urls,price,currency,rating,review_count,category,tags
sku-123,Steel Water Bottle,https://www.meesho.com/p/sku-123,https://www.meesho.com/p/sku-123?aff=42,https://cdn.example.com/1.jpg,349,INR,4.2,1250,home-kitchen,bottle|hydration
```

For CSV, separate multiple images and tags with `|`.

## Required fields

| Field | Rules |
| --- | --- |
| `external_id` | Stable product id. Used for the 30 day cooldown. |
| `title` | 3 to 500 characters. Shown in the video and caption. |
| `url` | Product page, https. |
| `affiliate_url` | Your tracking link, https, on an allowed domain. |
| `image_urls` | At least one https image. Three are used when available. |
| `price` | Number above zero. Displayed in the video, so it must be current. |

## Optional fields

`currency`, `rating`, `review_count`, `category`, `tags`, `description`,
`available`, `demand_score`, `trend_score`, `competition_score`,
`commission_rate`, `signal_sources`, `observed_at`, `source`, `is_sample`.

Scores accept either 0 to 1 or 0 to 100; values above 1 are divided by 100.

## Field aliases

The parser also accepts common alternative names:

- id: `id`, `product_id`, `sku`, `catalog_id`
- title: `name`, `product_name`, `product_title`
- url: `product_url`, `product_link`, `web_url`
- affiliate_url: `affiliate_link`, `tracked_url`, `tracking_url`
- image_urls: `images`, `image_url`, `image`, `image_links`
- price: `selling_price`, `offer_price`, `sale_price`
- rating: `average_rating`, `avg_rating`
- review_count: `reviews`, `rating_count`, `review_total`
- category: `category_name`, `primary_category`
- tags: `labels`, `use_cases`, `keywords`
- description: `short_description`, `summary`
- available: `in_stock`, `is_available`
- demand_score: `demand`, `popularity_score`, `popularity`
- trend_score: `trend`, `momentum`, `trend_momentum`
- competition_score: `competition`, `saturation`, `content_saturation`
- commission_rate: `commission`, `affiliate_commission`

## Rejection rules

A row is rejected, and logged with a reason, when:

- a required field is missing or empty
- `url` or `affiliate_url` is not an absolute https URL
- `affiliate_url` contains a placeholder marker such as `your-affiliate` or
  `example.com`
- no image URL is present
- `price` is not a positive number

Rejected rows never reach selection. The count and first few reasons appear in
the feed log and in `python -m app.cli feed`.

## Sample data

`data/sample_products.json` is for local dry runs. Rows loaded from a sample
source are marked `is_sample=true` and cannot be published when `DRY_RUN=false`.
Use it to test rendering and selection, never to go live.

## Signals

`demand_score`, `trend_score` and `competition_score` are optional. When you
supply them, also fill `signal_sources` with where each number came from, for
example:

```json
"signal_sources": {"demand": "affiliate dashboard 7 day clicks", "trend": "feed rank change"}
```

Without a source the number is treated as unverified. With
`REQUIRE_VERIFIED_SIGNALS=true`, products missing either score are rejected.

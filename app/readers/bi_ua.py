from __future__ import annotations

import html as ihtml
import json
import re
from typing import Any, Optional, Tuple

import httpx

SITE = "bi.ua"

_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/120.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "uk-UA,uk;q=0.9,en-US;q=0.8,en;q=0.7",
}


def _uah_to_float(s: str) -> Optional[float]:
    if not s:
        return None
    s = ihtml.unescape(s).replace("\u00a0", " ").strip()
    s = re.sub(r"[^\d\s,\.]", "", s).strip()
    if not s:
        return None
    if re.fullmatch(r"[\d\s]+", s):
        return float(int(s.replace(" ", "")))
    s = s.replace(" ", "").replace(",", ".")
    try:
        return float(s)
    except ValueError:
        return None


def _walk(obj: Any):
    if isinstance(obj, dict):
        yield obj
        for v in obj.values():
            yield from _walk(v)
    elif isinstance(obj, list):
        for x in obj:
            yield from _walk(x)


def _strip_tags_to_text(html: str) -> str:
    text = re.sub(r"<script\b[^>]*>.*?</script>", " ", html, flags=re.IGNORECASE | re.DOTALL)
    text = re.sub(r"<style\b[^>]*>.*?</style>", " ", text, flags=re.IGNORECASE | re.DOTALL)
    text = re.sub(r"<[^>]+>", " ", text)
    text = ihtml.unescape(text).replace("\u00a0", " ")
    return re.sub(r"\s+", " ", text).strip()


def _price_from_jsonld(html: str) -> Optional[float]:
    scripts = re.findall(
        r'<script[^>]+type=["\']application/ld\+json["\'][^>]*>(.*?)</script>',
        html,
        flags=re.IGNORECASE | re.DOTALL,
    )

    for raw in scripts:
        raw = ihtml.unescape(raw).strip()
        if not raw:
            continue
        try:
            data = json.loads(raw)
        except Exception:
            continue

        for d in _walk(data):
            typ = d.get("@type")
            is_product = (
                (isinstance(typ, str) and typ.lower() == "product")
                or (
                    isinstance(typ, list)
                    and any(isinstance(t, str) and t.lower() == "product" for t in typ)
                )
            )
            if not is_product:
                continue

            offers = d.get("offers")
            if isinstance(offers, list):
                offers = next((o for o in offers if isinstance(o, dict)), None)
            if not isinstance(offers, dict):
                continue

            price_val = offers.get("price")
            if isinstance(price_val, (int, float)):
                return float(price_val)
            if isinstance(price_val, str):
                n = _uah_to_float(price_val)
                if n is not None:
                    return n

    return None


def _price_from_fallback(html: str) -> Optional[float]:
    h = ihtml.unescape(html).replace("\u00a0", " ")
    meta_patterns = [
        r'property=["\']product:price:amount["\'][^>]*content=["\']([\d\.,\s]+)["\']',
        r'property=["\']og:price:amount["\'][^>]*content=["\']([\d\.,\s]+)["\']',
        r'itemprop=["\']price["\'][^>]*content=["\']([\d\.,\s]+)["\']',
    ]
    for pattern in meta_patterns:
        m = re.search(pattern, h, flags=re.IGNORECASE)
        if m:
            n = _uah_to_float(m.group(1))
            if n is not None:
                return n

    matches = re.findall(r"(\d[\d\s]{0,20})\s*(?:₴|грн\.?|uah)", h, flags=re.IGNORECASE)
    if matches:
        n = _uah_to_float(matches[-1])
        if n is not None:
            return n

    m = re.search(r'"price"\s*:\s*"?([\d\.,\s]+)"?', h, flags=re.IGNORECASE)
    if m:
        n = _uah_to_float(m.group(1))
        if n is not None:
            return n

    return None



def _expected_sku_from_url(url: str) -> Optional[str]:
    # bi.ua product URLs typically end with "-<SKU>.html" where SKU is 5 digits for LEGO.
    m = re.search(r"-([0-9]{4,6})\.html", url)
    return m.group(1) if m else None


def _availability_from_jsonld(html: str, expected_sku: Optional[str] = None) -> Optional[bool]:
    """Availability from schema.org JSON-LD, scoped to the current product when possible.

    bi.ua can embed multiple Product JSON-LD blocks (recommendations/variants).
    If expected_sku is provided, we only consider Product blocks matching it (sku/mpn/gtin/name).
    Returns:
      - True  if any matching offer is InStock/Available
      - False if matching offers are present but all indicate OutOfStock/PreOrder-like
      - None  if no matching product/offers were found
    """
    scripts = re.findall(
        r'<script[^>]+type=["\']application/ld\+json["\'][^>]*>(.*?)</script>',
        html,
        flags=re.IGNORECASE | re.DOTALL,
    )

    statuses: list[bool] = []

    def _matches_expected(prod: dict) -> bool:
        if not expected_sku:
            return True
        exp = str(expected_sku)
        for k in ("sku", "mpn", "gtin", "gtin13", "productID", "productId"):
            v = prod.get(k)
            if isinstance(v, (int, float)):
                v = str(int(v))
            if isinstance(v, str) and exp in v:
                return True
        name = prod.get("name")
        if isinstance(name, str) and exp in name:
            return True
        return False

    for raw in scripts:
        raw = ihtml.unescape(raw).strip()
        if not raw:
            continue
        try:
            data = json.loads(raw)
        except Exception:
            continue

        for d in _walk(data):
            if not isinstance(d, dict):
                continue
            typ = d.get("@type")
            is_product = (
                (isinstance(typ, str) and typ.lower() == "product")
                or (
                    isinstance(typ, list)
                    and any(isinstance(t, str) and t.lower() == "product" for t in typ)
                )
            )
            if not is_product:
                continue
            if not _matches_expected(d):
                continue

            offers = d.get("offers")
            if isinstance(offers, list):
                # Sometimes they provide multiple offers (pickup/delivery), take all.
                offer_list = [o for o in offers if isinstance(o, dict)]
            elif isinstance(offers, dict):
                offer_list = [offers]
            else:
                offer_list = []

            for offer in offer_list:
                availability = offer.get("availability")
                if isinstance(availability, dict):
                    availability = availability.get("@id") or availability.get("url")
                if not isinstance(availability, str):
                    continue

                a = availability.lower()

                # Treat pre-order as NOT in stock (user requirement).
                if "preorder" in a or "pre_order" in a or "presale" in a:
                    statuses.append(False)
                    continue

                if "outofstock" in a or a.strip() in {"outofstock", "out_of_stock"}:
                    statuses.append(False)
                    continue
                if "instock" in a or a.strip() in {"instock", "in_stock", "available"}:
                    statuses.append(True)
                    continue

    if True in statuses:
        return True
    if statuses:  # we saw matching offers, but none were InStock
        return False
    return None


def _availability_from_html(html: str, expected_sku: Optional[str] = None) -> Optional[bool]:
    """HTML availability with bias against false 'in stock' from templates/headers."""
    raw = ihtml.unescape(html).replace("\u00a0", " ").lower()

    # Focus on the buy/price area to avoid header/footer template noise.
    anchors = []
    if expected_sku and expected_sku in raw:
        anchors.append(raw.find(expected_sku))
    for needle in ("код товару", "ціна", "price"):
        i = raw.find(needle)
        if i != -1:
            anchors.append(i)
    anchor = min(anchors) if anchors else -1
    snippet = raw[max(0, anchor - 2500): anchor + 3500] if anchor != -1 else raw[:12000]

    in_btn = [
        r"додати\s+в\s+кошик",
        r"в\s+кошик",
        r">\s*купити\s*<",
        r">\s*придбати\s*<",
        r"add\s+to\s+cart",
        r"buy\s+now",
    ]
    out_btn = [
        r"повідомити\s+про\s+наявн",
        r"notify\s+me",
        r"нема[є]?\s+в\s+наявност",
        r"товар\s+відсутн",
        r"нет\s+в\s+наличии",
        r"out\s+of\s+stock",
        r"передзамов",
        r"pre[-\s]?order",
    ]

    in_found = any(re.search(p, snippet, flags=re.IGNORECASE) for p in in_btn)
    out_found = any(re.search(p, snippet, flags=re.IGNORECASE) for p in out_btn)

    # If both appear, check whether the buy/add-to-cart control is disabled.
    if in_found and out_found:
        # Typical disabled patterns on buttons/inputs
        disabled_patterns = [
            r"<button[^>]*disabled",
            r"class=[\"\\'][^\"\\']*(disabled|is-disabled|btn-disabled)[^\"\\']*[\"\\']",
            r"aria-disabled\s*=\s*[\"\']true[\"\']",
        ]
        disabled = any(re.search(p, snippet, flags=re.IGNORECASE) for p in disabled_patterns)
        if disabled:
            return False
        # Otherwise prefer out-of-stock signal in the purchase area
        return False

    if out_found:
        return False
    if in_found:
        return True

    # Secondary: look for explicit boolean flags (more trustworthy than plain text).
    out_json = [
        r'"is_available"\s*:\s*false',
        r'"isavailable"\s*:\s*false',
        r'"available"\s*:\s*false',
        r'"in_stock"\s*:\s*false',
        r'"instock"\s*:\s*false',
        r'data-availability\s*=\s*"0"',
        r'data-available\s*=\s*"false"',
    ]
    in_json = [
        r'"is_available"\s*:\s*true',
        r'"isavailable"\s*:\s*true',
        r'"available"\s*:\s*true',
        r'"in_stock"\s*:\s*true',
        r'"instock"\s*:\s*true',
        r'data-availability\s*=\s*"1"',
        r'data-available\s*=\s*"true"',
    ]
    if any(re.search(p, snippet, flags=re.IGNORECASE) for p in out_json):
        return False
    if any(re.search(p, snippet, flags=re.IGNORECASE) for p in in_json):
        return True

    return None


def get_price(url: str, client: httpx.Client) -> float:
    r = client.get(url, headers=_HEADERS, follow_redirects=True, timeout=25.0)
    r.raise_for_status()
    html = r.text

    price = _price_from_jsonld(html)
    if price is None:
        price = _price_from_fallback(html)
    if price is None:
        raise ValueError("Could not extract price from bi.ua page (layout may have changed).")

    return float(price)


def get_status(url: str, client: httpx.Client) -> Tuple[Optional[float], Optional[bool]]:
    r = client.get(url, headers=_HEADERS, follow_redirects=True, timeout=25.0)
    r.raise_for_status()
    html = r.text

    expected_sku = _expected_sku_from_url(url)
    availability = _availability_from_jsonld(html, expected_sku=expected_sku)
    if availability is None:
        availability = _availability_from_html(html, expected_sku=expected_sku)

    price = _price_from_jsonld(html)
    if price is None:
        price = _price_from_fallback(html)

    return price, availability

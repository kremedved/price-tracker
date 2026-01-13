from __future__ import annotations

import html
import json
import re
from typing import Optional, Tuple, Dict, Any

import httpx

SITE = "bi.ua"

_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/120.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "uk-UA,uk;q=0.9,en-US;q=0.8,en;q=0.7",
}


def _clean_price_str(s: str) -> Optional[float]:
    """Converts price string (e.g., '6 999 грн') to float."""
    if not s:
        return None
    # Remove non-numeric characters except dots/commas
    clean = re.sub(r"[^\d.,]", "", s.replace("\xa0", "").replace(" ", ""))
    if not clean:
        return None
    try:
        return float(clean.replace(",", "."))
    except ValueError:
        return None


def _extract_json_ld(html_content: str) -> Optional[Dict[str, Any]]:
    """Finds and returns the Product JSON-LD dictionary."""
    # Find all script tags with ld+json type
    scripts = re.findall(
        r'<script[^>]+type=["\']application/ld\+json["\'][^>]*>(.*?)</script>',
        html_content,
        flags=re.IGNORECASE | re.DOTALL,
    )

    for script in scripts:
        try:
            data = json.loads(script)
            # Handle list of schemas or single schema
            if isinstance(data, list):
                for item in data:
                    if _is_product_schema(item):
                        return item
            elif isinstance(data, dict):
                if _is_product_schema(data):
                    return data
                # specific bi.ua case: sometimes wrapped in a graph
                if "@graph" in data:
                    for item in data["@graph"]:
                        if _is_product_schema(item):
                            return item
        except json.JSONDecodeError:
            continue
    return None


def _is_product_schema(data: Dict[str, Any]) -> bool:
    """Checks if a JSON dict is a Product schema."""
    dtype = data.get("@type")
    if isinstance(dtype, str):
        return dtype.lower() == "product"
    if isinstance(dtype, list):
        return any(t.lower() == "product" for t in dtype if isinstance(t, str))
    return False


def _get_data_from_html_fallback(html_content: str) -> Tuple[Optional[float], Optional[bool]]:
    """Regex fallback if JSON-LD fails."""
    
    # 1. Fallback Price: look for standard bi.ua price classes
    price = None
    # Matches: <p class="goods-info__price-current"> 6 999 <span>
    price_match = re.search(
        r'class=["\'][^"\']*(?:price-current|cost__current)[^"\']*["\'][^>]*>([\d\s]+)', 
        html_content, 
        re.IGNORECASE
    )
    if price_match:
        price = _clean_price_str(price_match.group(1))

    # 2. Fallback Availability
    # Default to None (unknown)
    is_available = None
    
    html_lower = html_content.lower()

    # Strong signals for OUT OF STOCK
    out_signals = [
        r"немає в наявності",
        r"повідомити про наявність", # Notify button usually implies out of stock
        r"товар закінчився",
        r'class="[^"]*is-unavailable',
    ]
    
    # Strong signals for IN STOCK
    in_signals = [
        r"є в наявності",
        r"купити",          # "Buy" button usually implies in stock
        r"додати в кошик",  # "Add to cart"
    ]

    if any(re.search(p, html_lower) for p in out_signals):
        is_available = False
    elif any(re.search(p, html_lower) for p in in_signals):
        is_available = True

    return price, is_available


def get_price(url: str, client: httpx.Client) -> float:
    price, _ = get_status(url, client)
    if price is None:
        raise ValueError(f"Could not extract price from {SITE}")
    return price


def get_status(url: str, client: httpx.Client) -> Tuple[Optional[float], Optional[bool]]:
    r = client.get(url, headers=_HEADERS, follow_redirects=True, timeout=25.0)
    r.raise_for_status()
    html_content = r.text

    # Strategy 1: JSON-LD (Preferred)
    price = None
    available = None
    
    product_data = _extract_json_ld(html_content)
    if product_data:
        offers = product_data.get("offers")
        if isinstance(offers, dict):
            # Extract Price
            price_val = offers.get("price")
            if price_val:
                price = float(price_val)
            
            # Extract Availability
            avail_val = offers.get("availability", "")
            if "InStock" in avail_val:
                available = True
            elif "OutOfStock" in avail_val or "PreOrder" in avail_val:
                available = False

    # Strategy 2: HTML Fallback (if JSON missed something)
    fb_price, fb_avail = _get_data_from_html_fallback(html_content)
    
    if price is None:
        price = fb_price
    if available is None:
        available = fb_avail

    return price, available
from __future__ import annotations

import html
import json
import re
from typing import Optional, Tuple, Dict, Any, List

import httpx

SITE = "bi.ua"

_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/120.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "uk-UA,uk;q=0.9,en-US;q=0.8,en;q=0.7",
}


def _clean_price(s: str) -> Optional[float]:
    """Parses a price string (e.g. '6 999 грн') into a float."""
    if not s:
        return None
    # Remove all non-digit/non-separator chars
    # We replace non-breaking spaces (\xa0) and regular spaces
    clean = re.sub(r"[^\d.,]", "", s.replace("\xa0", "").replace(" ", ""))
    if not clean:
        return None
    try:
        # Replace comma with dot for float conversion
        return float(clean.replace(",", "."))
    except ValueError:
        return None


def _find_product_in_jsonld(data: Any) -> Optional[Dict[str, Any]]:
    """Recursively searches for a dictionary with @type='Product'."""
    if isinstance(data, dict):
        # Check if this dict is the product
        t = data.get("@type")
        if isinstance(t, str) and t.lower() == "product":
            return data
        if isinstance(t, list) and any(str(x).lower() == "product" for x in t):
            return data
        
        # Bi.ua sometimes uses @graph
        if "@graph" in data and isinstance(data["@graph"], list):
            for item in data["@graph"]:
                res = _find_product_in_jsonld(item)
                if res:
                    return res
                    
        # Recurse into values
        for v in data.values():
            res = _find_product_in_jsonld(v)
            if res:
                return res
                
    elif isinstance(data, list):
        for item in data:
            res = _find_product_in_jsonld(item)
            if res:
                return res
    return None


def _extract_from_jsonld(html_content: str) -> Tuple[Optional[float], Optional[bool]]:
    """Extracts price and availability from JSON-LD schema."""
    scripts = re.findall(
        r'<script[^>]+type=["\']application/ld\+json["\'][^>]*>(.*?)</script>',
        html_content,
        flags=re.IGNORECASE | re.DOTALL,
    )

    for script_content in scripts:
        try:
            data = json.loads(script_content)
            product = _find_product_in_jsonld(data)
            if not product:
                continue

            # Extract offers
            offers = product.get("offers")
            if isinstance(offers, list):
                # Take the first offer if it's a list
                offers = next((o for o in offers if isinstance(o, dict)), None)
            
            if not isinstance(offers, dict):
                continue

            # PRICE
            price = None
            price_val = offers.get("price")
            if price_val is not None:
                price = _clean_price(str(price_val))

            # AVAILABILITY
            available = None
            avail_val = offers.get("availability")
            if isinstance(avail_val, str):
                avail_lower = avail_val.lower()
                if "instock" in avail_lower:
                    available = True
                elif "outofstock" in avail_lower or "preorder" in avail_lower:
                    available = False

            # If we found at least one valid data point, return it
            # (Availability might be missing in JSON but price present, or vice versa)
            if price is not None or available is not None:
                return price, available

        except (json.JSONDecodeError, TypeError, AttributeError):
            continue

    return None, None


def _extract_from_html(html_content: str) -> Tuple[Optional[float], Optional[bool]]:
    """Fallback extraction using Regex on HTML classes."""
    price = None
    available = None
    
    # Unescape HTML entities once for regex matching
    text = html.unescape(html_content)

    # --- PRICE ---
    # Look for the specific bi.ua class: goods-info__price-current
    # Pattern: class="...goods-info__price-current..." ... > 6 999 <span>
    price_pattern = r'class=["\'][^"\']*goods-info__price-current[^"\']*["\'][^>]*>([\d\s\xa0]+)'
    m = re.search(price_pattern, text, re.IGNORECASE)
    if m:
        price = _clean_price(m.group(1))
    
    # Fallback Price: Open Graph or standard meta
    if price is None:
        meta_patterns = [
            r'property=["\']product:price:amount["\'][^>]*content=["\']([\d\.,\s]+)["\']',
            r'itemprop=["\']price["\'][^>]*content=["\']([\d\.,\s]+)["\']'
        ]
        for p in meta_patterns:
            m_meta = re.search(p, text, re.IGNORECASE)
            if m_meta:
                price = _clean_price(m_meta.group(1))
                if price: break

    # --- AVAILABILITY ---
    # 1. Check for specific status classes
    # is-unavailable usually means out of stock
    if re.search(r'class=["\'][^"\']*goods-info__availability[^"\']*is-unavailable', text, re.IGNORECASE):
        available = False
    # is-available usually means in stock
    elif re.search(r'class=["\'][^"\']*goods-info__availability[^"\']*is-available', text, re.IGNORECASE):
        available = True
    
    # 2. Check for button text / signals if class check failed
    if available is None:
        lower_text = text.lower()
        
        # Out of stock signals
        out_signals = [
            r"немає в наявності",
            r"повідомити про наявність",
            r"pre-order",
            r"out of stock"
        ]
        
        # In stock signals
        in_signals = [
            r"є в наявності",
            r"додати в кошик",
            r"купити",
            r"in stock"
        ]

        if any(re.search(s, lower_text) for s in out_signals):
            available = False
        elif any(re.search(s, lower_text) for s in in_signals):
            available = True

    return price, available


def get_price(url: str, client: httpx.Client) -> float:
    price, _ = get_status(url, client)
    if price is None:
        raise ValueError("Could not extract price from bi.ua page.")
    return price


def get_status(url: str, client: httpx.Client) -> Tuple[Optional[float], Optional[bool]]:
    r = client.get(url, headers=_HEADERS, follow_redirects=True, timeout=25.0)
    r.raise_for_status()
    html_raw = r.text

    # 1. Try JSON-LD (Most reliable)
    j_price, j_avail = _extract_from_jsonld(html_raw)

    # 2. Try HTML Fallback
    h_price, h_avail = _extract_from_html(html_raw)

    # Merge results (JSON-LD takes precedence)
    final_price = j_price if j_price is not None else h_price
    final_avail = j_avail if j_avail is not None else h_avail

    return final_price, final_avail
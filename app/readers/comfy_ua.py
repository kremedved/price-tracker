from __future__ import annotations

import html as ihtml
import json
import re
from typing import Any, Optional

import httpx

SITE = "comfy.ua"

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
    """
    Convert "6 599" / "6 599 ₴" / "6599₴" to 6599.0
    """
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
                offers = next(
                    (o for o in offers if isinstance(o, dict) and o.get("price") is not None),
                    None,
                )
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
    """
    Fallback: look for common "price" occurrences with ₴.
    Take the last price-like match (often current price comes after old).
    """
    h = ihtml.unescape(html).replace("\u00a0", " ")

    # Most direct: "... 6 599 ₴ ..."
    matches = re.findall(r"(\d[\d\s]{0,20})\s*₴", h)
    if matches:
        n = _uah_to_float(matches[-1])
        if n is not None:
            return n

    # Sometimes price stored as content="6599" near "price"
    # e.g., itemprop="price" content="6599"
    m = re.search(r'itemprop=["\']price["\'][^>]*content=["\']([\d\.,\s]+)["\']', h, flags=re.IGNORECASE)
    if m:
        n = _uah_to_float(m.group(1))
        if n is not None:
            return n

    return None


def get_price(url: str, client: httpx.Client) -> float:
    r = client.get(url, headers=_HEADERS, follow_redirects=True, timeout=25.0)
    r.raise_for_status()
    html = r.text

    price = _price_from_jsonld(html)
    if price is None:
        price = _price_from_fallback(html)

    if price is None:
        raise ValueError("Could not extract price from Comfy page (layout may have changed).")

    return float(price)
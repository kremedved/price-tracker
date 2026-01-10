from __future__ import annotations

import html as ihtml
import json
import re
from typing import Any, Optional, Tuple

import httpx

SITE = "epicentrk.ua"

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


def _price_from_explicit(html: str) -> Optional[float]:
    h = ihtml.unescape(html).replace("\u00a0", " ")
    data_match = re.search(
        r'data-testid=["\']product-main-price["\'][^>]*>\s*([\d\s]+)\s*<',
        h,
        flags=re.IGNORECASE,
    )
    if data_match:
        n = _uah_to_float(data_match.group(1))
        if n is not None:
            return n

    title_match = re.search(
        r'title=["\']цена:\s*([\d\.,\s]+)\s*₴["\']', h, flags=re.IGNORECASE
    )
    if title_match:
        n = _uah_to_float(title_match.group(1))
        if n is not None:
            return n

    value_match = re.search(
        r'data-product-price-main["\'][^>]*>.*?<data[^>]*value=["\']([\d\.,]+)["\']',
        h,
        flags=re.IGNORECASE | re.DOTALL,
    )
    if value_match:
        n = _uah_to_float(value_match.group(1))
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

    m = re.search(r'"price"\s*:\s*"?([\d\.,\s]+)"?', h, flags=re.IGNORECASE)
    if m:
        n = _uah_to_float(m.group(1))
        if n is not None:
            return n

    matches = re.findall(r"(\d[\d\s]{0,20})\s*(?:₴|грн\.?|uah)", h, flags=re.IGNORECASE)
    if matches:
        n = _uah_to_float(matches[-1])
        if n is not None:
            return n

    return None


def _availability_from_jsonld(html: str) -> Optional[bool]:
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

            availability = offers.get("availability")
            if isinstance(availability, dict):
                availability = availability.get("@id") or availability.get("url")
            if not isinstance(availability, str):
                continue
            availability = availability.lower()
            if "outofstock" in availability:
                return False
            if "instock" in availability:
                return True

    return None


def _availability_from_html(html: str) -> Optional[bool]:
    raw = ihtml.unescape(html).lower()
    out_json = [
        r'"availability"\s*:\s*"(out_of_stock|not_available|unavailable)"',
        r'"availabilitystatus"\s*:\s*"(out_of_stock|not_available|unavailable)"',
        r'"status"\s*:\s*"(out_of_stock|not_available|unavailable)"',
        r'"sell_status"\s*:\s*"(out_of_stock|not_available|unavailable)"',
        r'"is_available"\s*:\s*false',
        r'"isavailable"\s*:\s*false',
        r'"available"\s*:\s*false',
        r'"in_stock"\s*:\s*false',
        r'"instock"\s*:\s*false',
        r'data-availability\s*=\s*"0"',
        r'data-available\s*=\s*"false"',
    ]
    in_json = [
        r'"availability"\s*:\s*"(in_stock|available)"',
        r'"availabilitystatus"\s*:\s*"(in_stock|available)"',
        r'"is_available"\s*:\s*true',
        r'"isavailable"\s*:\s*true',
        r'"available"\s*:\s*true',
        r'"in_stock"\s*:\s*true',
        r'"instock"\s*:\s*true',
        r'data-availability\s*=\s*"1"',
        r'data-available\s*=\s*"true"',
    ]
    out_found = any(re.search(pattern, raw, flags=re.IGNORECASE) for pattern in out_json)
    in_found = any(re.search(pattern, raw, flags=re.IGNORECASE) for pattern in in_json)
    if out_found and not in_found:
        return False
    if in_found and not out_found:
        return True
    if out_found and in_found:
        return None

    text = _strip_tags_to_text(html).lower()
    text = text[:12000]
    out_patterns = [
        r"нет\s+в\s+наличии",
        r"товар\s+недоступен\s+в\s+данном\s+регионе",
        r"out\s+of\s+stock",
    ]
    out_found = any(re.search(pattern, text, flags=re.IGNORECASE) for pattern in out_patterns)

    in_found = False
    if re.search(r"готов\s+к\s+отправке", text, flags=re.IGNORECASE):
        in_found = True
    if not in_found:
        for match in re.finditer(r"в\s+наличии", text, flags=re.IGNORECASE):
            prefix = text[max(0, match.start() - 12): match.start()]
            if re.search(r"нет", prefix, flags=re.IGNORECASE):
                continue
            in_found = True
            break
    if not in_found and re.search(r"in\s+stock", text, flags=re.IGNORECASE):
        in_found = True

    if out_found and not in_found:
        return False
    if in_found and not out_found:
        return True
    if out_found and in_found:
        return None

    return None


def get_price(url: str, client: httpx.Client) -> float:
    r = client.get(url, headers=_HEADERS, follow_redirects=True, timeout=25.0)
    r.raise_for_status()
    html = r.text

    price = _price_from_explicit(html)
    if price is None:
        price = _price_from_jsonld(html)
    if price is None:
        price = _price_from_fallback(html)
    if price is not None and price <= 0:
        price = None
    if price is None:
        raise ValueError("Could not extract price from epicentrk.ua page (layout may have changed).")

    return float(price)


def get_status(url: str, client: httpx.Client) -> Tuple[Optional[float], Optional[bool]]:
    r = client.get(url, headers=_HEADERS, follow_redirects=True, timeout=25.0)
    r.raise_for_status()
    html = r.text

    availability = _availability_from_jsonld(html)
    if availability is None:
        availability = _availability_from_html(html)

    price = _price_from_explicit(html)
    if price is None:
        price = _price_from_jsonld(html)
    if price is None:
        price = _price_from_fallback(html)
    if price is not None and price <= 0:
        price = None

    return price, availability

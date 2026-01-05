from __future__ import annotations

import html as ihtml
import json
import re
from typing import Any, Optional, Tuple

import httpx

SITE = "rozetka.com.ua"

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
    Convert strings like:
      "32 625₴"
      "32\u00a0625\u00a0₴"
      "32&nbsp;625₴"
    into 32625.0
    """
    if not s:
        return None

    s = ihtml.unescape(s)
    s = s.replace("\u00a0", " ").strip()

    # Keep only digits/spaces/dot/comma
    s = re.sub(r"[^\d\s,\.]", "", s).strip()
    if not s:
        return None

    # "32 625" -> 32625
    if re.fullmatch(r"[\d\s]+", s):
        return float(int(s.replace(" ", "")))

    # "1 234,56" -> 1234.56
    s = s.replace(" ", "").replace(",", ".")
    try:
        return float(s)
    except ValueError:
        return None


def _walk(obj: Any):
    """Yield all dicts found inside nested JSON."""
    if isinstance(obj, dict):
        yield obj
        for v in obj.values():
            yield from _walk(v)
    elif isinstance(obj, list):
        for x in obj:
            yield from _walk(x)


def _price_from_jsonld(html: str) -> Optional[float]:
    """
    Try schema.org Product JSON-LD:
      {"@type":"Product","offers":{"price":...,"priceCurrency":"UAH"}}
    """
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


def _price_from_availability_block(html: str) -> Optional[float]:
    """
    Fallback for typical Rozetka product page:
    Find the block between 'Є в наявності' and 'Купити' and extract ₴ prices there.
    Usually contains old price then current price; we take the LAST one.
    """
    h = ihtml.unescape(html)

    start_markers = [
        "Є в наявності",
        "Нет в наличии",
        "Немає в наявності",
        "Нема в наявності",
    ]
    end_markers = ["Купити", "Купить"]

    start_idx = -1
    for m in start_markers:
        start_idx = h.find(m)
        if start_idx != -1:
            break

    if start_idx == -1:
        return None

    end_idx = -1
    for m in end_markers:
        end_idx = h.find(m, start_idx)
        if end_idx != -1:
            break

    block = h[start_idx : (end_idx if end_idx != -1 else start_idx + 5000)]

    # Capture things like "32 625₴" or "32&nbsp;625₴"
    matches = re.findall(r"(\d[\d\s\u00a0]{0,20})\s*₴", block)
    if not matches:
        matches = re.findall(r"(\d[\d\s\u00a0]{0,20})\s*₴", h)
        if not matches:
            return None

    price = _uah_to_float(matches[-1])
    return price


def _availability_from_html(html: str) -> Optional[bool]:
    h = ihtml.unescape(html)
    raw = h.lower()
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
    for pattern in out_json:
        if re.search(pattern, raw, flags=re.IGNORECASE):
            return False
    for pattern in in_json:
        if re.search(pattern, raw, flags=re.IGNORECASE):
            return True

    text = re.sub(r"<[^>]+>", " ", h)
    text = re.sub(r"\s+", " ", text)
    out_patterns = [
        r"нема[є]?\s+в\s+наявност",
        r"нет\s+в\s+наличии",
        r"out\s+of\s+stock",
    ]
    in_patterns = [
        r"є\s+в\s+наявност",
        r"в\s+наличии",
        r"in\s+stock",
    ]
    for pattern in out_patterns:
        if re.search(pattern, text, flags=re.IGNORECASE):
            return False
    for pattern in in_patterns:
        if re.search(pattern, text, flags=re.IGNORECASE):
            return True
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


def get_price(url: str, client: httpx.Client) -> float:
    r = client.get(url, headers=_HEADERS, follow_redirects=True, timeout=25.0)
    r.raise_for_status()
    html = r.text

    price = _price_from_jsonld(html)
    if price is None:
        price = _price_from_availability_block(html)

    if price is None:
        raise ValueError("Could not extract price from Rozetka page (layout may have changed).")

    return float(price)


def get_status(url: str, client: httpx.Client) -> Tuple[Optional[float], bool]:
    r = client.get(url, headers=_HEADERS, follow_redirects=True, timeout=25.0)
    r.raise_for_status()
    html = r.text

    availability = _availability_from_jsonld(html)
    if availability is None:
        availability = _availability_from_html(html)

    price = _price_from_jsonld(html)
    if price is None:
        price = _price_from_availability_block(html)

    return price, availability if availability is not None else True

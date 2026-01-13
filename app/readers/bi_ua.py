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


def _availability_from_jsonld(html: str) -> Optional[bool]:
    scripts = re.findall(
        r'<script[^>]+type=["\']application/ld\+json["\'][^>]*>(.*?)</script>',
        html,
        flags=re.IGNORECASE | re.DOTALL,
    )

    statuses: list[bool] = []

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

            a = availability.lower()

            # Treat pre-order as NOT in stock.
            if "preorder" in a or "pre_order" in a or "presale" in a:
                statuses.append(False)
                continue

            if "outofstock" in a:
                statuses.append(False)
                continue
            if "instock" in a:
                statuses.append(True)
                continue

            if a.strip() in {"outofstock", "out_of_stock"}:
                statuses.append(False)
            if a.strip() in {"instock", "in_stock", "available"}:
                statuses.append(True)

    if True in statuses:
        return True
    if False in statuses:
        return False
    return None


def _availability_from_html(html: str) -> Optional[bool]:
    raw = ihtml.unescape(html).lower()

    # Strong positive signals (add-to-cart / buy)
    in_found = False
    in_strong = [
        r"в\s+кошик",
        r"додати\s+в\s+кошик",
        r"добавить\s+в\s+корзину",
        r"add\s+to\s+cart",
        r"buy\s+now",
        r">\s*купити\s*<",
        r">\s*придбати\s*<",
    ]
    if any(re.search(p, raw, flags=re.IGNORECASE) for p in in_strong):
        in_found = True

    # Strong negative signals (out of stock / notify / preorder)
    out_found = False
    out_strong = [
        r"повідомити\s+про\s+наявн",
        r"notify\s+me",
        r"нема[є]?\s+в\s+наявност",
        r"товар\s+відсутн",
        r"нет\s+в\s+наличии",
        r"out\s+of\s+stock",
        r"передзамов",
        r"pre[-\s]?order",
    ]
    if any(re.search(p, raw, flags=re.IGNORECASE) for p in out_strong):
        out_found = True

    # Inline JSON / data-attributes flags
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
    out_found = out_found or any(re.search(p, raw, flags=re.IGNORECASE) for p in out_json)
    in_found = in_found or any(re.search(p, raw, flags=re.IGNORECASE) for p in in_json)

    # Light text fallback
    if not in_found or not out_found:
        text = _strip_tags_to_text(html).lower()[:12000]

        if not out_found:
            out_patterns = [
                r"нема[є]?\s+в\s+наявност",
                r"нема[є]?\s+в\s+продаж",
                r"товар\s+відсутн",
                r"повідомити\s+про\s+наявн",
                r"нет\s+в\s+наличии",
                r"out\s+of\s+stock",
                r"передзамов",
            ]
            out_found = any(re.search(p, text, flags=re.IGNORECASE) for p in out_patterns)

        if not in_found:
            if re.search(r"є\s+в\s+наявност", text, flags=re.IGNORECASE):
                in_found = True
            if not in_found:
                for m in re.finditer(r"в\s+наявност", text, flags=re.IGNORECASE):
                    prefix = text[max(0, m.start() - 12): m.start()]
                    if re.search(r"нема|немає|нет", prefix, flags=re.IGNORECASE):
                        continue
                    in_found = True
                    break
            if not in_found and re.search(r"в\s+продаж", text, flags=re.IGNORECASE):
                in_found = True
            if not in_found and re.search(r"in\s+stock", text, flags=re.IGNORECASE):
                in_found = True

    # Decision: in-stock wins to avoid false negatives from templates.
    if in_found:
        return True
    if out_found:
        return False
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

    availability = _availability_from_jsonld(html)
    if availability is None:
        availability = _availability_from_html(html)

    price = _price_from_jsonld(html)
    if price is None:
        price = _price_from_fallback(html)

    return price, availability

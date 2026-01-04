from __future__ import annotations

import html as ihtml
import json
import re
from typing import Any, Optional

import httpx

SITE = "maudau.com.ua"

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
    Convert strings like "33 589 ₴" into 33589.0
    """
    if not s:
        return None
    s = s.replace("\u00a0", " ").strip()
    # Keep only digits/spaces/dot/comma
    s = re.sub(r"[^\d\s,\.]", "", s).strip()
    if not s:
        return None

    # "33 589" -> 33589
    if re.fullmatch(r"[\d\s]+", s):
        return float(int(s.replace(" ", "")))

    # "1 234,56" -> 1234.56
    s = s.replace(" ", "").replace(",", ".")
    try:
        return float(s)
    except ValueError:
        return None


def _walk(obj: Any):
    """
    Yield all dicts found in a nested JSON structure.
    """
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
    # capture JSON-LD scripts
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
            # Some sites embed multiple JSON objects or invalid JSON; skip in MVP
            continue

        for d in _walk(data):
            typ = d.get("@type")
            is_product = (
                (isinstance(typ, str) and typ.lower() == "product")
                or (isinstance(typ, list) and any(isinstance(t, str) and t.lower() == "product" for t in typ))
            )
            if not is_product:
                continue

            offers = d.get("offers")
            if isinstance(offers, list):
                offers = next((o for o in offers if isinstance(o, dict) and o.get("price") is not None), None)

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


def _strip_tags_to_text(html: str) -> str:
    # crude but effective for fallback parsing
    text = re.sub(r"<script\b[^>]*>.*?</script>", " ", html, flags=re.IGNORECASE | re.DOTALL)
    text = re.sub(r"<style\b[^>]*>.*?</style>", " ", text, flags=re.IGNORECASE | re.DOTALL)
    text = re.sub(r"<[^>]+>", " ", text)
    text = ihtml.unescape(text)
    text = text.replace("\u00a0", " ")
    text = re.sub(r"\s+", " ", text).strip()
    return text


def _price_from_text(html: str) -> Optional[float]:
    """
    Fallback: look near 'В наявності' and capture the last '... ₴' price in that area.
    Your sample page contains old price + new price, so taking the last usually yields the current.
    """
    text = _strip_tags_to_text(html)

    anchor_positions = []
    for anchor in ("В наявності", "Немає в наявності", "Нема в наявності"):
        p = text.find(anchor)
        if p != -1:
            anchor_positions.append(p)

    if anchor_positions:
        idx = min(anchor_positions)
        window = text[idx : idx + 1500]
    else:
        window = text  # last resort

    matches = re.findall(r"(\d[\d\s]{0,20})\s*₴", window)
    if not matches:
        matches = re.findall(r"(\d[\d\s]{0,20})\s*₴", text)
        if not matches:
            return None

    last = matches[-1]
    return _uah_to_float(last)


def get_price(url: str, client: httpx.Client) -> float:
    # PriceWatch passes a shared client
    r = client.get(url, headers=_HEADERS, follow_redirects=True, timeout=25.0)
    r.raise_for_status()
    html = r.text

    price = _price_from_jsonld(html)
    if price is None:
        price = _price_from_text(html)
    if price is None:
        raise ValueError("Could not extract price from MAUDAU page (layout may have changed).")

    return float(price)
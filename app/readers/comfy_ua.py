from __future__ import annotations

import html as ihtml
import json
import re
from typing import Any, Optional, Tuple
import os
import time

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

    # Meta tags often include clean numeric prices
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

    # Look for data attributes with numeric prices
    data_attr_patterns = [
        r'data-price=["\']([\d\.,\s]+)["\']',
        r'data-current-price=["\']([\d\.,\s]+)["\']',
        r'data-price-value=["\']([\d\.,\s]+)["\']',
    ]
    for pattern in data_attr_patterns:
        m = re.search(pattern, h, flags=re.IGNORECASE)
        if m:
            n = _uah_to_float(m.group(1))
            if n is not None:
                return n

    # JSON snippets that include UAH currency markers
    for m in re.finditer(r'"priceCurrency"\s*:\s*"UAH"', h, flags=re.IGNORECASE):
        snippet = h[max(0, m.start() - 250) : m.end() + 250]
        price_match = re.search(r'"price"\s*:\s*"?([\d\.,\s]+)"?', snippet)
        if price_match:
            n = _uah_to_float(price_match.group(1))
            if n is not None:
                return n

    # Generic JSON price fields named price_uah / priceUAH
    price_key = re.search(r'"price(?:_uah|UAH)"\s*:\s*"?([\d\.,\s]+)"?', h)
    if price_key:
        n = _uah_to_float(price_key.group(1))
        if n is not None:
            return n

    # Most direct: "... 6 599 ₴ ..." or "... 6 599 грн ..."
    matches = re.findall(r"(\d[\d\s]{0,20})\s*(?:₴|грн\.?|uah)", h, flags=re.IGNORECASE)
    if matches:
        n = _uah_to_float(matches[-1])
        if n is not None:
            return n

    # Sometimes price stored as "price": "6599" in JS
    m = re.search(r'"price"\s*:\s*"?([\d\.,\s]+)"?', h, flags=re.IGNORECASE)
    if m:
        n = _uah_to_float(m.group(1))
        if n is not None:
            return n

    return None


def _price_from_text(text: str) -> Optional[float]:
    if not text:
        return None
    t = ihtml.unescape(text).replace("\u00a0", " ")
    matches = re.findall(r"(\d[\d\s]{0,20})\s*(?:₴|грн\.?|uah)", t, flags=re.IGNORECASE)
    if matches:
        n = _uah_to_float(matches[-1])
        if n is not None:
            return n
    return None


def _availability_from_text(text: str) -> Optional[bool]:
    if not text:
        return None
    t = ihtml.unescape(text).lower()
    out_patterns = [
        r"нема[є]?\s+в\s+наявност",
        r"нема[є]?\s+в\s+продаж",
        r"товар\s+відсутн",
        r"нет\s+в\s+наличии",
        r"out\s+of\s+stock",
    ]
    in_patterns = [
        r"є\s+в\s+наявност",
        r"в\s+наявност",
        r"в\s+продаж",
        r"in\s+stock",
    ]
    for pattern in out_patterns:
        if re.search(pattern, t, flags=re.IGNORECASE):
            return False
    for pattern in in_patterns:
        if re.search(pattern, t, flags=re.IGNORECASE):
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
    for pattern in out_json:
        if re.search(pattern, raw, flags=re.IGNORECASE):
            return False
    for pattern in in_json:
        if re.search(pattern, raw, flags=re.IGNORECASE):
            return True

    text = re.sub(r"<[^>]+>", " ", ihtml.unescape(html))
    text = re.sub(r"\s+", " ", text)
    return _availability_from_text(text)


def _is_bot_challenge(html: str) -> bool:
    h = html.lower()
    return any(
        token in h
        for token in (
            "captcha",
            "recaptcha",
            "hcaptcha",
            "cf-challenge",
            "turnstile",
            "cloudflare",
            "px-captcha",
            "perimeterx",
            "verify you are human",
            "human verification",
        )
    )


def _status_from_selenium(url: str) -> Tuple[Optional[float], Optional[bool], bool]:
    try:
        from selenium import webdriver
        from selenium.webdriver.firefox.options import Options
    except Exception:
        return None, None, False

    headless = os.getenv("COMFY_SELENIUM_HEADLESS", "true").lower() in ("1", "true", "yes")
    wait_seconds = int(os.getenv("COMFY_SELENIUM_WAIT", "120"))

    options = Options()
    if headless:
        options.add_argument("-headless")

    driver = None
    saw_challenge = False
    try:
        driver = webdriver.Firefox(options=options)
        driver.set_page_load_timeout(30)
        driver.get(url)
        time.sleep(2)

        deadline = time.time() + wait_seconds
        while time.time() < deadline:
            html = driver.page_source
            if _is_bot_challenge(html):
                saw_challenge = True
            price = _price_from_jsonld(html)
            if price is None:
                price = _price_from_fallback(html)
            availability = _availability_from_jsonld(html)
            if availability is None:
                availability = _availability_from_html(html)
            try:
                text = driver.execute_script("return document.body && document.body.innerText")
            except Exception:
                text = None
            text_price = _price_from_text(text or "")
            if text_price is not None:
                price = text_price
            text_availability = _availability_from_text(text or "")
            if text_availability is not None:
                availability = text_availability
            if price is not None or availability is not None:
                return price, availability, saw_challenge
            time.sleep(2)
    except Exception:
        pass
    finally:
        if driver:
            driver.quit()

    return None, None, saw_challenge


def get_price(url: str, client: httpx.Client) -> float:
    r = client.get(url, headers=_HEADERS, follow_redirects=True, timeout=25.0)
    r.raise_for_status()
    html = r.text

    price = _price_from_jsonld(html)
    if price is None:
        price = _price_from_fallback(html)

    if price is None or _is_bot_challenge(html):
        selenium_price, _, saw_challenge = _status_from_selenium(url)
        if selenium_price is not None:
            return float(selenium_price)
        from . import ManualCheckRequired

        if _is_bot_challenge(html) or saw_challenge:
            raise ManualCheckRequired(SITE, url)
        raise ManualCheckRequired(SITE, url)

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
        price = _price_from_fallback(html)

    if price is None or availability is None or _is_bot_challenge(html):
        selenium_price, selenium_available, saw_challenge = _status_from_selenium(url)
        if selenium_price is not None:
            price = selenium_price
        if selenium_available is not None:
            availability = selenium_available
        if _is_bot_challenge(html) or saw_challenge:
            from . import ManualCheckRequired

            raise ManualCheckRequired(SITE, url)

    return price, availability if availability is not None else True

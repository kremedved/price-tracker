from __future__ import annotations

import html as ihtml
import json
import re
import os
import time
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
    "Referer": "https://rozetka.com.ua/",
}


def _uah_to_float(s: str) -> Optional[float]:
    """
    Convert "6 599" / "6 599 ₴" / "6599₴" to 6599.0
    """
    if not s:
        return None
    s = ihtml.unescape(s).replace("\u00a0", " ").strip()
    # Remove currency symbols and non-numeric chars except . and ,
    s = re.sub(r"[^\d\s,\.]", "", s).strip()
    if not s:
        return None
    
    # Handle simple "6 599" or "6599"
    if re.fullmatch(r"[\d\s]+", s):
        return float(int(s.replace(" ", "")))
    
    # Handle "6.599,00" or "6 599.00"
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
            # Offers can be a list or a single dict
            if isinstance(offers, list):
                # prioritize offers with a price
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


def _price_from_dom(html: str) -> Optional[float]:
    h = ihtml.unescape(html).replace("\u00a0", " ")
    
    # Limit search scope for performance
    h_snippet = h if len(h) <= 120000 else (h[:60000] + " " + h[-60000:])

    def parse_block(block: str) -> Optional[float]:
        text = re.sub(r"<[^>]+>", " ", block)
        text = re.sub(r"\s+", " ", text).strip()
        return _uah_to_float(text)

    candidates: list[tuple[float, int, int]] = []

    # 1. Primary Rozetka price class: "product-prices__big" or "product-price__big"
    # Example: <p class="product-prices__big">46 799₴</p>
    for match in re.finditer(
        r'class=["\'][^"\']*(?:product-prices?__big|product-price__big)[^"\']*["\'][^>]*>(.*?)<',
        h_snippet,
        flags=re.IGNORECASE | re.DOTALL,
    ):
        value = parse_block(match.group(1))
        if value is None or value <= 0:
            continue
        # Rank by finding the one that looks most like a main price
        digits = len(str(int(round(value))))
        candidates.append((value, digits, 3))

    # 2. Secondary/Old price (sometimes current is here if styles change)
    for match in re.finditer(
        r'class=["\'][^"\']*product-prices?__small[^"\']*["\'][^>]*>(.*?)<',
        h_snippet,
        flags=re.IGNORECASE | re.DOTALL,
    ):
        value = parse_block(match.group(1))
        if value is None or value <= 0:
            continue
        digits = len(str(int(round(value))))
        candidates.append((value, digits, 1)) # Lower priority

    if not candidates:
        return None
    
    # Sort by priority (desc), then digits (desc), then value (desc)
    candidates.sort(key=lambda item: (item[2], item[1], item[0]), reverse=True)
    return candidates[0][0]


def _price_from_fallback(html: str, min_weight: int = 0) -> Optional[float]:
    """
    Look for common "price" occurrences with ₴ or meta tags.
    """
    h = ihtml.unescape(html).replace("\u00a0", " ")
    candidates: list[tuple[float, int]] = []

    def add_candidate(value: Optional[float], weight: int):
        if value is None or value <= 0:
            return
        candidates.append((value, weight))

    # Meta tags
    meta_patterns = [
        r'property=["\']product:price:amount["\'][^>]*content=["\']([\d\.,\s]+)["\']',
        r'itemprop=["\']price["\'][^>]*content=["\']([\d\.,\s]+)["\']',
    ]
    for pattern in meta_patterns:
        for m in re.finditer(pattern, h, flags=re.IGNORECASE):
            add_candidate(_uah_to_float(m.group(1)), 5)

    # Common regex for text like "46 799 ₴"
    # Rozetka often uses non-breaking spaces or just spaces
    matches = re.findall(r"(\d[\d\s]{1,10})\s*(?:₴|грн|UAH)", h, flags=re.IGNORECASE)
    for match in matches:
        add_candidate(_uah_to_float(match), 2)

    # JS variables
    for m in re.finditer(r'"price"\s*:\s*"?([\d\.,\s]+)"?', h, flags=re.IGNORECASE):
        add_candidate(_uah_to_float(m.group(1)), 1)

    if not candidates:
        return None

    # Group by value to find consensus
    buckets: dict[int, dict[str, float]] = {}
    for value, weight in candidates:
        key = int(round(value))
        bucket = buckets.setdefault(key, {"value": value, "max_weight": 0.0, "count": 0.0})
        bucket["count"] += 1
        if weight > bucket["max_weight"]:
            bucket["max_weight"] = float(weight)
            bucket["value"] = value

    best = sorted(
        buckets.values(),
        key=lambda item: (item["max_weight"], item["count"], item["value"]),
        reverse=True,
    )[0]
    
    if best["max_weight"] < min_weight:
        return None
    return float(best["value"])


def _availability_from_text(text: str) -> Optional[bool]:
    if not text:
        return None
    t = ihtml.unescape(text).lower()
    
    out_patterns = [
        r"нема[є]?\s+в\s+наявност",
        r"нема[є]?\s+в\s+продаж",
        r"товар\s+закінчився",
        r"знято\s+з\s+виробництва",
        r"out\s+of\s+stock",
        r"повідомити\s+про\s+наявність", # "Notify when available" button text
    ]
    in_patterns = [
        r"є\s+в\s+наявност",
        r"в\s+наявност",
        r"готовий\s+до\s+відправки",
        r"закінчується", # "Ending soon" implies it IS available
        r"in\s+stock",
    ]
    
    # Priority check: "Notify" usually means out of stock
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


def _availability_from_dom(html: str) -> Optional[bool]:
    h = ihtml.unescape(html).replace("\u00a0", " ")
    
    # 1. Look for status labels
    # <p class="status-label status-label--green">Є в наявності</p>
    # <p class="status-label status-label--gray">Немає в наявності</p>
    matches = re.findall(
        r'class=["\'][^"\']*status-label[^"\']*["\'][^>]*>(.*?)<',
        h,
        flags=re.IGNORECASE | re.DOTALL
    )
    for match in matches:
        res = _availability_from_text(match)
        if res is not None:
            return res
            
    # 2. Look for Buy button (explicit availability)
    # <button ... class="buy-button ...">
    if re.search(r'class=["\'][^"\']*\bbuy-button\b[^"\']*["\']', h, flags=re.IGNORECASE):
        # If "Notify" button is present instead of Buy, it often uses a different class or text inside
        # But generic buy-button usually means stock.
        return True

    return None


def _use_local_selenium() -> bool:
    flag = os.getenv("GLOBAL_SELENIUM_FALLBACK", "").lower()
    if flag in ("1", "true", "yes", "on"):
        return False
    return not bool(os.getenv("GLOBAL_SELENIUM_PROFILE"))


def _is_bot_challenge(html: str) -> bool:
    h = html.lower()
    return any(
        token in h
        for token in (
            "hcaptcha",
            "cf-challenge",
            "turnstile",
            "g-recaptcha",
            "recaptcha/api2",
            "verify you are human",
            "human verification",
            "attention required",
        )
    )


def _status_from_selenium(url: str) -> Tuple[Optional[float], Optional[bool], bool]:
    try:
        from selenium import webdriver
        from selenium.webdriver.firefox.options import Options
        from selenium.webdriver.common.by import By
        from selenium.webdriver.support.ui import WebDriverWait
        from selenium.webdriver.support import expected_conditions as EC
    except Exception:
        return None, None, False

    headless = os.getenv("GLOBAL_SELENIUM_HEADLESS", "true").lower() in ("1", "true", "yes")
    wait_seconds = int(os.getenv("GLOBAL_SELENIUM_WAIT", "120"))
    page_load_timeout = int(os.getenv("GLOBAL_SELENIUM_PAGELOAD_TIMEOUT", "30"))
    page_load_strategy = os.getenv("GLOBAL_SELENIUM_PAGELOAD_STRATEGY", "normal").lower()

    options = Options()
    if headless:
        options.add_argument("-headless")
    if page_load_strategy in ("normal", "eager", "none"):
        options.page_load_strategy = page_load_strategy

    driver = None
    saw_challenge = False
    try:
        driver = webdriver.Firefox(options=options)
        driver.set_page_load_timeout(page_load_timeout)
        try:
            driver.get(url)
        except Exception:
            pass
        time.sleep(2)

        deadline = time.time() + wait_seconds
        while time.time() < deadline:
            html = driver.page_source
            if _is_bot_challenge(html):
                saw_challenge = True
            
            price = _price_from_jsonld(html)
            if price is None:
                price = _price_from_dom(html)
            if price is None:
                price = _price_from_fallback(html)
                
            availability = _availability_from_jsonld(html)
            if availability is None:
                availability = _availability_from_dom(html)
            if availability is None:
                # Fallback to text scan of the body
                try:
                    text = driver.execute_script("return document.body && document.body.innerText")
                    availability = _availability_from_text(text or "")
                except Exception:
                    pass

            if price is not None:
                # If we have price, we often assume available unless explicitly stated otherwise
                # But safer to wait for explicit availability signal if possible.
                return price, availability, saw_challenge
            
            # If we see a challenge, we might need to wait longer or just return failure flag
            if saw_challenge and not _is_bot_challenge(html):
                # Challenge passed
                saw_challenge = False
                continue

            time.sleep(2)
    except Exception:
        pass
    finally:
        if driver:
            try:
                driver.quit()
            except Exception:
                pass

    return None, None, saw_challenge


def get_price(url: str, client: httpx.Client) -> float:
    try:
        r = client.get(url, headers=_HEADERS, follow_redirects=True, timeout=25.0)
        r.raise_for_status()
        html = r.text
    except Exception:
        html = ""

    price = _price_from_jsonld(html)
    if price is None:
        price = _price_from_dom(html)
    if price is None:
        price = _price_from_fallback(html)

    if price is None:
        if _use_local_selenium():
            selenium_price, _, saw_challenge = _status_from_selenium(url)
            if selenium_price is not None:
                return float(selenium_price)
            if saw_challenge:
                from . import ManualCheckRequired

                raise ManualCheckRequired(SITE, url)
        from . import ManualCheckRequired

        raise ManualCheckRequired(SITE, url)

    return float(price)


def get_status(url: str, client: httpx.Client) -> Tuple[Optional[float], Optional[bool]]:
    try:
        r = client.get(url, headers=_HEADERS, follow_redirects=True, timeout=25.0)
        html = r.text
    except Exception as e:
        from . import ManualCheckRequired
        raise ManualCheckRequired(SITE, f"{url} (fetch failed: {e})")

    if r.status_code in (403, 429):
        from . import ManualCheckRequired
        raise ManualCheckRequired(SITE, f"{url} (blocked: HTTP {r.status_code})")

    # optional: if they returned a “challenge/robot” page
    if _is_bot_challenge(html):
        from . import ManualCheckRequired
        raise ManualCheckRequired(SITE, url)

    availability = _availability_from_jsonld(html)
    if availability is None:
        availability = _availability_from_dom(html)

    price = _price_from_jsonld(html)
    if price is None:
        price = _price_from_dom(html)
    if price is None:
        min_weight = 4 if availability is False else 0
        price = _price_from_fallback(html, min_weight=min_weight)

    if price is None:
        if _use_local_selenium():
            selenium_price, selenium_available, saw_challenge = _status_from_selenium(url)
            if selenium_price is not None:
                price = selenium_price
            if selenium_available is not None:
                availability = selenium_available
            if price is None and (_is_bot_challenge(html) or saw_challenge):
                from . import ManualCheckRequired

                raise ManualCheckRequired(SITE, url)
        else:
            return None, None

    return price, availability

from __future__ import annotations

import html as ihtml
import json
import re
import os
import time
from typing import Any, Optional, Tuple

import httpx

SITE = "foxtrot.com.ua"

_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/120.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/webp,*/*;q=0.8",
    "Accept-Language": "uk-UA,uk;q=0.9,ru;q=0.8,en-US;q=0.7,en;q=0.6",
    "Referer": "https://www.foxtrot.com.ua/",
}


def _uah_to_float(s: str) -> Optional[float]:
    """
    Convert "39 999", "39 999 ₴", "39.999" to 39999.0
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


def _price_from_dom(html: str) -> Optional[float]:
    h = ihtml.unescape(html).replace("\u00a0", " ")
    
    candidates: list[tuple[float, int, int]] = []

    def parse_block(block: str) -> Optional[float]:
        text = re.sub(r"<[^>]+>", " ", block)
        text = re.sub(r"\s+", " ", text).strip()
        return _uah_to_float(text)

    # 1. Main Foxtrot price containers
    # <div class="product-box__main-price"> <div class="price__value"> 39 999 ₴ </div> </div>
    # <div class="card-price"> 39 999 ₴ </div>
    patterns = [
        r'class=["\'][^"\']*product-box__main-price[^"\']*["\'][^>]*>(.*?)</div>',
        r'class=["\'][^"\']*card-price[^"\']*["\'][^>]*>(.*?)</div>',
        r'class=["\'][^"\']*price__value[^"\']*["\'][^>]*>(.*?)</div>',
    ]

    for pat in patterns:
        for match in re.finditer(pat, h, flags=re.IGNORECASE | re.DOTALL):
            value = parse_block(match.group(1))
            if value is None or value <= 0:
                continue
            digits = len(str(int(round(value))))
            candidates.append((value, digits, 3))

    if not candidates:
        return None
    
    candidates.sort(key=lambda item: (item[2], item[1], item[0]), reverse=True)
    return candidates[0][0]


def _price_from_fallback(html: str, min_weight: int = 0) -> Optional[float]:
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

    matches = re.findall(r"(\d[\d\s]{1,10})\s*(?:₴|грн)", h, flags=re.IGNORECASE)
    for match in matches:
        add_candidate(_uah_to_float(match), 2)

    if not candidates:
        return None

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
        # UA
        r"нема[є]?\s+в\s+наявност",
        r"нема[є]?\s+в\s+продаж",
        r"товар\s+закінчився",
        r"повідомити\s+про\s+наявність", # Notify me
        r"очікується", # Expected
        r"знято\s+з\s+виробництва",
        # RU
        r"нет\s+в\s+наличии",
        r"товар\s+закончился",
        r"сообщить\s+о\s+наличии",
        r"ожидается",
        r"снят\s+с\s+производства",
        # EN
        r"out\s+of\s+stock",
    ]
    in_patterns = [
        # UA
        r"є\s+в\s+наявност",
        r"в\s+наявност",
        r"готовий\s+до\s+відправки",
        r"купити",
        # RU
        r"есть\s+в\s+наличии",
        r"в\s+наличии",
        r"готов\s+к\s+отправке",
        r"купить",
        # EN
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
            if "outofstock" in availability or "preorder" in availability:
                return False
            if "instock" in availability:
                return True

    return None


def _availability_from_dom(html: str) -> Optional[bool]:
    h = ihtml.unescape(html).replace("\u00a0", " ")
    
    # 1. Status label containers
    # <div class="product-box__main-status status_out-of-stock"> ... </div>
    # <div class="product-box__main-status status_available"> ... </div>
    
    # Check for explicit status classes first
    if re.search(r'class=["\'][^"\']*status_out-of-stock[^"\']*["\']', h, flags=re.IGNORECASE):
        return False
    if re.search(r'class=["\'][^"\']*status_available[^"\']*["\']', h, flags=re.IGNORECASE):
        return True

    # Check text content inside status containers
    matches = re.findall(
        r'class=["\'][^"\']*product-box__main-status[^"\']*["\'][^>]*>(.*?)</div>',
        h,
        flags=re.IGNORECASE | re.DOTALL
    )
    for match in matches:
        text = re.sub(r"<[^>]+>", " ", match).strip()
        res = _availability_from_text(text)
        if res is not None:
            return res
            
    # 2. Check for "Buy" button (id="buy-button" or class="button-buy")
    # Foxtrot often changes the "Buy" button to "Notify" (Сообщить) when out of stock
    if re.search(r'(?:id=["\']buy-button["\']|class=["\'][^"\']*button-buy[^"\']*["\'])', h, flags=re.IGNORECASE):
        # We need to make sure this button doesn't say "Notify"
        # Usually if the "Buy" ID exists, it is buyable. Notify buttons have different IDs/Classes often.
        return True
        
    return None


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
            "verify you are human",
            "human verification",
            "attention required",
        )
    )


def _status_from_selenium(url: str) -> Tuple[Optional[float], Optional[bool], bool]:
    try:
        from selenium import webdriver
        from selenium.webdriver.firefox.options import Options
    except Exception:
        return None, None, False

    headless = os.getenv("FOXTROT_SELENIUM_HEADLESS", "true").lower() in ("1", "true", "yes")
    wait_seconds = int(os.getenv("FOXTROT_SELENIUM_WAIT", "120"))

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
                price = _price_from_dom(html)
            if price is None:
                price = _price_from_fallback(html)
            
            availability = _availability_from_jsonld(html)
            if availability is None:
                availability = _availability_from_dom(html)
            if availability is None:
                try:
                    text = driver.execute_script("return document.body.innerText")
                    availability = _availability_from_text(text or "")
                except Exception:
                    pass

            if price is not None or availability is not None:
                return price, availability, saw_challenge
            
            if saw_challenge and not _is_bot_challenge(html):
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

    if price is None or _is_bot_challenge(html):
        selenium_price, _, saw_challenge = _status_from_selenium(url)
        if selenium_price is not None:
            return float(selenium_price)
        from . import ManualCheckRequired
        raise ManualCheckRequired(SITE, url)

    return float(price)


def get_status(url: str, client: httpx.Client) -> Tuple[Optional[float], Optional[bool]]:
    try:
        r = client.get(url, headers=_HEADERS, follow_redirects=True, timeout=25.0)
        r.raise_for_status()
        html = r.text
    except Exception:
        html = ""

    availability = _availability_from_jsonld(html)
    if availability is None:
        availability = _availability_from_dom(html)

    price = _price_from_jsonld(html)
    if price is None:
        price = _price_from_dom(html)
    if price is None:
        min_weight = 4 if availability is False else 0
        price = _price_from_fallback(html, min_weight=min_weight)

    if price is None or availability is None or _is_bot_challenge(html):
        selenium_price, selenium_available, saw_challenge = _status_from_selenium(url)
        if selenium_price is not None:
            price = selenium_price
        if selenium_available is not None:
            availability = selenium_available

        if (price is None and _is_bot_challenge(html)) or saw_challenge:
            from . import ManualCheckRequired
            raise ManualCheckRequired(SITE, url)

    return price, availability
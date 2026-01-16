from __future__ import annotations

import html as ihtml
import json
import re
import os
import time
from typing import Any, Optional, Tuple, List, Dict

import httpx

SITE = "epicentrk.ua"

_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/124.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8",
    "Accept-Language": "uk-UA,uk;q=0.9,en-US;q=0.8,en;q=0.7",
    "Cache-Control": "no-cache",
    "Pragma": "no-cache",
    "Referer": "https://epicentrk.ua/",
}

# --- Helper Functions ---

def _clean_text(text: str) -> str:
    """Unescapes HTML entities and normalizes whitespace."""
    if not text:
        return ""
    text = ihtml.unescape(text)
    # Replace non-breaking spaces and other whitespace with a single space
    text = re.sub(r"[\s\xa0]+", " ", text).strip()
    return text

def _uah_to_float(s: str) -> Optional[float]:
    """
    Parses strings like '6 599 ₴', '6.599', '120,50' into a float.
    """
    if not s:
        return None
    
    clean_s = _clean_text(s)
    # Remove currency symbols and text, keep digits, dots, commas
    clean_s = re.sub(r"[^\d.,]", "", clean_s)
    
    if not clean_s:
        return None

    # Scenario: "6599" -> 6599.0
    if clean_s.isdigit():
        return float(clean_s)

    # Scenario: "6.599" (thousands) vs "6.99" (decimal)
    # In UA locale, space is thousand sep, comma is decimal sep usually.
    # But sometimes dot is used for thousands.
    
    # If comma exists, treat it as decimal separator
    if "," in clean_s:
        clean_s = clean_s.replace(".", "").replace(",", ".")
        try:
            return float(clean_s)
        except ValueError:
            return None
            
    # If no comma, but dots exist:
    # "6.599" could be 6599. "6.5" is 6.5.
    # Heuristic: if 3 digits follow the last dot, it might be thousands.
    # However, to be safe, standard float parsing:
    try:
        return float(clean_s)
    except ValueError:
        return None

def _extract_jsonld(html_content: str) -> List[Dict[str, Any]]:
    """Extracts all JSON-LD data blocks from HTML."""
    scripts = re.findall(
        r'<script[^>]+type=["\']application/ld\+json["\'][^>]*>(.*?)</script>',
        html_content,
        flags=re.IGNORECASE | re.DOTALL,
    )
    results = []
    for script in scripts:
        try:
            cleaned = script.strip()
            if not cleaned:
                continue
            data = json.loads(cleaned)
            if isinstance(data, list):
                results.extend(data)
            else:
                results.append(data)
        except json.JSONDecodeError:
            continue
    return results

def _is_bot_challenge(html_content: str) -> bool:
    """Checks for common Cloudflare/bot challenge indicators."""
    soup = html_content.lower()
    triggers = [
        "cf-challenge",
        "cloudflare",
        "turnstile",
        "verify you are human",
        "human verification",
        "just a moment...",
        "checking your browser",
    ]
    return any(t in soup for t in triggers)

# --- Price Strategies ---

def _price_from_jsonld(html_content: str) -> Optional[float]:
    data_blocks = _extract_jsonld(html_content)
    
    for data in data_blocks:
        # Search for Product schema
        if data.get("@type") != "Product":
            continue
            
        offers = data.get("offers")
        if not offers:
            continue
            
        # Offers can be a list or single dict
        target_offer = None
        if isinstance(offers, dict):
            target_offer = offers
        elif isinstance(offers, list):
            # Try to find the lowest price offer or the first available one
            # For simplicity, take the first one that has a price
            for o in offers:
                if isinstance(o, dict) and "price" in o:
                    target_offer = o
                    break
        
        if target_offer:
            p = target_offer.get("price")
            if p is not None:
                try:
                    return float(p)
                except (ValueError, TypeError):
                    pass
    return None

def _price_from_dom(html_content: str) -> Optional[float]:
    """
    Regex fallback looking for specific Epicentr CSS classes.
    Target: <div class="p-price__main">...</div>
    """
    # Pattern 1: Standard price container
    # Matches: <div class="p-price__main ..."> 1 234 ₴ </div>
    pattern_main = r'class=["\'][^"\']*(?:p-price__main|product-price__main)[^"\']*["\'][^>]*>(.*?)</div>'
    
    matches = re.finditer(pattern_main, html_content, flags=re.IGNORECASE | re.DOTALL)
    
    for match in matches:
        content = match.group(1)
        # Often contains a span for currency, remove tags
        text_only = re.sub(r"<[^>]+>", "", content)
        price = _uah_to_float(text_only)
        if price is not None and price > 0:
            return price
            
    # Pattern 2: Fallback meta tags
    meta_patterns = [
        r'property=["\']product:price:amount["\'][^>]*content=["\']([\d\.]+)["\']',
        r'itemprop=["\']price["\'][^>]*content=["\']([\d\.]+)["\']'
    ]
    for pat in meta_patterns:
        m = re.search(pat, html_content, flags=re.IGNORECASE)
        if m:
            try:
                return float(m.group(1))
            except ValueError:
                continue

    return None

# --- Availability Strategies ---

def _availability_from_jsonld(html_content: str) -> Optional[bool]:
    data_blocks = _extract_jsonld(html_content)
    for data in data_blocks:
        if data.get("@type") != "Product":
            continue
        
        offers = data.get("offers")
        target_offer = None
        
        if isinstance(offers, dict):
            target_offer = offers
        elif isinstance(offers, list):
            if offers:
                target_offer = offers[0]
                
        if target_offer:
            avail = target_offer.get("availability", "")
            if isinstance(avail, str):
                if "InStock" in avail:
                    return True
                if "OutOfStock" in avail or "Discontinued" in avail:
                    return False
    return None

def _availability_from_dom(html_content: str) -> Optional[bool]:
    """
    Checks for specific classes and text phrases.
    """
    html_lower = html_content.lower()
    
    # 1. Check for specific "Out of Stock" indicators
    # Matches: <div class="p-limit p-limit--red">...</div>
    if 'p-limit--red' in html_lower or 'status--unavailable' in html_lower:
        # Double check text content to be sure
        if "немає в наявності" in html_lower or "закінчився" in html_lower:
            return False
            
    # 2. Check for "In Stock" indicators
    if 'p-limit--green' in html_lower or 'status--available' in html_lower:
        return True

    # 3. Text fallback
    text_only = re.sub(r"<[^>]+>", " ", html_content).lower()
    
    unavailable_phrases = [
        "немає в наявності",
        "товар закінчився",
        "знято з виробництва",
        "тимчасово відсутній"
    ]
    for phrase in unavailable_phrases:
        if phrase in text_only:
            return False
            
    available_phrases = [
        "є в наявності",
        "готовий до відправки",
        "купити" # If the buy button text is present/visible
    ]
    for phrase in available_phrases:
        if phrase in text_only:
            return True
            
    return None

# --- Selenium Fallback ---

def _status_from_selenium(url: str) -> Tuple[Optional[float], Optional[bool], bool]:
    """
    Fallback using Selenium if request is blocked or dynamic.
    Returns: (price, is_available, saw_challenge)
    """
    driver = None
    try:
        from selenium import webdriver
        from selenium.webdriver.firefox.options import Options
    except ImportError:
        return None, None, False

    headless = os.getenv("EPICENTR_SELENIUM_HEADLESS", "true").lower() in ("1", "true", "yes")
    wait_seconds = int(os.getenv("EPICENTR_SELENIUM_WAIT", "120"))

    options = Options()
    if headless:
        options.add_argument("-headless")

    saw_challenge = False
    price = None
    available = None

    try:
        driver = webdriver.Firefox(options=options)
        driver.set_page_load_timeout(60)
        driver.get(url)
        
        # Initial sleep to let JS render
        time.sleep(5)
        
        start_time = time.time()
        while time.time() - start_time < wait_seconds:
            html = driver.page_source
            
            if _is_bot_challenge(html):
                saw_challenge = True
                time.sleep(5)
                continue
            
            # If we passed challenge, reset flag
            if saw_challenge and not _is_bot_challenge(html):
                saw_challenge = False
            
            # Attempt extraction
            price = _price_from_jsonld(html) or _price_from_dom(html)
            available = _availability_from_jsonld(html)
            if available is None:
                available = _availability_from_dom(html)
                
            if price is not None:
                return price, available, saw_challenge
                
            time.sleep(2)
            
    except Exception:
        pass
    finally:
        if driver:
            try:
                driver.quit()
            except Exception:
                pass
                
    return price, available, saw_challenge

# --- Global Selenium Hook ---

def _global_selenium_enabled() -> bool:
    flag = os.getenv("GLOBAL_SELENIUM_FALLBACK", "").lower()
    if flag in ("1", "true", "yes", "on"):
        return True
    return bool(os.getenv("GLOBAL_SELENIUM_PROFILE"))


def _using_selenium_client(client: httpx.Client) -> bool:
    return hasattr(client, "driver")

# --- Main Interface ---

def get_price(url: str, client: httpx.Client) -> float:
    try:
        r = client.get(url, headers=_HEADERS, follow_redirects=True, timeout=30.0)
        r.raise_for_status()
        html = r.text
    except Exception:
        html = ""

    # 1. Try JSON-LD
    price = _price_from_jsonld(html)
    
    # 2. Try DOM
    if price is None:
        price = _price_from_dom(html)

    # 3. Selenium Fallback
    # Trigger if price missing OR if we detect a bot wall
    needs_selenium = price is None or _is_bot_challenge(html)
    if needs_selenium and _global_selenium_enabled() and not _using_selenium_client(client):
        # Let the global selenium fallback handle this URL to avoid spawning a new browser.
        raise RuntimeError("global selenium fallback required")
    if needs_selenium:
        sel_price, _, saw_challenge = _status_from_selenium(url)
        if sel_price is not None:
            return float(sel_price)
        
        if saw_challenge:
            # If we saw a challenge and couldn't solve it even with Selenium
            from . import ManualCheckRequired
            raise ManualCheckRequired(SITE, url)

    if price is not None:
        return float(price)

    # Final fallback: if page loaded but no price found, it might be discontinued/out of stock without price
    # Returning 0.0 or raising error depends on business logic. 
    # Usually returning 0.0 implies "check manually" if not expected.
    return 0.0

def get_status(url: str, client: httpx.Client) -> Tuple[Optional[float], Optional[bool]]:
    try:
        r = client.get(url, headers=_HEADERS, follow_redirects=True, timeout=30.0)
        r.raise_for_status()
        html = r.text
    except Exception:
        html = ""

    # 1. JSON-LD
    price = _price_from_jsonld(html)
    avail = _availability_from_jsonld(html)

    # 2. DOM Fallback
    if price is None:
        price = _price_from_dom(html)
    if avail is None:
        avail = _availability_from_dom(html)

    # 3. Selenium Fallback
    need_selenium = (price is None) or (avail is None) or _is_bot_challenge(html)
    
    if need_selenium and _global_selenium_enabled() and not _using_selenium_client(client):
        # Let the global selenium fallback handle this URL to avoid spawning a new browser.
        raise RuntimeError("global selenium fallback required")

    if need_selenium and not _using_selenium_client(client):
        sel_price, sel_avail, saw_challenge = _status_from_selenium(url)
        
        if sel_price is not None:
            price = sel_price
        if sel_avail is not None:
            avail = sel_avail
            
        if saw_challenge and (price is None or avail is None):
            from . import ManualCheckRequired
            raise ManualCheckRequired(SITE, url)

    return price, avail

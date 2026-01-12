from __future__ import annotations

import html
import json
import logging
import os
import re
import time
from typing import Any, Optional, Tuple, Dict

import httpx

# Configure logging if needed, or keep it silent
logger = logging.getLogger(__name__)

SITE = "comfy.ua"

# Constants
TIMEOUT_SECONDS = 30.0
USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/124.0.0.0 Safari/537.36"
)

HEADERS = {
    "User-Agent": USER_AGENT,
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/webp,*/*;q=0.8",
    "Accept-Language": "uk-UA,uk;q=0.9,en-US;q=0.8,en;q=0.7",
    "Cache-Control": "no-cache",
    "Pragma": "no-cache",
}

# Bot challenge markers
BOT_MARKERS = [
    "captcha",
    "recaptcha",
    "hcaptcha",
    "cf-challenge",
    "turnstile",
    "cloudflare",
    "verify you are human",
]


def _use_local_selenium() -> bool:
    flag = os.getenv("GLOBAL_SELENIUM_FALLBACK", "").lower()
    if flag in ("1", "true", "yes", "on"):
        return False
    return not bool(os.getenv("GLOBAL_SELENIUM_PROFILE"))

class ManualCheckRequired(Exception):
    def __init__(self, site: str, url: str):
        super().__init__(f"Manual check required for {site}: {url}")
        self.site = site
        self.url = url


class ComfyParser:
    """Parses Comfy.ua product pages for price and availability."""

    def __init__(self, html_content: str):
        self.raw_html = html_content
        self.html = html.unescape(html_content).replace("\u00a0", " ")
        self.json_data = self._extract_json_ld()

    def _extract_json_ld(self) -> list[Dict[str, Any]]:
        """Extracts all JSON-LD data blocks from the HTML."""
        data = []
        pattern = r'<script[^>]+type=["\']application/ld\+json["\'][^>]*>(.*?)</script>'
        matches = re.findall(pattern, self.raw_html, flags=re.IGNORECASE | re.DOTALL)
        
        for match in matches:
            try:
                content = match.strip()
                if not content:
                    continue
                json_obj = json.loads(content)
                if isinstance(json_obj, list):
                    data.extend(json_obj)
                else:
                    data.append(json_obj)
            except json.JSONDecodeError:
                continue
        return data

    def _clean_price(self, value: Any) -> Optional[float]:
        """Converts string or number to float price."""
        if value is None:
            return None
        if isinstance(value, (int, float)):
            return float(value)
        
        s = str(value).strip()
        # Remove non-numeric chars except dots and commas
        s = re.sub(r"[^\d.,]", "", s)
        if not s:
            return None
        
        # Handle "6 741" -> "6741" and "6,741.50"
        try:
            return float(s.replace(",", "."))
        except ValueError:
            # Fallback for complex formats if necessary
            pass
        return None

    def get_price_from_json(self) -> Optional[float]:
        """Tries to find price in Product schema."""
        for item in self.json_data:
            # Check for generic graph structure
            graph = item.get("@graph", []) if "@graph" in item else [item]
            
            for node in graph:
                if node.get("@type") == "Product":
                    offers = node.get("offers")
                    if isinstance(offers, dict):
                        price = offers.get("price")
                        if price:
                            return self._clean_price(price)
                    elif isinstance(offers, list):
                        # Find first offer with a price
                        for offer in offers:
                            price = offer.get("price")
                            if price:
                                return self._clean_price(price)
        return None

    def get_price_from_regex(self) -> Optional[float]:
        """Fallback: Extracts price using regex patterns."""
        # Pattern 1: Meta tags (High confidence)
        meta_patterns = [
            r'property="product:price:amount"\s+content="([\d\.]+)"',
            r'itemprop="price"\s+content="([\d\.]+)"',
        ]
        for p in meta_patterns:
            m = re.search(p, self.raw_html)
            if m:
                return self._clean_price(m.group(1))

        # Pattern 2: Specific Price Block (Medium confidence)
        # Matches: <span class="price-value">6 741</span>
        dom_patterns = [
            r'class=["\'][^"\']*price-value[^"\']*["\'][^>]*>\s*([\d\s]+)\s*<',
            r'class=["\'][^"\']*price__current[^"\']*["\'][^>]*>.*?([\d\s]+)\s*₴',
        ]
        for p in dom_patterns:
            m = re.search(p, self.html, flags=re.DOTALL)
            if m:
                return self._clean_price(m.group(1).replace(" ", ""))

        # Pattern 3: Loose text match (Low confidence, last resort)
        # Matches: "6 741 ₴"
        text_match = re.search(r'(\d[\d\s\u00A0]{2,})\s*(?:₴|грн\.?)', self.html, flags=re.IGNORECASE)
        if text_match:
            return self._clean_price(text_match.group(1).replace(" ", ""))
            
        return None

    def get_availability_from_json(self) -> Optional[bool]:
        """Tries to find availability in Product schema."""
        for item in self.json_data:
            graph = item.get("@graph", []) if "@graph" in item else [item]
            for node in graph:
                if node.get("@type") == "Product":
                    offers = node.get("offers")
                    if isinstance(offers, dict):
                        status = offers.get("availability", "")
                        if "InStock" in status:
                            return True
                        if "OutOfStock" in status:
                            return False
        return None

    def get_availability_from_regex(self) -> Optional[bool]:
        """Fallback: Extracts availability from text or classes."""
        # Check specific status classes/data
        if re.search(r'["\']availability["\']\s*:\s*["\']http://schema.org/InStock["\']', self.raw_html):
            return True
        if re.search(r'["\']availability["\']\s*:\s*["\']http://schema.org/OutOfStock["\']', self.raw_html):
            return False

        # Check text content (Ukrainian/Russian/English)
        text_lower = self.html.lower()
        
        in_stock_keywords = ["в наявності", "є в наявності", "in stock"]
        out_stock_keywords = ["немає в наявності", "немає в продажу", "out of stock", "товар закінчився", "товар закончился"]

        # Limit search scope to likely areas to avoid false positives (e.g. "Notify when in stock")
        # However, a simple contains check is often sufficient for these pages if generic text is avoided.
        
        # Priority: explicit "Out of stock" message usually overrides "In stock"
        for kw in out_stock_keywords:
            if kw in text_lower:
                return False
                
        for kw in in_stock_keywords:
            if kw in text_lower:
                return True
                
        return None


def _run_selenium_fallback(url: str) -> Tuple[Optional[float], Optional[bool]]:
    """Runs a headless browser to render JS if requests fail."""
    if not _use_local_selenium():
        return None, None
    try:
        from selenium import webdriver
        from selenium.webdriver.firefox.options import Options
    except ImportError:
        return None, None

    headless = os.getenv("GLOBAL_SELENIUM_HEADLESS", "true").lower() in ("1", "true", "yes")
    opts = Options()
    if headless:
        opts.add_argument("-headless")
    
    driver = None
    try:
        driver = webdriver.Firefox(options=opts)
        driver.set_page_load_timeout(45)
        driver.get(url)
        time.sleep(3)  # Wait for JS hydration

        html_source = driver.page_source
        parser = ComfyParser(html_source)
        
        price = parser.get_price_from_json() or parser.get_price_from_regex()
        avail = parser.get_availability_from_json() or parser.get_availability_from_regex()
        
        return price, avail
    except Exception:
        return None, None
    finally:
        if driver:
            try:
                driver.quit()
            except Exception:
                pass


def _check_bot_protection(html_content: str) -> bool:
    """Returns True if a bot challenge is detected."""
    content = html_content.lower()
    return any(marker in content for marker in BOT_MARKERS)


def get_price(url: str, client: httpx.Client) -> float:
    """
    Main entry point for price extraction.
    Raises ManualCheckRequired if blocked or price not found.
    """
    try:
        r = client.get(url, headers=HEADERS, follow_redirects=True, timeout=TIMEOUT_SECONDS)
        r.raise_for_status()
        html_content = r.text
    except Exception as e:
        # Network error -> Try selenium or fail
        logger.warning(f"Network error for {url}: {e}")
        price, _ = _run_selenium_fallback(url)
        if price is not None:
            return price
        raise ManualCheckRequired(SITE, url)

    if _check_bot_protection(html_content):
        # Blocked -> Try Selenium
        price, _, = _run_selenium_fallback(url)
        if price is not None:
            return price
        raise ManualCheckRequired(SITE, url)

    parser = ComfyParser(html_content)
    price = parser.get_price_from_json()
    
    if price is None:
        price = parser.get_price_from_regex()

    if price is None:
        # Parsing failed -> Try Selenium
        price, _ = _run_selenium_fallback(url)

    if price is None:
        raise ManualCheckRequired(SITE, url)

    return price


def get_status(url: str, client: httpx.Client) -> Tuple[Optional[float], Optional[bool]]:
    """
    Main entry point for price and availability extraction.
    Returns (price, is_available).
    """
    try:
        r = client.get(url, headers=HEADERS, follow_redirects=True, timeout=TIMEOUT_SECONDS)
        r.raise_for_status()
        html_content = r.text
    except Exception:
        price, avail = _run_selenium_fallback(url)
        if price is None and avail is None:
            raise ManualCheckRequired(SITE, url)
        return price, avail

    if _check_bot_protection(html_content):
        price, avail = _run_selenium_fallback(url)
        if price is None and avail is None:
            raise ManualCheckRequired(SITE, url)
        return price, avail

    parser = ComfyParser(html_content)

    # 1. Try JSON-LD
    price = parser.get_price_from_json()
    avail = parser.get_availability_from_json()

    # 2. Regex fallback
    if price is None:
        price = parser.get_price_from_regex()
    if avail is None:
        avail = parser.get_availability_from_regex()

    # 2.5 Detect "wrong HTML" (soft block / stub) BEFORE selenium
    if price is None and avail is None:
        is_productish = ("Код:" in html_content) or ("Конструктор" in html_content)
        if not is_productish:
            s_price, s_avail = _run_selenium_fallback(url)
            price = s_price
            avail = s_avail

    # 3. Selenium if still missing something critical
    if price is None or avail is None:
        s_price, s_avail = _run_selenium_fallback(url)
        if price is None:
            price = s_price
        if avail is None:
            avail = s_avail

    # last-chance price extraction
    if price is None:
        price = parser.get_price_from_text_last_chance()

    # if still no price AND availability is also unknown -> manual
    if price is None and avail is None:
        raise ManualCheckRequired(SITE, url)

    if not _use_local_selenium() and (price is None or avail is None):
        return None, None

    return price, avail

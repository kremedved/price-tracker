from pathlib import Path
import importlib
import os
import time
import atexit
from typing import Protocol, Optional, Tuple
import httpx


class PriceExtractor(Protocol):
    def __call__(self, url: str, client: httpx.Client) -> float: ...


class StatusExtractor(Protocol):
    def __call__(
        self, url: str, client: httpx.Client
    ) -> Tuple[Optional[float], Optional[bool]]: ...


class SiteNotSupported(Exception):
    def __init__(self, site: str):
        super().__init__(f"Site {site} is not supported yet.")


class ManualCheckRequired(Exception):
    def __init__(self, site: str, url: str):
        super().__init__(
            f"Manual check may be required for {site}. "
            f"If no verification appears in your browser, the price extractor needs an update. "
            f"URL: {url}"
        )


def _selenium_fallback_enabled() -> bool:
    flag = os.getenv("GLOBAL_SELENIUM_FALLBACK", "").lower()
    if flag in ("1", "true", "yes", "on"):
        return True
    return bool(os.getenv("GLOBAL_SELENIUM_PROFILE"))


def _selenium_profile_path() -> Optional[str]:
    return os.getenv("GLOBAL_SELENIUM_PROFILE")


def _selenium_lightweight_enabled() -> bool:
    flag = os.getenv("GLOBAL_SELENIUM_LIGHTWEIGHT", "").lower()
    return flag in ("1", "true", "yes", "on")


def _selenium_page_load_strategy() -> str:
    value = os.getenv("GLOBAL_SELENIUM_PAGELOAD_STRATEGY", "normal").lower()
    if value in ("normal", "eager", "none"):
        return value
    return "normal"


def _apply_lightweight_prefs(profile, options):
    prefs = {
        "permissions.default.image": 2,
        "media.autoplay.default": 5,
        "media.autoplay.blocking_policy": 2,
        "media.autoplay.enabled": False,
        "dom.ipc.processCount": 1,
        "network.prefetch-next": False,
        "browser.sessionstore.resume_from_crash": False,
    }
    for key, value in prefs.items():
        if profile is not None:
            profile.set_preference(key, value)
        else:
            options.set_preference(key, value)


def _apply_profile_prefs(profile, options):
    prefs = {
        "browser.privatebrowsing.autostart": False,
        "places.history.enabled": True,
    }
    for key, value in prefs.items():
        options.set_preference(key, value)
        if profile is not None:
            profile.set_preference(key, value)
    if profile is not None:
        profile.update_preferences()


def _is_generic_bot_challenge(html: str) -> bool:
    h = html.lower()
    return any(
        token in h
        for token in (
            "cf-challenge",
            "just a moment",
            "__cf_chl",
            "hcaptcha",
            "g-recaptcha",
            "recaptcha/api2",
            "verify you are human",
            "human verification",
            "attention required",
            "turnstile",
        )
    )


def _page_looks_ready(html: str) -> bool:
    h = html.lower()
    return any(
        token in h
        for token in (
            "application/ld+json",
            "schema.org",
            'itemprop="price"',
            "data-testid=\"product-main-price\"",
        )
    )


class _SeleniumResponse:
    def __init__(self, text: str):
        self.text = text
        self.status_code = 200
        self.headers: dict[str, str] = {}

    def raise_for_status(self):
        return None


class _SeleniumClient:
    def __init__(self):
        from selenium import webdriver
        from selenium.webdriver.firefox.options import Options
        from selenium.webdriver.firefox.firefox_profile import FirefoxProfile

        profile_path = _selenium_profile_path()
        headless = os.getenv("GLOBAL_SELENIUM_HEADLESS", "true").lower() in ("1", "true", "yes")
        self.wait_seconds = int(os.getenv("GLOBAL_SELENIUM_WAIT", "30"))
        self.content_wait_seconds = int(os.getenv("GLOBAL_SELENIUM_CONTENT_WAIT", "6"))
        self.page_load_timeout = int(os.getenv("GLOBAL_SELENIUM_PAGELOAD_TIMEOUT", "30"))
        lightweight = _selenium_lightweight_enabled()
        page_load_strategy = _selenium_page_load_strategy()

        options = Options()
        if headless:
            options.add_argument("-headless")
        options.page_load_strategy = page_load_strategy

        if profile_path:
            profile = FirefoxProfile(profile_path)
            _apply_profile_prefs(profile, options)
            if lightweight:
                _apply_lightweight_prefs(profile, options)
            options.profile = profile
            self.driver = webdriver.Firefox(options=options)
        else:
            _apply_profile_prefs(None, options)
            if lightweight:
                _apply_lightweight_prefs(None, options)
            self.driver = webdriver.Firefox(options=options)
        self.driver.set_page_load_timeout(self.page_load_timeout)

    def get(self, url: str, *_, **__):
        try:
            self.driver.get(url)
        except Exception as exc:
            _log_warning(f"[WARN] selenium navigation failed: {exc} ({url})")
        time.sleep(2)
        deadline = time.time() + self.wait_seconds
        content_deadline = time.time() + self.content_wait_seconds
        html = self.driver.page_source
        best_html = None
        while time.time() < deadline:
            if _page_looks_ready(html):
                best_html = html
            if _is_generic_bot_challenge(html):
                if best_html is not None:
                    html = best_html
                    break
                time.sleep(2)
                html = self.driver.page_source
                continue
            if best_html is not None:
                html = best_html
                break
            if time.time() < content_deadline:
                time.sleep(1)
                html = self.driver.page_source
                continue
            break
        return _SeleniumResponse(html)

    def close(self):
        try:
            self.driver.quit()
        except Exception:
            pass


_selenium_client_instance: Optional[_SeleniumClient] = None


def _get_selenium_client() -> _SeleniumClient:
    global _selenium_client_instance
    if _selenium_client_instance is None:
        _selenium_client_instance = _SeleniumClient()
    return _selenium_client_instance


def _close_selenium_client():
    global _selenium_client_instance
    if _selenium_client_instance is not None:
        _selenium_client_instance.close()
        _selenium_client_instance = None


atexit.register(_close_selenium_client)


def _run_with_selenium(extractor, url: str):
    client = _get_selenium_client()
    return extractor(url, client)


def _log_warning(message: str):
    print(message)


def _get_price_with_source(
    url: str, client: httpx.Client
) -> tuple[Optional[float], str]:
    kind = url.split("/")[2]
    extract_price = get_price_extractor(kind)
    used_source = "http"
    try:
        price = extract_price(url, client)
    except Exception as exc:
        if _selenium_fallback_enabled():
            used_source = "selenium"
            try:
                price = _run_with_selenium(extract_price, url)
            except Exception as selenium_exc:
                _log_warning(
                    f"[WARN] {kind} price fetch failed via selenium: {selenium_exc} ({url})"
                )
                raise
        else:
            _log_warning(f"[WARN] {kind} price fetch failed via http: {exc} ({url})")
            raise
    return price, used_source


class Modules:
    def __init__(self):
        self.modules = []
        current_dir = Path(__file__).parent
        module_files = Path(current_dir).rglob("*.py")
        for module_file in module_files:
            module_name = module_file.stem
            if module_name == "__init__":
                continue
            module = importlib.import_module(f".{module_name}", __package__)
            if hasattr(module, "SITE"):
                self.modules.append(module)

    def __getitem__(self, key):
        for m in self.modules:
            if m.SITE in key:
                return m


def get_price_extractor(site: str) -> PriceExtractor:
    module = Modules()[site]
    if module is None:
        raise SiteNotSupported(site)
    return module.get_price


def get_status_extractor(site: str) -> StatusExtractor | None:
    module = Modules()[site]
    if module is None:
        raise SiteNotSupported(site)
    return getattr(module, "get_status", None)


def get_price(url: str, client: Optional[httpx.Client] = None) -> float:
    should_create_local_client = client is None
    if should_create_local_client:
        client = httpx.Client()
    price, source = _get_price_with_source(url, client)
    if price is None:
        kind = url.split("/")[2]
        _log_warning(f"[WARN] {kind} price missing via {source} ({url})")
    if should_create_local_client:
        client.close()  # type: ignore
    return price


def get_status(
    url: str, client: Optional[httpx.Client] = None
) -> Tuple[Optional[float], Optional[bool]]:
    should_create_local_client = client is None
    if should_create_local_client:
        client = httpx.Client()
    kind = url.split("/")[2]
    extract_status = get_status_extractor(kind)
    used_source = "http"
    if extract_status is not None:
        try:
            result = extract_status(url, client)
        except Exception:
            if _selenium_fallback_enabled():
                used_source = "selenium"
                result = _run_with_selenium(extract_status, url)
            else:
                raise
        if _selenium_fallback_enabled() and result == (None, None):
            used_source = "selenium"
            result = _run_with_selenium(extract_status, url)
    else:
        price, used_source = _get_price_with_source(url, client)
        result = (price, True)
    if should_create_local_client:
        client.close()  # type: ignore
    price, available = result
    if price is None or available is None:
        missing = []
        if price is None:
            missing.append("price")
        if available is None:
            missing.append("availability")
        _log_warning(
            f"[WARN] {kind} missing {', '.join(missing)} via {used_source} ({url})"
        )
    return result


def get_item_price_with_retries(
    url: str, max_retires: int = 10, client: Optional[httpx.Client] = None
) -> float:
    retries = max_retires
    exception = Exception("error")
    while retries > 0:
        try:
            price = get_price(url, client)
            break
        except SiteNotSupported:
            raise
        except ManualCheckRequired:
            raise
        except Exception as e:
            exception = e
            retries -= 1
    else:
        raise exception
    return price


def get_item_status_with_retries(
    url: str, max_retires: int = 10, client: Optional[httpx.Client] = None
) -> Tuple[Optional[float], Optional[bool]]:
    retries = max_retires
    exception = Exception("error")
    while retries > 0:
        try:
            status = get_status(url, client)
            break
        except SiteNotSupported:
            raise
        except ManualCheckRequired:
            raise
        except Exception as e:
            exception = e
            retries -= 1
    else:
        raise exception
    return status

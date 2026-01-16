from pathlib import Path
import importlib
import os
import time
import atexit
import configparser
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


def _resolve_profile_from_ini(profile_name: str) -> Optional[str]:
    base_dir = Path.home() / ".mozilla" / "firefox"
    ini_path = base_dir / "profiles.ini"
    if not ini_path.is_file():
        return None
    parser = configparser.RawConfigParser()
    parser.read(ini_path)
    profiles = []
    for section in parser.sections():
        if not section.startswith("Profile"):
            continue
        name = parser.get(section, "Name", fallback="")
        path_value = parser.get(section, "Path", fallback="")
        if not path_value:
            continue
        is_relative = parser.get(section, "IsRelative", fallback="1") == "1"
        full_path = base_dir / path_value if is_relative else Path(path_value)
        profiles.append((name, path_value, full_path))
        if profile_name in (name, path_value, full_path.name):
            return str(full_path)
    if profile_name in ("default", "default-esr"):
        for section in parser.sections():
            if section.startswith("Install"):
                default_path = parser.get(section, "Default", fallback="")
                if default_path:
                    candidate = base_dir / default_path
                    if candidate.is_dir():
                        return str(candidate)
        for section in parser.sections():
            if section.startswith("Profile") and parser.get(section, "Default", fallback="0") == "1":
                path_value = parser.get(section, "Path", fallback="")
                if not path_value:
                    continue
                is_relative = parser.get(section, "IsRelative", fallback="1") == "1"
                full_path = base_dir / path_value if is_relative else Path(path_value)
                return str(full_path)
    return None


def _selenium_profile_path() -> Optional[str]:
    raw = os.getenv("GLOBAL_SELENIUM_PROFILE", "").strip()
    if not raw:
        return None
    expanded = os.path.expanduser(os.path.expandvars(raw))
    path = Path(expanded)
    if path.is_dir():
        return str(path)
    if not path.is_absolute():
        candidate = Path.home() / ".mozilla" / "firefox" / expanded
        if candidate.is_dir():
            return str(candidate)
    resolved = _resolve_profile_from_ini(expanded)
    if resolved:
        return resolved
    print(f"[WARN] selenium profile not found: {raw}")
    return None


def _selenium_lightweight_enabled() -> bool:
    flag = os.getenv("GLOBAL_SELENIUM_LIGHTWEIGHT", "").lower()
    return flag in ("1", "true", "yes", "on")


def _selenium_page_load_strategy() -> str:
    value = os.getenv("GLOBAL_SELENIUM_PAGELOAD_STRATEGY", "normal").lower()
    if value in ("normal", "eager", "none"):
        return value
    return "normal"


def _global_http_timeout() -> Optional[float]:
    value = os.getenv("GLOBAL_HTTP_TIMEOUT", "").strip()
    if not value:
        return None
    try:
        return float(value)
    except ValueError:
        return None


class _TimeoutHttpClient:
    def __init__(self, client: httpx.Client, timeout: float):
        self._client = client
        self._timeout = timeout

    def request(self, *args, **kwargs):
        kwargs["timeout"] = self._timeout
        return self._client.request(*args, **kwargs)

    def get(self, *args, **kwargs):
        kwargs["timeout"] = self._timeout
        return self._client.get(*args, **kwargs)

    def post(self, *args, **kwargs):
        kwargs["timeout"] = self._timeout
        return self._client.post(*args, **kwargs)

    def close(self):
        return self._client.close()

    def __enter__(self):
        self._client.__enter__()
        return self

    def __exit__(self, exc_type, exc, tb):
        return self._client.__exit__(exc_type, exc, tb)

    def __getattr__(self, name):
        return getattr(self._client, name)


def _apply_global_http_timeout(client: httpx.Client):
    timeout = _global_http_timeout()
    if timeout is None:
        return client
    if hasattr(client, "driver"):
        return client
    if isinstance(client, _TimeoutHttpClient):
        return client
    return _TimeoutHttpClient(client, timeout)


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


_PROFILE_PREFS = {
    "browser.privatebrowsing.autostart": False,
    "places.history.enabled": True,
}


def _apply_profile_prefs(profile, options):
    for key, value in _PROFILE_PREFS.items():
        options.set_preference(key, value)
        if profile is not None:
            profile.set_preference(key, value)
    if profile is not None:
        profile.update_preferences()


def _force_profile_user_prefs(profile_path: str) -> None:
    profile_dir = Path(profile_path)
    if not profile_dir.is_dir():
        return
    user_js = profile_dir / "user.js"
    existing_lines = []
    if user_js.is_file():
        existing_lines = user_js.read_text().splitlines()
    filtered = []
    for line in existing_lines:
        stripped = line.strip()
        if any(stripped.startswith(f'user_pref("{key}"') for key in _PROFILE_PREFS):
            continue
        filtered.append(line)
    for key, value in _PROFILE_PREFS.items():
        js_value = "true" if value is True else "false"
        filtered.append(f'user_pref("{key}", {js_value});')
    user_js.write_text("\n".join(filtered) + "\n")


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
            _force_profile_user_prefs(profile_path)
            _apply_profile_prefs(None, options)
            if lightweight:
                _apply_lightweight_prefs(None, options)
            options.add_argument("-profile")
            options.add_argument(profile_path)
            options.add_argument("-no-remote")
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
    client = _apply_global_http_timeout(client)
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
    client = _apply_global_http_timeout(client)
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
    client = _apply_global_http_timeout(client)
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

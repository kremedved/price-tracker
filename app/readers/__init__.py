from pathlib import Path
import importlib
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
    kind = url.split("/")[2]
    extract_price = get_price_extractor(kind)
    price = extract_price(url, client)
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
    if extract_status is not None:
        result = extract_status(url, client)
    else:
        result = (get_price(url, client), True)
    if should_create_local_client:
        client.close()  # type: ignore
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

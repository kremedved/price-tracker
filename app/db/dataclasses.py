from datetime import datetime
from dataclasses import dataclass, field
from typing import Dict, List, Optional
from copy import deepcopy


@dataclass
class Item:
    name: str
    urls: List[str] = field(default_factory=list)
    prices: Dict[str, Optional[float]] = field(default_factory=dict)
    image_url: Optional[str] = None
    link_url: Optional[str] = None
    availability: Dict[str, bool] = field(default_factory=dict)
    availability_pending: Dict[str, Optional[bool]] = field(default_factory=dict)
    notify_out_of_stock: bool = True
    last_fetch: Optional[str] = None

    def __init__(
        self,
        name: str,
        url: Optional[str] = None,
        urls: Optional[List[str]] = None,
        prices: Optional[object] = None,
        last_price: Optional[float] = None,
        image_url: Optional[str] = None,
        imageUrl: Optional[str] = None,
        link_url: Optional[str] = None,
        linkUrl: Optional[str] = None,
        availability: Optional[Dict[str, bool]] = None,
        availability_pending: Optional[Dict[str, Optional[bool]]] = None,
        notify_out_of_stock: Optional[bool] = True,
        last_fetch: Optional[str] = None,
    ):
        self.name = name
        self.image_url = image_url or imageUrl
        self.link_url = link_url or linkUrl
        if urls is None:
            if url:
                urls = [url]
            elif isinstance(prices, dict):
                urls = list(prices.keys())
            else:
                urls = []
        self.urls = list(dict.fromkeys(urls))

        self.last_fetch = last_fetch

        def parse_timestamp(value: object) -> Optional[datetime]:
            if not isinstance(value, str):
                return None
            raw = value.rstrip("Z")
            try:
                return datetime.fromisoformat(raw)
            except ValueError:
                return None

        def consider_fetch(value: Optional[str]):
            if not value:
                return
            if self.last_fetch is None:
                self.last_fetch = value
                return
            current = parse_timestamp(self.last_fetch)
            candidate = parse_timestamp(value)
            if current is None or candidate is None:
                return
            if candidate > current:
                self.last_fetch = value

        prices_by_url: Dict[str, Optional[float]] = {}
        if isinstance(prices, dict):
            for price_url, price_value in prices.items():
                if isinstance(price_value, list):
                    if price_value:
                        last_entry = price_value[-1]
                        if isinstance(last_entry, (list, tuple)) and len(last_entry) >= 2:
                            prices_by_url[price_url] = float(last_entry[1])
                            if isinstance(last_entry[0], str):
                                consider_fetch(last_entry[0])
                        else:
                            prices_by_url[price_url] = None
                    else:
                        prices_by_url[price_url] = None
                elif isinstance(price_value, (int, float)):
                    prices_by_url[price_url] = float(price_value)
                else:
                    prices_by_url[price_url] = None
        elif isinstance(prices, list) and url:
            if prices:
                last_entry = prices[-1]
                if isinstance(last_entry, (list, tuple)) and len(last_entry) >= 2:
                    prices_by_url[url] = float(last_entry[1])
                    if isinstance(last_entry[0], str):
                        consider_fetch(last_entry[0])
                else:
                    prices_by_url[url] = None
            else:
                prices_by_url[url] = None

        for url_value in self.urls:
            prices_by_url.setdefault(url_value, None)
        self.prices = prices_by_url

        availability_by_url: Dict[str, bool] = {}
        if isinstance(availability, dict):
            availability_by_url = deepcopy(availability)
        self.availability = availability_by_url
        pending_by_url: Dict[str, Optional[bool]] = {}
        if isinstance(availability_pending, dict):
            pending_by_url = deepcopy(availability_pending)
        self.availability_pending = pending_by_url
        self.notify_out_of_stock = True if notify_out_of_stock is None else notify_out_of_stock

        if last_price is not None and self.urls:
            self.add_price(self.urls[0], last_price)

    @property
    def price(self) -> float:
        if not self.urls:
            return 0.0
        value = self.latest_price(self.urls[0])
        return value if value is not None else 0.0

    @price.setter
    def price(self, value: float):
        if not self.urls:
            return
        self.add_price(self.urls[0], value)

    def add_url(self, url: str):
        if url not in self.urls:
            self.urls.append(url)
        self.prices.setdefault(url, None)

    def add_price(self, url: str, value: float, timestamp: Optional[str] = None):
        if timestamp is None:
            timestamp = datetime.now().replace(microsecond=0).isoformat() + "Z"
        self.add_url(url)
        self.prices[url] = value
        self.last_fetch = timestamp

    def set_availability(self, url: str, available: Optional[bool]):
        if available is None:
            return
        self.add_url(url)
        self.availability[url] = available

    def get_availability(self, url: str) -> Optional[bool]:
        return self.availability.get(url)

    def get_availability_pending(self, url: str) -> Optional[bool]:
        return self.availability_pending.get(url)

    def set_availability_pending(self, url: str, pending: Optional[bool]):
        if pending is None:
            self.availability_pending.pop(url, None)
            return
        self.availability_pending[url] = pending

    def latest_price(self, url: str) -> Optional[float]:
        return self.prices.get(url)

    def latest_timestamp(self, url: str) -> Optional[str]:
        return self.last_fetch

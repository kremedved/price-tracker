from datetime import datetime
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple
from copy import deepcopy


@dataclass
class Item:
    name: str
    urls: List[str] = field(default_factory=list)
    prices: Dict[str, List[Tuple[str, float]]] = field(default_factory=dict)
    image_url: Optional[str] = None
    link_url: Optional[str] = None
    availability: Dict[str, bool] = field(default_factory=dict)
    availability_pending: Dict[str, Optional[bool]] = field(default_factory=dict)
    notify_out_of_stock: bool = True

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

        prices_by_url: Dict[str, List[Tuple[str, float]]] = {}
        if isinstance(prices, dict):
            prices_by_url = deepcopy(prices)
        elif isinstance(prices, list) and url:
            prices_by_url[url] = deepcopy(prices)

        for url_value in self.urls:
            prices_by_url.setdefault(url_value, [])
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
        return self.latest_price(self.urls[0])

    @price.setter
    def price(self, value: float):
        if not self.urls:
            return
        self.add_price(self.urls[0], value)

    def add_url(self, url: str):
        if url not in self.urls:
            self.urls.append(url)
        self.prices.setdefault(url, [])

    def add_price(self, url: str, value: float, timestamp: Optional[str] = None):
        if timestamp is None:
            timestamp = datetime.now().replace(microsecond=0).isoformat() + "Z"
        self.add_url(url)
        self.prices[url].append((timestamp, value))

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

    def latest_price(self, url: str) -> float:
        history = self.prices.get(url, [])
        return history[-1][1] if history else 0.0

    def latest_timestamp(self, url: str) -> Optional[str]:
        history = self.prices.get(url, [])
        return history[-1][0] if history else None

from http.server import HTTPServer, BaseHTTPRequestHandler
import hashlib
import json
import os
from urllib.parse import urlparse, parse_qs, unquote
import httpx
from app.db import item_service, item_repo, Item
from app.readers import get_item_status_with_retries, ManualCheckRequired, SiteNotSupported
from typing import Union


def _normalize_urls(data: dict) -> list[str]:
    urls = data.get("urls")
    if isinstance(urls, str):
        urls = [urls]
    if not urls and data.get("url"):
        urls = [data["url"]]
    if not urls:
        return []
    return [url for url in urls if isinstance(url, str) and url.strip()]


def _image_cache_dir() -> str:
    return os.path.join(os.path.dirname(item_repo.db_path), "images")


def _image_cache_paths(url: str) -> tuple[str, str]:
    cache_key = hashlib.sha256(url.encode("utf-8")).hexdigest()
    cache_dir = _image_cache_dir()
    image_path = os.path.join(cache_dir, f"{cache_key}.bin")
    meta_path = os.path.join(cache_dir, f"{cache_key}.json")
    return image_path, meta_path


def _fetch_and_cache_image(url: str) -> tuple[bytes, str]:
    response = httpx.get(
        url,
        follow_redirects=True,
        timeout=20.0,
        headers={"User-Agent": "PriceWatch image fetcher"},
    )
    response.raise_for_status()
    content_type = response.headers.get("content-type", "application/octet-stream")
    content_type = content_type.split(";")[0].strip()
    return response.content, content_type


def _load_cached_image(url: str) -> tuple[bytes | None, str | None]:
    image_path, meta_path = _image_cache_paths(url)
    if os.path.exists(image_path) and os.path.exists(meta_path):
        with open(meta_path, "r") as meta_fp:
            meta = json.load(meta_fp)
        with open(image_path, "rb") as image_fp:
            return image_fp.read(), meta.get("content_type")
    return None, None


def _save_cached_image(url: str, content: bytes, content_type: str):
    image_path, meta_path = _image_cache_paths(url)
    cache_dir = os.path.dirname(image_path)
    if not os.path.exists(cache_dir):
        os.makedirs(cache_dir)
    with open(image_path, "wb") as image_fp:
        image_fp.write(content)
    with open(meta_path, "w") as meta_fp:
        json.dump({"content_type": content_type}, meta_fp)


def _try_fetch_status(url: str) -> tuple[float | None, bool | None] | None:
    try:
        return get_item_status_with_retries(url)
    except SiteNotSupported:
        raise
    except ManualCheckRequired as exc:
        print(exc)
        return None
    except Exception as exc:
        print(f"Failed to fetch price for {url}: {exc}")
        return None


def fetch_price_and_add_item(
    name: str,
    urls: list[str],
    image_url: str | None = None,
    link_url: str | None = None,
    notify_out_of_stock: bool = True,
):
    deduped_urls = list(dict.fromkeys(urls))
    item = Item(
        name=name,
        urls=deduped_urls,
        image_url=image_url,
        link_url=link_url,
        notify_out_of_stock=notify_out_of_stock,
    )
    for url in deduped_urls:
        status = _try_fetch_status(url)
        if status is not None:
            price, available = status
            if price is not None:
                item.add_price(url, price)
            if available is not None:
                item.set_availability(url, available)
    item_service.add_item(item)


def update_item_and_fetch_price(
    item_index: int,
    name: str,
    urls: list[str],
    image_url: str | None = None,
    link_url: str | None = None,
    notify_out_of_stock: bool = True,
):
    items = item_service.get_items()
    item = items[item_index]
    deduped_urls = list(dict.fromkeys(urls))
    removed_urls = set(item.urls) - set(deduped_urls)
    for url in removed_urls:
        item.prices.pop(url, None)
        item.availability.pop(url, None)
        item.availability_pending.pop(url, None)
    item.urls = deduped_urls
    for url in deduped_urls:
        if item.prices.get(url) is None:
            status = _try_fetch_status(url)
            if status is not None:
                price, available = status
                if price is not None:
                    item.add_price(url, price)
                if available is not None:
                    item.set_availability(url, available)
    item.name = name
    item.image_url = image_url
    item.link_url = link_url
    item.notify_out_of_stock = notify_out_of_stock
    item_service.update_item(item_index, item)


class SimpleWebServer(BaseHTTPRequestHandler):
    def __send_response(
        self,
        response_code: int,
        response: Union[str, bytes],
        headers: dict[str, str] | None = None,
    ):
        self.send_response(response_code)
        if headers:
            for key, value in headers.items():
                self.send_header(key, value)
        self.end_headers()
        if isinstance(response, str):
            response = response.encode("utf-8")
        self.wfile.write(response)

    def do_GET(self):
        parsed = urlparse(self.path)
        path = parsed.path.strip("/")
        if path == "image":
            try:
                query = parse_qs(parsed.query)
                raw_url = query.get("url", [None])[0]
                if not raw_url:
                    self.__send_response(400, "Missing url")
                    return
                image_url = unquote(raw_url)
                cached, content_type = _load_cached_image(image_url)
                if cached is None:
                    content, content_type = _fetch_and_cache_image(image_url)
                    _save_cached_image(image_url, content, content_type)
                    cached = content
                headers = {
                    "Content-Type": content_type or "application/octet-stream",
                    "Cache-Control": "public, max-age=86400",
                }
                self.__send_response(200, cached, headers=headers)
            except Exception as exc:
                self.__send_response(502, f"Image fetch failed: {exc}")
            return
        try:
            if path == "items":
                data_to_send = json.dumps(item_repo.get_items_json())
                self.__send_response(200, data_to_send)
                return
            file_path = os.path.join(os.path.dirname(__file__), path or "index.html")
            with open(file_path, "rb") as fp:
                self.__send_response(200, fp.read())
        except FileNotFoundError:
            self.__send_response(404, "File not found!")

    def do_PUT(self):
        content_length = int(self.headers["Content-Length"])
        put_data = self.rfile.read(content_length)

        data = json.loads(put_data)
        urls = _normalize_urls(data)
        if not urls:
            self.__send_response(400, "Must provide at least one URL")
            return
        image_url = data.get("image_url") or data.get("imageUrl")
        link_url = data.get("link_url") or data.get("linkUrl")
        notify_out_of_stock = data.get("notify_out_of_stock", True)
        item_index = int(self.path.split("/")[-1])
        try:
            update_item_and_fetch_price(
                item_index, data["name"], urls, image_url, link_url, notify_out_of_stock
            )
        except SiteNotSupported as e:
            self.__send_response(400, str(e))
            return
        self.__send_response(200, "Success")

    def do_POST(self):
        content_length = int(self.headers["Content-Length"])
        post_data = self.rfile.read(content_length)
        data = json.loads(post_data)
        path = self.path.strip("/")
        if path == "items/reorder":
            order = data.get("order")
            items = item_service.get_items()
            if (
                not isinstance(order, list)
                or len(order) != len(items)
                or sorted(order) != list(range(len(items)))
            ):
                self.__send_response(400, "Invalid order payload")
                return
            reordered = [items[i] for i in order]
            item_repo.save_items(reordered)
            self.__send_response(200, "Success")
            return
        urls = _normalize_urls(data)
        if not urls:
            self.__send_response(400, "Must provide at least one URL")
            return
        image_url = data.get("image_url") or data.get("imageUrl")
        link_url = data.get("link_url") or data.get("linkUrl")
        notify_out_of_stock = data.get("notify_out_of_stock", True)
        try:
            fetch_price_and_add_item(
                data["name"], urls, image_url, link_url, notify_out_of_stock
            )
        except SiteNotSupported as e:
            self.__send_response(400, str(e))
            return
        self.__send_response(200, "Success")

    def do_DELETE(self):
        item_index = int(self.path.split("/")[-1])
        item_service.delete_item(item_index)
        self.__send_response(200, "Success")


def run(server_class=HTTPServer, handler_class=SimpleWebServer, port=8700):
    server_address = ("", port)
    httpd = server_class(server_address, handler_class)
    print(f"Starting httpd server on port {port}")
    httpd.serve_forever()


run()

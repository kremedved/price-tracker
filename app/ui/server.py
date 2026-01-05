from http.server import HTTPServer, BaseHTTPRequestHandler
import json
import os
from app.db import item_service, item_repo, Item
from app.readers import get_item_price_with_retries, SiteNotSupported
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


def _try_fetch_price(url: str) -> float | None:
    try:
        return get_item_price_with_retries(url)
    except SiteNotSupported:
        raise
    except Exception as exc:
        print(f"Failed to fetch price for {url}: {exc}")
        return None


def fetch_price_and_add_item(name: str, urls: list[str]):
    deduped_urls = list(dict.fromkeys(urls))
    item = Item(name=name, urls=deduped_urls)
    for url in deduped_urls:
        price = _try_fetch_price(url)
        if price is not None:
            item.add_price(url, price)
    item_service.add_item(item)


def update_item_and_fetch_price(item_index: int, name: str, urls: list[str]):
    items = item_service.get_items()
    item = items[item_index]
    deduped_urls = list(dict.fromkeys(urls))
    removed_urls = set(item.urls) - set(deduped_urls)
    for url in removed_urls:
        item.prices.pop(url, None)
    item.urls = deduped_urls
    for url in deduped_urls:
        if not item.prices.get(url):
            price = _try_fetch_price(url)
            if price is not None:
                item.add_price(url, price)
    item.name = name
    item_service.update_item(item_index, item)


class SimpleWebServer(BaseHTTPRequestHandler):
    def __send_response(self, response_code: int, response: Union[str, bytes]):
        self.send_response(response_code)
        self.end_headers()
        if isinstance(response, str):
            response = response.encode("utf-8")
        self.wfile.write(response)

    def do_GET(self):
        try:
            path = self.path.strip("/")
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
        item_index = int(self.path.split("/")[-1])
        try:
            update_item_and_fetch_price(item_index, data["name"], urls)
        except SiteNotSupported as e:
            self.__send_response(400, str(e))
            return
        self.__send_response(200, "Success")

    def do_POST(self):
        content_length = int(self.headers["Content-Length"])
        post_data = self.rfile.read(content_length)
        data = json.loads(post_data)
        urls = _normalize_urls(data)
        if not urls:
            self.__send_response(400, "Must provide at least one URL")
            return
        try:
            fetch_price_and_add_item(data["name"], urls)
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

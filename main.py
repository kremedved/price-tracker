import os
import random
from time import sleep
from datetime import datetime
import asyncio
import httpx
from app.notifiers import telegram_notifier, demo_notifier
from app.db import item_service
from app.readers import get_item_status_with_retries, ManualCheckRequired

os.environ["PYTHONDONTWRITEBYTECODE"] = "1"

def _url_delay_seconds() -> float:
    fixed = os.getenv("URL_DELAY_SECONDS", "").strip()
    if fixed:
        try:
            return max(0.0, float(fixed))
        except ValueError:
            return 0.0
    min_raw = os.getenv("URL_DELAY_MIN_SECONDS", "").strip()
    max_raw = os.getenv("URL_DELAY_MAX_SECONDS", "").strip()
    if not (min_raw or max_raw):
        return 2.0
    try:
        min_delay = float(min_raw) if min_raw else 0.0
        max_delay = float(max_raw) if max_raw else min_delay
    except ValueError:
        return 2.0
    if max_delay < min_delay:
        min_delay, max_delay = max_delay, min_delay
    return random.uniform(max(0.0, min_delay), max(0.0, max_delay))


async def notify(msg: str):
    try:
        await telegram_notifier.notify(msg)
    except Exception as exc:
        print(f"[WARN] Telegram notify failed: {exc}")


async def main():
    items = item_service.get_items()
    with httpx.Client() as client:
        notified_manual_checks: set[tuple[str, str]] = set()
        for index, item in enumerate(items):
            if not item.urls:
                continue
            for url in item.urls:
                start_time = datetime.now()
                fetch_timestamp = start_time.replace(microsecond=0).isoformat() + "Z"
                print(f"[{start_time}] Checking {item.name} @ {url}...", flush=True)
                try:
                    price, available = get_item_status_with_retries(url, client=client)
                except ManualCheckRequired as exc:
                    print("manual check required", flush=True)
                    continue
                except KeyboardInterrupt:
                    return
                except Exception as exc:
                    print(f"error: {exc}", flush=True)
                    continue
                elapsed = (datetime.now() - start_time).total_seconds()
                if available is True:
                    availability_label = "in stock"
                elif available is False:
                    availability_label = "out of stock"
                else:
                    availability_label = "availability unknown"
                if price is not None:
                    print(f"UAH {price} ({availability_label}) in {elapsed:.1f}s", flush=True)
                else:
                    print(f"no price ({availability_label}) in {elapsed:.1f}s", flush=True)
                sleep(2)
                previous_price = item.latest_price(url)
                if price is not None and previous_price is not None and price != previous_price:
                    print("Price has changed!")
                    msg = (
                        f"Price has changed for {item.name} "
                        + f"at {url} from UAH {previous_price} to UAH {price}."
                    )
                    await notify(msg)
                if price is not None:
                    item.add_price(url, price, fetch_timestamp)

                previous_availability = item.get_availability(url)
                if available is not None:
                    item.set_availability(url, available)
                    item.set_availability_pending(url, None)
                    if (
                        item.notify_out_of_stock
                        and available is False
                        and previous_availability is True
                    ):
                        msg = f"{item.name} is out of stock at {url}."
                        await notify(msg)
                    if (
                        item.notify_out_of_stock
                        and available is True
                        and previous_availability is False
                    ):
                        price_for_message = price
                        if price_for_message is None:
                            price_for_message = item.latest_price(url)
                        if price_for_message is not None:
                            msg = f"{item.name} is back in stock at {url} for UAH {price_for_message}."
                        else:
                            msg = f"{item.name} is back in stock at {url}."
                        await notify(msg)
                sleep(_url_delay_seconds())
            item_service.update_item(index, item)


if __name__ == "__main__":
    asyncio.run(main())

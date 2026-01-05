import os
from time import sleep
from datetime import datetime
import asyncio
import httpx
from app.notifiers import telegram_notifier, demo_notifier
from app.db import item_service
from app.readers import get_item_price_with_retries, ManualCheckRequired

os.environ["PYTHONDONTWRITEBYTECODE"] = "1"


async def notify(msg: str):
    await telegram_notifier.notify(msg)


async def main():
    items = item_service.get_items()
    with httpx.Client() as client:
        notified_manual_checks: set[tuple[str, str]] = set()
        for index, item in enumerate(items):
            if not item.urls:
                continue
            for url in item.urls:
                current_time = datetime.now()
                print(f"[{current_time}] Checking {item.name} @ {url}...", end="")
                try:
                    price = get_item_price_with_retries(url, client=client)
                except ManualCheckRequired as exc:
                    print("manual check required")
                    if (item.name, url) not in notified_manual_checks:
                        await notify(str(exc))
                        notified_manual_checks.add((item.name, url))
                    continue
                except KeyboardInterrupt:
                    return
                except Exception:
                    print("error")
                    continue
                print(f"UAH {price}")
                sleep(2)
                previous_price = item.latest_price(url)
                if price != previous_price:
                    print("Price has changed!")
                    msg = (
                        f"Price has changed for {item.name} "
                        + f"at {url} from UAH {previous_price} to UAH {price}. "
                        + f"Check it out: {url}"
                    )
                    await notify(msg)
                item.add_price(url, price)
            item_service.update_item(index, item)


if __name__ == "__main__":
    asyncio.run(main())

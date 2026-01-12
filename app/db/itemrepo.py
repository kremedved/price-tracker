import os
import json
import shutil
from .dataclasses import Item


def is_data_old_format(data: list[dict]) -> bool:
    if not data:
        return False
    for item in data:
        if "urls" not in item:
            return True
        prices = item.get("prices")
        if isinstance(prices, list):
            return True
        if isinstance(prices, dict) and any(isinstance(value, list) for value in prices.values()):
            return True
        if "last_fetch" not in item:
            return True
    return False


def update_data_to_new_format(data: list[dict]) -> list[dict]:
    return [Item(**item).__dict__ for item in data]


class ItemRepository:
    def __init__(self, db_path: str):
        self.db_path = db_path
        self.backup_path = f"{db_path}.bak"

    def _load_json(self, path: str) -> list[dict]:
        with open(path, "r") as f:
            data = json.load(f)
        return data if isinstance(data, list) else []

    def _atomic_write_json(self, path: str, payload: list[dict]):
        tmp_path = f"{path}.tmp"
        with open(tmp_path, "w") as f:
            json.dump(payload, f)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp_path, path)

    def _backup_current(self):
        if not os.path.exists(self.db_path):
            return
        try:
            shutil.copyfile(self.db_path, self.backup_path)
        except OSError:
            pass

    def get_items_json(self) -> list[dict]:
        items = self.get_items()
        return [item.__dict__ for item in items]

    def get_items(self) -> list[Item]:
        if not os.path.exists(self.db_path):
            return []
        try:
            items = self._load_json(self.db_path)
        except json.JSONDecodeError:
            if not os.path.exists(self.backup_path):
                return []
            try:
                items = self._load_json(self.backup_path)
            except json.JSONDecodeError:
                return []
            self._atomic_write_json(self.db_path, items)
        if is_data_old_format(items):
            items = update_data_to_new_format(items)
            self._atomic_write_json(self.db_path, items)
        return [Item(**item) for item in items]

    def save_items(self, items: list[Item]):
        if not os.path.exists(os.path.dirname(self.db_path)):
            os.makedirs(os.path.dirname(self.db_path))
        payload = [item.__dict__ for item in items]
        self._backup_current()
        self._atomic_write_json(self.db_path, payload)

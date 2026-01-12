import json
import pytest
from datetime import datetime
from unittest.mock import mock_open, patch
from .itemrepo import ItemRepository
from .dataclasses import Item


@pytest.fixture
def sample_items():
    return [
        {
            "name": "Item1",
            "urls": ["http://item1.com"],
            "prices": {"http://item1.com": 10.0},
            "availability": {"http://item1.com": True},
            "availability_pending": {},
            "image_url": None,
            "link_url": None,
            "notify_out_of_stock": True,
            "last_fetch": "2021-10-15T13:00:19Z",
        }
    ]


def test_get_items_when_file_exists(sample_items):
    with patch("builtins.open", mock_open(read_data=json.dumps(sample_items))), patch(
        "os.path.exists", return_value=True
    ):
        repo = ItemRepository("dummy_path")
        items = repo.get_items()
        assert len(items) == 1
        assert items[0].name == "Item1"


def test_save_items(sample_items):
    items = [Item(**item) for item in sample_items]
    repo = ItemRepository("dummy_path")
    with patch.object(repo, "_backup_current") as backup_mock, patch.object(
        repo, "_atomic_write_json"
    ) as write_mock:
        repo.save_items(items)
        backup_mock.assert_called_once()
        write_mock.assert_called_once_with("dummy_path", sample_items)


def test_can_get_items_as_json(sample_items):
    with patch("builtins.open", mock_open(read_data=json.dumps(sample_items))), patch(
        "os.path.exists", return_value=True
    ):
        repo = ItemRepository("dummy_path")
        assert repo.get_items_json() == sample_items


def test_get_items_when_file_does_not_exist_returns_blank_list():
    with patch("os.path.exists", return_value=False):
        repo = ItemRepository("dummy_path")
        items = repo.get_items()
        assert items == []


def test_create_dir_if_not_exists():
    repo = ItemRepository("data/dummy_path")
    with patch("os.path.exists", return_value=False), patch("os.makedirs") as m, patch.object(
        repo, "_backup_current"
    ), patch.object(repo, "_atomic_write_json") as write_mock:
        repo.save_items([])
        m.assert_called_once_with("data")
        write_mock.assert_called_once()


def test_can_get_latest_price():
    url = "http://example.com"
    prices = {
        url: [("2021-10-15T13:00:12", 10.0), ("2021-10-15T14:00:12", 15.0)]
    }
    availability = {url: True}
    item = Item(name="item1", urls=[url], prices=prices, availability=availability)
    assert item.prices == {url: 15.0}
    assert item.last_fetch == "2021-10-15T14:00:12"


def test_setting_price_updates_last_price_and_fetch_time():
    url = "http://example.com"
    item = Item(name="item1", urls=[url])
    with patch("app.db.dataclasses.datetime") as mock_datetime:
        assert item.prices[url] is None
        mock_datetime.now.return_value = datetime(2021, 10, 15, 13, 0, 19)
        item.price = 10.0
        mock_datetime.now.return_value = datetime(2021, 10, 15, 15, 0, 19)
        item.price = 8.99
        assert item.prices[url] == 8.99
        assert item.last_fetch == "2021-10-15T15:00:19Z"


def test_can_get_current_price_for_item():
    url = "http://example.com"
    prices = {url: [("2021-10-15T13:00:12Z", 10.0), ("2021-10-15T14:00:12Z", 15.0)]}
    availability = {url: True}
    item = Item(name="item1", urls=[url], prices=prices, availability=availability)
    assert item.latest_price(url) == 15.0

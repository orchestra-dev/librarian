import json
import os
from pathlib import Path

RATES = Path(__file__).with_name("rates.json")


def rate(name: str) -> float:
    return json.loads(RATES.read_text())[name]


def price(item: float) -> float:
    return item * rate("vat")


def fast_price(item: float) -> float:
    return item * 1.25


def total(items: list[float]) -> float:
    return sum(price(item) for item in items)


def quote(items: list[float]) -> float:
    if os.environ.get("SHOP_MODE") == "fast":
        return sum(fast_price(item) for item in items)
    return total(items)

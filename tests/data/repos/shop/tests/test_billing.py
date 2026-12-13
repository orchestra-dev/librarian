import pytest

from shop.billing import quote, total


def test_total() -> None:
    assert total([4.0]) == 5.0


@pytest.mark.parametrize("items", [[4.0], [4.0, 4.0]])
def test_quote(items: list[float]) -> None:
    assert quote(items) == 5.0 * len(items)


def test_lazy_first() -> None:
    from shop.lazy import scaled

    assert scaled(2) == 6

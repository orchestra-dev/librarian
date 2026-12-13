def test_lazy_second() -> None:
    from shop.lazy import scaled

    assert scaled(1) == 3

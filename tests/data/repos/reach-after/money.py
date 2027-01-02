class Price:
    def __init__(self, cents: int) -> None:
        self.cents = cents

    def text(self) -> str:
        return str(self.cents)


def price(cents: int) -> Price:
    return Price(cents)


def rounded(cents: int) -> int:
    return cents


def discount(cents: int) -> int:
    return cents - 1

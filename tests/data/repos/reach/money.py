class Price:
    def __init__(self, cents: int) -> None:
        self.cents = cents

    def label(self) -> str:
        return str(self.cents)


def price(cents: int) -> Price:
    return Price(cents)


def rounded(cents: int) -> int:
    return cents

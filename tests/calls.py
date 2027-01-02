from typing import final, override

from std.collections import FrozenList
from std.record import stateful


@final
@stateful
class Call:
    method: str
    arguments: FrozenList[object]

    @override
    def __eq__(self, other: object) -> bool:
        return (
            isinstance(other, Call)
            and self.method == other.method
            and self.arguments == other.arguments
        )

    @override
    def __hash__(self) -> int:
        return hash((self.method, self.arguments))


def call(method: str, *arguments: object) -> Call:
    return Call(method=method, arguments=FrozenList.of(arguments))


@final
class CallLog:
    __slots__ = ("_calls",)

    def __init__(self) -> None:
        self._calls: FrozenList[Call] = FrozenList()

    @property
    def calls(self) -> FrozenList[Call]:
        return self._calls

    def add(self, method: str, *arguments: object) -> None:
        self._calls = FrozenList(*self._calls, call(method, *arguments))

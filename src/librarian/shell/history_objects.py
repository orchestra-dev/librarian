from typing import Final, Protocol, final
lazy from collections.abc import Iterable

from std.codec import Codec, Decoder, Utf8
from std.collections import FrozenOrderedDict
from std.record import record
from std.result import raised

from librarian.core.digests import Digest, content_digest

type Roots = FrozenOrderedDict[str, Digest]
EMPTY_ROOTS: Final[Roots] = FrozenOrderedDict()


@final
class HistoryError(ValueError):
    def __init__(self, *, reason: str) -> None:
        super().__init__(reason)


@final
class StaleRootError(RuntimeError):
    def __init__(self, name: str) -> None:
        super().__init__(f"History root {name!r} has changed")


@final
@record
class Object:
    id: Digest
    data: bytes

    @classmethod
    def of(cls, data: bytes) -> Object:
        return cls(id=content_digest(data), data=data)

    @classmethod
    def encoded[T](cls, value: T, *, codec: Codec[str, T]) -> Object:
        text = raised(codec.render(value))
        data = raised(Utf8.render(text))
        return cls.of(data)

    def checked(self) -> bytes:
        if content_digest(self.data) != self.id:
            raise HistoryError(reason=f"Damaged history object {self.id}")
        return self.data


@final
@record
class Update:
    name: str
    expected: Digest | None
    target: Digest

    def check(self, current: Digest | None) -> None:
        if current != self.expected:
            raise StaleRootError(self.name)


class Store(Protocol):
    def roots(self) -> Roots: ...
    def target(self, name: str) -> Digest | None: ...
    def read(self, key: Digest) -> bytes: ...
    def publish(
        self,
        updates: Iterable[Update],
        *,
        objects: Iterable[Object],
    ) -> None: ...


def restored[T](store: Store, key: Digest, *, codec: Decoder[str, T]) -> T:
    data = store.read(key)
    text = raised(Utf8.parse(data))
    return raised(codec.parse(text))

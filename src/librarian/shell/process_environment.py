from typing import Protocol
lazy from collections.abc import Iterable


class EnvironmentVariables(Protocol):
    def get(self, key: str, /) -> str | None: ...


class ProcessEnvironment(Protocol):
    def get(self, key: str, /) -> str | None: ...

    def items(self) -> Iterable[tuple[str, str]]: ...

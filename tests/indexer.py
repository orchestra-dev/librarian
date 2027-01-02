from pathlib import Path
from typing import Final

from std.collections import FrozenList
from std.effect import settled
from std.record import record
from std.result import Ok
lazy from std.effect import Effect

from librarian.core.indexers import NO_ENVIRONMENT, IndexPlan, PythonEnvironment

PRICE: Final = "def price(x: int) -> int:\n    return x + 1\n"


DISCOUNTED: Final = PRICE.replace("x + 1", "x - 1")


def fixture_environment(
    _root: Path,
    /,
    *,
    plan: IndexPlan,
) -> Effect[PythonEnvironment]:
    _ = plan
    return settled(Ok(NO_ENVIRONMENT))


def compiled(*parts: bytes) -> Effect[FrozenList[bytes]]:
    outputs = FrozenList(*parts)
    return settled(Ok(outputs))


@record
class RecordedIndex:
    data: bytes

    @staticmethod
    def prepare(root: Path, /, *, plan: IndexPlan) -> Effect[PythonEnvironment]:
        return fixture_environment(root, plan=plan)

    def index(
        self,
        _root: Path,
        /,
        **_options: object,
    ) -> Effect[FrozenList[bytes]]:
        return compiled(self.data)

    def index_dependency(
        self,
        _root: Path,
        /,
        *,
        output: Path,
        **_options: object,
    ) -> Effect[None]:
        _ = output.write_bytes(self.data)
        return settled(Ok(None))


EMPTY_INDEX: Final = RecordedIndex(data=b"")

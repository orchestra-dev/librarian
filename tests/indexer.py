from pathlib import Path
from typing import Final

from std.collections import FrozenList
from std.record import record

from librarian.core.indexers import NO_ENVIRONMENT, IndexPlan, PythonEnvironment

PRICE: Final = "def price(x: int) -> int:\n    return x + 1\n"


DISCOUNTED: Final = PRICE.replace("x + 1", "x - 1")


def fixture_environment(
    _root: Path,
    /,
    *,
    plan: IndexPlan,
) -> PythonEnvironment:
    _ = plan
    return NO_ENVIRONMENT


@record
class RecordedIndex:
    data: bytes

    @staticmethod
    def prepare(root: Path, /, *, plan: IndexPlan) -> PythonEnvironment:
        return fixture_environment(root, plan=plan)

    def index(
        self,
        _root: Path,
        /,
        **_options: object,
    ) -> FrozenList[bytes]:
        return FrozenList(self.data)

    def index_dependency(
        self,
        _root: Path,
        /,
        *,
        output: Path,
        **_options: object,
    ) -> None:
        _ = output.write_bytes(self.data)


EMPTY_INDEX: Final = RecordedIndex(data=b"")

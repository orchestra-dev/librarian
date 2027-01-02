from enum import StrEnum, auto
from typing import Final, final
lazy from collections.abc import Iterable

from std.collections import (
    FrozenList,
    FrozenOrderedDict,
    FrozenOrderedSet,
)
from std.consumers import grouped
from std.record import record

from librarian.core.digests import Digest
lazy from librarian.core.symbols import Function, Symbol, SymbolId


class InventoryStatus(StrEnum):
    MISSING = auto()
    UNREADABLE = auto()
    PARTIAL = auto()
    OUTDATED = auto()
    COMPLETE = auto()


@final
@record
class PytestInvocation:
    directory: str
    arguments: FrozenList[str]
    targets: FrozenList[str]
    version: str


@final
@record
class CollectedCase:
    node: str
    test: SymbolId | None


class CollectionResult(StrEnum):
    COMPLETE = auto()
    PARTIAL = auto()


@final
@record
class RunnerInventory:
    snapshot: Digest
    invocation: PytestInvocation
    status: CollectionResult
    cases: FrozenList[CollectedCase]


@final
@record
class InventoryReport:
    status: InventoryStatus
    invocation: PytestInvocation
    case_count: int = 0
    function_count: int = 0
    unmapped_count: int = 0


@final
@record
class TestInventory:
    report: InventoryReport
    units: FrozenOrderedDict[SymbolId, FrozenList[str]] = FrozenOrderedDict()


DEFAULT_INVENTORY: Final = "default"
STALE_SNAPSHOT: Final = Digest("")
NO_INVOCATION: Final = PytestInvocation(
    directory="", arguments=FrozenList(), targets=FrozenList(), version=""
)
NO_COLLECTION: Final = InventoryReport(
    status=InventoryStatus.MISSING, invocation=NO_INVOCATION
)
NO_INVENTORY: Final = TestInventory(report=NO_COLLECTION)


def _test(pair: tuple[SymbolId, str]) -> SymbolId:
    test, _ = pair
    return test


def assess_inventory(
    inventory: RunnerInventory,
    *,
    snapshot: Digest | None,
    symbols: Iterable[Symbol],
) -> TestInventory:
    if snapshot is None or inventory.snapshot != snapshot:
        return TestInventory(
            report=InventoryReport(
                status=InventoryStatus.OUTDATED, invocation=inventory.invocation
            )
        )
    functions = FrozenOrderedSet.of(
        symbol.id for symbol in symbols if isinstance(symbol, Function)
    )
    cases = FrozenList.of(
        (case.test, case.node)
        for case in inventory.cases
        if case.test is not None and case.test in functions
    )
    unmapped = len(inventory.cases) - len(cases)
    units = FrozenOrderedDict.of_pairs(
        (test, FrozenList.of(node for _, node in rows))
        for test, rows in (cases ^ grouped(by=_test)).items()
    )
    status = (
        InventoryStatus.COMPLETE
        if inventory.status is CollectionResult.COMPLETE and unmapped == 0
        else InventoryStatus.PARTIAL
    )
    return TestInventory(
        report=InventoryReport(
            status=status,
            invocation=inventory.invocation,
            case_count=len(inventory.cases),
            function_count=len(units),
            unmapped_count=unmapped,
        ),
        units=units,
    )

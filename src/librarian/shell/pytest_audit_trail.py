from enum import StrEnum, auto
from itertools import chain
from typing import Final, Literal
lazy from collections.abc import Iterable

from std.codec import Json, Tags
from std.collections import FrozenList, FrozenOrderedDict, FrozenOrderedSet
from std.record import amend, record, to

from librarian.core.digests import FileDigest
from librarian.shell.wire import WireId, WirePath

TRAIL: Final = "LIBRARIAN_PYTEST_READS"
SESSION: Final = "LIBRARIAN_PYTEST_READ_SESSION"
REPOSITORY: Final = "LIBRARIAN_PYTEST_READ_REPOSITORY"
TEST_RESULTS: Final = (0, 1)


class AuditGap(StrEnum):
    TRAIL_UNAVAILABLE = auto()
    SNAPSHOT_CHANGED = auto()
    UNSUPPORTED_RUN = auto()
    SUBPROCESS = auto()
    NATIVE_IO = auto()
    NETWORK = auto()
    UNRESOLVED_PATH = auto()
    CONCURRENT_IO = auto()
    INSTALLED_READS = auto()


@record
class AuditInputs:
    session: str
    files: FrozenList[tuple[WirePath, FileDigest]]
    absent: FrozenList[WirePath]


AUDIT_INPUTS: Final = Json(AuditInputs, tags=Tags.OMITTED)


@record
class FileRead:
    path: WirePath
    test: WireId | None
    module: WirePath | None = None


class CaseResult(StrEnum):
    PASSED = auto()
    FAILED = auto()
    INCOMPLETE = auto()


@record
class Case:
    test: WireId
    result: CaseResult
    gaps: FrozenList[AuditGap] = FrozenList()


@record
class ReadTrail:
    version: Literal[1]
    root: str
    session: str
    status: int
    cases: FrozenList[Case]
    reads: FrozenList[FileRead]
    gaps: FrozenList[AuditGap]


READ_TRAIL: Final = Json(ReadTrail, tags=Tags.OMITTED)


@record
class WorkerTrail:
    ran: FrozenList[str]
    collected: FrozenList[tuple[str, WireId]]
    trail: ReadTrail


WORKER_TRAIL: Final = Json(WorkerTrail, tags=Tags.OMITTED)


def joined(own: ReadTrail, *, workers: Iterable[WorkerTrail]) -> ReadTrail:
    found = FrozenList.of(workers)
    trails = FrozenList.of(each.trail for each in found)
    ran = FrozenOrderedSet.of(chain.from_iterable(each.ran for each in found))
    collected = FrozenOrderedDict.of_pairs(
        chain.from_iterable(each.collected for each in found)
    )
    idle = (
        Case(test=test, result=CaseResult.INCOMPLETE)
        for nodeid, test in collected.items()
        if nodeid not in ran
    )
    seen = FrozenOrderedSet(
        *own.gaps, *(gap for each in trails for gap in each.gaps)
    )
    return amend(
        own,
        to(
            ReadTrail,
            cases=FrozenList(
                *own.cases,
                *chain.from_iterable(each.cases for each in trails),
                *idle,
            ),
            reads=FrozenList(
                *own.reads,
                *chain.from_iterable(each.reads for each in trails),
            ),
            gaps=FrozenList.of(gap for gap in AuditGap if gap in seen),
        ),
    )

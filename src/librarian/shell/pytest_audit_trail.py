from enum import StrEnum, auto
from typing import Final, Literal, final

from std.codec import Json, Tags
from std.collections import FrozenList
from std.record import record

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


@final
@record
class AuditInputs:
    session: str
    files: FrozenList[tuple[WirePath, FileDigest]]
    absent: FrozenList[WirePath]


AUDIT_INPUTS: Final = Json(AuditInputs, tags=Tags.OMITTED)


@final
@record
class FileRead:
    path: WirePath
    test: WireId | None
    module: WirePath | None = None


class CaseResult(StrEnum):
    PASSED = auto()
    FAILED = auto()
    INCOMPLETE = auto()


@final
@record
class Case:
    test: WireId
    result: CaseResult
    gaps: FrozenList[AuditGap] = FrozenList()


@final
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

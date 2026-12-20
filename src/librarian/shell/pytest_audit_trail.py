from enum import StrEnum, auto
from typing import Final, Literal, final

from pydantic import TypeAdapter
from std.record import record

from librarian.core.digests import FileDigest
from librarian.shell.wire import Listed, WireId, WirePath

TRAIL: Final = "LIBRARIAN_PYTEST_READS"
SESSION: Final = "LIBRARIAN_PYTEST_READ_SESSION"
TEST_RESULTS: Final = (0, 1)


class AuditGap(StrEnum):
    TRAIL_UNAVAILABLE = auto()
    SNAPSHOT_CHANGED = auto()
    UNSUPPORTED_RUN = auto()
    SUBPROCESS = auto()
    NATIVE_IO = auto()
    UNRESOLVED_PATH = auto()
    CONCURRENT_IO = auto()


@final
@record
class AuditInputs:
    session: str
    files: Listed[tuple[WirePath, FileDigest]]
    absent: Listed[WirePath]


AUDIT_INPUTS: Final = TypeAdapter(AuditInputs)


@final
@record
class FileRead:
    path: WirePath
    test: WireId | None


class CaseResult(StrEnum):
    PASSED = auto()
    FAILED = auto()
    INCOMPLETE = auto()


@final
@record
class Case:
    test: WireId
    result: CaseResult


@final
@record
class ReadTrail:
    version: Literal[1]
    root: str
    session: str
    status: int
    cases: Listed[Case]
    reads: Listed[FileRead]
    gaps: Listed[AuditGap]


READ_TRAIL: Final = TypeAdapter(ReadTrail)

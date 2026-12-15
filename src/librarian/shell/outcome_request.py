from enum import Enum, auto
from typing import final
lazy from pathlib import Path

from std.record import record


class MigrationRequest(Enum):
    SKIP = auto()
    MIGRATE = auto()


class LegacyNotes(Enum):
    KEEP = auto()
    RETIRE = auto()


@final
@record
class Publication:
    path: Path
    pr: int | None
    promote: int | None
    migrate: MigrationRequest
    retire_legacy: LegacyNotes
    merge_plan: Path | None = None

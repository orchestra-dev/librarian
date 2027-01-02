from enum import Enum, auto
lazy from pathlib import Path

from std.record import record


class IndexTrigger(Enum):
    AUTOMATIC = auto()
    RETRY_FAILED = auto()


@record
class Analysis:
    root: Path
    trigger: IndexTrigger = IndexTrigger.AUTOMATIC

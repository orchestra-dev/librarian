from enum import Enum, auto
from pathlib import Path
from typing import final

from std.record import record


class IndexTrigger(Enum):
    AUTOMATIC = auto()
    RETRY_FAILED = auto()


@final
@record
class Analysis:
    root: Path
    trigger: IndexTrigger = IndexTrigger.AUTOMATIC

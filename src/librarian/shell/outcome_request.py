from enum import Enum, auto
from typing import final
lazy from pathlib import Path

from std.record import record


class Migration(Enum):
    RETAIN_LEGACY = auto()
    RETIRE_LEGACY = auto()


@final
@record
class MainPublication:
    path: Path
    migration: Migration | None = None


@final
@record
class PullPublication:
    path: Path
    number: int


@final
@record
class PromotedPublication:
    path: Path
    number: int
    merge_plan: Path


type Publication = MainPublication | PullPublication | PromotedPublication

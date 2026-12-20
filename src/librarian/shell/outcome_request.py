from typing import final
lazy from pathlib import Path

from std.record import record


@final
@record
class MainPublication:
    path: Path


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

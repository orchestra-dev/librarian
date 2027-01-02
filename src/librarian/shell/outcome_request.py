lazy from pathlib import Path

from std.record import record


@record
class MainPublication:
    path: Path


@record
class PullPublication:
    path: Path
    number: int


@record
class PromotedPublication:
    path: Path
    number: int
    merge_plan: Path


type Publication = MainPublication | PullPublication | PromotedPublication

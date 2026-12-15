from typing import final
lazy from pathlib import Path

from std.record import record


@final
@record
class Publication:
    path: Path
    pr: int | None
    promote: int | None
    migrate: bool
    retire_legacy: bool
    merge_plan: Path | None = None

from pathlib import Path
from typing import final
lazy from collections.abc import Sequence
lazy from pathlib import PurePath

from std.collections import FrozenOrderedDict
from std.record import record

from librarian.core.sync import FileStat
from librarian.shell.infrastructure.shared.files import (
    read_optional,
    stat_optional,
)


@final
@record
class InstalledFiles:
    files: FrozenOrderedDict[str, str]

    def stats(self) -> FrozenOrderedDict[str, FileStat]:
        return FrozenOrderedDict(
            (path, FileStat(mtime_ns=found.st_mtime_ns, size=found.st_size))
            for path, installed in self.files.items()
            if (found := stat_optional(Path(installed))) is not None
        )

    def contents(self, paths: Sequence[str]) -> FrozenOrderedDict[str, bytes]:
        return FrozenOrderedDict(
            (path, data)
            for path in paths
            if (installed := self.files.get(path)) is not None
            and (data := read_optional(Path(installed))) is not None
        )

    def mounted(self, target: PurePath) -> str | None:
        installed = str(Path(target).resolve())
        found = (
            path for path, file in self.files.items() if file == installed
        )
        return next(found, None)

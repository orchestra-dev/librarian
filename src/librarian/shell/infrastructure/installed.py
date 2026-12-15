from pathlib import Path
from typing import Final, final
lazy from collections.abc import Iterable, Iterator
lazy from pathlib import PurePath

from std.collections import FrozenOrderedDict, OrderedMapping

from librarian.core.sync import FileStat
from librarian.shell.infrastructure.shared.files import (
    read_optional,
    resolved,
    stat_optional,
)


@final
class InstalledFiles:
    def __init__(self, *, files: OrderedMapping[str, str]) -> None:
        self.files: Final = FrozenOrderedDict(
            (path, Path(installed)) for path, installed in files.items()
        )

    def stats(self) -> FrozenOrderedDict[str, FileStat]:
        return FrozenOrderedDict(self._stats())

    def _stats(self) -> Iterator[tuple[str, FileStat]]:
        return (
            (path, FileStat(mtime_ns=found.st_mtime_ns, size=found.st_size))
            for path, installed in self.files.items()
            if (found := stat_optional(installed)) is not None
        )

    def contents(self, paths: Iterable[str]) -> FrozenOrderedDict[str, bytes]:
        return FrozenOrderedDict(self._contents(paths))

    def _contents(self, paths: Iterable[str]) -> Iterator[tuple[str, bytes]]:
        return (
            (path, data)
            for path in paths
            if (installed := self.files.get(path)) is not None
            and (data := read_optional(installed)) is not None
        )

    def mounted(self, target: PurePath) -> str | None:
        installed = resolved(Path(target))
        found = (path for path, file in self.files.items() if file == installed)
        return next(found, None)

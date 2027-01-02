from pathlib import Path
from typing import Final, final
lazy from collections.abc import Iterable, Iterator
lazy from pathlib import PurePath

from std.collections import FrozenOrderedDict
lazy from std.collections import OrderedMapping
lazy from std.effect import Effect

from librarian.core.sync import FileStat
from librarian.shell.file_reads import (
    FILE_BYTES,
    observed,
    read_paths,
    stat_paths,
)
from librarian.shell.infrastructure.shared.files import resolved
lazy from librarian.core.dependencies import Dependency


@final
class InstalledFiles:
    def __init__(self, dependencies: Iterable[Dependency]) -> None:
        self.files: Final = FrozenOrderedDict.of_pairs(
            (str(path), Path(dependency.location) / file)
            for dependency in dependencies
            for path, file in dependency.mounts().items()
        )

    def stats(self) -> FrozenOrderedDict[str, FileStat]:
        return FrozenOrderedDict.of_pairs(self._stats())

    def _stats(self) -> Iterator[tuple[str, FileStat]]:
        return (
            (path, FileStat(mtime_ns=found.st_mtime_ns, size=found.st_size))
            for path, found in stat_paths(self.files).items()
        )

    def _wanted(
        self,
        path_names: Iterable[str],
    ) -> OrderedMapping[str, Path]:
        return FrozenOrderedDict.of_pairs(
            (path, installed)
            for path in path_names
            if (installed := self.files.get(path)) is not None
        )

    def reading(
        self,
        path_names: Iterable[str],
    ) -> Effect[OrderedMapping[str, bytes]]:
        return observed(self._wanted(path_names), read=FILE_BYTES)

    def contents(
        self,
        path_names: Iterable[str],
    ) -> FrozenOrderedDict[str, bytes]:
        wanted = self._wanted(path_names)
        return FrozenOrderedDict.of(read_paths(wanted))

    def mounted(self, target: PurePath) -> str | None:
        installed = resolved(Path(target))
        found = (path for path, file in self.files.items() if file == installed)
        return next(found, None)

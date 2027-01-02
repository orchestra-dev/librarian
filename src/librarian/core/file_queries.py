from json import dumps
from pathlib import PurePosixPath
from typing import final
lazy from collections.abc import Iterator

from std.collections import FrozenList, FrozenOrderedDict, FrozenOrderedSet
from std.record import record

from librarian.core.digests import Digest, content_digest


@final
@record
class FileQueries:
    files: FrozenOrderedDict[PurePosixPath, Digest]
    directories: FrozenOrderedDict[PurePosixPath, Digest | None]
    missing: FrozenList[PurePosixPath]

    def paths(self) -> Iterator[PurePosixPath]:
        yield from self.files
        yield from self.directories
        yield from self.missing

    def covered(self) -> bool:
        paths = FrozenList.of(self.paths())
        return bool(self.files) and len(FrozenOrderedSet.of(paths)) == len(
            paths
        )

    def merged(self, fresh: FileQueries) -> FileQueries | None:
        if not fresh.covered() or any(
            path in self.files and self.files.get(path) != digest
            for path, digest in fresh.files.items()
        ):
            return None
        listings = FrozenOrderedDict.of_pairs(
            (path, digest)
            for path, digest in fresh.directories.items()
            if digest is not None or path not in self.directories
        )
        if any(
            old != digest
            for path, digest in listings.items()
            if (old := self.directories.get(path)) is not None
        ):
            return None
        prior = FrozenOrderedSet.of(self.missing)
        added = (path for path in fresh.missing if path not in prior)
        combined = FileQueries(
            files=self.files | fresh.files,
            directories=self.directories | listings,
            missing=FrozenList(*self.missing, *added),
        )
        return combined if combined.covered() else None

    def fingerprint(self) -> Digest:
        inputs = (
            sorted((str(name), data) for name, data in self.files.items()),
            sorted(
                (str(name), data) for name, data in self.directories.items()
            ),
            sorted(map(str, self.missing)),
        )
        return content_digest(dumps(inputs, separators=(",", ":")).encode())

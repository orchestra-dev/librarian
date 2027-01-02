from errno import EIO
from pathlib import Path, PurePosixPath
from stat import S_ISDIR, S_ISREG
from typing import final
lazy from collections.abc import Iterator

from std import blocking
from std.collections import FrozenList, FrozenOrderedDict, FrozenOrderedSet
from std.record import amend, record, to
from std.result import Ok, catching, raised
lazy from std.collections import OrderedMapping, OrderedSequence, OrderedSet
lazy from std.effect import Effect

from librarian.core.indexers import index_setting, indexed
from librarian.shell.file_reads import FILE_LSTAT, read_all, tree_modes
from librarian.shell.infrastructure.shared.files import resolved
from librarian.shell.runtime import run
lazy from librarian.core.indexers import BuildSources


@final
@record
class _Tree:
    directories: FrozenList[str]
    contents: FrozenOrderedDict[str, bytes]


def _stage_inputs(
    root: Path,
    *,
    directories: OrderedSequence[str],
    contents: OrderedMapping[str, bytes],
) -> Effect[None, OSError]:
    create = Path.mkdir
    write = Path.write_bytes

    def place() -> None:
        for entry in (*directories, *contents):
            path = PurePosixPath(entry)
            if path.is_absolute() or ".." in path.parts:
                raise OSError(entry)
        create(root)
        for folder in directories:
            create(root / folder)
        for name, data in contents.items():
            target = root / name
            if write(target, data) != len(data):
                raise OSError(EIO, "short compiler input write", target)

    return blocking.call(place, catching=OSError)


def stage_dependency(
    root: Path,
    *,
    sources: OrderedMapping[str, bytes],
) -> Effect[None, OSError]:
    parents = FrozenOrderedSet.of(
        str(parent)
        for name in sources
        for parent in PurePosixPath(name).parents[:-1]
    )
    directories = FrozenList.of(sorted(parents))
    return _stage_inputs(root, directories=directories, contents=sources)


@catching(OSError)
def _tree(root: Path, *, generated: Path | None = None) -> _Tree:
    found = raised(FILE_LSTAT(root))
    if resolved(root) != root or not S_ISDIR(found.st_mode):
        raise OSError(root)
    entries = raised(tree_modes(root, generated=generated) > run)
    directories = FrozenList.of(
        sorted(name for name, mode in entries.items() if S_ISDIR(mode))
    )
    files = FrozenList.of(
        sorted(name for name, mode in entries.items() if S_ISREG(mode))
    )
    if len(directories) + len(files) != len(entries):
        raise OSError(root)
    contents = read_all(root, files)
    if len(contents) != len(files):
        raise OSError(root)
    return _Tree(
        directories=directories, contents=FrozenOrderedDict.of(contents)
    )


@final
@record
class ProjectInputs:
    tree: _Tree
    selection: FrozenOrderedDict[str, FrozenOrderedSet[str]]
    captured: BuildSources

    def intact(self, root: Path) -> bool:
        return _tree(root) == Ok(self.tree)

    def after_cargo(self, root: Path) -> bool:
        if "target" in self.tree.directories or "target" in self.tree.contents:
            return self.intact(root)
        return _tree(root, generated=root / "target") == Ok(self.tree)

    def visible(self, sources: OrderedSet[str]) -> Iterator[tuple[str, bytes]]:
        return (
            (name, contents)
            for name, contents in self.tree.contents.items()
            if name in sources or name in self.captured.settings
        )

    def place(
        self,
        root: Path,
        *,
        sources: OrderedSet[str],
    ) -> Effect[None, OSError]:
        contents = FrozenOrderedDict.of_pairs(self.visible(sources))
        return _stage_inputs(
            root, directories=self.tree.directories, contents=contents
        )


def read_project(
    root: Path,
    *,
    taken: BuildSources,
    selection: OrderedMapping[str, FrozenOrderedSet[str]],
) -> ProjectInputs | None:
    match _tree(root):
        case Ok(tree):
            pass
        case _:
            return None
    known = taken.sources | taken.settings
    extra = FrozenList.of(name for name in tree.contents if name not in known)
    if (
        taken.tracked != FrozenOrderedSet.of(tree.contents)
        or any(
            tree.contents.get(name) != data
            for group in (taken.sources, taken.settings)
            for name, data in group.items()
        )
        or any(indexed(name) or index_setting(name) for name in extra)
    ):
        return None
    settings = FrozenOrderedDict.of_pairs(
        (name, data)
        for name, data in tree.contents.items()
        if name not in taken.sources or name in taken.settings
    )
    return ProjectInputs(
        tree=tree,
        selection=FrozenOrderedDict.of(selection),
        captured=amend(taken, to(BuildSources, settings=settings)),
    )

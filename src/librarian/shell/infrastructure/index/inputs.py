from dataclasses import replace
from pathlib import Path
from stat import S_ISDIR, S_ISREG
from typing import final
lazy from collections.abc import Iterator

from std import effect
from std.collections import FrozenList, FrozenOrderedDict, FrozenOrderedSet
from std.files import ensured_directory, write
from std.record import record
from std.result import Ok, catching, raised
lazy from std.collections import OrderedMapping, OrderedSet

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


@catching(OSError)
def _tree(root: Path, *, generated: Path | None = None) -> _Tree:
    found = raised(FILE_LSTAT(root))
    if resolved(root) != root or not S_ISDIR(found.st_mode):
        raise OSError(root)
    entries = raised(tree_modes(root, generated=generated) > run)
    directories = FrozenList(
        sorted(name for name, mode in entries.items() if S_ISDIR(mode))
    )
    files = FrozenList(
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

    @effect.catching(OSError)
    async def place(self, root: Path, *, sources: OrderedSet[str]) -> None:
        raised(await (root >> ensured_directory))
        for folder in self.tree.directories:
            raised(await ((root / folder) >> ensured_directory))
        for name, contents in self.visible(sources):
            raised(await (contents >> write(bytes) >> (root / name)))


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
    extra = FrozenList(name for name in tree.contents if name not in known)
    if (
        taken.tracked != FrozenOrderedSet(tree.contents)
        or any(
            tree.contents.get(name) != data
            for group in (taken.sources, taken.settings)
            for name, data in group.items()
        )
        or any(indexed(name) or index_setting(name) for name in extra)
    ):
        return None
    settings = FrozenOrderedDict(
        (name, data)
        for name, data in tree.contents.items()
        if name not in taken.sources or name in taken.settings
    )
    return ProjectInputs(
        tree=tree,
        selection=FrozenOrderedDict.of(selection),
        captured=replace(taken, settings=settings),
    )

from pathlib import Path
from stat import S_ISDIR, S_ISREG
from typing import final
lazy from collections.abc import Iterator

from std import effect
from std.collections import FrozenList, FrozenOrderedDict, FrozenOrderedSet
from std.files import ensured_directory, write
from std.record import record
from std.result import Ok, catching, raised
lazy from std.collections import OrderedSequence

from librarian.core.digests import Digest, chunks_digest, source_chunks
from librarian.core.incremental import script_project
from librarian.core.indexers import index_setting, indexed
from librarian.shell.file_reads import FILE_LSTAT, read_all, tree_modes
from librarian.shell.infrastructure.shared.files import resolved
from librarian.shell.runtime import run
lazy from librarian.core.indexers import BuildSources, IndexPlan


@final
@record
class _Tree:
    directories: FrozenList[str]
    contents: FrozenOrderedDict[str, bytes]


@catching(OSError)
def _tree(root: Path) -> _Tree:
    found = raised(FILE_LSTAT(root))
    if resolved(root) != root or not S_ISDIR(found.st_mode):
        raise OSError(root)
    entries = raised(tree_modes(root) > run)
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
    scripts: FrozenOrderedSet[str]
    context: Digest

    def intact(self, root: Path) -> bool:
        return _tree(root) == Ok(self.tree)

    @effect.catching(OSError)
    async def place(self, root: Path) -> None:
        raised(await (root >> ensured_directory))
        for folder in self.tree.directories:
            raised(await ((root / folder) >> ensured_directory))
        for name, contents in self.tree.contents.items():
            if name not in self.scripts:
                raised(await (contents >> write(bytes) >> (root / name)))


def _context(tree: _Tree, *, extra: OrderedSequence[str]) -> Iterator[bytes]:
    for directory in tree.directories:
        yield from source_chunks(directory, data=None)
    for name in extra:
        yield from source_chunks(name, data=tree.contents.get(name))


def project_inputs(
    root: Path,
    *,
    taken: BuildSources,
    plan: IndexPlan,
) -> ProjectInputs | None:
    scripts = script_project(plan, taken=taken)
    if not scripts:
        return None
    match _tree(root):
        case Ok(tree):
            pass
        case _:
            return None
    known = taken.sources | taken.settings
    extra = FrozenList(name for name in tree.contents if name not in known)
    if (
        len(known) != len(taken.sources) + len(taken.settings)
        or any(tree.contents.get(name) != data for name, data in known.items())
        or any(indexed(name) or index_setting(name) for name in extra)
    ):
        return None
    return ProjectInputs(
        tree=tree,
        scripts=FrozenOrderedSet(scripts),
        context=chunks_digest(_context(tree, extra=extra)),
    )

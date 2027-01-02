from abc import ABC, abstractmethod
from os import fspath
from pathlib import Path, PurePosixPath
from typing import Final, Never, final, override
lazy from collections.abc import Callable, Iterable, Iterator
lazy from pathlib import PurePath

from pygit2 import (
    GIT_STATUS_CONFLICTED,
    GIT_STATUS_WT_DELETED,
    GIT_STATUS_WT_MODIFIED,
    GIT_STATUS_WT_NEW,
    GIT_STATUS_WT_RENAMED,
    GIT_STATUS_WT_TYPECHANGE,
    GIT_STATUS_WT_UNREADABLE,
    Blob,
    Commit,
    GitError,
    Index,
    IndexEntry,
    Oid,
    Repository,
    Tree,
    discover_repository,
)
from std import blocking
from std.collections import (
    FrozenList,
    FrozenOrderedDict,
    FrozenOrderedSet,
    OrderedMapping,
)
from std.effect import do
from std.files import resolved_path
from std.record import record, stateful
from std.result import Err, Ok, catching, raised, value
lazy from std.effect import Effect, Steps

from librarian.core.diff import StagedFile
from librarian.core.digests import Digest, FileDigest, blob_id
from librarian.core.sync import FileStat, WorktreeStatus
from librarian.core.tree import (
    File,
    FileTree,
    InvalidPath,
    RepoPath,
    mounted_tree,
)
from librarian.shell.file_reads import (
    FILE_BYTES,
    observed_below,
    read_all,
    stat_all,
)
from librarian.shell.infrastructure.shared.files import (
    common_git_dir,
    read_optional,
    resolved,
    shared_git_dir,
    state_file,
)
from librarian.shell.runtime import run
from librarian.shell.tracked_files import digests_of, unchanged_files
lazy from librarian.core.codemap import NoMergeBase
lazy from librarian.shell.process_environment import EnvironmentVariables

CEILING_ENV: Final = "GIT_CEILING_DIRECTORIES"
ACROSS_FILESYSTEMS: Final = False
DATABASE: Final = "librarian.db"
WORKTREE_CHANGES: Final = (
    GIT_STATUS_WT_MODIFIED
    | GIT_STATUS_WT_DELETED
    | GIT_STATUS_WT_TYPECHANGE
    | GIT_STATUS_WT_RENAMED
    | GIT_STATUS_WT_UNREADABLE
    | GIT_STATUS_CONFLICTED
)


def _blob_ids(entries: Iterable[object]) -> OrderedMapping[str, Oid]:
    return FrozenOrderedDict.of_pairs(
        (fspath(entry.path), entry.id)
        for entry in entries
        if isinstance(entry, IndexEntry)
    )


@final
class UnreadableRepositoryError(OSError):
    def __init__(self, start: Path) -> None:
        super().__init__(f"librarian can't read the git repository at {start}")


def _existing(start: Path) -> Path:
    return next(
        (folder for folder in (start, *start.parents) if folder.is_dir()),
        start,
    )


@catching(GitError)
def _repository(start: Path, *, ceilings: str) -> Repository | None:
    text_existing = str(_existing(start))
    found = discover_repository(text_existing, ACROSS_FILESYSTEMS, ceilings)
    return Repository(found) if found is not None else None


@catching(ValueError)
def _relative(root: Path, path: PurePath) -> str:
    return resolved(root / path).relative_to(root).as_posix()


@catching(KeyError)
def _revision_blob(repository: Repository, spec: str) -> bytes | None:
    found = repository.revparse_single(spec)
    return found.data if isinstance(found, Blob) else None


def _shared_ancestor(repository: Repository, *, base: Oid) -> Oid | None:
    return repository.merge_base(base, repository.head.target)


@final
@stateful
class WorkingReads:
    root: Path
    repository: Repository
    entries: Callable[[], OrderedMapping[str, Oid]]

    def contents(
        self,
        path_names: Iterable[str],
    ) -> Effect[OrderedMapping[str, bytes]]:
        return observed_below(self.root, path_names, read=FILE_BYTES)

    def _indexed(
        self,
    ) -> tuple[OrderedMapping[str, int], OrderedMapping[str, Oid]]:
        return FrozenOrderedDict.of_pairs(
            self.repository.status().items()
        ), self.entries()

    @do
    def status(self) -> Steps[WorktreeStatus, Never]:
        found, entries = yield from blocking.call(self._indexed)
        edited = FrozenOrderedSet.of(
            path for path, flags in found.items() if flags & WORKTREE_CHANGES
        )
        unchanged = yield from unchanged_files(
            self.root,
            FrozenOrderedDict.of_pairs(
                (path, Digest(str(oid)))
                for path, oid in entries.items()
                if path not in edited
            ),
        )
        return WorktreeStatus(
            tracked=FrozenOrderedSet.of(entries),
            untracked=FrozenOrderedSet.of(
                path
                for path, flags in found.items()
                if flags & GIT_STATUS_WT_NEW
            ),
            unchanged=FrozenOrderedDict.of(unchanged),
        )

    def digests(
        self,
        tree: FileTree,
        *,
        status: WorktreeStatus,
    ) -> Effect[OrderedMapping[RepoPath, FileDigest]]:
        return digests_of(
            self.root,
            (
                file.path
                for file in tree.nodes.values()
                if isinstance(file, File) and str(file.path) in status.tracked
            ),
            indexed=status.unchanged,
        )


class _WorkingFiles(ABC):
    repository: Repository
    root: Path

    def relative(self, path: PurePath) -> str | None:
        found = _relative(self.root, path)
        return found.value if isinstance(found, Ok) else None

    def read(self, path_text: str) -> bytes | None:
        return read_optional(self.root / path_text)

    def contents(self, path_names: Iterable[str]) -> OrderedMapping[str, bytes]:
        return read_all(self.root, path_names)

    @property
    def reads(self) -> WorkingReads:
        return WorkingReads(
            root=self.root, repository=self.repository, entries=self._entries
        )

    def status(self) -> WorktreeStatus:
        return value(self.reads.status() > run)

    def digests(
        self,
        tree: FileTree,
        *,
        status: WorktreeStatus,
    ) -> FrozenOrderedDict[RepoPath, FileDigest]:
        reading = self.reads.digests(tree, status=status)
        return FrozenOrderedDict.of(value(reading > run))

    def digest(self, path_text: str) -> Digest | None:
        data = self.read(path_text)
        return blob_id(data) if data is not None else None

    def stats(self, path_names: Iterable[str]) -> OrderedMapping[str, FileStat]:
        return FrozenOrderedDict.of_pairs(
            (path, FileStat(mtime_ns=found.st_mtime_ns, size=found.st_size))
            for path, found in stat_all(self.root, path_names).items()
        )

    def read_revision(
        self,
        path_text: str,
        *,
        revision: str = "HEAD",
    ) -> bytes | None:
        found = _revision_blob(self.repository, f"{revision}:{path_text}")
        return found.value if isinstance(found, Ok) else None

    def _entries(self) -> OrderedMapping[str, Oid]:
        return _blob_ids(self._index())

    def _indexed(self) -> FrozenList[str]:
        return FrozenList.of(self._entries())

    def tree(
        self,
        *,
        mounted: Iterable[RepoPath] = (),
    ) -> FileTree | InvalidPath:
        return mounted_tree(self._indexed(), mounted=mounted)

    def tracked_files(
        self,
        *,
        status: WorktreeStatus | None = None,
    ) -> FrozenList[str]:
        if status is None:
            ordered_indexed = sorted(self._indexed())
            return FrozenList.of(ordered_indexed)
        return FrozenList.of(sorted(status.tracked | status.untracked))

    @abstractmethod
    def _index(self) -> Index: ...


@final
@record
class Places:
    git_dir: Path
    graph: Path
    holds: Path


@do
def _places(
    repository: Repository,
    *,
    root: Path,
    override: str | None,
) -> Steps[Places, OSError]:
    own = Path(repository.path)
    git_dir = yield from (own >> resolved_path)
    graph = yield from state_file(
        root, git_dir=own, override=override, name=DATABASE
    )
    shared = yield from shared_git_dir(own)
    holds = yield from state_file(
        root, git_dir=shared, override=override, name=DATABASE
    )
    return Places(git_dir=git_dir, graph=graph, holds=holds)


@final
@stateful
class Checkout(_WorkingFiles):
    repository: Repository
    root: Path

    @classmethod
    def at(
        cls,
        start: Path,
        *,
        environment: EnvironmentVariables,
    ) -> Checkout | None:
        match _repository(start, ceilings=environment.get(CEILING_ENV) or ""):
            case Err(error):
                raise UnreadableRepositoryError(start) from error
            case Ok(Repository() as repository):
                root = resolved(Path(repository.workdir))
                return cls(
                    repository=repository,
                    root=root,
                )
            case _:
                return None

    def shared_dir(self) -> Path:
        return common_git_dir(Path(self.repository.path))

    def is_root(self, start: Path) -> bool:
        return self.root == resolved(start)

    def places(self, override: str | None) -> Places:
        placing = _places(self.repository, root=self.root, override=override)
        return raised(placing > run)

    @override
    def _index(self) -> Index:
        index = self.repository.index
        index.read(force=False)
        return index

    def _head_tree(self) -> Tree | None:
        repository = self.repository
        return None if repository.head_is_unborn else repository.head.peel(Tree)

    def _blob(self, oid: Oid) -> bytes | None:
        found = self.repository.get(oid)
        return found.data if isinstance(found, Blob) else None

    def staged(self) -> Iterator[StagedFile]:
        index = self._index()
        match self._head_tree():
            case None:
                for path, oid in _blob_ids(index).items():
                    yield StagedFile(
                        path=PurePosixPath(path), old=None, new=self._blob(oid)
                    )
            case tree:
                for delta in index.diff_to_tree(tree).deltas:
                    yield StagedFile(
                        path=PurePosixPath(delta.new_file.path),
                        old=self._blob(delta.old_file.id),
                        new=self._blob(delta.new_file.id),
                    )

    def merge_base(self, revision: str) -> str | NoMergeBase:
        repository = self.repository
        base = repository.revparse_single(revision).peel(Commit).id
        match _shared_ancestor(repository, base=base):
            case None:
                return NoMergeBase(revision=revision)
            case shared:
                return str(shared)

    def changed_paths(self, base: str) -> FrozenList[str]:
        repository = self.repository
        deltas = (
            repository
            .revparse_single(base)
            .peel(Tree)
            .diff_to_tree(repository.head.peel(Tree))
            .deltas
        )
        ordered = sorted(
            FrozenOrderedSet.of(
                path
                for delta in deltas
                for path in (delta.old_file.path, delta.new_file.path)
            )
        )
        return FrozenList.of(ordered)

    def changed_since(self, commit: str | None) -> FrozenList[str] | None:
        if commit is None:
            return None
        found = self._changed_paths(commit)
        return found.value if isinstance(found, Ok) else None

    @catching(GitError)
    def _changed_paths(self, commit: str) -> FrozenList[str]:
        return self.changed_paths(commit)

    def head_commit(self) -> str | None:
        repository = self.repository
        return (
            None if repository.head_is_unborn else str(repository.head.target)
        )

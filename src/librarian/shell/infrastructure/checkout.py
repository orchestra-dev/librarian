from os import fspath
from pathlib import Path
from stat import S_ISLNK, S_IXUSR
from typing import Final, final
lazy from collections.abc import Iterable
lazy from os import stat_result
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
from std.collections import (
    FrozenList,
    FrozenOrderedDict,
    FrozenOrderedSet,
    OrderedMapping,
)
from std.record import stateful
from std.result import Err, Ok, catching

from librarian.core.digests import Digest, FileDigest, Mode, blob_id
from librarian.core.sync import FileStat, WorktreeStatus
from librarian.core.tree import (
    File,
    FileTree,
    InvalidPath,
    RepoPath,
    file_tree,
    parse_paths,
)
from librarian.shell.infrastructure.shared.files import (
    STATE_DIR,
    common_git_dir,
    ensure_parents,
    lstat_all,
    read_all,
    read_optional,
    resolved,
    stat_all,
    worktree_state,
)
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
    return FrozenOrderedDict(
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
    found = discover_repository(
        str(_existing(start)), ACROSS_FILESYSTEMS, ceilings
    )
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


def _mode(found: stat_result) -> Mode:
    if S_ISLNK(found.st_mode):
        return Mode.SYMLINK
    return Mode.EXECUTABLE if found.st_mode & S_IXUSR else Mode.REGULAR


@final
@stateful
class Checkout:
    repository: Repository
    root: Path

    @classmethod
    def at(
        cls, start: Path, *, environment: EnvironmentVariables
    ) -> Checkout | None:
        match _repository(start, ceilings=environment.get(CEILING_ENV) or ""):
            case Err(error):
                raise UnreadableRepositoryError(start) from error
            case Ok(Repository() as repository):
                return cls(
                    repository=repository,
                    root=resolved(Path(repository.workdir)),
                )
            case _:
                return None

    def _shared_dir(self) -> Path:
        return common_git_dir(Path(self.repository.path))

    def is_root(self, start: Path) -> bool:
        return self.root == resolved(start)

    def _database(self, git_dir: Path, *, override: str | None) -> Path:
        if override:
            path = Path(override)
            ensure_parents(path.parent)
            return path
        state = git_dir / STATE_DIR
        worktree_state(self.root, git_dir=git_dir, path=state)
        return state / DATABASE

    def holds_database(self, override: str | None) -> Path:
        return self._database(self._shared_dir(), override=override)

    def graph_database(self, override: str | None) -> Path:
        return self._database(Path(self.repository.path), override=override)

    def relative(self, path: PurePath) -> str | None:
        found = _relative(self.root, path)
        return found.value if isinstance(found, Ok) else None

    def read(self, path: str) -> bytes | None:
        return read_optional(self.root / path)

    def contents(self, paths: Iterable[str]) -> OrderedMapping[str, bytes]:
        return read_all(self.root, paths)

    def status(self) -> WorktreeStatus:
        found = self.repository.status()
        return WorktreeStatus(
            untracked=FrozenOrderedSet(
                path
                for path, flags in found.items()
                if flags & GIT_STATUS_WT_NEW
            ),
            edited=FrozenOrderedSet(
                path
                for path, flags in found.items()
                if flags & WORKTREE_CHANGES
            ),
        )

    def digests(
        self, tree: FileTree, *, status: WorktreeStatus
    ) -> FrozenOrderedDict[RepoPath, FileDigest]:
        blob_ids = self._entries()
        changed = status.edited
        files = FrozenList(
            (file.path, str(file.path))
            for file in tree.nodes.values()
            if isinstance(file, File)
        )
        edited = self.contents(
            FrozenList(path for _, path in files if path in changed)
        )
        clean = (
            (repo_path, Digest(str(entry)), path)
            for repo_path, path in files
            if path not in changed and (entry := blob_ids.get(path)) is not None
        )
        hashed = (
            (repo_path, blob_id(data), path)
            for repo_path, path in files
            if (data := edited.get(path)) is not None
        )
        entries = FrozenList((*clean, *hashed))
        stats = lstat_all(self.root, (path for _, _, path in entries))
        return FrozenOrderedDict(
            sorted(
                (repo_path, FileDigest(content=content, mode=_mode(found)))
                for repo_path, content, path in entries
                if (found := stats.get(path)) is not None
            )
        )

    def digest(self, path: str) -> Digest | None:
        data = self.read(path)
        return blob_id(data) if data is not None else None

    def stats(self, paths: Iterable[str]) -> OrderedMapping[str, FileStat]:
        return FrozenOrderedDict(
            (path, FileStat(mtime_ns=found.st_mtime_ns, size=found.st_size))
            for path, found in stat_all(self.root, paths).items()
        )

    def read_revision(
        self, path: str, *, revision: str = "HEAD"
    ) -> bytes | None:
        found = _revision_blob(self.repository, f"{revision}:{path}")
        return found.value if isinstance(found, Ok) else None

    def _index(self) -> Index:
        index = self.repository.index
        index.read(force=False)
        return index

    def _entries(self) -> OrderedMapping[str, Oid]:
        return _blob_ids(self._index())

    def read_staged(self, path: str) -> bytes | None:
        match self._entries().get(path):
            case None:
                return None
            case blob_id:
                found = self.repository.get(blob_id)
                return found.data if isinstance(found, Blob) else None

    def _head_tree(self) -> Tree | None:
        repository = self.repository
        return None if repository.head_is_unborn else repository.head.peel(Tree)

    def _indexed(self) -> FrozenList[str]:
        return FrozenList(self._entries())

    def tree(
        self, *, mounted: Iterable[RepoPath] = ()
    ) -> FileTree | InvalidPath:
        match parse_paths(self._indexed()):
            case InvalidPath() as invalid:
                return invalid
            case paths:
                return file_tree(FrozenList((*paths, *mounted)))

    def staged_paths(self) -> FrozenList[str]:
        index = self._index()
        match self._head_tree():
            case None:
                paths = FrozenOrderedSet(self._indexed())
            case tree:
                paths = FrozenOrderedSet(
                    delta.new_file.path
                    for delta in index.diff_to_tree(tree).deltas
                )
        return FrozenList(sorted(paths))

    def tracked_files(
        self, *, status: WorktreeStatus | None = None
    ) -> FrozenList[str]:
        new = status.untracked if status is not None else ()
        return FrozenList(sorted(FrozenOrderedSet((*self._indexed(), *new))))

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
        return FrozenList(
            sorted(
                FrozenOrderedSet(
                    path
                    for delta in deltas
                    for path in (delta.old_file.path, delta.new_file.path)
                )
            )
        )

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

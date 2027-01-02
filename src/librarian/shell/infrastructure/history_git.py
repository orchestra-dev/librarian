from typing import Final, final
lazy from collections.abc import Iterable
lazy from pathlib import Path

from pygit2 import (
    Blob,
    Commit,
    GitError,
    Repository,
    Signature,
    Tree,
    init_repository,
)
from pygit2.enums import FileMode, RepositoryOpenFlag
from std.codec import Json
from std.collections import FrozenList, FrozenOrderedDict
from std.record import stateful
from std.result import catching, raised, value
lazy from pygit2 import Oid

from librarian.shell.file_reads import glob_paths
from librarian.shell.history_objects import (
    EMPTY_ROOTS,
    HistoryError,
    Object,
    Roots,
)
from librarian.shell.runtime import run
lazy from librarian.core.digests import Digest
lazy from librarian.shell.history_objects import Update

LOG: Final = "refs/librarian/history"
ROOTS: Final = Json(Roots)
WRITER: Final = Signature("Librarian", "history@localhost")


@catching(GitError, OSError)
def _repository(path: Path) -> Repository:
    if value(glob_paths(path, "*") > run):
        return Repository(path, flags=RepositoryOpenFlag.NO_SEARCH)
    return init_repository(path, bare=True)


def _roots(tree: Tree | None) -> Roots:
    if tree is None:
        return EMPTY_ROOTS
    parse = ROOTS.parse((tree / "roots").peel(Blob).data.decode())
    return raised(parse)


@final
@stateful
class GitHistory:
    repo: Repository

    @classmethod
    def open(cls, path: Path) -> GitHistory:
        repo = raised(_repository(path))
        return cls(repo=repo)

    def _latest(self) -> Commit | None:
        ref = self.repo.references.get(LOG)
        return ref.peel(Commit) if ref is not None else None

    def _tree(self) -> Tree | None:
        head = self._latest()
        return head.tree if head is not None else None

    def roots(self) -> Roots:
        return _roots(self._tree())

    def target(self, name: str) -> Digest | None:
        return self.roots().get(name)

    def read(self, key: Digest) -> bytes:
        tree = self._tree()
        if tree is None or key not in tree:
            raise HistoryError(reason=f"Missing history object {key}")
        return Object(id=key, data=(tree / key).peel(Blob).data).checked()

    def _write(
        self,
        previous: Tree | None,
        *,
        updates: Iterable[Update],
        objects: Iterable[Object],
    ) -> Oid:
        roots = _roots(previous)
        changes = FrozenList.of(updates)
        for update in changes:
            update.check(roots.get(update.name))
        after = roots | FrozenOrderedDict.of_pairs(
            (change.name, change.target) for change in changes
        )
        tree = (
            self.repo.TreeBuilder(previous)
            if previous is not None
            else self.repo.TreeBuilder()
        )
        for item in objects:
            blob = self.repo.create_blob(item.checked())
            tree.insert(item.id, blob, FileMode.BLOB)
        result = raised(ROOTS.render(after))
        input_blob = self.repo.create_blob(result)
        tree.insert(
            "roots",
            input_blob,
            FileMode.BLOB,
        )
        written = tree.write()
        match self.repo.get(written):
            case Tree() as complete if all(
                change.target in complete for change in changes
            ):
                pass
            case _:
                raise HistoryError(reason="Missing history root")
        return written

    def publish(
        self,
        updates: Iterable[Update],
        *,
        objects: Iterable[Object],
    ) -> None:
        with self.repo.transaction() as transaction:
            transaction.lock_ref(LOG)
            head = self._latest()
            tree = self._write(
                head.tree if head is not None else None,
                updates=updates,
                objects=objects,
            )
            saved = _publish_commit(self.repo, tree=tree, head=head)
            transaction.set_target(LOG, saved)


def _publish_commit(
    repository: Repository,
    *,
    tree: Oid,
    head: Commit | None,
) -> Oid:
    return repository.create_commit(
        None,
        WRITER,
        WRITER,
        "Publish history",
        tree,
        [head.id] if head is not None else [],
    )

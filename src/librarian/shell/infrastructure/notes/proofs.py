from re import fullmatch
from typing import final

from pygit2 import Commit, Oid
from std.collections import FrozenOrderedDict, FrozenOrderedSet
from std.effect import do
from std.record import stateful
lazy from std.collections import OrderedMapping
lazy from std.effect import Effect, Environment, Steps

from librarian.shell.infrastructure.notes.data import note_commit
from librarian.shell.infrastructure.notes.store import (
    READ_REJECTIONS,
    RUNS,
    note_ref,
    source_refs,
)
from librarian.shell.infrastructure.notes.transport import (
    MAIN_BACKUP,
    MAIN_REF,
    pr_ref,
)
from librarian.shell.outcome_scope import outcome_scope
lazy from librarian.shell.infrastructure.notes.transport import SnapshotRemote


@final
@stateful
class Snapshot:
    remote: SnapshotRemote
    refs: OrderedMapping[str, Oid]
    ref: str
    number: int

    @property
    def versions(self) -> OrderedMapping[str, str]:
        return FrozenOrderedDict.of_pairs(
            (name, str(tip))
            for name, tip in sorted(self.refs.items())
            if name != self.ref
        )

    @do
    def proof(self) -> Steps[str | None, OSError, Environment]:
        fetching = self.remote.fetch_tips(
            (self.refs.get(self.ref),), at=self.refs, watching=self.refs
        )
        match (yield from fetching):
            case [tip]:
                match self.remote.repository.get(tip):
                    case None:
                        raise KeyError(str(tip))
                    case found:
                        return found.peel(Commit).message
            case []:
                return None
            case _:
                message = "proof sources changed during the read"
                raise OSError(message)

    def _same_tree(self, ref: str) -> bool:
        repo = self.remote.repository
        match repo.references.get(ref), self.refs.get(ref):
            case None, None:
                return True
            case (None, _) | (_, None):
                return False
            case local, expected:
                remote = repo.get(expected)
                return (
                    remote is not None
                    and local.peel(Commit).tree_id
                    == remote.peel(Commit).tree_id
                )

    def _exact_sources(self) -> bool:
        scope = outcome_scope(self.remote.environment)
        if scope is None or scope.included != FrozenOrderedSet(self.number):
            return False
        main, pull = source_refs(scope)
        expected = ((main, MAIN_REF), (pull, pr_ref(self.number)))
        references = self.remote.repository.references
        return all(
            self._same_tree(note_ref(kind)) for kind in (RUNS, READ_REJECTIONS)
        ) and all(
            (reference := references.get(local)) is not None
            and reference.target == self.refs.get(origin)
            for local, origin in expected
        )

    @do
    def publish(self, message: str) -> Steps[bool, OSError, Environment]:
        return self._exact_sources() and (yield from self._replaced(message))

    def _replaced(self, message: str) -> Effect[bool, OSError, Environment]:
        repo = self.remote.repository
        tree = repo.TreeBuilder().write()
        commit = note_commit(repo, message=message, tree=tree)
        return self.remote.replace_refs(
            at=self.refs, updates=FrozenOrderedDict.of({self.ref: commit})
        )


@do
def snapshot(
    remote: SnapshotRemote,
    *,
    number: int,
    channel: str,
    slot: int,
) -> Steps[Snapshot | None, OSError, Environment]:
    if number < 1 or slot < 0 or not fullmatch(r"[a-z][a-z0-9-]*", channel):
        message = "invalid proof channel, slot or pull request number"
        raise ValueError(message)
    ref = f"refs/notes/{channel}-proof/{slot}"
    pull = pr_ref(number)
    refs = yield from remote.refs(
        MAIN_REF,
        MAIN_BACKUP,
        pull,
        note_ref(RUNS),
        note_ref(READ_REJECTIONS),
        ref,
    )
    if MAIN_BACKUP in refs or MAIN_REF not in refs or pull not in refs:
        return None
    return Snapshot(remote=remote, refs=refs, ref=ref, number=number)

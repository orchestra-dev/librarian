from enum import Enum, auto
from functools import reduce
from typing import Final
lazy from collections.abc import Iterable

from pygit2 import Blob, Oid, Repository, Tree
from pygit2.enums import FileMode
from std.collections import (
    FrozenList,
    FrozenOrderedDict,
    FrozenOrderedSet,
    OrderedMapping,
    OrderedSequence,
)

from librarian.core.grouping import group
from librarian.core.observations import merged
from librarian.core.outcomes import agreed
from librarian.shell.infrastructure.outcome_notes.data import (
    FANOUT,
    OUTCOME_KIND,
    RECORDER,
    about_key,
    decode_observations,
    found_notes,
)
lazy from librarian.core.keys import Key
lazy from librarian.core.outcomes import Noted

MAX_LEAVES: Final = 4096


def _text(note: Blob | str) -> str:
    return note.data.decode() if isinstance(note, Blob) else note


def _combined(earlier: Blob | str | None, *, incoming: Blob) -> Blob | str:
    if earlier is None or (
        isinstance(earlier, Blob) and earlier.id == incoming.id
    ):
        return incoming
    match merged(
        OUTCOME_KIND.merge,
        base=None,
        ours=_text(earlier),
        theirs=incoming.data.decode(),
    ):
        case str() as combined:
            return combined
        case None:
            return earlier


def _retained(
    repository: Repository,
    *,
    keys: OrderedSequence[str],
    sources: Iterable[Oid],
) -> FrozenOrderedDict[str, Blob | str]:
    def accumulated(
        retained: OrderedMapping[str, Blob | str], tree: Tree
    ) -> FrozenOrderedDict[str, Blob | str]:
        incoming = FrozenOrderedDict(
            (about, _combined(retained.get(about), incoming=entry.peel(Blob)))
            for about, entry in found_notes(tree, abouts=keys)
        )
        return FrozenOrderedDict(retained.items()) | incoming

    return reduce(
        accumulated,
        (
            repository.revparse_single(str(source)).peel(Tree)
            for source in FrozenOrderedSet(sources)
        ),
        FrozenOrderedDict[str, Blob | str](),
    )


class _TreeLayout(Enum):
    FANOUT = auto()
    FLAT = auto()


def _tree(
    repository: Repository,
    *,
    entries: OrderedSequence[tuple[str, Oid]],
    layout: _TreeLayout,
) -> Oid:
    tree = repository.TreeBuilder()
    if layout is _TreeLayout.FANOUT or len(entries) > MAX_LEAVES:
        grouped = group(
            FrozenList(
                (about[:FANOUT], (about[FANOUT:], blob))
                for about, blob in entries
            )
        )
        for prefix, leaves in grouped.items():
            child = _tree(
                repository, entries=FrozenList(leaves), layout=_TreeLayout.FLAT
            )
            tree.insert(prefix, child, FileMode.TREE)
    else:
        for about, blob in entries:
            tree.insert(about, blob, FileMode.BLOB)
    return tree.write()


def materialize(
    repository: Repository,
    *,
    keys: Iterable[Key],
    sources: Iterable[Oid],
    message: str = "Snapshot outcomes",
) -> Oid:
    abouts = FrozenList(FrozenOrderedSet(about_key(key) for key in keys))
    retained = _retained(repository, keys=abouts, sources=sources)
    tree = _tree(
        repository,
        entries=FrozenList(
            (
                about,
                note.id
                if isinstance(note, Blob)
                else repository.create_blob(note),
            )
            for about, note in retained.items()
        ),
        layout=_TreeLayout.FANOUT,
    )
    return repository.create_commit(None, RECORDER, RECORDER, message, tree, [])


def noted(
    repository: Repository, *, keys: Iterable[Key], sources: Iterable[Oid]
) -> OrderedMapping[Key, Noted | None]:
    wanted = FrozenOrderedDict((key, about_key(key)) for key in keys)
    retained = _retained(
        repository, keys=FrozenList(wanted.values()), sources=sources
    )
    return FrozenOrderedDict(
        (
            key,
            agreed(decode_observations(_text(note)))
            if note is not None
            else None,
        )
        for key, about in wanted.items()
        for note in (retained.get(about),)
    )

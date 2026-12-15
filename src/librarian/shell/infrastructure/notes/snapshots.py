from typing import Final
lazy from collections.abc import Iterable

from pygit2 import Blob, Oid, Repository, Tree
from pygit2.enums import FileMode
from std.collections import FrozenList, FrozenOrderedDict

from librarian.core.grouping import group
from librarian.core.observations import merged
from librarian.core.outcomes import agreed
from librarian.shell.infrastructure.notes.data import (
    FANOUT,
    OUTCOMES,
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


def _retained(
    repository: Repository, *, keys: FrozenList[str], sources: Iterable[Oid]
) -> dict[str, Blob | str]:
    retained: dict[str, Blob | str] = {}
    for source in dict.fromkeys(sources):
        tree = repository[source].peel(Tree)
        for about, entry in found_notes(tree, abouts=keys):
            incoming = entry.peel(Blob)
            earlier = retained.get(about)
            if earlier is None:
                retained[about] = incoming
            elif not isinstance(earlier, Blob) or earlier.id != incoming.id:
                note = merged(
                    OUTCOMES.merge,
                    base=None,
                    ours=_text(earlier),
                    theirs=incoming.data.decode(),
                )
                if note is not None:
                    retained[about] = note
    return retained


def _tree(
    repository: Repository,
    *,
    entries: FrozenList[tuple[str, Oid]],
    fanout: bool,
) -> Oid:
    tree = repository.TreeBuilder()
    if fanout or len(entries) > MAX_LEAVES:
        grouped = group(
            FrozenList(
                (about[:FANOUT], (about[FANOUT:], blob))
                for about, blob in entries
            )
        )
        for prefix, leaves in grouped.items():
            child = _tree(repository, entries=FrozenList(leaves), fanout=False)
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
    abouts = FrozenList(dict.fromkeys(about_key(key) for key in keys))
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
        fanout=True,
    )
    return repository.create_commit(
        None, RECORDER, RECORDER, message, tree, []
    )


def noted(
    repository: Repository, *, keys: Iterable[Key], sources: Iterable[Oid]
) -> FrozenOrderedDict[Key, Noted | None]:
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

from concurrent.futures import ProcessPoolExecutor
from functools import partial
from socket import socket, socketpair
from typing import Final
lazy from pathlib import Path

from pygit2 import Repository, init_repository
from std.collections import FrozenList, FrozenOrderedDict

from librarian.core import holds
from librarian.core.keys import Key
from librarian.core.outcomes import Observed, Passed
from librarian.shell.infrastructure.notes.store import Outcomes

PASSED: Final = Observed(outcome=Passed(), commit=holds.Commit("c2"))
WRITERS: Final = 8
CREATING_ROUNDS: Final = 60


def _created_at_once(repository: str, writer: int, *, start: socket) -> None:
    outcomes = Outcomes(repository=Repository(repository))
    start.settimeout(30)
    start.sendall(b".")
    assert start.recv(1) == b"+"
    outcomes.put(FrozenOrderedDict((Key(f"{writer:064}"), PASSED)))


def _lost_on_creation(
    pool: ProcessPoolExecutor,
    *,
    path: Path,
    start: socket,
    workers: socket,
) -> bool:
    _ = init_repository(path)
    completed = pool.map(
        partial(_created_at_once, start=start),
        (str(path),) * WRITERS,
        range(WRITERS),
    )
    for _ in range(WRITERS):
        assert workers.recv(1) == b"."
    workers.sendall(b"+" * WRITERS)
    _ = FrozenList.of(completed)
    keys = FrozenList.of(Key(f"{writer:064}") for writer in range(WRITERS))
    found = Outcomes(repository=Repository(path)).noted(keys)
    return not all(found.get(key) == PASSED for key in keys)


def test_processes_creating_the_notes_ref_at_once_keep_every_outcome(
    tmp_path: Path,
) -> None:
    start, workers = socketpair()
    with start, workers, ProcessPoolExecutor(WRITERS) as pool:
        workers.settimeout(30)
        lost = FrozenList.of(
            _lost_on_creation(
                pool, path=tmp_path / f"{round_}", start=start, workers=workers
            )
            for round_ in range(CREATING_ROUNDS)
        )
    assert not any(lost)

from concurrent.futures import ProcessPoolExecutor
from functools import partial
from time import sleep, time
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
START_DELAY_SECONDS: Final = 0.05


def _created_at_once(repository: str, writer: int, *, start: float) -> None:
    outcomes = Outcomes(repository=Repository(repository))
    sleep(max(0.0, start - time()))
    outcomes.put(FrozenOrderedDict(((Key(f"{writer:064}"), PASSED),)))


def _lost_on_creation(pool: ProcessPoolExecutor, *, path: Path) -> bool:
    _ = init_repository(path)
    _ = FrozenList(
        pool.map(
            partial(_created_at_once, start=time() + START_DELAY_SECONDS),
            (str(path),) * WRITERS,
            range(WRITERS),
        )
    )
    keys = FrozenList(Key(f"{writer:064}") for writer in range(WRITERS))
    found = Outcomes(repository=Repository(path)).noted(keys)
    return not all(found.get(key) == PASSED for key in keys)


def test_processes_creating_the_notes_ref_at_once_keep_every_outcome(
    tmp_path: Path,
) -> None:
    with ProcessPoolExecutor(WRITERS) as pool:
        lost = FrozenList(
            _lost_on_creation(pool, path=tmp_path / f"{round_}")
            for round_ in range(CREATING_ROUNDS)
        )
    assert not any(lost)

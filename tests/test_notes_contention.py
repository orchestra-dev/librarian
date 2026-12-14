from concurrent.futures import Future, ProcessPoolExecutor, wait
from multiprocessing import Manager
from threading import Event
from typing import Final
lazy from collections.abc import Sequence
lazy from pathlib import Path

from pygit2 import Repository, init_repository
from std.collections import FrozenList, FrozenOrderedDict

from librarian.core import holds
from librarian.core.digests import Digest
from librarian.core.outcomes import Observed, Passed
from librarian.shell.infrastructure.notes import OBSERVED_WIRE, OUTCOMES, Log
from librarian.shell.wire import WireObserved, wire_observed

SEEN: Final = wire_observed(
    Observed(outcome=Passed(), commit=holds.Commit("c2"))
)
OURS: Final = Digest("a" * 40)
THEIRS: Final = Digest("b" * 40)
GRACE_SECONDS: Final = 0.5


def _log(path: str) -> Log[WireObserved]:
    return Log(repository=Repository(path), kind=OUTCOMES, wire=OBSERVED_WIRE)


def _put_when_told(path: str, go: Event) -> None:
    _ = go.wait()
    _log(path).add(FrozenOrderedDict(((THEIRS, SEEN),)))


class _Overlapping:
    def __init__(self, go: Event, theirs: Future[None]) -> None:
        self.go: Final = go
        self.theirs: Final = theirs
        self.computed: Final = list[WireObserved]()

    def __call__(
        self, _noted: Sequence[WireObserved], value: WireObserved
    ) -> bool:
        if not self.computed:
            self.go.set()
            _ = wait((self.theirs,), timeout=GRACE_SECONDS)
        self.computed.append(value)
        return False


def test_a_write_that_overlaps_another_computes_its_batch_once(
    tmp_path: Path,
) -> None:
    _ = init_repository(tmp_path)
    log = _log(str(tmp_path))
    with Manager() as manager, ProcessPoolExecutor(1) as pool:
        go = manager.Event()
        overlapping = _Overlapping(
            go, pool.submit(_put_when_told, str(tmp_path), go)
        )
        log.add(FrozenOrderedDict(((OURS, SEEN),)), known=overlapping)
        overlapping.theirs.result()
    assert overlapping.computed == [SEEN]
    assert _log(str(tmp_path)).get(OURS) == FrozenList((SEEN,))
    assert _log(str(tmp_path)).get(THEIRS) == FrozenList((SEEN,))

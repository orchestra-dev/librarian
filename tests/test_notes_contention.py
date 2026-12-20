from concurrent.futures import Future, ProcessPoolExecutor, wait
from functools import partial
from time import sleep
from typing import Final
lazy from pathlib import Path

from pygit2 import Repository, init_repository
from std.collections import FrozenList, FrozenOrderedDict
lazy from std.collections import OrderedSequence

from librarian.core import holds
from librarian.core.digests import Digest
from librarian.core.outcomes import Observed, Passed
from librarian.shell.infrastructure.notes import LOCAL_OUTCOMES, Log
from librarian.shell.infrastructure.outcome_notes.data import WIRE_OBSERVATION
from librarian.shell.wire import WireObserved, wire_observed

SEEN: Final = wire_observed(
    Observed(outcome=Passed(), commit=holds.Commit("c2"))
)
OURS: Final = Digest("a" * 40)
THEIRS: Final = Digest("b" * 40)
GRACE_SECONDS: Final = 0.5
POLL_SECONDS: Final = 0.005
POLLS: Final = 2000
GO: Final = "go"
COMPUTED: Final = "computed"
ONCE: Final = "computed\n"


def _log(path: Path) -> Log[WireObserved]:
    return Log(
        repository=Repository(str(path)),
        ref=LOCAL_OUTCOMES,
        wire=WIRE_OBSERVATION,
    )


def _put_when_told(repo: Path, *, signals: Path) -> None:
    for _ in range(POLLS):
        if (signals / GO).exists():
            break
        sleep(POLL_SECONDS)
    _log(repo).add(FrozenOrderedDict(((THEIRS, SEEN),)))


def _overlapping(
    _noted: OrderedSequence[WireObserved],
    _value: WireObserved,
    *,
    signals: Path,
    theirs: Future[None],
) -> bool:
    go = signals / GO
    if not go.exists():
        go.touch()
        _ = wait((theirs,), timeout=GRACE_SECONDS)
    with (signals / COMPUTED).open("a") as computed:
        _ = computed.write(ONCE)
    return False


def test_a_write_that_overlaps_another_computes_its_batch_once(
    tmp_path: Path,
) -> None:
    repo, signals = tmp_path / "repo", tmp_path / "signals"
    _ = init_repository(repo)
    signals.mkdir()
    with ProcessPoolExecutor(1) as pool:
        theirs = pool.submit(_put_when_told, repo, signals=signals)
        known = partial(_overlapping, signals=signals, theirs=theirs)
        _log(repo).add(FrozenOrderedDict(((OURS, SEEN),)), known=known)
        theirs.result()
    assert (signals / COMPUTED).read_text() == ONCE
    assert _log(repo).get(OURS) == FrozenList((SEEN,))
    assert _log(repo).get(THEIRS) == FrozenList((SEEN,))

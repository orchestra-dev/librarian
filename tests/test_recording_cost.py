from itertools import starmap
from pathlib import Path
from typing import Final

from std.collections import FrozenList, FrozenOrderedDict

from librarian.core.edges import Edge, EdgeKind, Site
from librarian.core.holds import Commit
from librarian.core.keys import Key, KeySession
from librarian.core.lockfiles import Configs
from librarian.core.outcomes import Failed, Finding, Observed, Passed
from librarian.core.selection import Graph, import_graph
from librarian.core.symbols import extract
from librarian.core.tree import file_tree
from librarian.shell.interfaces.library import Keys
from tests.fakes import FakeApplication, FakeOpener, FakeOutcomes
from tests.support import PROVENANCE, entry, regular, repo_path, symbol
from tools.recording_cost import judged, known, recording_keys
from tools.replay_report import Cost

RECORDER: Final = "src/librarian/shell/interfaces/recorder.py"
RECORDING: Final = "src/librarian/shell/interfaces/recording.py"
RECORDINGS: Final = "src/librarian/core/recordings.py"
APPLICATION: Final = "src/librarian/shell/application.py"
TEXTS: Final[FrozenOrderedDict[str, str]] = FrozenOrderedDict((
    (
        RECORDER,
        (
            "def pytest_configure():\n    return start()\n\n\n"
            "class Store:\n    def __call__(self):\n        return recorded()\n"
        ),
    ),
    (
        RECORDING,
        (
            "def start():\n    return 1\n\n\n"
            "def pytest_sessionfinish():\n    return reason()\n"
        ),
    ),
    (RECORDINGS, "def reason():\n    return 1\n"),
    (
        APPLICATION,
        "def recorded():\n    return 1\n\n\ndef unrelated():\n    return 2\n",
    ),
))
CALLS: Final = (
    (f"{RECORDER}::pytest_configure", f"{RECORDING}::start"),
    (f"{RECORDER}::Store.__call__", f"{APPLICATION}::recorded"),
    (f"{RECORDING}::pytest_sessionfinish", f"{RECORDINGS}::reason"),
)


def _edge(src: str, dst: str) -> Edge:
    source = symbol(src)
    return Edge(
        src=source,
        dst=symbol(dst),
        kind=EdgeKind.CALL,
        path=source.path,
        site=Site.BODY,
    )


def _keys(
    *edits: tuple[str, str], outcomes: FakeOutcomes | None = None
) -> Keys:
    texts = FrozenOrderedDict((*TEXTS.items(), *edits))
    tree = file_tree(FrozenList(map(repo_path, texts)))
    graph = Graph.of(
        import_graph((), tree=tree),
        symbols=FrozenList(
            each
            for path, text in texts.items()
            for each in extract(repo_path(path), source=text.encode()).values()
        ),
        edges=FrozenList(starmap(_edge, CALLS)),
        configs=Configs.of(FrozenOrderedDict()),
    )
    session = KeySession(
        tree=tree,
        graph=graph,
        digests=FrozenOrderedDict(
            (repo_path(path), regular(text)) for path, text in texts.items()
        ),
        provenance=PROVENANCE,
    )
    found = Keys.at(
        Path("/repo"),
        open_application=FakeOpener(
            application=FakeApplication(
                session=session,
                outcomes=outcomes if outcomes is not None else FakeOutcomes(),
            )
        ),
    )
    assert isinstance(found, Keys)
    return found


def _recording_keys(keys: Keys) -> FrozenList[Key]:
    found = recording_keys(keys)
    assert found is not None
    return found


def test_the_cost_key_follows_code_a_hook_reaches_outside_the_recorder() -> (
    None
):
    edited = _keys((RECORDINGS, "def reason():\n    return 2\n"))
    assert _recording_keys(edited) != _recording_keys(_keys())


def test_the_cost_key_follows_code_the_stored_runs_reach() -> None:
    edited = _keys((
        APPLICATION,
        "def recorded():\n    return 9\n\n\ndef unrelated():\n    return 2\n",
    ))
    assert _recording_keys(edited) != _recording_keys(_keys())


def test_the_cost_key_stays_when_code_the_recorder_never_reaches_changes() -> (
    None
):
    edited = _keys((
        APPLICATION,
        "def recorded():\n    return 1\n\n\ndef unrelated():\n    return 9\n",
    ))
    assert _recording_keys(edited) == _recording_keys(_keys())


def test_the_cost_key_follows_any_edit_to_the_recorder_files() -> None:
    edited = _keys((RECORDING, f"{entry(TEXTS, RECORDING)}\n\nLATER = 1\n"))
    assert _recording_keys(edited) != _recording_keys(_keys())


PASSED: Final = Observed(outcome=Passed(), commit=Commit("c1"))


def test_a_cost_is_known_once_every_key_holds_it() -> None:
    outcomes = FakeOutcomes()
    keys = _keys(outcomes=outcomes)
    wanted = _recording_keys(keys)
    assert known(keys, wanted=wanted) is None
    for key in wanted:
        keys.observe(key, observed=PASSED)
    assert known(keys, wanted=wanted) == PASSED


def test_a_cost_is_unknown_when_new_recording_code_has_no_outcome() -> None:
    outcomes = FakeOutcomes()
    keys = _keys(outcomes=outcomes)
    for key in _recording_keys(keys):
        keys.observe(key, observed=PASSED)
    grown = _keys(
        (RECORDER, f"{entry(TEXTS, RECORDER)}\n\ndef later():\n    return 1\n"),
        outcomes=outcomes,
    )
    assert known(grown, wanted=_recording_keys(grown)) is None


def test_a_cost_within_the_limit_passes() -> None:
    cost = Cost(
        plain=FrozenList((10.0, 12.0, 11.0)),
        recorded=FrozenList((11.0, 13.0, 12.0)),
    )
    assert judged(cost, path=repo_path(RECORDER)) == Passed()


def test_a_cost_over_the_limit_fails_with_its_numbers() -> None:
    cost = Cost(
        plain=FrozenList((10.0, 12.0, 11.0)),
        recorded=FrozenList((13.0, 15.0, 12.0, 99.0)),
    )
    assert judged(cost, path=repo_path(RECORDER)) == Failed(
        first=Finding(
            path=repo_path(RECORDER),
            span=None,
            rule="recording-cost",
            message="11.00s → 13.00s, +18.2% over 3 runs each; limit 10%",
        ),
        rest=FrozenList(),
    )


def test_a_cost_without_a_finished_pair_is_not_judged() -> None:
    cost = Cost(plain=FrozenList((10.0,)), recorded=FrozenList[float]())
    assert judged(cost, path=repo_path(RECORDER)) is None

from collections.abc import Iterable, Iterator
from typing import Final, assert_never

from std.collections import FrozenList, OrderedSequence

from librarian.core.keys import Key, Version
from librarian.core.outcomes import (
    Failed,
    Finding,
    NonDeterministic,
    Noted,
    Observed,
    Outcome,
    Passed,
)
from librarian.core.tree import File, parse_path
from librarian.core.units import (
    Check,
    InFile,
    Local,
    RuleCode,
    Tool,
    ToolName,
    Unit,
)
from tools.replay_report import LIMIT, Cost, overhead
lazy from librarian.core.tree import RepoPath
lazy from librarian.shell.interfaces.library import Keys

RECORDER_MODULE: Final = "src/librarian/shell/interfaces/recorder.py"


RECORDING_CODE: Final = FrozenList((
    RECORDER_MODULE,
    "src/librarian/shell/interfaces/recording.py",
))


REPLAY: Final = Tool(name=ToolName("librarian-replay"), version=Version("1"))


RULE: Final = "recording-cost"


def _file(keys: Keys, *, path: str) -> File | None:
    match parse_path(path):
        case RepoPath() as parsed:
            found = keys.tree.file(parsed)
            return found if isinstance(found, File) else None
        case _:
            return None


def _units(keys: Keys, *, file: File) -> Iterator[Unit]:
    match keys.symbols_in(file):
        case FrozenList() as found:
            return (
                Unit(
                    check=Check(
                        tool=REPLAY,
                        rule=RuleCode(symbol=each),
                        config=FrozenList(),
                        reach=Local(),
                    ),
                    subject=InFile(file=file),
                )
                for each in found
            )
        case _:
            return iter(())


def recording_units(keys: Keys) -> OrderedSequence[Unit] | None:
    files = FrozenList(
        file
        for path in RECORDING_CODE
        if (file := _file(keys, path=path)) is not None
    )
    if len(files) != len(RECORDING_CODE):
        return None
    return FrozenList(
        unit for file in files for unit in _units(keys, file=file)
    )


def recording_keys(keys: Keys) -> FrozenList[Key] | None:
    match recording_units(keys):
        case None | []:
            return None
        case units:
            found = FrozenList(keys.analysis.static_unit_keys(units).values())
            keyed = FrozenList(key for key in found if isinstance(key, str))
            return keyed if len(keyed) == len(found) else None


def known(keys: Keys, *, wanted: Iterable[Key]) -> Noted | None:
    noted = FrozenList(keys.outcomes(wanted).values())
    if None in noted:
        return None
    return next((each for each in noted if each is not None), None)


def judged(cost: Cost, *, path: RepoPath) -> Outcome | None:
    match overhead(cost):
        case None:
            return None
        case found if found.percent <= LIMIT:
            return Passed()
        case found:
            return Failed(
                first=Finding(
                    path=path,
                    span=None,
                    rule=RULE,
                    message=(
                        f"{found.plain:.2f}s → {found.recorded:.2f}s,"
                        f" {found.percent:+.1f}% over {found.pairs} runs"
                        f" each; limit {LIMIT:g}%"
                    ),
                ),
                rest=FrozenList(),
            )


def _verdict(outcome: Outcome) -> str:
    match outcome:
        case Passed():
            return "passed"
        case Failed(first=first):
            return f"failed, {first.message}"
        case _:
            assert_never(outcome)


def noted_line(noted: Noted) -> str:
    match noted:
        case Observed(outcome=outcome, commit=commit):
            return f"recording cost already measured at {commit}: {_verdict(outcome)}\n"
        case NonDeterministic(observed=observed):
            return "".join(noted_line(each) for each in observed)
        case _:
            assert_never(noted)

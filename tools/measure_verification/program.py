from argparse import ArgumentParser
from asyncio import create_subprocess_exec, to_thread
from asyncio.subprocess import PIPE, STDOUT
from dataclasses import replace
from functools import partial
from importlib import metadata
from os import environ
from pathlib import Path
from shlex import join
from sys import executable, stdout, version
from tempfile import TemporaryDirectory
from time import monotonic
from typing import Final, final
lazy from collections.abc import Iterator

from pygit2 import Repository
from std.collections import FrozenList, FrozenOrderedDict
from std.effect import effect, threaded
from std.record import record
from std.result import Ok, value
lazy from std.collections import OrderedMapping, OrderedSequence

from librarian.core.grouping import group
from librarian.core.indexers import SCIP_PYTHON
from librarian.core.keys import KEY_FORMAT, Invocation, Version
from librarian.core.outcomes import Failed, Finding, Observed, Passed
from librarian.core.units import (
    Check,
    Recorded,
    RuleId,
    RuleTool,
    TestCase,
    Tool,
    ToolName,
    Unit,
)
from librarian.shell.application import Librarian
from librarian.shell.infrastructure.notes import OUTCOME_SCOPE
from librarian.shell.interfaces.library import Keys
from librarian.shell.runtime import run
from tools.measure import node_symbol
from tools.measure_verification.keying import MeasuredApplication
from tools.measure_verification.pytest_run import OPTIONS, RESULT_OPTION
from tools.measure_verification.report import (
    REPORT,
    Report,
    Sample,
    Timings,
    UnitRun,
    Unkeyable,
    table,
)
from tools.measure_verification.results import (
    EMPTY_SUITE,
    SUITE,
    CaseOutcome,
    Decision,
    Suite,
    compare,
    plan,
)
from tools.measure_verification.scenarios import (
    DataDeclaration,
    Scenario,
    advance,
    baseline,
    prepare,
)
from tools.recordings import recording_repos, repo_digest, sources_of
lazy from librarian.core.holds import Commit
lazy from librarian.core.keys import Key
lazy from librarian.core.outcomes import Outcome
lazy from librarian.core.tree import RepoPath

MODULE: Final = "tools.measure_verification"
FIXTURE: Final = "shop"
PYTEST: Final = "pytest"
PYTEST_VERSION: Final = metadata.version(PYTEST)
COLLECT: Final = FrozenList(("--collect-only",))
CHECK: Final = Check(
    tool=Tool(name=ToolName(PYTEST), version=Version(PYTEST_VERSION)),
    rule=RuleTool(id=RuleId(PYTEST)),
    config=FrozenList(),
    reach=Recorded(),
    invocation=Invocation(arguments=FrozenList((PYTEST, *OPTIONS))),
)
CACHE_STATE: Final = (
    "Each sequence starts with an empty worktree graph, index and outcome store. "
    "Python, pytest and indexer installations, the shared home cache and filesystem "
    "page cache are warm or inherited. Fixture copying, Git edits and validation "
    "are outside incremental wall time. Pytest runs in fresh processes with "
    "plugin autoload, bytecode writes and pytest's cache disabled. Index includes "
    "Librarian's internal freshness checks and any refresh during build_index. "
    "Phases are serial. Publication writes only local Git outcome notes. "
    "Full wall time runs the same checkout's complete pytest inventory. It starts "
    "after the incremental run, so OS cache effects can favour it."
)


@final
class MeasurementError(RuntimeError):
    def __init__(self, failure: object) -> None:
        super().__init__(str(failure))


@final
class SuiteError(RuntimeError):
    def __init__(
        self, status: int | None, *, root: Path, output: bytes
    ) -> None:
        super().__init__(
            f"pytest exited {status} in {root}\n{output.decode(errors='replace')}"
        )


@final
class Arguments:
    def __init__(self) -> None:
        self.output = Path(".librarian/scratch/verification.json")
        self.samples = 5
        self.declaration = DataDeclaration.DECLARED


@final
@record
class Runner:
    root: Path
    environment: FrozenOrderedDict[str, str]

    @classmethod
    def for_shop(cls, root: Path, *, project: Path) -> Runner:
        environment = FrozenOrderedDict(
            (name, setting)
            for name, setting in environ.items()
            if not name.startswith("PYTEST_") and name != "SHOP_MODE"
        ) | FrozenOrderedDict((
            ("PYTHONPATH", str(project)),
            ("PYTEST_DISABLE_PLUGIN_AUTOLOAD", "1"),
            ("PYTHONDONTWRITEBYTECODE", "1"),
        ))
        return cls(root=root, environment=environment)

    @effect
    async def run_suite(
        self, destination: Path, *, arguments: OrderedSequence[str]
    ) -> Ok[Suite]:
        process = await create_subprocess_exec(
            executable,
            "-m",
            PYTEST,
            *OPTIONS,
            "-p",
            f"{MODULE}.pytest_run",
            RESULT_OPTION,
            str(destination),
            *arguments,
            cwd=self.root,
            env=self.environment,
            stdout=PIPE,
            stderr=STDOUT,
        )
        try:
            output, _ = await process.communicate()
        finally:
            if process.returncode is None:
                process.kill()
                _ = await process.wait()
        if process.returncode not in {0, 1, 5}:
            raise SuiteError(process.returncode, root=self.root, output=output)
        return Ok(SUITE.validate_json(await to_thread(destination.read_bytes)))


def _unit(keys: Keys, *, node: str) -> Unit | None:
    symbol = (
        keys.session.graph.by_id.get(found)
        if (found := node_symbol(node))
        else None
    )
    return (
        Unit(check=CHECK, subject=TestCase(test=symbol, case=None))
        if symbol is not None
        else None
    )


@final
@record
class KeyedUnit:
    node: str
    cases: FrozenList[str]
    key: Key | Unkeyable
    path: RepoPath | None


def _function_node(case: str) -> str:
    function, _, _ = case.partition("[")
    return function


def _keyed(
    keys: Keys, inventory: OrderedSequence[str]
) -> OrderedSequence[KeyedUnit]:
    cases = group((_function_node(node), node) for node in inventory)
    units = FrozenList(
        (node, collected, _unit(keys, node=node))
        for node, collected in cases.items()
    )
    found = keys.unit_keys(unit for _, _, unit in units if unit is not None)
    return FrozenList(
        KeyedUnit(
            node=node,
            cases=FrozenList(collected),
            key=key
            if isinstance(
                key := found.get(unit) if unit is not None else None, str
            )
            else Unkeyable(reason=str(key or "no function symbol")),
            path=unit.subject.test.id.path
            if unit is not None and isinstance(unit.subject, TestCase)
            else None,
        )
        for node, collected, unit in units
    )


def _planned(
    keys: Keys, *, keyed: OrderedSequence[KeyedUnit]
) -> OrderedMapping[str, Decision]:
    unit_keys = FrozenOrderedDict(
        (unit.node, unit.key if isinstance(unit.key, str) else None)
        for unit in keyed
    )
    noted = keys.outcomes(key for key in unit_keys.values() if key is not None)
    return plan(unit_keys, noted=noted)


def _outcome(unit: KeyedUnit, *, selected: Suite) -> Outcome | None:
    if unit.path is None:
        return None
    results = selected.by_node
    if failures := FrozenList(
        Finding(path=unit.path, span=None, rule=PYTEST, message=node)
        for node in unit.cases
        if results.get(node) is CaseOutcome.FAILED
    ):
        first, *rest = failures
        return Failed(first=first, rest=FrozenList(rest))
    return (
        Passed()
        if all(results.get(node) is CaseOutcome.PASSED for node in unit.cases)
        else None
    )


def _publish(
    keys: Keys,
    *,
    keyed: OrderedSequence[KeyedUnit],
    selected: Suite,
    commit: Commit,
) -> None:
    observed = FrozenOrderedDict(
        (unit.key, Observed(outcome=outcome, commit=commit))
        for unit in keyed
        if isinstance(unit.key, str)
        and (outcome := _outcome(unit, selected=selected)) is not None
    )
    keys.observe_all(observed)


@final
@record
class Verification:
    inventory: Suite
    selected: Suite
    units: FrozenList[UnitRun]
    timings: Timings


def _verified(
    keys: Keys,
    *,
    runner: Runner,
    result: Path,
    timings: Timings,
    commit: Commit,
) -> Verification:
    collecting = monotonic()
    inventory = value(run(runner.run_suite(result, arguments=COLLECT)))
    collected = monotonic()
    keyed = _keyed(keys, inventory.inventory)
    computed = monotonic()
    decisions = _planned(keys, keyed=keyed)
    planned = monotonic()
    units = FrozenList(
        UnitRun(
            unit=unit.node,
            key=unit.key,
            cases=unit.cases,
            decision=decisions.get(unit.node, Decision.UNKEYABLE),
        )
        for unit in keyed
    )
    selection = FrozenList(
        case
        for unit in units
        if unit.decision is not Decision.REUSED
        for case in unit.cases
    )
    executing = monotonic()
    suite = (
        value(run(runner.run_suite(result, arguments=selection)))
        if selection
        else EMPTY_SUITE
    )
    executed = monotonic()
    _publish(keys, keyed=keyed, selected=suite, commit=commit)
    return Verification(
        inventory=inventory,
        selected=suite,
        units=units,
        timings=replace(
            timings,
            inventory=collected - collecting,
            keying=computed - collected,
            retrieval=planned - computed,
            execution=executed - executing,
            publication=monotonic() - executed,
        ),
    )


def _refresh(
    application: MeasuredApplication, *, previous: Keys | None
) -> Keys:
    match (
        previous.refreshed()
        if previous is not None
        else Keys.opened(application)
    ):
        case Keys() as found:
            return found
        case failed:
            raise MeasurementError(failed)


@final
class Sequence:
    def __init__(self, runner: Runner, *, scratch: Path) -> None:
        self.runner = runner
        self.scratch = scratch
        self.keys: Keys | None = None
        self.measured: MeasuredApplication | None = None

    def _open(self) -> MeasuredApplication:
        match Librarian.at(
            self.runner.root,
            environment=FrozenOrderedDict[str, str](((OUTCOME_SCOPE, "main"),)),
        ):
            case Librarian() as application:
                return MeasuredApplication(application=application)
            case _:
                raise FileNotFoundError(self.runner.root)

    def sample(
        self, scenario: Scenario, *, number: int, commit: Commit
    ) -> Sample:
        started = monotonic()
        application = self.measured or self._open()
        opened = monotonic()
        found = _refresh(application, previous=self.keys)
        self.keys = found
        self.measured = application
        result = self.scratch / "pytest.json"
        verified = _verified(
            found,
            runner=self.runner,
            result=result,
            commit=commit,
            timings=Timings(
                open_checkout=opened - started,
                index=application.index_seconds,
                refresh=application.refresh_seconds,
                snapshot=application.snapshot_seconds,
            ),
        )
        verified_at = monotonic()
        fresh = value(
            run(self.runner.run_suite(result, arguments=FrozenList()))
        )
        full_seconds = monotonic() - verified_at
        return Sample(
            round=number,
            scenario=scenario,
            commit=commit,
            index_refresh=application.index_refresh,
            full_seconds=full_seconds,
            incremental=replace(verified.timings, wall=verified_at - started),
            units=verified.units,
            selected=verified.selected,
            fresh=fresh,
            comparison=compare(
                verified.inventory.inventory,
                selected=verified.selected,
                fresh=fresh,
                reused=FrozenList(
                    case
                    for unit in verified.units
                    if unit.decision is Decision.REUSED
                    for case in unit.cases
                ),
            ),
        )


def _sequence(
    project: Path,
    *,
    scratch: Path,
    sources: OrderedMapping[str, bytes],
    number: int,
) -> Iterator[Sample]:
    root = scratch / FIXTURE
    repository = prepare(root, sources=sources)
    sequence = Sequence(
        runner=Runner.for_shop(root, project=project), scratch=scratch
    )
    for scenario in Scenario:
        commit = advance(repository, scenario=scenario, sources=sources)
        yield sequence.sample(scenario, number=number, commit=commit)


def _measured(
    project: Path,
    *,
    scratch: Path,
    number: int,
    sources: OrderedMapping[str, bytes],
) -> OrderedSequence[Sample]:
    with value(
        run(threaded(partial(TemporaryDirectory, dir=scratch)))
    ) as temporary:
        return FrozenList(
            _sequence(
                project, scratch=Path(temporary), sources=sources, number=number
            )
        )


def _report(project: Path, *, arguments: Arguments) -> Report:
    fixture = recording_repos() / FIXTURE
    sources = baseline(sources_of(fixture), declaration=arguments.declaration)
    control = (
        ("--undeclared",)
        if arguments.declaration is DataDeclaration.UNDECLARED
        else ()
    )
    command = join((
        "uv",
        "run",
        "--frozen",
        "python",
        "-m",
        MODULE,
        "--samples",
        str(arguments.samples),
        *control,
        "--output",
        str(arguments.output),
    ))
    return Report(
        revision=str(Repository(project).head.target),
        fixture=fixture.name,
        fixture_digest=repo_digest(sources),
        runner=f"Python {version}, pytest {PYTEST_VERSION}",
        indexers=FrozenList((str(SCIP_PYTHON),)),
        key_format=KEY_FORMAT,
        cache_state=CACHE_STATE,
        check=PYTEST,
        declaration=arguments.declaration,
        command=command,
        samples=FrozenList(
            sample
            for number in range(1, arguments.samples + 1)
            for sample in _measured(
                project,
                scratch=arguments.output.parent,
                number=number,
                sources=sources,
            )
        ),
    )


def main() -> int:
    parser = ArgumentParser(
        description="Measure incremental verification of the shop fixture against fresh pytest runs."
    )
    _ = parser.add_argument("--output", type=Path)
    _ = parser.add_argument(
        "--samples", type=int, help="Number of independent edit sequences"
    )
    _ = parser.add_argument(
        "--undeclared",
        dest="declaration",
        action="store_const",
        const=DataDeclaration.UNDECLARED,
        help="Remove the VAT dependency declaration for the stale-pass control",
    )
    arguments = Arguments()
    _ = parser.parse_args(namespace=arguments)
    if arguments.samples < 1:
        parser.error("--samples must be positive")
    arguments.output.parent.mkdir(parents=True, exist_ok=True)
    report = _report(Path.cwd(), arguments=arguments)
    _ = arguments.output.write_bytes(REPORT.dump_json(report, indent=2) + b"\n")
    _ = stdout.write(f"{table(report)}\n\nRaw samples in {arguments.output}\n")
    return int(
        any(not sample.comparison.comparable for sample in report.samples)
    )

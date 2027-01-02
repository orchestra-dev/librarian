from argparse import ArgumentParser
from importlib import metadata
from os import environ
from pathlib import Path
from shlex import join
from sys import executable, stdout, version
from time import monotonic
from typing import Final, final
lazy from collections.abc import Iterator

from pygit2 import Repository
from std.codec import decode
from std.collections import FrozenList, FrozenOrderedDict
from std.command import INHERIT, MERGED, Argv, executed
from std.effect import effect
from std.files import read, unlinked
from std.record import amend, record, to
from std.result import Ok, raised, value
lazy from std.collections import OrderedMapping, OrderedSequence

from librarian.core.indexers import SCIP_PYTHON
from librarian.core.keys import KEY_FORMAT, Invocation, Key, Version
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
from librarian.shell.infrastructure.shared.files import scratch_directory
from librarian.shell.interfaces.library import Keys
from librarian.shell.outcome_scope import OUTCOME_SCOPE
from librarian.shell.runtime import run
from tools.measure.program import node_symbol
from tools.measure_verification.keying import MeasuredApplication
from tools.measure_verification.report import (
    REPORT,
    Report,
    Sample,
    Timings,
    UnitRun,
    table,
)
from tools.measure_verification.results import (
    Decision,
    KeyedUnit,
    Unkeyable,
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
from tools.replay_report import compare, passed_cases
from tools.replay_results import (
    RESULT_ENV,
    RESULTS,
    CaseResult,
    Outcome,
    Suite,
    grouped_cases,
)
lazy from librarian.core import outcomes
lazy from librarian.core.holds import Commit

MODULE: Final = "tools.measure_verification"
FIXTURE: Final = "shop"
PYTEST: Final = "pytest"
PYTEST_VERSION: Final = metadata.version(PYTEST)
COLLECT: Final = FrozenList("--collect-only")
OPTIONS: Final = FrozenList(
    "-q",
    "-c",
    "pyproject.toml",
    "-p",
    "no:cacheprovider",
    "-p",
    "tools.replay_results",
)
EMPTY_SUITE: Final = Suite(cases=FrozenList())
CHECK: Final = Check(
    tool=Tool(name=ToolName(PYTEST), version=Version(PYTEST_VERSION)),
    rule=RuleTool(id=RuleId(PYTEST)),
    config=FrozenList(),
    reach=Recorded(),
    invocation=Invocation(arguments=FrozenList(PYTEST, *OPTIONS)),
)
CACHE_STATE: Final = (
    "This experiment measures candidate reuse by static key against fresh pytest. "
    "Each sequence starts with an empty worktree graph, index and outcome store. "
    "Python, pytest and indexer installations, the shared home cache and filesystem "
    "page cache are warm or inherited. Fixture copying, Git edits and validation "
    "are outside incremental wall time. Pytest runs in fresh processes with "
    "plugin autoload, bytecode writes and pytest's cache disabled. Index includes "
    "freshness checks for source and installed dependencies. Refresh updates the graph. "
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
        self,
        status: int | None,
        *,
        root: Path,
        output: bytes,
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
        environment = FrozenOrderedDict.of_pairs(
            (name, setting)
            for name, setting in environ.items()
            if not name.startswith("PYTEST_") and name != "SHOP_MODE"
        ) | FrozenOrderedDict(
            ("PYTHONPATH", str(project)),
            ("PYTEST_DISABLE_PLUGIN_AUTOLOAD", "1"),
            ("PYTHONDONTWRITEBYTECODE", "1"),
        )
        return cls(root=root, environment=environment)

    @effect
    async def run_suite(
        self,
        destination: Path,
        *,
        arguments: OrderedSequence[str],
    ) -> Ok[Suite]:
        cleared = (destination >> unlinked).on(FileNotFoundError) | Ok(None)
        raised(await cleared)
        invocation = FrozenList(executable, "-m", PYTEST, *OPTIONS, *arguments)
        launch = Argv(*invocation) >> executed(
            cwd=self.root,
            env=self.environment
            | FrozenOrderedDict((RESULT_ENV, str(destination))),
            stdin=INHERIT,
            stderr=MERGED,
        )
        process = raised(await launch)
        if process.status not in {0, 1, 5}:
            raise SuiteError(
                process.status, root=self.root, output=process.stdout
            )
        suite = raised(await (destination >> read >> decode(RESULTS)))
        return Ok(suite)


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


def _keyed(keys: Keys, inventory: Suite) -> OrderedSequence[KeyedUnit]:
    units = FrozenList.of(
        (
            node,
            FrozenList.of(case.node for case in collected),
            _unit(keys, node=node),
        )
        for node, collected in grouped_cases(inventory.cases)
    )
    found = keys.analysis.static_unit_keys(
        unit for _, _, unit in units if unit is not None
    )
    return FrozenList.of(
        KeyedUnit(
            node=node,
            cases=collected,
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
    keys: Keys,
    *,
    keyed: OrderedSequence[KeyedUnit],
    previous: OrderedMapping[Key, FrozenList[CaseResult]],
) -> OrderedMapping[str, Decision]:
    noted = keys.outcomes(
        unit.key for unit in keyed if isinstance(unit.key, str)
    )
    return plan(keyed, noted=noted, previous=previous)


def _outcome(
    unit: KeyedUnit,
    *,
    selected: Suite,
    passed: OrderedMapping[str, FrozenList[CaseResult]],
) -> outcomes.Outcome | None:
    if unit.path is None:
        return None
    results = selected.by_node
    if failures := FrozenList.of(
        Finding(path=unit.path, span=None, rule=PYTEST, message=node)
        for node in unit.cases
        if results.get(node) in {Outcome.FAILED, Outcome.ERROR}
    ):
        first, *rest = failures
        return Failed(first=first, rest=FrozenList.of(rest))
    return (
        Passed()
        if (cases := passed.get(unit.node))
        and FrozenList.of(case.node for case in cases) == unit.cases
        else None
    )


def _publish(
    keys: Keys,
    *,
    keyed: OrderedSequence[KeyedUnit],
    selected: Suite,
    commit: Commit,
) -> OrderedMapping[Key, FrozenList[CaseResult]]:
    passed = passed_cases(selected)
    observed = FrozenOrderedDict.of_pairs(
        (unit.key, Observed(outcome=outcome, commit=commit))
        for unit in keyed
        if isinstance(unit.key, str)
        and (outcome := _outcome(unit, selected=selected, passed=passed))
        is not None
    )
    keys.observe_all(observed)
    published = (
        (unit.key, unit.node)
        for unit in keyed
        if isinstance(unit.key, str) and unit.key in observed
    )
    return FrozenOrderedDict.of_pairs(
        (key, group) for key, name in published if (group := passed.get(name))
    )


@final
@record
class Verification:
    inventory: Suite
    selected: Suite
    units: FrozenList[UnitRun]
    timings: Timings

    reused: FrozenList[CaseResult]


def _refresh(
    application: MeasuredApplication,
    *,
    previous: Keys | None,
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
        self.passes = FrozenOrderedDict[Key, FrozenList[CaseResult]]()

    def _open(self) -> MeasuredApplication:
        match Librarian.at(
            self.runner.root,
            environment=FrozenOrderedDict[str, str]((OUTCOME_SCOPE, "main")),
        ):
            case Librarian() as application:
                return MeasuredApplication(application=application)
            case _:
                raise FileNotFoundError(self.runner.root)

    def _verified(
        self,
        keys: Keys,
        *,
        result: Path,
        timings: Timings,
        commit: Commit,
    ) -> Verification:
        collecting = monotonic()
        inventory = value(
            self.runner.run_suite(result, arguments=COLLECT) > run
        )
        collected = monotonic()
        keyed = _keyed(keys, inventory)
        computed = monotonic()
        decisions = _planned(keys, keyed=keyed, previous=self.passes)
        planned = monotonic()
        units = FrozenList.of(
            UnitRun(
                unit=unit.node,
                key=unit.key,
                cases=unit.cases,
                decision=decisions.get(unit.node, Decision.UNKEYABLE),
            )
            for unit in keyed
        )
        selection = FrozenList.of(
            case
            for unit in units
            if unit.decision is not Decision.REUSED
            for case in unit.cases
        )
        executing = monotonic()
        suite = (
            value(self.runner.run_suite(result, arguments=selection) > run)
            if selection
            else EMPTY_SUITE
        )
        executed = monotonic()
        reused = FrozenList.of(
            case
            for unit in units
            if unit.decision is Decision.REUSED and isinstance(unit.key, str)
            for case in self.passes.get(unit.key, FrozenList())
        )
        self.passes |= _publish(
            keys, keyed=keyed, selected=suite, commit=commit
        )
        return Verification(
            reused=reused,
            inventory=inventory,
            selected=suite,
            units=units,
            timings=amend(
                timings,
                to(
                    Timings,
                    inventory=collected - collecting,
                    keying=computed - collected,
                    retrieval=planned - computed,
                    execution=executed - executing,
                    publication=monotonic() - executed,
                ),
            ),
        )

    def sample(
        self,
        scenario: Scenario,
        *,
        number: int,
        commit: Commit,
    ) -> Sample:
        started = monotonic()
        application = self.measured or self._open()
        opened = monotonic()
        found = _refresh(application, previous=self.keys)
        self.keys = found
        self.measured = application
        result = self.scratch / "pytest.json"
        verified = self._verified(
            found,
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
            self.runner.run_suite(result, arguments=FrozenList()) > run
        )
        full_seconds = monotonic() - verified_at
        return Sample(
            round=number,
            scenario=scenario,
            commit=commit,
            index_refresh=application.index_refresh,
            full_seconds=full_seconds,
            incremental=amend(
                verified.timings, to(Timings, wall=verified_at - started)
            ),
            units=verified.units,
            selected=verified.selected,
            fresh=fresh,
            comparison=compare(
                fresh,
                inventory=verified.inventory,
                ran=verified.selected,
                reused=verified.reused,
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
    with scratch_directory(inside=scratch) as temporary:
        return FrozenList.of(
            _sequence(
                project, scratch=temporary, sources=sources, number=number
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
        indexers=FrozenList(str(SCIP_PYTHON)),
        key_format=KEY_FORMAT,
        cache_state=CACHE_STATE,
        check=PYTEST,
        declaration=arguments.declaration,
        command=command,
        samples=FrozenList.of(
            sample
            for number in range(1, arguments.samples + 1)
            for sample in _measured(
                project,
                scratch=arguments.output.parent.absolute(),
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
    _ = arguments.output.write_bytes(
        raised(REPORT.render(report)).encode() + b"\n"
    )
    _ = stdout.write(f"{table(report)}\n\nRaw samples in {arguments.output}\n")
    return int(any(not sample.comparison.agrees for sample in report.samples))

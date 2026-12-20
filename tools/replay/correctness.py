from asyncio import to_thread
from functools import partial
from pathlib import Path
from shutil import copytree, ignore_patterns
from sys import executable, stdout
from tempfile import TemporaryDirectory
from time import monotonic
from typing import Final, final
lazy from collections.abc import Iterator

from pygit2 import Oid, Repository, Signature, init_repository
from pygit2.enums import ResetMode
from std.collections import (
    FrozenList,
    FrozenOrderedDict,
    FrozenOrderedSet,
    OrderedMapping,
    OrderedSequence,
)
from std.effect import effect, threaded
from std.record import record
from std.result import Ok, value

from librarian.core.holds import Commit
from librarian.core.units import TestCase
from librarian.shell.runtime import run
from tools.replay.program import (
    Context,
    ReplayEnvironment,
    Scratch,
    TimeLimits,
    audit_baseline,
    replay_environment,
    replay_librarian,
    replay_revision,
)
from tools.replay_report import Replayed, Stopped, findings, node_id
from tools.replay_results import Outcome

FIXTURE: Final = Path("tests/data/repos/shop")
PYPROJECT: Final = Path("pyproject.toml")
RATES: Final = Path("shop/rates.json")
BILLING: Final = Path("shop/billing.py")
TEST_BILLING: Final = Path("tests/test_billing.py")
TEST_OTHER: Final = Path("tests/test_other.py")
SHADOW: Final = Path("tests/policy.py")
PASSIVE: Final = Path("README.md")
WHO: Final = Signature("Replay", "replay@localhost", 0, 0)
BUDGET: Final = 180.0
DECLARATION: Final = 'data = ["shop/rates.json"]\n'
CONTROL_TESTS: Final = """


def test_selected() -> None:
    assert False


def check_missing() -> None:
    assert True
"""
COLLECTION_HOOK: Final = """
def pytest_configure(config):
    config.addinivalue_line("python_functions", "check_*")
"""
PYTEST: Final = FrozenList((
    executable,
    "-m",
    "pytest",
    "-q",
    "-p",
    "no:cacheprovider",
))
OTHER_TOOL: Final = "9.1.1"
STALE: Final = FrozenOrderedSet((
    f"{TEST_BILLING}::test_total",
    f"{TEST_BILLING}::test_quote[items0]",
    f"{TEST_BILLING}::test_quote[items1]",
))
SELECTED: Final = f"{TEST_OTHER}::test_selected"
MISSING: Final = f"{TEST_OTHER}::check_missing"
UNSTABLE_CASE: Final = f"{TEST_OTHER}::test_unstable"
SHOP_CASES: Final = 5
AFTER_REMOVAL_CASES: Final = 4
UNSTABLE: Final = """\n\ndef test_unstable() -> None:
    from pathlib import Path

    marker = Path(".replay-toggle")
    if marker.exists():
        marker.unlink()
        return
    marker.touch()
    assert False
"""


@final
@record
class Edit:
    path: Path
    text: str | None


@final
@record
class Revision:
    name: str
    fact: str
    edits: FrozenList[Edit] = FrozenList()
    restore: Commit | None = None
    command: FrozenList[str] = PYTEST


def _commit(repository: Repository, name: str) -> Oid:
    repository.index.add_all()
    repository.index.write()
    return repository.create_commit(
        "HEAD",
        WHO,
        WHO,
        name,
        repository.index.write_tree(),
        [] if repository.head_is_unborn else [repository.head.target],
    )


@effect
async def _edits(tree: Path, edits: OrderedSequence[Edit]) -> Ok[None]:
    for edit in edits:
        await _edit(tree, edit)
    return Ok(None)


async def _edit(tree: Path, edit: Edit) -> None:
    target = tree / edit.path
    match edit.text:
        case None:
            await to_thread(target.unlink)
        case text:
            await to_thread(target.parent.mkdir, parents=True, exist_ok=True)
            _ = await to_thread(target.write_text, text, encoding="utf-8")


def _read(tree: Path, relative: Path) -> str:
    return value(
        run(threaded(partial((tree / relative).read_text, encoding="utf-8")))
    )


def _revisions(
    tree: Path, *, baseline: Commit, project: Path
) -> Iterator[Revision]:
    billing = _read(tree, BILLING)
    config = _read(tree, PYPROJECT)
    other = _read(tree, TEST_OTHER)
    yield Revision(name="unchanged", fact="same tree and pytest version")
    yield Revision(
        name="unrelated",
        fact="add README.md",
        edits=FrozenList((Edit(path=PASSIVE, text="# Shop\n"),)),
    )
    yield Revision(
        name="body",
        fact="shop/billing.py changes price to add 1",
        edits=FrozenList((
            Edit(
                path=BILLING,
                text=billing.replace(
                    'return item * rate("vat")', 'return item * rate("vat") + 1'
                ),
            ),
        )),
    )
    yield Revision(
        name="signature",
        fact="shop/billing.py requires a keyword argument in price",
        edits=FrozenList((
            Edit(
                path=BILLING,
                text=billing.replace(
                    "def price(item: float)", "def price(*, item: float)"
                ),
            ),
        )),
    )
    yield Revision(
        name="restore-code", fact="restore baseline source", restore=baseline
    )
    yield Revision(
        name="declared-vat",
        fact="shop/rates.json changes VAT from 1.25 to 1.50",
        edits=FrozenList((Edit(path=RATES, text='{"vat": 1.50}\n'),)),
    )
    yield Revision(name="revert-vat", fact="restore VAT 1.25", restore=baseline)
    yield Revision(
        name="removed-test",
        fact="remove tests/test_other.py",
        edits=FrozenList((Edit(path=TEST_OTHER, text=None),)),
    )
    yield Revision(
        name="shadowed-import",
        fact="add tests/policy.py ahead of root policy.py during pytest import",
        restore=baseline,
        edits=FrozenList((Edit(path=SHADOW, text="SCALE = 4\n"),)),
    )
    yield Revision(
        name="collection-config",
        fact="pyproject.toml collects check_* in addition to test_*",
        restore=baseline,
        edits=FrozenList((
            Edit(
                path=PYPROJECT,
                text=config.replace(
                    'testpaths = ["tests"]',
                    'testpaths = ["tests"]\npython_functions = ["test_*", "check_*"]',
                ),
            ),
        )),
    )
    yield Revision(
        name="restore-config",
        fact="restore pytest collection settings",
        restore=baseline,
    )
    yield Revision(
        name="tool",
        fact=f"run pytest {OTHER_TOOL} in uv overlay",
        command=FrozenList((
            "uv",
            "run",
            "--frozen",
            "--project",
            str(project),
            "--with",
            f"pytest=={OTHER_TOOL}",
            "python",
            *PYTEST[1:],
        )),
    )
    yield Revision(name="revert-tool", fact="restore the locked pytest version")
    yield Revision(
        name="uncertain",
        fact="declare test_lazy_second always-run",
        restore=baseline,
        edits=FrozenList((
            Edit(
                path=PYPROJECT,
                text=f'{config}\nalways = ["{TEST_OTHER}::test_lazy_second"]\n',
            ),
        )),
    )
    yield Revision(
        name="flaky",
        fact="pytest runs test_unstable against alternating untracked marker state",
        restore=baseline,
        edits=FrozenList((Edit(path=TEST_OTHER, text=other + UNSTABLE),)),
    )
    yield Revision(
        name="incomparable",
        fact="pytest aborts collection on import error in tests/test_other.py",
        restore=baseline,
        edits=FrozenList((
            Edit(path=TEST_OTHER, text="import nonexistent_replay_module\n"),
        )),
    )


def _revision(context: Context, revision: Revision) -> Replayed:
    tree = context.scratch.tree
    if revision.restore is not None:
        _restore(context.repository, Oid(hex=revision.restore))
    value(run(_edits(tree, revision.edits)))
    commit = _commit(context.repository, revision.name)
    match replay_revision(
        context, revision.command, commit=str(commit), label=revision.name
    ):
        case Stopped(reason=reason):
            raise SystemExit(reason)
        case step:
            _ = stdout.write(_line(revision, step))
            _ = stdout.flush()
            return step


def _line(revision: Revision, step: Replayed) -> str:
    report = "; ".join(findings(step.comparison)) or "agree"
    reasons = "; ".join(
        f"{node} [{reason}]" for node, reason in step.uncertain.items()
    )
    candidates = FrozenOrderedSet(case.function for case in step.fresh.cases)
    reused = FrozenOrderedSet(case.function for case in step.reused)
    ran = FrozenOrderedSet(case.function for case in step.executed.cases)
    return (
        f"{revision.name} {step.commit[:12]} | {revision.fact}\n"
        f"  pytest {step.fresh.version}, status incremental/fresh {step.keyed_status}/{step.full_status}\n"
        f"  fresh {len(step.fresh.cases)} cases / {len(candidates)} functions, "
        f"executed {len(step.executed.cases)} / {len(ran)}, reused {len(step.reused)} / {len(reused)}\n"
        f"  fresh failures [{', '.join(step.failed)}]\n"
        f"  comparison {report}\n"
        f"  execution due to uncertainty {reasons or 'none'}\n"
    )


def _restore(repository: Repository, baseline: Oid) -> None:
    head = repository.head.peel().id
    repository.reset(baseline, ResetMode.HARD)
    repository.reset(head, ResetMode.SOFT)


@effect
async def _fixture(project: Path, root: Path) -> Ok[Scratch]:
    scratch = Scratch(
        root=root,
        tree=root / "tree",
        database=root / "state" / "graph.db",
        dumps=root / "dumps",
        logs=root / "logs",
    )
    for folder in (scratch.database.parent, scratch.dumps, scratch.logs):
        await to_thread(folder.mkdir, parents=True)
    _ = await to_thread(
        copytree,
        project / FIXTURE,
        scratch.tree,
        ignore=ignore_patterns("__pycache__", ".pytest_cache"),
    )
    return Ok(scratch)


def _context(project: Path, root: Path) -> Context:
    scratch = value(run(_fixture(project, root)))
    repository = init_repository(scratch.tree, initial_head="main")
    value(
        run(
            _edits(
                Path(repository.path),
                FrozenList((
                    Edit(path=Path("info/exclude"), text=".replay-toggle\n"),
                )),
            )
        )
    )
    return Context(
        scratch=scratch,
        repository=repository,
        librarian=replay_librarian(scratch),
        limits=TimeLimits(deadline=monotonic() + BUDGET, per_commit=BUDGET),
        environment=ReplayEnvironment(
            project=project,
            variables=FrozenOrderedDict.of(replay_environment())
            | FrozenOrderedDict((
                ("SHOP_MODE", "ordinary"),
                ("PYTEST_DISABLE_PLUGIN_AUTOLOAD", "1"),
            )),
        ),
    )


def _protected(context: Context) -> Iterator[tuple[str, Replayed]]:
    tree = context.scratch.tree
    other = _read(tree, TEST_OTHER)
    edits = FrozenList((
        Edit(path=Path("policy.py"), text="SCALE = 3\n"),
        Edit(
            path=TEST_OTHER,
            text=other
            + """
\n\ndef test_policy() -> None:
    from policy import SCALE

    assert SCALE == 3


def check_extra() -> None:
    assert True
""",
        ),
    ))
    baseline = _revision(
        context,
        Revision(
            name="baseline",
            fact="declared shop fixture plus policy import and check_extra",
            edits=edits,
        ),
    )
    yield "baseline", baseline
    for revision in _revisions(
        tree, baseline=Commit(baseline.commit), project=context.project
    ):
        yield revision.name, _revision(context, revision)


def _undeclared(context: Context, *, label: str) -> Replayed:
    tree = context.scratch.tree
    return _revision(
        context,
        Revision(
            name=f"{label}-baseline",
            fact="remove vat data declaration before the baseline",
            edits=FrozenList((
                Edit(
                    path=PYPROJECT,
                    text=_read(tree, PYPROJECT).replace(DECLARATION, ""),
                ),
                Edit(path=Path("tests/conftest.py"), text=COLLECTION_HOOK),
            )),
        ),
    )


def _vat(context: Context, *, label: str) -> Replayed:
    return _revision(
        context,
        Revision(
            name=f"{label}-vat",
            fact="only shop/rates.json changes, to VAT 1.50",
            edits=FrozenList((Edit(path=RATES, text='{"vat": 1.50}\n'),)),
        ),
    )


def _audited(context: Context) -> bool:
    baseline = _undeclared(context, label="audited")
    audit = audit_baseline(context, command=PYTEST, step=baseline)
    if context.keys is None:
        return False
    explanations = context.keys.analysis.explain(audit.units)
    rejected = FrozenOrderedSet(
        test
        for detail in explanations.values()
        for test in detail.rejected_tests()
    )
    if rejected != FrozenOrderedSet(
        unit for unit, finding in audit.units.items() if finding.undeclared
    ):
        return False
    unmodeled = FrozenOrderedSet(
        (node_id(unit.subject.test.id), str(path))
        for unit, finding in audit.units.items()
        if isinstance(unit.subject, TestCase)
        for path in finding.undeclared
    )
    for test, path in unmodeled:
        _ = stdout.write(
            f"  Rejected a previous match for {test} after reading {path}\n"
        )
    after = _vat(context, label="audited")
    billing = FrozenOrderedSet((
        f"{TEST_BILLING}::test_total",
        f"{TEST_BILLING}::test_quote",
    ))
    return (
        not audit.gaps
        and baseline.comparison.agrees
        and unmodeled
        == FrozenOrderedSet((test, str(RATES)) for test in billing)
        and after.comparison.agrees
        and FrozenOrderedSet(case.function for case in after.executed.cases)
        == billing
        and len(after.reused) == SHOP_CASES - len(STALE)
        and after.failed == STALE
    )


def _unsafe(context: Context) -> Iterator[Replayed]:
    tree = context.scratch.tree
    _ = _undeclared(context, label="unsafe")
    yield _vat(context, label="unsafe")
    yield _revision(
        context,
        Revision(
            name="unsafe-inventory",
            fact="add failing test_selected and check_missing, collected only via the pytest configuration hook",
            edits=FrozenList((
                Edit(
                    path=TEST_OTHER,
                    text=_read(tree, TEST_OTHER) + CONTROL_TESTS,
                ),
            )),
        ),
    )


def _unsafe_detected(vat: Replayed, mixed: Replayed) -> bool:
    return (
        FrozenOrderedSet(vat.comparison.stale) == STALE
        and len(vat.reused) == SHOP_CASES
        and not vat.executed.cases
        and FrozenOrderedSet(mixed.comparison.stale) == STALE
        and mixed.comparison.missing == (MISSING,)
        and any(
            case.node == SELECTED and case.outcome is Outcome.FAILED
            for case in mixed.executed.cases
        )
        and mixed.keyed_status == mixed.full_status == 1
    )


def _scenario(steps: OrderedMapping[str, Replayed], name: str) -> Replayed:
    match steps.get(name):
        case Replayed() as step:
            return step
        case _:
            raise KeyError(name)


def _expected(steps: OrderedMapping[str, Replayed]) -> bool:
    stable = FrozenList(
        step
        for name, step in steps.items()
        if name not in {"flaky", "incomparable"}
    )
    return (
        all(step.comparison.agrees for step in stable)
        and all(
            _scenario(steps, name).failed == STALE
            for name in ("body", "signature", "declared-vat")
        )
        and len(_scenario(steps, "declared-vat").executed.cases) == len(STALE)
        and all(
            not _scenario(steps, name).executed.cases
            for name in (
                "unchanged",
                "unrelated",
                "restore-code",
                "revert-vat",
                "revert-tool",
            )
        )
        and len(_scenario(steps, "removed-test").fresh.cases)
        == AFTER_REMOVAL_CASES
        and _scenario(steps, "shadowed-import").failed
        == FrozenOrderedSet((f"{TEST_OTHER}::test_policy",))
        and len(_scenario(steps, "collection-config").fresh.cases)
        == len(_scenario(steps, "baseline").fresh.cases) + 1
        and _runner_expected(steps)
    )


def _runner_expected(steps: OrderedMapping[str, Replayed]) -> bool:
    tool = _scenario(steps, "tool")
    return (
        tool.fresh.version == OTHER_TOOL
        and not tool.reused
        and not tool.failed
        and f"{TEST_OTHER}::test_lazy_second"
        in _scenario(steps, "uncertain").uncertain
        and _scenario(steps, "flaky").comparison.flaky == (UNSTABLE_CASE,)
        and bool(_scenario(steps, "incomparable").comparison.incomparable)
    )


def main(project: Path) -> int:
    scratch = project / ".librarian" / "scratch"
    value(run(threaded(partial(scratch.mkdir, parents=True, exist_ok=True))))
    temporary = partial(
        TemporaryDirectory, prefix="replay-correctness-", dir=scratch
    )
    with value(run(threaded(temporary))) as directory:
        root = Path(directory)
        _ = stdout.write(
            f"Fixture {FIXTURE} at working tree, Python {executable}\n"
        )
        _ = stdout.write(
            "Static key experiment in local copies. The audit can veto a match. Fresh runs validate all candidate reuse.\n"
        )
        vat, mixed = _unsafe(_context(project, root / "unsafe"))
        audited = _audited(_context(project, root / "audited"))
        steps = FrozenOrderedDict(
            _protected(_context(project, root / "protected"))
        )
    valid = _unsafe_detected(vat, mixed) and audited and _expected(steps)
    _ = stdout.write(f"Correctness checks {'passed' if valid else 'failed'}\n")
    return 0 if valid else 1

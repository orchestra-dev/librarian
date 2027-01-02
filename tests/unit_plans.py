from pathlib import Path
from typing import Final
lazy from collections.abc import Iterable

from std.collections import FrozenList, FrozenOrderedDict, FrozenOrderedSet
from std.record import amend, to
lazy from std.collections import OrderedMapping, OrderedSequence

from librarian.core import tree, units, verification
from librarian.core.edges import Edge, EdgeKind, Site
from librarian.core.hermetic import (
    FixedInput,
    InputEffect,
    RunnerProfile,
    VersionedInput,
)
from librarian.core.holds import Commit
from librarian.core.indexers import detected, indexer_pins
from librarian.core.keys import (
    Indexed,
    Invocation,
    Part,
    Pins,
    Snapshot,
    Version,
)
from librarian.core.lockfiles import Configs
from librarian.core.outcomes import Failed, Finding, Observed
from librarian.core.selection import Exactly, Graph, Settings, import_graph
from librarian.core.settings import KeyPath, key_path
from librarian.core.symbols import extract
from librarian.core.tree import file_tree
from librarian.core.units import (
    Check,
    Local,
    Recorded,
    RuleFile,
    RuleId,
    RuleTool,
    Tool,
    ToolName,
    Unit,
)
from librarian.core.verification import FileScan
from librarian.shell.interfaces.library import Keys
from tests.fakes import FakeApplication, FakeOpener, FakeOutcomes
from tests.support import (
    PINS,
    entry,
    repo_path,
    symbol,
    toml_settings,
    tracked_file,
    written,
)
lazy from librarian.core.units import Reach, Rule

ROOT: Final = Path("/repo")


PYPROJECT: Final = "pyproject.toml"


LONG: Final = "rules/long.yml"


PRINTS: Final = "rules/print.yml"


SUBJECTS: Final = "a.py", "b.py"


CODE: Final = "checks.py"


TEST_HELPER: Final = "tests/test_helper.py"


TEST_OTHER: Final = "tests/test_other.py"


LIB: Final = "lib.py"


MID: Final = "mid.py"


APP: Final = "app.py"


INTERFACED: Final = LIB, MID, APP


LIB_TEXT: Final = (
    "def f(x: int) -> int:\n    return x\n\n\nclass Shape:\n    pass\n"
)


MID_TEXT: Final = "def wrap(x: int = f(0)) -> int:\n    return x\n"


RULE: Final = b"def rule():\n    return helper()\n\n\ndef helper():\n    return 1\n\n\ndef other():\n    return 2\n"


HELPER_TESTS: Final = """def test_helper():
    assert helper() == 1


def test_plain():
    assert True
"""


TEXTS: Final[FrozenOrderedDict[str, str]] = FrozenOrderedDict((
    (
        PYPROJECT,
        "[tool.ruff]\nline-length = 80\n\n[tool.mypy]\nstrict = true\n",
    ),
    (LONG, "id: long\n"),
    (PRINTS, "id: print\n"),
    ("a.py", "x = 1\n"),
    ("b.py", "y = 2\n"),
    ("c.py", "z = 3\n"),
    (CODE, RULE.decode()),
    (TEST_HELPER, HELPER_TESTS),
    (TEST_OTHER, "def test_other():\n    assert other() == 2\n"),
    (LIB, LIB_TEXT),
    (MID, MID_TEXT),
    (APP, "def main(s: Shape) -> int:\n    return wrap(1)\n"),
))


VERSION: Final = Version("0.40.0")


LOCAL: Final = Local()


def edge(src: str, dst: str, *, kind: EdgeKind, site: Site) -> Edge:
    source = symbol(src)
    return Edge(
        src=source, dst=symbol(dst), kind=kind, path=source.path, site=site
    )


EDGES: Final = (
    edge(
        "checks.py::rule",
        "checks.py::helper",
        kind=EdgeKind.CALL,
        site=Site.BODY,
    ),
    edge("mid.py::wrap", "lib.py::f", kind=EdgeKind.CALL, site=Site.SIGNATURE),
    edge("app.py::main", "mid.py::wrap", kind=EdgeKind.CALL, site=Site.BODY),
    edge(
        f"{TEST_HELPER}::test_helper",
        "checks.py::helper",
        kind=EdgeKind.CALL,
        site=Site.BODY,
    ),
    edge(
        "app.py::main", "lib.py::Shape", kind=EdgeKind.TYPE, site=Site.SIGNATURE
    ),
)


NO_EDGES: Final = FrozenList[Edge]()


def graph(
    texts: OrderedMapping[str, str],
    *,
    edges: OrderedSequence[Edge],
) -> Graph:
    items = FrozenList(map(repo_path, texts))
    tree = file_tree(items)
    found = FrozenList(
        each
        for path in (CODE, TEST_HELPER, TEST_OTHER, *INTERFACED)
        for each in extract(
            repo_path(path), source=entry(texts, path).encode()
        ).values()
    )
    imports = import_graph(FrozenList(), tree=tree)
    configs = Configs.of(
        FrozenOrderedDict((
            (
                repo_path(PYPROJECT),
                toml_settings(entry(texts, PYPROJECT)),
            ),
        ))
    )
    return Graph.of(
        imports,
        symbols=found,
        edges=FrozenList((*EDGES, *edges)),
        configs=configs,
    )


def unit_snapshot(
    texts: OrderedMapping[str, str],
    *,
    edges: OrderedSequence[Edge],
    syntax_errors: Iterable[str] = (),
) -> Snapshot:
    items = FrozenList(map(repo_path, texts))
    return Snapshot(
        tree=file_tree(items),
        graph=graph(texts, edges=edges),
        files=FrozenOrderedDict(
            (repo_path(path), written(text)) for path, text in texts.items()
        ),
        pins=PINS,
        syntax_errors=FrozenOrderedSet(map(repo_path, syntax_errors)),
    )


def open_keys(
    *edits: tuple[str, str],
    edges: OrderedSequence[Edge] = NO_EDGES,
    outcomes: FakeOutcomes | None = None,
    syntax_errors: Iterable[str] = (),
) -> Keys:
    snapshot = unit_snapshot(
        FrozenOrderedDict((*TEXTS.items(), *edits)),
        edges=edges,
        syntax_errors=syntax_errors,
    )
    found = Keys.at(
        ROOT,
        open_application=FakeOpener(
            application=FakeApplication(
                snapshot=snapshot,
                outcomes=outcomes if outcomes is not None else FakeOutcomes(),
            )
        ),
    )
    assert isinstance(found, Keys)
    return found


def ruff(keys: Keys) -> Settings:
    under = key_path("tool.ruff")
    assert isinstance(under, KeyPath)
    return Settings(
        of=Exactly(file=tracked_file(keys.tree, PYPROJECT)), under=under
    )


def check(
    keys: Keys,
    rule: Rule,
    *,
    version: Version = VERSION,
    reach: Reach = LOCAL,
) -> Check:
    return Check(
        tool=Tool(name=ToolName("ast-grep"), version=version),
        rule=rule,
        config=FrozenList((ruff(keys),)),
        reach=reach,
        invocation=Invocation(arguments=FrozenList(("ast-grep", "scan"))),
    )


def file_rule(keys: Keys, path_text: str) -> RuleFile:
    return RuleFile(file=tracked_file(keys.tree, path_text))


def failed() -> Observed:
    return Observed(
        outcome=Failed(
            first=Finding(
                path=repo_path("a.py"),
                span=None,
                rule="long",
                message="line too long",
            ),
            rest=FrozenList(),
        ),
        commit=Commit("checked"),
    )


def pytest_check(keys: Keys) -> Check:
    return amend(
        check(keys, RuleTool(id=RuleId("pytest"))),
        to(
            Check,
            tool=Tool(name=ToolName("pytest"), version=Version("9.0.0")),
            invocation=Invocation(arguments=FrozenList(("pytest",))),
            reach=Recorded(),
        ),
    )


def profile_keys(*edits: tuple[str, str]) -> Keys:
    keys = open_keys(*edits)
    plan = detected(FrozenList(TEXTS), project="profiles")
    pins = amend(
        PINS,
        to(
            Pins,
            index=Indexed.by(plan.commands),
            indexers=indexer_pins(plan.commands),
        ),
    )
    snapshot = amend(
        keys.session,
        to(
            Snapshot,
            pins=pins,
            indexed_sources=FrozenOrderedSet(
                repo_path(path) for path in TEXTS if path.endswith(".py")
            ),
        ),
    )
    return amend(keys, to(Keys, session=snapshot, index_plan=plan))


def runner_profile() -> RunnerProfile:
    return RunnerProfile(
        recipe=repo_path(LONG),
        inputs=FrozenOrderedDict(
            (
                effect,
                VersionedInput(files=FrozenOrderedSet((repo_path(PRINTS),)))
                if effect is InputEffect.ENVIRONMENT
                else FixedInput(),
            )
            for effect in InputEffect
        ),
    )


CHECK_PART: Final = Part(path=tree.ROOT)


CHECK_NAME: Final = "scan"


def file_scan(keys: Keys) -> verification.FileScan:
    rule = verification.RuleSelection(definition=file_rule(keys, PRINTS))
    return verification.FileScan(
        check=check(keys, file_rule(keys, LONG)),
        files=FrozenOrderedSet(
            tracked_file(keys.tree, path) for path in SUBJECTS
        ),
        rules=FrozenOrderedDict((
            (RuleId("left"), rule),
            (RuleId("right"), rule),
        )),
    )


def decisions(
    keys: Keys,
    plan: verification.Plan,
    purpose: verification.Purpose,
) -> FrozenList[verification.Decision]:
    return entry(keys.decisions(plan, purpose=purpose), CHECK_NAME)


def controlled_requests(
    keys: Keys,
    profile: RunnerProfile,
) -> FrozenOrderedDict[str, verification.Request]:
    scan = file_scan(keys)
    controlled = amend(
        scan,
        to(FileScan, check=amend(scan.check, to(Check, execution=profile))),
    )
    return FrozenOrderedDict(((CHECK_NAME, controlled),))


def pytest_requests(
    keys: Keys,
    profile: RunnerProfile,
    *,
    case: str | None = None,
) -> FrozenOrderedDict[str, verification.Request]:
    test = entry(keys.session.graph.by_id, symbol(f"{TEST_HELPER}::test_plain"))
    unit = Unit(
        check=amend(pytest_check(keys), to(Check, execution=profile)),
        subject=units.TestCase(test=test, case=case),
    )
    request = verification.Target(
        scope=verification.ScopeName("plain"), unit=unit
    )
    return FrozenOrderedDict(((CHECK_NAME, FrozenList((request,))),))

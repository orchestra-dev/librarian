from functools import partial
from pathlib import Path
from shlex import join
from typing import Final, final
lazy from collections.abc import Callable, Iterable

from std import blocking
from std.collections import FrozenList, FrozenOrderedDict
from std.effect import settled
from std.record import amend, record, to
from std.result import Ok, raised
from std.runtime import run
lazy from std.collections import OrderedMapping, OrderedSequence
lazy from std.effect import Effect

from librarian.core.digests import content_digest
from librarian.core.indexers import (
    Build,
    BuildSources,
    IndexPlan,
    PythonEnvironment,
    detected,
)
from librarian.core.keys import Version
from librarian.core.scip import (
    IndexInfo,
    IndexManifest,
    IndexMeta,
    index_meta,
)
from librarian.shell.infrastructure.index.store import (
    AnalysisStore,
    BuildRequest,
    DependencyIndexes,
    IndexFiles,
    IndexView,
    Published,
)
from tests.calls import CallLog
from tests.commands import Command, Invocation
from tests.indexer import DISCOUNTED, PRICE, compiled, fixture_environment
from tests.scip_fixtures import CALLER, Range, doc, index, occ
from tests.support import BILLING, entry, sample

OUTPUT: Final = "--output"


REBUILT: Final = 2


VERSION: Final = Version("1.2.3")


NO_SOURCES: Final = BuildSources(commit="abc", sources=FrozenOrderedDict())


ONE: Final = index(doc("one.py"))


TWO: Final = index(doc("two.py"))


VENV: Final = "/trees/venv"


IN_VENV: Final = FrozenOrderedDict[str, str](
    ("UV_PROJECT_ENVIRONMENT", VENV), ("UV_LINK_MODE", "copy")
)


def no_sources() -> BuildSources:
    return NO_SOURCES


@record
class Reply:
    stdout: str = ""
    output: bytes = b""


def output(arguments: OrderedSequence[str]) -> Path | None:
    if OUTPUT not in arguments:
        return None
    argument, *_ = arguments[arguments.index(OUTPUT) + 1 :]
    return Path(argument)


@record
class FakeStarter:
    replies: FrozenOrderedDict[Invocation, Reply]
    journal: Path

    def __call__(self, process: Command) -> Effect[str]:
        arguments = process.arguments
        target = output(arguments)
        normalized = FrozenList.of(
            target.name if target is not None and item == str(target) else item
            for item in arguments
        )
        invocation = Invocation.capture(process)
        reply = entry(
            self.replies,
            amend(invocation, to(Invocation, arguments=normalized)),
        )
        with self.journal.open("a", encoding="utf-8") as journal:
            _ = journal.write(join(normalized) + "\n")
        if target is not None:
            _ = target.write_bytes(reply.output)
        return settled(Ok(reply.stdout))


def files(tmp_path: Path) -> IndexFiles:
    output = tmp_path / "out"
    output.mkdir(exist_ok=True)
    return IndexFiles(
        store=AnalysisStore(path=output / "index.scip"),
        cache=DependencyIndexes(path=tmp_path / "deps"),
    )


def starter(
    tmp_path: Path,
    replies: OrderedMapping[Invocation, Reply] | None = None,
) -> FakeStarter:
    return FakeStarter(
        replies=FrozenOrderedDict.of(
            replies or FrozenOrderedDict[Invocation, Reply]()
        ),
        journal=tmp_path / "started",
    )


def all_started(starter: FakeStarter) -> bool:
    journal = starter.journal
    started = journal.read_text(encoding="utf-8") if journal.exists() else ""
    return FrozenList.of(started.splitlines()) == FrozenList.of(
        join(process.arguments) for process in starter.replies
    )


def project(tmp_path: Path) -> Path:
    root = tmp_path / "proj"
    root.mkdir()
    return root


def plan(*commands: str, setup: Iterable[str] = ()) -> IndexPlan:
    return IndexPlan(
        project="app",
        setup=FrozenList.of(setup),
        commands=FrozenList.of(commands),
        environment=None,
        tsconfig=None,
    )


def process(
    root: Path,
    *arguments: str,
    output: str = "DIAGNOSTIC",
    inherit: str = "CALLER",
) -> Invocation:
    return Invocation(
        arguments=FrozenList.of(arguments),
        cwd=root,
        environment=IN_VENV,
        output=output,
        inherit=inherit,
    )


def part(number: int) -> str:
    return f"index.tmp.part{number}"


def published(files: IndexFiles) -> Path:
    analysis = files.store.current()
    assert analysis is not None
    return files.store.directory / f"{analysis.entry.generation}.scip"


def publication(files: IndexFiles, data: bytes) -> Published:
    meta = index_meta(
        "abc",
        commands=FrozenList(),
        sources=FrozenOrderedDict(
            ("billing.py", BILLING.encode()), ("caller.py", CALLER.encode())
        ),
        data=data,
    )
    staging = files.store.path.with_suffix(".tmp")
    _ = staging.write_bytes(data)
    return files.store.publish(
        staging,
        identity=content_digest(data),
        meta=meta,
        dependencies=FrozenList(),
    )


def publish(files: IndexFiles, data: bytes) -> IndexManifest:
    _ = publication(files, data)
    manifest = files.built()
    assert manifest is not None
    return manifest


def outcome(view: IndexView | None) -> Build | None:
    assert view is not None
    return view.state.last


def at_commit(root: Path, *path_names: str, commit: str) -> BuildSources:
    return amend(taken(root, *path_names), to(BuildSources, commit=commit))


def taken(root: Path, *path_names: str) -> BuildSources:
    return BuildSources(
        commit="abc",
        sources=FrozenOrderedDict.of_pairs(
            (path, (root / path).read_bytes()) for path in path_names
        ),
    )


SHOP: Final = detected(FrozenList("item.py", "use.py", "ui.ts"), project="shop")
PYTHON_SHOP: Final = detected(FrozenList("item.py", "use.py"), project="shop")


USE: Final = doc("use.py")


UI: Final = doc("ui.ts")


@final
class ShopIndex:
    prepare = staticmethod(fixture_environment)

    def __init__(
        self,
        *,
        partial_output: bytes | None = None,
        companion: bytes | None = None,
    ) -> None:
        self.log = CallLog()
        self.companion = companion if companion is not None else index(UI)
        self.partial_output = partial_output

    def index(
        self,
        root: Path,
        /,
        *,
        plan: IndexPlan,
        prepared: PythonEnvironment,
        **_options: object,
    ) -> Effect[FrozenList[bytes]]:
        _ = prepared
        self.log.add("index", plan.python_files, plan.commands)
        item = (
            doc("item.py", occ("local 0", Range(line=1, start=11, end=12)))
            if (root / "item.py").read_text() == DISCOUNTED
            else doc("item.py")
        )
        if plan.python_files == SHOP.python_files:
            if plan.commands == PYTHON_SHOP.commands:
                return compiled(index(USE, item))
            return compiled(index(USE, item), index(UI))
        patch = (
            self.partial_output
            if self.partial_output is not None
            else index(item, USE)
        )
        if plan.commands == SHOP.commands:
            return compiled(patch, self.companion)
        return compiled(patch)

    def index_dependency(
        self,
        _root: Path,
        /,
        *,
        output: Path,
        **_options: object,
    ) -> Effect[None]:
        self.log.add("index_dependency")
        _ = output.write_bytes(b"")
        return settled(Ok(None))


def shop(root: Path) -> None:
    _ = (root / "item.py").write_text(PRICE)
    _ = (root / "use.py").write_text("from item import price\n")
    _ = (root / "ui.ts").write_text(sample("data/web/export-ui.ts"))


def build(
    files: IndexFiles,
    request: BuildRequest,
    *,
    snapshot: Callable[[], BuildSources],
) -> IndexView | None:
    building = files.building(request, sourcing=blocking.call(snapshot))
    return raised(building > run)


def shop_build(
    root: Path,
    *,
    files: IndexFiles,
    indexer: ShopIndex,
    chosen: IndexPlan = SHOP,
    commit: str = "abc",
) -> IndexInfo:
    paths = (
        ("item.py", "use.py")
        if chosen.commands == PYTHON_SHOP.commands
        else ("item.py", "use.py", "ui.ts")
    )
    view = build(
        files,
        BuildRequest(root=root, plan=chosen, indexer=indexer),
        snapshot=partial(at_commit, root, *paths, commit=commit),
    )
    result = outcome(view)
    assert isinstance(result, IndexMeta)
    return result

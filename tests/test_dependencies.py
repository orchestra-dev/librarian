from os import utime
from pathlib import Path
from shutil import copytree, rmtree
from typing import Final

import pytest
from pygit2 import Repository
from std import blocking
from std.collections import (
    FrozenList,
    FrozenOrderedDict,
    FrozenOrderedSet,
    OrderedMapping,
    OrderedSet,
)
from std.effect import settled
from std.record import amend, field, stateful, to
from std.result import Ok, raised
from std.runtime import run
lazy from std.effect import Effect

from librarian.core import agents, units
from librarian.core.agents import AgentName
from librarian.core.dependencies import (
    Dependency,
    DependencyBehind,
    DependencyUnindexed,
    Installed,
    Registry,
    Reinstalled,
)
from librarian.core.edges import ALL_KINDS
from librarian.core.hermetic import EnvironmentFailed, TreeRun
from librarian.core.holds import Aspect, Read, read_digests
from librarian.core.indexers import (
    NO_ENVIRONMENT,
    IndexPlan,
    Package,
    PythonEnvironment,
)
from librarian.core.keys import (
    NO_VERSIONS,
    IndexBehind,
    Snapshot,
    Unlocked,
    Version,
)
from librarian.core.lockfiles import DistributionFile
from librarian.core.packages import PackageName
from librarian.core.probes import Probe, lookup_presences
from librarian.core.python_bindings import ModuleName
from librarian.core.resync import IndexPolicy
from librarian.core.scip import index_meta
from librarian.core.selection import (
    Closure,
    Exactly,
    Named,
    One,
    Settings,
    Union,
    Uses,
    all_symbols,
    select,
    symbols_of,
)
from librarian.core.settings import KeyPath, key_path
from librarian.core.symbols import QualName, parse_qualname
from librarian.core.tree import File, RepoPath, Role, classify
from librarian.core.units import Check, InFile, RuleFile, Tool, ToolName, Unit
from librarian.core.writes import WRITE, HookPath, ToolInput, WriteRequest
from librarian.shell.application import DB_ENV, Librarian
from librarian.shell.history import Advance, History, RevisionInfo
from librarian.shell.index_wire import EncodedMeta, dependency_bytes
from librarian.shell.infrastructure.index.store import (
    DEPENDENCY_CACHE,
    META_FILE,
    SNAPSHOTS,
)
from librarian.shell.infrastructure.shared.files import CACHE_ENV, read_optional
from librarian.shell.infrastructure.trees import TrackedTree
from librarian.shell.installations import Inventory, PackageDetails
from librarian.shell.interfaces.library import CommandGraph, Keys
from tests import locked_checkout
from tests.calls import CallLog, call
from tests.claiming import claim
from tests.fakes import TREE_ROOT, FakeTree
from tests.indexer import compiled
from tests.locked_checkout import COMMIT
from tests.program import InProcessLaunch
from tests.scip_fixtures import OccurrenceRole, Range, doc, index, occ
from tests.support import (
    commit,
    entry,
    init,
    repo_path,
    stage,
    symbol,
    tracked_file,
    write_file,
)
lazy from librarian.core.reaches import UnitKey
lazy from librarian.core.symbols import SymbolId
lazy from librarian.shell.infrastructure.shared.processes import Process

BUMPED: Final = "2" * 40


SITE: Final = ".venv/lib/python3.15/site-packages"


STD_ORIGIN: Final = f"{SITE}/std-0.1.0.dist-info/direct_url.json"


EDITABLE: Final = '{"url": "file:///tools", "dir_info": {"editable": true}}'


STD: Final = "scip-python python std 0.1.0 "


FROZEN_LIST: Final = f"{STD}`std.collections`/FrozenList#"


SIZE: Final = f"{STD}`std.collections`/size()."


BASE: Final = f"{STD}`std.base`/Base#"


APP: Final = """\
from std.collections import FrozenList, size


def make():
    return FrozenList()


def other(items):
    return size(items)


def check():
    return None
"""


COLLECTIONS: Final = """\
from std.base import Base


class FrozenList(Base):
    pass


def size(items):
    return len(items)


def unused():
    return 0
"""


BASE_MODULE: Final = "class Base:\n    pass\n"


BASE_FILE: Final = "std/base.py"


RULE_YAML: Final = "std/config/rules/long.yml"


TOOL_TOML: Final = "std/config/pyproject.toml"


TOOL_JSON: Final = "std/config/jscpd.json"


SHIPPED_RULE: Final = "id: long\nlanguage: python\n"


SHIPPED_TOML: Final = (
    '[project]\nname = "shipped"\n\n[tool.uv.workspace]\nmembers = []\n\n'
    "[tool.ruff]\nline-length = 80\n\n[tool.mypy]\nstrict = true\n"
)


SHIPPED_JSON: Final = '{"threshold": 0, "reporters": ["console"]}\n'


CHANGED_BASE: Final = "class Base:\n    kind = 1\n"


_DOCUMENT: Final = doc(
    "app.py",
    occ(FROZEN_LIST, Range(line=4, start=11, end=21)),
    occ(SIZE, Range(line=8, start=11, end=15)),
)


REPO_INDEX: Final = index(_DOCUMENT)


COLLECTIONS_DOCUMENT: Final = doc(
    "std/collections.py",
    occ(
        FROZEN_LIST,
        Range(line=3, start=6, end=16),
        role=OccurrenceRole.DEFINITION,
    ),
    occ(BASE, Range(line=3, start=17, end=21)),
    occ(SIZE, Range(line=7, start=4, end=8), role=OccurrenceRole.DEFINITION),
)


BASE_DOCUMENT: Final = doc(
    BASE_FILE,
    occ(BASE, Range(line=0, start=6, end=10), role=OccurrenceRole.DEFINITION),
)


STD_INDEX: Final = index(
    COLLECTIONS_DOCUMENT,
    BASE_DOCUMENT,
)


MAKE: Final = symbol("app.py::make")


OTHER: Final = symbol("app.py::other")


MOUNTED_LIST: Final = symbol("@deps/std/std/collections.py::FrozenList")


MOUNTED_BASE: Final = symbol("@deps/std/std/base.py::Base")


MOUNTED_SIZE: Final = symbol("@deps/std/std/collections.py::size")


@stateful
class DependencyIndexer:
    environment: PythonEnvironment = NO_ENVIRONMENT
    log: CallLog = field(default_factory=CallLog)
    data: bytes = REPO_INDEX

    def index(
        self,
        _root: Path,
        /,
        **_options: object,
    ) -> Effect[FrozenList[bytes]]:
        self.log.add("index")
        return compiled(self.data)

    def index_runs(self) -> int:
        return sum(1 for each in self.log.calls if each.method == "index")

    def dependency_runs(self) -> int:
        return sum(
            1 for each in self.log.calls if each.method == "index_dependency"
        )

    def prepare(
        self,
        _root: Path,
        /,
        *,
        plan: IndexPlan,
    ) -> Effect[PythonEnvironment]:
        _ = plan
        return settled(Ok(self.environment))

    def index_dependency(
        self,
        _root: Path,
        /,
        *,
        dependency: Dependency,
        environment: PythonEnvironment,
        source: Path,
        output: Path,
    ) -> Effect[None]:
        assert environment == self.environment
        base = read_optional(source / BASE_FILE)
        self.log.add("index_dependency", dependency.name, dependency.pin, base)
        _ = output.write_bytes(STD_INDEX)
        return settled(Ok(None))


TWO: Final = 2


def _scanned(venv: Path, *, details: PackageDetails) -> Inventory:
    return raised(Inventory.at(venv, details=details) > run)


def _vcs(commit: str) -> str:
    return (
        '{"url": "https://example.com/std.git",'
        f' "vcs_info": {{"vcs": "git", "commit_id": "{commit}"}}}}'
    )


def _install(
    root: Path,
    name: str,
    files: OrderedMapping[str, str],
    *,
    origin: str = "",
) -> None:
    info = f"{SITE}/{name}-0.1.0.dist-info"
    write_file(root, f"{info}/METADATA", f"Name: {name}\nVersion: 0.1.0\n")
    write_file(root, f"{info}/RECORD", "".join(f"{path},,\n" for path in files))
    if origin:
        write_file(root, f"{info}/direct_url.json", origin)
    for path, text in files.items():
        write_file(root, f"{SITE}/{path}", text)


def _repo(root: Path) -> Path:
    commit(_staged(root), "init")
    return root


def _staged(root: Path) -> Path:
    init(root)
    write_file(root, ".gitignore", ".venv/\n")
    write_file(root, "app.py", APP)
    write_file(root, "uv.lock", locked_checkout.lock(COMMIT))
    _install(
        root,
        "std",
        FrozenOrderedDict(
            ("std/__init__.py", ""),
            ("std/collections.py", COLLECTIONS),
            (BASE_FILE, BASE_MODULE),
            (RULE_YAML, SHIPPED_RULE),
            (TOOL_TOML, SHIPPED_TOML),
            (TOOL_JSON, SHIPPED_JSON),
            ("../../../bin/std-tool", ""),
        ),
        origin=_vcs(COMMIT),
    )
    _install(
        root,
        "pydantic",
        FrozenOrderedDict((
            "pydantic/__init__.py",
            "class BaseModel:\n    pass\n",
        )),
    )
    _install(
        root,
        "tools",
        FrozenOrderedDict(("tools.pth", "/elsewhere\n")),
        origin=EDITABLE,
    )
    stage(root)
    return root


def _opened(
    root: Path,
    *,
    cache: Path,
    indexer: DependencyIndexer,
) -> Librarian:
    found = InProcessLaunch(
        indexer=indexer, commands=FrozenList("index")
    ).opened(
        root,
        environment=FrozenOrderedDict[str, str]((CACHE_ENV, str(cache))),
    )
    assert found is not None
    _ = found.build_index()
    return found


def _snapshot(found: Librarian) -> Snapshot:
    _ = found.build_index()
    _ = found.refresh()
    snapshot = found.keys()
    assert isinstance(snapshot, Snapshot)
    return snapshot


def _reach(start: SymbolId, *, snapshot: Snapshot) -> Closure:
    return Closure(
        step=Uses(
            kinds=ALL_KINDS,
            of=One(symbol=entry(snapshot.graph.by_id, start)),
            within=all_symbols(snapshot.tree),
        )
    )


def _closure(start: SymbolId, *, snapshot: Snapshot) -> OrderedSet[str]:
    found = select(
        _reach(start, snapshot=snapshot),
        tree=snapshot.tree,
        graph=snapshot.graph,
    )
    return FrozenOrderedSet.of(str(each.id) for each in symbols_of(found))


def _uses(start: SymbolId, *, snapshot: Snapshot) -> OrderedSet[SymbolId]:
    return FrozenOrderedSet.of(
        edge.dst for edge in entry(snapshot.graph.uses, start)
    )


def _imported(path_text: str, *, snapshot: Snapshot) -> OrderedSet[str]:
    found = snapshot.graph.files.imported(repo_path(path_text))
    return FrozenOrderedSet.of(str(each) for each in found)


def _mounted_name(path: RepoPath) -> str | None:
    match path.parts:
        case ["@deps", name, _, *_]:
            return name
        case _:
            return None


def _keys(snapshot: Snapshot) -> FrozenList[str]:
    reads = FrozenList.of(
        Read(selection=_reach(start, snapshot=snapshot), aspect=Aspect.BODY)
        for start in (MAKE, OTHER)
    )
    return FrozenList.of(read_digests(reads, snapshot=snapshot).values())


def _changed_std(root: Path) -> None:
    write_file(root, "uv.lock", locked_checkout.lock(BUMPED))
    write_file(root, f"{SITE}/std/base.py", CHANGED_BASE)
    write_file(root, STD_ORIGIN, _vcs(BUMPED))
    stage(root)
    commit(root, "bump std")


def test_repository_code_has_edges_into_a_git_dependency(
    tmp_path: Path,
) -> None:
    found = _opened(
        _repo(tmp_path / "repo"),
        cache=tmp_path / "cache",
        indexer=DependencyIndexer(),
    )
    snapshot = _snapshot(found)
    assert MOUNTED_LIST in _uses(MAKE, snapshot=snapshot)
    assert MOUNTED_SIZE in _uses(OTHER, snapshot=snapshot)
    assert _closure(MAKE, snapshot=snapshot) >= FrozenOrderedSet(
        str(MOUNTED_LIST), str(MOUNTED_BASE)
    )
    assert "@deps/std/std/collections.py" in _imported(
        "app.py", snapshot=snapshot
    )
    assert "@deps/std/std/base.py" in _imported(
        "@deps/std/std/collections.py", snapshot=snapshot
    )
    assert snapshot.tree.file(repo_path("@deps/std/std/base.py")) == File(
        path=repo_path("@deps/std/std/base.py"),
        language=classify(repo_path("x.py")).language,
        role=Role.DEPENDENCY,
    )


def test_an_indexed_dependency_file_is_an_indexed_source(
    tmp_path: Path,
) -> None:
    found = _opened(
        _repo(tmp_path / "repo"),
        cache=tmp_path / "cache",
        indexer=DependencyIndexer(),
    )
    mounted = FrozenOrderedSet.of(
        map(
            repo_path, ("@deps/std/std/collections.py", "@deps/std/std/base.py")
        )
    )
    assert mounted <= _snapshot(found).indexed_sources


def test_registry_and_editable_packages_are_not_indexed(tmp_path: Path) -> None:
    session = _opened(
        _repo(tmp_path / "repo"),
        cache=tmp_path / "cache",
        indexer=DependencyIndexer(),
    )
    snapshot = _snapshot(session)
    mounted = FrozenOrderedSet.of(
        name
        for path in snapshot.tree.nodes
        if (name := _mounted_name(path)) is not None
    )
    assert mounted == FrozenOrderedSet("std")


def test_one_checkout_keys_alike_under_an_empty_dependency_cache(
    tmp_path: Path,
) -> None:
    root = _repo(tmp_path / "repo")
    indexer = DependencyIndexer()
    snapshot = _snapshot(
        _opened(root, cache=tmp_path / "built", indexer=indexer)
    )
    built = _keys(snapshot)
    uncached = _snapshot(
        _opened(root, cache=tmp_path / "bare", indexer=indexer)
    )
    bare = _keys(uncached)
    cached = _snapshot(_opened(root, cache=tmp_path / "bare", indexer=indexer))
    reused = _keys(cached)
    assert (bare, reused) == (built, built)
    assert indexer.dependency_runs() == TWO


def test_keying_refuses_while_a_locked_dependency_is_unindexed(
    tmp_path: Path,
) -> None:
    cache = tmp_path / "cache"
    found = _opened(
        _repo(tmp_path / "repo"), cache=cache, indexer=DependencyIndexer()
    )
    rmtree(cache / DEPENDENCY_CACHE)
    _ = found.refresh()
    refused = found.keys()
    assert refused == DependencyUnindexed(
        package=PackageName("std"), pin=COMMIT
    )
    assert str(refused) == f"the index of std at {COMMIT} is missing"


def test_keying_refuses_a_dependency_installed_from_another_commit(
    tmp_path: Path,
) -> None:
    root = _repo(tmp_path / "repo")
    write_file(root, STD_ORIGIN, _vcs(BUMPED))
    found = _opened(root, cache=tmp_path / "cache", indexer=DependencyIndexer())
    refused = Keys.opened(found)
    assert isinstance(refused, Reinstalled)
    assert str(refused) == (
        f"std 0.1.0 is installed from git {BUMPED}"
        f" but the lock pins it from git {COMMIT}"
    )


def test_keying_refuses_a_package_the_lock_doesnt_list_where_tests_run(
    tmp_path: Path,
) -> None:
    found = _opened(
        _repo(tmp_path / "repo"),
        cache=tmp_path / "cache",
        indexer=DependencyIndexer(),
    )
    extra = Installed(
        name=PackageName("extra"),
        version="1.0",
        location=str(tmp_path),
        files=FrozenList(),
        source=Registry(),
    )
    tested = amend(
        found,
        to(
            Librarian,
            tree=FakeTree(root=TREE_ROOT, tested=FrozenList(extra)),
        ),
    )
    refused = Keys.opened(tested)
    assert refused == Unlocked(
        package=PackageName("extra"), version="1.0", locked=NO_VERSIONS
    )


def test_a_second_repository_reuses_the_cached_dependency_index(
    tmp_path: Path,
) -> None:
    indexer = DependencyIndexer()
    cache = tmp_path / "cache"
    session = _opened(_repo(tmp_path / "a"), cache=cache, indexer=indexer)
    first = _snapshot(session)
    input_session = _opened(_repo(tmp_path / "b"), cache=cache, indexer=indexer)
    second = _snapshot(input_session)
    assert indexer.dependency_runs() == 1
    assert MOUNTED_LIST in _uses(MAKE, snapshot=second)
    assert _closure(MAKE, snapshot=first) == _closure(MAKE, snapshot=second)


@pytest.mark.parametrize("installed", FrozenList(CHANGED_BASE, None))
def test_alternating_checkouts_reuse_each_dependency_index(
    tmp_path: Path,
    installed: str | None,
) -> None:
    indexer = DependencyIndexer()
    cache = tmp_path / "cache"
    first = _repo(tmp_path / "a")
    second = _repo(tmp_path / "b")
    if installed is None:
        (second / SITE / BASE_FILE).unlink()
    else:
        write_file(second, f"{SITE}/{BASE_FILE}", installed)

    def keyed(root: Path) -> FrozenList[str]:
        opened = _opened(root, cache=cache, indexer=indexer)
        return _keys(_snapshot(opened))

    cold_first, cold_second = keyed(first), keyed(second)
    assert (keyed(first), keyed(second)) == (cold_first, cold_second)
    first_make, first_other = cold_first
    second_make, second_other = cold_second
    assert first_make != second_make
    assert first_other == second_other
    indexed = FrozenList.of(
        each for each in indexer.log.calls if each.method == "index_dependency"
    )
    expected = installed.encode() if installed is not None else None
    assert indexed == FrozenList(
        call("index_dependency", "std", COMMIT, BASE_MODULE.encode()),
        call("index_dependency", "std", COMMIT, expected),
    )


def test_a_shared_cache_uses_the_environment_passed_to_the_indexer(
    tmp_path: Path,
) -> None:
    first = DependencyIndexer()
    package = Package(
        name="dep",
        version="1",
        files=FrozenList(DistributionFile("dep/mod.py")),
    )
    second = amend(
        first,
        to(
            DependencyIndexer,
            environment=PythonEnvironment(
                paths=FrozenList(), packages=FrozenList(package)
            ),
        ),
    )
    cache = tmp_path / "cache"
    left = _repo(tmp_path / "a")
    right = _repo(tmp_path / "b")
    _ = _snapshot(_opened(left, cache=cache, indexer=first))
    _ = _snapshot(_opened(right, cache=cache, indexer=second))
    assert first.dependency_runs() == TWO


def test_dependency_indexes_follow_provider_file_ownership(
    tmp_path: Path,
) -> None:
    indexer = DependencyIndexer()
    cache = tmp_path / "cache"
    first = _repo(tmp_path / "a")
    second = _repo(tmp_path / "b")
    write_file(
        second,
        f"{SITE}/pydantic-0.1.0.dist-info/RECORD",
        "external/__init__.py,,\n",
    )
    for root in (first, second, first, second):
        _ = _snapshot(_opened(root, cache=cache, indexer=indexer))
    assert indexer.dependency_runs() == TWO


def test_a_dependency_index_from_an_older_librarian_is_rebuilt(
    tmp_path: Path,
) -> None:
    indexer = DependencyIndexer()
    cache = tmp_path / "cache"
    _ = _opened(_repo(tmp_path / "a"), cache=cache, indexer=indexer)
    _outdated(cache)
    session = _opened(_repo(tmp_path / "b"), cache=cache, indexer=indexer)
    second = _snapshot(session)
    assert indexer.dependency_runs() == TWO
    assert MOUNTED_LIST in _uses(MAKE, snapshot=second)
    _ = _opened(_repo(tmp_path / "c"), cache=cache, indexer=indexer)
    assert indexer.dependency_runs() == TWO


def _outdated(cache: Path) -> None:
    [meta] = cache.rglob(META_FILE)
    input_index_meta = index_meta(
        None, commands=FrozenList(), sources=FrozenOrderedDict()
    )
    input_dependency_bytes = dependency_bytes(
        EncodedMeta.of(input_index_meta).manifest
    )
    _ = meta.write_bytes(input_dependency_bytes)


def test_a_rebuilt_dependency_index_reloads_the_checkouts_graph(
    tmp_path: Path,
) -> None:
    indexer = DependencyIndexer()
    cache = tmp_path / "cache"
    root = _repo(tmp_path / "a")
    stamp = _opened(root, cache=cache, indexer=indexer).index.view().state.stamp
    assert (
        _opened(root, cache=cache, indexer=indexer).index.view().state.stamp
        == stamp
    )
    _outdated(cache)
    assert (
        _opened(root, cache=cache, indexer=indexer).index.view().state.stamp
        != stamp
    )


def test_a_key_view_keeps_the_dependency_analysis_it_opened(
    tmp_path: Path,
) -> None:
    cache = tmp_path / "cache"
    found = _opened(
        _repo(tmp_path / "a"), cache=cache, indexer=DependencyIndexer()
    )
    selected = found.index.view()
    expected = found.index.view().contents()
    with found.verification() as view:
        [meta] = cache.rglob(META_FILE)
        meta.with_suffix("").unlink()
        snapshot = view.snapshot(None)
    assert selected.contents() == expected
    assert isinstance(snapshot, Snapshot)
    assert MOUNTED_LIST in _uses(MAKE, snapshot=snapshot)
    assert isinstance(found.keys(), DependencyUnindexed)


def test_a_replaced_dependency_index_rebuilds_without_a_source_edit(
    tmp_path: Path,
) -> None:
    indexer = DependencyIndexer()
    cache = tmp_path / "cache"
    root = _repo(tmp_path / "a")
    found = _opened(root, cache=cache, indexer=indexer)
    stamp = found.index.view().state.stamp
    [meta] = cache.rglob(META_FILE)
    data = meta.with_suffix("")
    stat = data.stat()
    _ = data.write_bytes(STD_INDEX.replace(b"base.py", b"lost.py"))
    utime(data, ns=(stat.st_atime_ns, stat.st_mtime_ns))
    assert found.index.view().state.stamp != stamp
    assert isinstance(found.keys(), DependencyUnindexed)
    assert MOUNTED_LIST in _uses(MAKE, snapshot=_snapshot(found))
    assert indexer.dependency_runs() == TWO
    assert data.read_bytes() == STD_INDEX


def test_a_damaged_dependency_snapshot_invalidates_the_mount(
    tmp_path: Path,
) -> None:
    indexer = DependencyIndexer()
    cache = tmp_path / "cache"
    found = _opened(_repo(tmp_path / "a"), cache=cache, indexer=indexer)
    stamp = found.index.view().state.stamp
    [folder] = cache.rglob(SNAPSHOTS)
    path = next(folder.iterdir())
    original = path.read_bytes()
    _ = path.write_bytes(b"damaged")
    assert found.index.view().state.stamp != stamp
    assert isinstance(found.keys(), DependencyUnindexed)
    assert MOUNTED_LIST in _uses(MAKE, snapshot=_snapshot(found))
    assert indexer.dependency_runs() == TWO
    assert path.read_bytes() == original


def test_another_environment_indexes_the_dependency_apart(
    tmp_path: Path,
) -> None:
    indexer = DependencyIndexer()
    cache = tmp_path / "cache"
    _ = _opened(_repo(tmp_path / "a"), cache=cache, indexer=indexer)
    other = _repo(tmp_path / "b")
    _install(other, "extra", FrozenOrderedDict(("extra/__init__.py", "")))
    _ = _opened(other, cache=cache, indexer=indexer)
    _ = _opened(_repo(tmp_path / "c"), cache=cache, indexer=indexer)
    assert indexer.dependency_runs() == TWO


def test_cached_package_records_follow_file_presence_and_rewritten_metadata(
    tmp_path: Path,
) -> None:
    info = f"{SITE}/demo-0.1.0.dist-info"
    _install(tmp_path, "demo", FrozenOrderedDict(("demo/a.py", "")))
    write_file(tmp_path, f"{info}/RECORD", 'demo/a.py,,\n"demo/b,c.py",,\n')
    [first] = _scanned(
        tmp_path / ".venv", details=PackageDetails.CONTENTS
    ).packages
    assert first.files == FrozenList(DistributionFile("demo/a.py"))
    (tmp_path / SITE / "demo/a.py").unlink()
    write_file(tmp_path, f"{SITE}/demo/b,c.py", "")
    [second] = _scanned(
        tmp_path / ".venv", details=PackageDetails.CONTENTS
    ).packages
    assert second.files == FrozenList(DistributionFile("demo/b,c.py"))
    write_file(tmp_path, f"{info}/RECORD", "demo/a.py,,\n")
    write_file(tmp_path, f"{info}/METADATA", "Name: demo\nVersion: 0.2.0\n")
    write_file(tmp_path, f"{info}/direct_url.json", _vcs(COMMIT))
    [third] = _scanned(
        tmp_path / ".venv", details=PackageDetails.CONTENTS
    ).packages
    assert not third.files
    assert third.version == "0.2.0"
    assert third.source != second.source


def test_a_failed_first_index_waits_for_new_inputs_or_a_retry(
    tmp_path: Path,
) -> None:
    root = _repo(tmp_path / "repo")
    cache = tmp_path / "cache"
    failed = DependencyIndexer(data=b"\xff")
    first = _opened(root, cache=cache, indexer=failed)
    refused = claim(first, "a", Aspect.BODY, MAKE)
    assert (
        refused.error == "compiler indexing failed during index output decoding"
    )
    assert not first.holds.active()
    working = amend(failed, to(DependencyIndexer, data=REPO_INDEX))
    reopened = _opened(root, cache=cache, indexer=working)
    assert claim(reopened, "b", Aspect.BODY, MAKE).error == refused.error
    assert not reopened.holds.active()
    assert (working.index_runs(), working.dependency_runs()) == (1, 1)
    assert isinstance(reopened.retry_index(), IndexPlan)
    assert not reopened.holds.active()
    assert claim(reopened, "b", Aspect.BODY, MAKE).ok
    assert (working.index_runs(), working.dependency_runs()) == (TWO, 1)


def test_an_uncommitted_correction_retries_the_failed_first_index(
    tmp_path: Path,
) -> None:
    root = _repo(tmp_path / "repo")
    cache = tmp_path / "cache"
    write_file(root, "app.py", f"{APP}\nBROKEN = 1\n")
    failed = DependencyIndexer(data=b"\xff")
    first = _opened(root, cache=cache, indexer=failed)
    assert not claim(first, "a", Aspect.BODY, MAKE).ok
    assert failed.index_runs() == 1
    write_file(root, "app.py", APP)
    working = amend(failed, to(DependencyIndexer, data=REPO_INDEX))
    opened = amend(first, to(Librarian, indexer=working))
    assert claim(opened, "a", Aspect.BODY, MAKE).ok
    assert (working.index_runs(), working.dependency_runs()) == (TWO, 1)


def test_a_dependency_correction_retries_the_failed_first_index(
    tmp_path: Path,
) -> None:
    root = _repo(tmp_path / "repo")
    failed = DependencyIndexer(data=b"\xff")
    first = _opened(root, cache=tmp_path / "cache", indexer=failed)
    working = amend(failed, to(DependencyIndexer, data=REPO_INDEX))
    reopened = amend(first, to(Librarian, indexer=working))
    write_file(root, "README.md", "Notes\n")
    stage(root)
    assert not claim(reopened, "a", Aspect.BODY, MAKE).ok
    assert working.index_runs() == 1
    _edited(root, old="len(items)", new="sum(items)")
    assert claim(reopened, "a", Aspect.BODY, MAKE).ok
    assert (working.index_runs(), working.dependency_runs()) == (TWO, TWO)


def test_refreshing_an_unchanged_repository_indexes_it_once(
    tmp_path: Path,
) -> None:
    root = _staged(tmp_path / "repo")
    indexer = DependencyIndexer()
    opened = Keys.opened(
        _opened(root, cache=tmp_path / "cache", indexer=indexer)
    )
    assert isinstance(opened, Keys)
    first = _closure(MAKE, snapshot=opened.session)
    refreshed = opened.refreshed()
    assert isinstance(refreshed, Keys)
    again = refreshed.refreshed()
    assert isinstance(again, Keys)
    assert (indexer.index_runs(), indexer.dependency_runs()) == (1, 1)
    assert MOUNTED_LIST in _uses(MAKE, snapshot=again.session)
    assert _closure(MAKE, snapshot=again.session) == first


def test_a_local_command_follows_a_change_in_provider_ownership(
    tmp_path: Path,
) -> None:
    root = _repo(tmp_path / "repo")
    indexer = DependencyIndexer()
    app = _opened(root, cache=tmp_path / "cache", indexer=indexer)
    command = CommandGraph(policy=IndexPolicy.LOCAL)
    before = Keys.opened(app, command=command)
    assert isinstance(before, Keys)
    after = before.refreshed()
    assert isinstance(after, Keys)
    assert indexer.dependency_runs() == 1
    assert after.session.graph is before.session.graph
    write_file(
        root,
        f"{SITE}/pydantic-0.1.0.dist-info/RECORD",
        "external/__init__.py,,\n",
    )
    changed = Keys.opened(app, command=command)
    assert isinstance(changed, Keys)
    assert indexer.dependency_runs() == TWO
    assert changed.synced.index != before.synced.index
    assert changed.session == _snapshot(app)


def test_a_local_refresh_rechecks_the_source_of_an_unchanged_distribution(
    tmp_path: Path,
) -> None:
    root = _repo(tmp_path / "repo")
    app = _opened(root, cache=tmp_path / "cache", indexer=DependencyIndexer())
    before = Keys.opened(app, command=CommandGraph(policy=IndexPolicy.LOCAL))
    assert isinstance(before, Keys)
    origin = root / STD_ORIGIN
    stamp = origin.stat()
    write_file(root, STD_ORIGIN, _vcs(BUMPED))
    utime(origin, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
    assert isinstance(before.refreshed(), Reinstalled)
    write_file(root, STD_ORIGIN, _vcs(COMMIT))
    after = before.refreshed()
    assert isinstance(after, Keys)
    assert after.session == before.session


def test_a_local_refresh_checks_mounted_bytes_even_with_unchanged_stats(
    tmp_path: Path,
) -> None:
    root = _repo(tmp_path / "repo")
    indexer = DependencyIndexer()
    app = _opened(root, cache=tmp_path / "cache", indexer=indexer)
    command = CommandGraph(policy=IndexPolicy.LOCAL)
    before = Keys.opened(app, command=command)
    assert isinstance(before, Keys)
    path = root / SITE / "std/collections.py"
    stat = path.stat()
    _edited(root, old="len(items)", new="sum(items)")
    utime(path, ns=(stat.st_atime_ns, stat.st_mtime_ns))
    refreshed = before.refreshed()
    assert isinstance(refreshed, Keys)
    assert indexer.dependency_runs() == TWO
    assert _checked(OTHER, snapshot=refreshed.session) != _checked(
        OTHER, snapshot=before.session
    )
    assert refreshed.session == _snapshot(app)


def test_the_same_record_resolves_files_in_each_environment(
    tmp_path: Path,
) -> None:
    first, other = tmp_path / "first", tmp_path / "other"
    info = f"{SITE}/demo-0.1.0.dist-info"
    for root in (first, other):
        _install(root, "demo", FrozenOrderedDict(("demo/a.py", "")))
        write_file(root, f"{info}/RECORD", "demo/b.py,,\ndemo/a.py,,\n")
    target = other / SITE / "demo/a.py"
    (other / SITE / "demo/b.py").symlink_to(target)
    [left] = _scanned(first / ".venv", details=PackageDetails.CONTENTS).packages
    [right] = _scanned(
        other / ".venv", details=PackageDetails.CONTENTS
    ).packages
    assert left.files == FrozenList(DistributionFile("demo/a.py"))
    assert right.files == FrozenList(
        DistributionFile("demo/b.py"), DistributionFile("demo/a.py")
    )
    target.unlink()
    [removed] = _scanned(
        other / ".venv", details=PackageDetails.CONTENTS
    ).packages
    assert not removed.files
    assert _scanned(
        first / ".venv", details=PackageDetails.CONTENTS
    ).packages == FrozenList(left)


def test_index_freshness_is_independent_of_the_working_graph(
    tmp_path: Path,
) -> None:
    root = _repo(tmp_path / "repo")
    indexer = DependencyIndexer()
    found = _opened(root, cache=tmp_path / "cache", indexer=indexer)
    empty = found.graph.synced()
    _ = found.build_index()
    assert found.graph.synced() == empty
    assert (indexer.index_runs(), indexer.dependency_runs()) == (1, 1)

    refreshed = found.refresh()
    assert refreshed.reindexed
    assert refreshed.files.parsed > 0


def test_changing_a_dependency_rekeys_only_closures_that_reach_it(
    tmp_path: Path,
) -> None:
    root = _repo(tmp_path / "repo")
    indexer = DependencyIndexer()
    cache = tmp_path / "cache"
    snapshot = _snapshot(_opened(root, cache=cache, indexer=indexer))
    make, other = _keys(snapshot)
    _changed_std(root)
    changed = _snapshot(_opened(root, cache=cache, indexer=indexer))
    after_make, after_other = _keys(changed)
    assert indexer.dependency_runs() == TWO
    assert after_make != make
    assert after_other == other


def _detected(
    root: Path,
    *,
    state: Path,
    indexer: DependencyIndexer,
) -> Librarian:
    found = Librarian.at(
        root,
        environment=FrozenOrderedDict[str, str](
            (CACHE_ENV, str(state / "cache")), (DB_ENV, str(state / "graph.db"))
        ),
    )
    assert found is not None
    return amend(found, to(Librarian, indexer=indexer))


def test_a_recorded_graph_is_reused_only_with_matching_bindings(
    tmp_path: Path,
) -> None:
    root = _repo(tmp_path / "repo")
    state = tmp_path / "state"
    indexer = DependencyIndexer()
    opened = Keys.opened(_detected(root, state=state, indexer=indexer))
    assert isinstance(opened, Keys)
    with History.sqlite(tmp_path / "revisions.sqlite3") as history:
        revision = opened.record_revision(
            history,
            root=root,
            advance=Advance(branch="main", expected=None),
            info=RevisionInfo(author="Ada", message="first"),
            context="python",
        )
        view = history.view(revision, context="python")
    assert view is not None
    write_file(root, f"{SITE}/{BASE_FILE}", CHANGED_BASE)
    changed = opened.refreshed(view=view)
    assert isinstance(changed, Keys)
    assert _keys(changed.session) != _keys(view.session)
    write_file(root, f"{SITE}/{BASE_FILE}", BASE_MODULE)
    restored = Keys.opened(
        _detected(root, state=state, indexer=indexer), view=view
    )
    assert isinstance(restored, Keys)
    assert restored.session.graph is view.session.graph
    assert restored.session == opened.session
    write_file(root, STD_ORIGIN, _vcs(BUMPED))
    assert isinstance(restored.refreshed(view=view), Reinstalled)


def test_restoring_dependency_bytes_recovers_the_clean_graph_and_keys(
    tmp_path: Path,
) -> None:
    root = _repo(tmp_path / "repo")
    indexer = DependencyIndexer()
    state = tmp_path / "state"
    found = _detected(root, state=state, indexer=indexer)
    before = _snapshot(found)
    write_file(root, f"{SITE}/{BASE_FILE}", CHANGED_BASE)
    assert _keys(_snapshot(found)) != _keys(before)
    write_file(root, f"{SITE}/{BASE_FILE}", BASE_MODULE)
    reopened = _detected(root, state=state, indexer=indexer)
    restored = _snapshot(reopened)
    assert (indexer.index_runs(), indexer.dependency_runs()) == (TWO, TWO)
    fresh = _detected(
        root, state=tmp_path / "fresh", indexer=DependencyIndexer()
    )
    clean = _snapshot(fresh)
    assert restored.graph == clean.graph
    assert (
        reopened.index.view().contents().edges
        == fresh.index.view().contents().edges
    )
    assert _keys(restored) == _keys(clean) == _keys(before)
    write_file(root, STD_ORIGIN, _vcs(BUMPED))
    refused = reopened.keys()
    assert isinstance(refused, Reinstalled)
    assert fresh.keys() == refused


def test_a_new_shadow_module_prevents_restoration_until_it_is_removed(
    tmp_path: Path,
) -> None:
    root = _repo(tmp_path / "repo")
    indexer = DependencyIndexer()
    found = _detected(root, state=tmp_path / "state", indexer=indexer)
    original = _snapshot(found)
    write_file(root, "std.py", "value = 1\n")
    stage(root)
    commit(root, "shadow std")
    _ = found.build_index()
    assert indexer.index_runs() == TWO
    assert found.keys() == IndexBehind(paths=FrozenList(repo_path("std.py")))
    (root / "std.py").unlink()
    stage(root)
    commit(root, "remove shadow")
    restored = _snapshot(found)
    assert indexer.index_runs() == TWO
    clean = _snapshot(
        _detected(root, state=tmp_path / "fresh", indexer=DependencyIndexer())
    )
    probes = FrozenList(
        Probe(paths=FrozenOrderedSet(repo_path("app.py"), repo_path("std.py")))
    )
    assert lookup_presences(probes, snapshot=restored) == lookup_presences(
        probes, snapshot=clean
    )
    assert _keys(restored) == _keys(clean) == _keys(original)


def test_a_run_requires_the_dependency_files_used_to_key_it(
    tmp_path: Path,
) -> None:
    root = _repo(tmp_path / "repo")
    found = _opened(root, cache=tmp_path / "cache", indexer=DependencyIndexer())
    snapshot = _snapshot(found)

    @blocking.step
    def install(process: Process) -> str:
        target = Path(entry(process.environment, "UV_PROJECT_ENVIRONMENT"))
        _ = copytree(root / ".venv", target)
        return ""

    tracked_tree = TrackedTree.of(Repository(root))
    tree = amend(tracked_tree, to(TrackedTree, start=install))
    with tree.run(snapshot) as original:
        assert isinstance(original, TreeRun)
    write_file(root, f"{SITE}/{BASE_FILE}", CHANGED_BASE)
    with tree.run(snapshot) as changed:
        assert isinstance(changed, EnvironmentFailed)
    (root / SITE / BASE_FILE).unlink()
    with tree.run(snapshot) as missing:
        assert isinstance(missing, EnvironmentFailed)
    write_file(root, f"{SITE}/{BASE_FILE}", BASE_MODULE)
    write_file(root, STD_ORIGIN, _vcs(BUMPED))
    with tree.run(snapshot) as replaced:
        assert isinstance(replaced, EnvironmentFailed)


def test_claiming_dependency_code_is_refused(tmp_path: Path) -> None:
    found = _opened(
        _repo(tmp_path / "repo"),
        cache=tmp_path / "cache",
        indexer=DependencyIndexer(),
    )
    result = claim(found, "a", Aspect.BODY, MOUNTED_BASE)
    assert result.error == (
        "@deps/std/std/base.py is installed dependency code and is read-only;"
        " change it in its own repository"
    )


def test_writing_an_installed_dependency_file_is_refused(
    tmp_path: Path,
) -> None:
    root = _repo(tmp_path / "repo")
    found = _opened(root, cache=tmp_path / "cache", indexer=DependencyIndexer())
    _ = found.refresh()
    target = root / SITE / "std/base.py"
    decision = found.check_write(
        WriteRequest(
            tool=WRITE,
            target=target,
            agent=agents.Named(name=AgentName("a")),
            tool_input=ToolInput(
                file_path=HookPath(str(target)), content=CHANGED_BASE
            ),
        )
    )
    assert decision is not None
    assert not decision.allowed
    assert "read-only" in decision.message


def _checked(start: SymbolId, *, snapshot: Snapshot) -> str:
    qualname = parse_qualname("check")
    assert isinstance(qualname, QualName)
    scope = One(symbol=entry(snapshot.graph.by_id, start))
    unit = Closure(
        step=Uses(
            kinds=ALL_KINDS,
            of=Union(
                parts=FrozenList(
                    scope, Named(module=ModuleName("app"), qualname=qualname)
                )
            ),
            within=all_symbols(snapshot.tree),
        )
    )
    read = Read(selection=unit, aspect=Aspect.BODY)
    return entry(read_digests((read,), snapshot=snapshot), read)


def _edited(root: Path, *, old: str, new: str) -> None:
    installed = root / SITE / "std/collections.py"
    _ = installed.write_text(installed.read_text().replace(old, new))


def test_a_check_unit_key_follows_the_std_function_its_scope_calls(
    tmp_path: Path,
) -> None:
    root = _repo(tmp_path / "repo")
    found = _opened(root, cache=tmp_path / "cache", indexer=DependencyIndexer())
    before = _checked(OTHER, snapshot=_snapshot(found))
    _edited(root, old="return 0", new="return 1")
    unrelated = _checked(OTHER, snapshot=_snapshot(found))
    _edited(root, old="len(items)", new="len(items) + 0")
    called = _checked(OTHER, snapshot=_snapshot(found))
    assert unrelated == before
    assert called != before


def test_a_mounted_edit_can_change_a_key_without_a_stat_change(
    tmp_path: Path,
) -> None:
    root = _repo(tmp_path / "repo")
    indexer = DependencyIndexer()
    found = _opened(root, cache=tmp_path / "cache", indexer=indexer)
    before = _checked(OTHER, snapshot=_snapshot(found))
    original = found.graph.synced()
    installed = root / SITE / "std/collections.py"
    stat = installed.stat()
    _edited(root, old="len(items)", new="sum(items)")
    utime(installed, ns=(stat.st_atime_ns, stat.st_mtime_ns))
    _ = found.build_index()
    assert found.graph.synced() == original
    assert isinstance(found.keys(), DependencyBehind)
    _ = found.refresh()
    after = found.keys()
    assert isinstance(after, Snapshot)
    assert _checked(OTHER, snapshot=after) != before
    assert indexer.dependency_runs() == TWO


def _shipped(root: Path, file_name: str, *, old: str, new: str) -> None:
    installed = root / SITE / file_name
    _ = installed.write_text(installed.read_text().replace(old, new))


def _under(text: str) -> KeyPath:
    found = key_path(text)
    assert isinstance(found, KeyPath)
    return found


def _shipped_unit(keys: Keys, *, config: str, under: str) -> Unit:
    tree = keys.tree
    return Unit(
        check=Check(
            tool=Tool(name=ToolName("ast-grep"), version=Version("0.40.0")),
            rule=RuleFile(file=tracked_file(tree, f"@deps/std/{RULE_YAML}")),
            config=FrozenList(
                Settings(
                    of=Exactly(file=tracked_file(tree, f"@deps/std/{config}")),
                    under=_under(under),
                )
            ),
            reach=units.Local(),
        ),
        subject=InFile(file=tracked_file(tree, "app.py")),
    )


def _shipped_key(found: Librarian, *, config: str, under: str) -> UnitKey:
    keys = Keys.opened(found)
    assert isinstance(keys, Keys)
    unit = _shipped_unit(keys, config=config, under=under)
    return entry(keys.analysis.static_unit_keys((unit,)), unit)


def _shipped_keys(
    tmp_path: Path,
    *,
    config: str,
    under: str,
    old: str,
    new: str,
) -> tuple[UnitKey, UnitKey]:
    root = _repo(tmp_path / "repo")
    found = _opened(root, cache=tmp_path / "cache", indexer=DependencyIndexer())
    before = _shipped_key(found, config=config, under=under)
    _shipped(root, config, old=old, new=new)
    return before, _shipped_key(found, config=config, under=under)


def test_a_rule_file_a_dependency_ships_keys_by_its_body(
    tmp_path: Path,
) -> None:
    root = _repo(tmp_path / "repo")
    found = _opened(root, cache=tmp_path / "cache", indexer=DependencyIndexer())
    before = _shipped_key(found, config=TOOL_TOML, under="tool.ruff")
    _shipped(root, RULE_YAML, old="python", new="rust")
    assert _shipped_key(found, config=TOOL_TOML, under="tool.ruff") != before


def test_a_setting_in_a_dependency_toml_rekeys_the_check_that_reads_it(
    tmp_path: Path,
) -> None:
    before, after = _shipped_keys(
        tmp_path,
        config=TOOL_TOML,
        under="tool.ruff",
        old="line-length = 80",
        new="line-length = 100",
    )
    assert after != before


def test_another_setting_in_a_dependency_toml_keeps_the_key(
    tmp_path: Path,
) -> None:
    before, after = _shipped_keys(
        tmp_path,
        config=TOOL_TOML,
        under="tool.ruff",
        old="strict = true",
        new="strict = false",
    )
    assert after == before


def test_a_setting_in_a_dependency_json_rekeys_the_check_that_reads_it(
    tmp_path: Path,
) -> None:
    before, after = _shipped_keys(
        tmp_path,
        config=TOOL_JSON,
        under="threshold",
        old='"threshold": 0',
        new='"threshold": 5',
    )
    assert after != before


def test_another_setting_in_a_dependency_json_keeps_the_key(
    tmp_path: Path,
) -> None:
    before, after = _shipped_keys(
        tmp_path,
        config=TOOL_JSON,
        under="threshold",
        old='"console"',
        new='"json"',
    )
    assert after == before


def test_a_manifest_a_dependency_ships_adds_no_package(tmp_path: Path) -> None:
    session = _opened(
        _repo(tmp_path / "repo"),
        cache=tmp_path / "cache",
        indexer=DependencyIndexer(),
    )
    snapshot = _snapshot(session)
    assert PackageName("shipped") not in snapshot.graph.packages.packages

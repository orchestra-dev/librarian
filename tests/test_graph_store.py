from functools import partial
from typing import Final
lazy from collections.abc import Mapping, Sequence
lazy from pathlib import Path

from std.collections import FrozenList, FrozenOrderedDict, FrozenOrderedSet

from librarian.core.digests import Digest
from librarian.core.edges import Edge, EdgeKind, Evidence, Site
from librarian.core.graph import affected_tests
from librarian.core.holds import Commit
from librarian.core.lockfiles import Environment
from librarian.core.packages import (
    NO_ENTRIES,
    NO_PACKAGES,
    Package,
    PackageGraph,
    PackageName,
)
from librarian.core.recordings import Recording
from librarian.core.scip import NO_CONTENTS, IndexContents
from librarian.core.selection import ImportRows
from librarian.core.symbols import SymbolId, body_of
from librarian.core.tree import FileTree, file_tree
from librarian.shell.application import share
from librarian.shell.infrastructure.shared.database import transaction
from tests.fakes import FakeNotes
from tests.recorded import (
    RECORDED_STAMP,
    present,
    recorded_contents,
    recorded_repo,
    repo_sources,
    stored,
)
from tests.scip_fixtures import CALLER
from tests.support import (
    BILLING,
    entry,
    module_ran,
    ran_case,
    repo_path,
    symbol,
    symbols,
    tracked_directory,
    tracked_file,
)
lazy from librarian.shell.infrastructure.graph import GraphStore

AMOUNT: Final = symbol("billing.py::Invoice.amount")
TOTAL: Final = symbol("billing.py::total")
TEST: Final = symbol("tests/test_billing.py::test_amount")
REPORT: Final = symbol("caller.py::report")
CALLS: Final = Edge(
    src=REPORT,
    dst=TOTAL,
    kind=EdgeKind.CALL,
    path=repo_path("caller.py"),
    site=Site.BODY,
)
REPO: Final = "billing"
TWO_HOPS: Final = 2
IMPORTS: Final = "imports-py"
TEST_FILE: Final = repo_path("tests/test_billing.py")


def _no_contents() -> IndexContents:
    return NO_CONTENTS


def _named(tmp_path: Path) -> GraphStore:
    return recorded_repo(REPO, tmp_path / "graph.db", indexed=False).graph


def _indexed(tmp_path: Path, name: str = REPO) -> GraphStore:
    return recorded_repo(name, tmp_path / "graph.db").graph


def test_name_uses_point_at_the_symbol_asked_about(tmp_path: Path) -> None:
    assert _named(tmp_path).edges_to(TOTAL) == FrozenList((
        Edge(
            src=AMOUNT,
            dst=TOTAL,
            kind=EdgeKind.CALL,
            path=repo_path("billing.py"),
            evidence=Evidence.NAME,
        ),
    ))


def test_exact_edges_from_a_symbol_keep_only_the_kinds_asked_for(
    tmp_path: Path,
) -> None:
    graph = _indexed(tmp_path)
    assert graph.edges_from(REPORT) == FrozenList((CALLS,))
    assert not graph.edges_from(REPORT, kinds=(EdgeKind.TYPE,))


def test_named_edges_from_a_symbol_keep_only_the_kinds_asked_for(
    tmp_path: Path,
) -> None:
    assert _named(tmp_path).edges_from(
        TEST, kinds=(EdgeKind.CALL,)
    ) == FrozenList((
        Edge(
            src=TEST,
            dst=AMOUNT,
            kind=EdgeKind.CALL,
            path=repo_path("tests/test_billing.py"),
            evidence=Evidence.NAME,
        ),
    ))


def test_an_impact_of_depth_zero_reaches_nothing(tmp_path: Path) -> None:
    assert _indexed(tmp_path).impact((TOTAL,), depth=0) == FrozenOrderedDict()


def test_a_reparsed_file_drops_the_names_it_no_longer_uses(
    tmp_path: Path,
) -> None:
    graph = _named(tmp_path)
    edited = FrozenOrderedDict((
        *repo_sources(REPO).items(),
        (
            "billing.py",
            BILLING.replace("return total(self.items)", "return 0").encode(),
        ),
    ))
    _ = stored(graph, edited)
    assert not graph.edges_to(TOTAL)


def test_a_touched_file_is_fresh_after_the_next_store(tmp_path: Path) -> None:
    graph = _indexed(tmp_path)
    sources = repo_sources(REPO)
    assert stored(graph, sources, mtime_ns=1).parsed == 0
    assert graph.stale(present(sources, mtime_ns=1)) == FrozenOrderedDict()


def test_a_store_reparses_only_changed_files_and_drops_removed_ones(
    tmp_path: Path,
) -> None:
    graph = _indexed(tmp_path)
    sources = repo_sources(REPO)
    more = (CALLER + "\n\ndef more():\n    return 1\n").encode()
    assert stored(graph, sources).parsed == 0
    assert (
        stored(
            graph, FrozenOrderedDict((*sources.items(), ("caller.py", more)))
        ).parsed
        == 1
    )
    gone = FrozenOrderedDict(
        (path, data) for path, data in sources.items() if path != "caller.py"
    )
    assert stored(graph, gone).removed == 1
    assert REPORT not in graph.symbols_by_id((REPORT,))


def test_reverting_an_edit_restores_exactness(tmp_path: Path) -> None:
    graph = _indexed(tmp_path)
    sources = repo_sources(REPO)
    edited = CALLER.replace("return t(inv.items)", "return 0").encode()
    _ = stored(
        graph, FrozenOrderedDict((*sources.items(), ("caller.py", edited)))
    )
    assert not graph.is_exact(REPORT)
    _ = stored(graph, sources)
    assert graph.is_exact(REPORT)
    assert REPORT in FrozenList(edge.src for edge in graph.edges_to(TOTAL))


def test_loading_an_index_replaces_the_one_before(tmp_path: Path) -> None:
    graph = _indexed(tmp_path)
    assert graph.is_exact(REPORT)
    assert CALLS in graph.edges_from(REPORT)
    assert graph.load_index("empty", contents=_no_contents)
    assert graph.synced().index == "empty"
    assert CALLS not in graph.edges_from(REPORT)
    assert not graph.is_exact(REPORT)


def test_a_new_stamp_preserves_unchanged_graph_and_import_rows(
    tmp_path: Path,
) -> None:
    graph = _indexed(tmp_path)
    imports = graph.file_imports(NO_PACKAGES)
    with transaction(graph.path) as db:
        for table in ("graph_edges", "graph_indexed", "graph_resolved"):
            _ = db.execute(
                f"""CREATE TRIGGER keep_{table} BEFORE DELETE ON {table}
                BEGIN SELECT RAISE(ABORT, 'unchanged graph row removed'); END"""
            )
    assert graph.load_index(
        "new stamp",
        contents=partial(recorded_contents, REPO, repo_sources(REPO)),
    )
    assert graph.file_imports(NO_PACKAGES) == imports


def test_a_refreshed_test_uses_the_fixture_its_parameter_names(
    tmp_path: Path,
) -> None:
    graph = _indexed(tmp_path, "fixtures")
    test = symbol("tests/test_invoice.py::test_invoice")
    fixture = symbol("tests/conftest.py::invoice")
    use = Edge(
        src=test,
        dst=fixture,
        kind=EdgeKind.CALL,
        path=repo_path("tests/test_invoice.py"),
        evidence=Evidence.FIXTURE,
    )
    assert graph.edges_from(test) == FrozenList((use,))
    assert graph.edges_to(fixture) == FrozenList((use,))


def test_impact_is_transitive_and_finds_tests(tmp_path: Path) -> None:
    graph = _indexed(tmp_path)
    reach = graph.impact((TOTAL,))
    assert entry(reach, AMOUNT) == 1
    assert entry(reach, symbol("billing.py::Invoice.vat")) == TWO_HOPS
    assert entry(reach, TEST) == TWO_HOPS
    assert FrozenOrderedSet(graph.impact((TOTAL,), depth=1)) == (
        FrozenOrderedSet((AMOUNT, REPORT))
    )
    found = graph.symbols_by_id((TOTAL, *reach))
    assert affected_tests(FrozenList(found.values())) == FrozenList((TEST,))


def _body(graph: GraphStore, test: str) -> Digest:
    found = graph.symbols_by_id((symbol(f"{TEST_FILE}::{test}"),))
    return body_of(entry(found, symbol(f"{TEST_FILE}::{test}")))


def _ran(
    graph: GraphStore, test: str, *ran: str, body: Digest | None = None
) -> FrozenOrderedDict[str, FrozenOrderedSet[str]]:
    notes = FakeNotes()
    graph.record(
        "run",
        recordings=FrozenList((
            Recording(
                test=TEST_FILE,
                content=Digest("1a"),
                commit=Commit("abc"),
                module=module_ran(str(TEST_FILE)),
                cases=ran_case(
                    f"{TEST_FILE}::{test}",
                    ran=symbols(*ran),
                    body=body if body is not None else _body(graph, test),
                ),
            ),
        )),
    )
    share(graph.shared_of("run"), notes=notes)
    (found,) = graph.shared_of(TEST_FILE)
    assert notes.shared == graph.shared_of("run")
    return FrozenOrderedDict(
        (str(each.test), FrozenOrderedSet(map(str, each.symbols)))
        for each in found.cases
    )


def test_recording_a_test_function_keeps_its_siblings_and_replaces_itself(
    tmp_path: Path,
) -> None:
    graph = _indexed(tmp_path)
    _ = _ran(graph, "helper", str(TOTAL))
    _ = _ran(graph, "test_amount", str(AMOUNT))
    assert _ran(graph, "helper", str(REPORT)) == FrozenOrderedDict((
        (f"{TEST_FILE}::helper", FrozenOrderedSet((str(REPORT),))),
        (f"{TEST_FILE}::test_amount", FrozenOrderedSet((str(AMOUNT),))),
    ))


def test_recording_a_file_drops_cases_of_tests_gone_or_edited_since(
    tmp_path: Path,
) -> None:
    graph = _indexed(tmp_path)
    _ = _ran(graph, "test_total", str(TOTAL), body=Digest("gone"))
    _ = _ran(graph, "helper", str(REPORT), body=Digest("edited"))
    assert _ran(graph, "test_amount", str(AMOUNT)) == FrozenOrderedDict((
        (f"{TEST_FILE}::test_amount", FrozenOrderedSet((str(AMOUNT),))),
    ))
    (recorded,) = graph.recorded_tests((TOTAL, REPORT))
    assert recorded.ran == FrozenList[SymbolId]()


def _store(db: Path, sources: Mapping[str, bytes]) -> GraphStore:
    graph = GraphStore.open(db)
    _ = stored(graph, sources)
    return graph


def _warm(
    tmp_path: Path, sources: Mapping[str, bytes], *, packages: PackageGraph
) -> GraphStore:
    graph = _store(tmp_path / "warm.db", sources)
    _ = graph.file_imports(packages)
    return graph


def _fresh_imports(
    tmp_path: Path, sources: Mapping[str, bytes], *, packages: PackageGraph
) -> ImportRows:
    return _store(tmp_path / "fresh.db", sources).file_imports(packages)


def test_import_rows_after_an_edit_match_a_fresh_build(tmp_path: Path) -> None:
    sources = repo_sources(IMPORTS)
    graph = _warm(tmp_path, sources, packages=NO_PACKAGES)
    edited = FrozenOrderedDict((
        *sources.items(),
        ("b.py", b"import os\n\n\ndef b_fn():\n    return os.sep\n"),
    ))
    _ = stored(graph, edited)
    assert graph.file_imports(NO_PACKAGES) == _fresh_imports(
        tmp_path, edited, packages=NO_PACKAGES
    )


def test_import_rows_after_a_new_file_match_a_fresh_build(
    tmp_path: Path,
) -> None:
    sources = FrozenOrderedDict[str, bytes]((
        *repo_sources(IMPORTS).items(),
        ("c.py", b"from d import d_fn\n\n\ndef c_fn():\n    return d_fn()\n"),
    ))
    graph = _warm(tmp_path, sources, packages=NO_PACKAGES)
    added = FrozenOrderedDict((
        *sources.items(),
        ("d.py", b"def d_fn():\n    return 1\n"),
    ))
    _ = stored(graph, added)
    assert graph.file_imports(NO_PACKAGES) == _fresh_imports(
        tmp_path, added, packages=NO_PACKAGES
    )


def test_import_rows_after_an_index_load_match_a_fresh_build(
    tmp_path: Path,
) -> None:
    graph = _named(tmp_path)
    _ = graph.file_imports(NO_PACKAGES)
    sources = repo_sources(REPO)
    assert graph.load_index(
        RECORDED_STAMP, contents=partial(recorded_contents, REPO, sources)
    )
    fresh = recorded_repo(REPO, tmp_path / "fresh.db").graph
    assert graph.file_imports(NO_PACKAGES) == fresh.file_imports(NO_PACKAGES)


def _core_package(tree: FileTree) -> PackageGraph:
    name = PackageName("@w/core")
    return PackageGraph(
        packages=FrozenOrderedDict((
            (
                name,
                Package(
                    name=name,
                    manifest=tracked_file(tree, "packages/core/package.json"),
                    root=tracked_directory(tree, "packages/core"),
                    entries=NO_ENTRIES,
                ),
            ),
        )),
        depends=FrozenOrderedDict(),
    )


def test_import_rows_under_new_packages_match_a_fresh_build(
    tmp_path: Path,
) -> None:
    sources = FrozenOrderedDict[str, bytes]((
        ("packages/core/package.json", b'{"name": "@w/core"}'),
        ("packages/core/src/index.ts", b"export const f = 1;\n"),
        ("packages/app/a.ts", b'import { f } from "@w/core";\n'),
    ))
    packages = _core_package(file_tree(FrozenList(map(repo_path, sources))))
    graph = _warm(tmp_path, sources, packages=NO_PACKAGES)
    assert graph.file_imports(packages) == _fresh_imports(
        tmp_path, sources, packages=packages
    )
    assert graph.file_imports(packages) != graph.file_imports(NO_PACKAGES)


def _scanned(listing: Sequence[str]) -> Environment:
    return Environment(
        listing=FrozenList(listing),
        modules=FrozenOrderedDict(
            (name, FrozenOrderedSet((PackageName(name), PackageName("shared"))))
            for name in listing
        ),
        plugins=FrozenOrderedSet(PackageName(name) for name in listing),
    )


def test_an_environment_is_scanned_again_only_for_a_new_listing(
    tmp_path: Path,
) -> None:
    graph = _named(tmp_path)
    first = FrozenList(("a-1.0.dist-info", "b-2.0.dist-info"))
    kept = graph.environment(first, scan=partial(_scanned, first))
    assert graph.environment(first, scan=partial(_scanned, ())) == kept
    second = FrozenList(("a-1.1.dist-info",))
    assert graph.environment(
        second, scan=partial(_scanned, second)
    ) == _scanned(second)


def test_a_reparsed_file_keeps_only_its_new_literals(tmp_path: Path) -> None:
    graph = _store(
        tmp_path / "graph.db",
        FrozenOrderedDict((("a.py", b'P = "x/y.json"\n'),)),
    )
    _ = stored(graph, FrozenOrderedDict((("a.py", b'P = "x/longer.json"\n'),)))
    assert graph.mentions().literals == FrozenOrderedDict((
        (symbol("a.py::P"), FrozenOrderedSet(("x/longer.json",))),
    ))


def test_a_reparsed_file_keeps_only_its_new_position_readers(
    tmp_path: Path,
) -> None:
    graph = _store(
        tmp_path / "graph.db",
        FrozenOrderedDict((("a.py", b"def f():\n    return inspect\n"),)),
    )
    _ = stored(
        graph,
        FrozenOrderedDict((("a.py", b"def g():\n    return warnings\n"),)),
    )
    assert graph.mentions().position_readers == FrozenOrderedSet((
        symbol("a.py::g"),
    ))

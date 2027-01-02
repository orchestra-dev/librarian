from contextlib import closing
from functools import partial
from sqlite3 import connect
from typing import Final
lazy from collections.abc import Iterable
lazy from pathlib import Path

import pytest
from std.collections import (
    FrozenList,
    FrozenOrderedDict,
    FrozenOrderedSet,
    OrderedMapping,
)
from std.record import amend, to
from std.result import FailureError
from std.schema import Malformed
lazy from std.collections import OrderedSequence

from librarian.core.claims import EditSources
from librarian.core.collection import (
    DEFAULT_COLLECTION,
    CollectionSettings,
    PytestDiscovery,
)
from librarian.core.digests import Digest
from librarian.core.edges import Edge, EdgeKind, Evidence, Site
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
from librarian.core.resync import Rebuild, SyncedFilePath, resync_paths
from librarian.core.scip import NO_CONTENTS, IndexContents
from librarian.core.selection import ImportRows
from librarian.core.symbols import SymbolId, body_of
from librarian.core.sync import WorktreeStatus, read_files
from librarian.core.tree import FileTree, file_tree
from librarian.shell.infrastructure.graph import GraphUpdate
from tests.examples import billing_files, fixtures_files, imports_py_files
from tests.fakes import FakeNotes
from tests.recorded import (
    RECORDED_STAMP,
    RecordedIndexState,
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
    sample,
    symbol,
    symbols,
    tracked_directory,
    tracked_file,
)
lazy from librarian.core.sync import FileStat, ReadFile
lazy from librarian.shell.infrastructure.graph import GraphStore
lazy from tools.recordings import RecordingFiles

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
TEST_FILE: Final = repo_path("tests/test_billing.py")


def _no_contents() -> IndexContents:
    return NO_CONTENTS


def _named(tmp_path: Path) -> GraphStore:
    return recorded_repo(
        billing_files(), tmp_path / "graph.db", index=RecordedIndexState.OMITTED
    ).graph


def _indexed(tmp_path: Path, files: RecordingFiles) -> GraphStore:
    return recorded_repo(files, tmp_path / "graph.db").graph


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


def test_repeated_graph_rows_share_validated_symbol_and_path_values(
    tmp_path: Path,
) -> None:
    graph = _indexed(tmp_path, billing_files())
    [first] = graph.edges_from(REPORT)
    [second] = graph.edges_from(REPORT)
    assert first == second == CALLS
    assert first.src is second.src
    assert first.dst is second.dst
    assert first.path is second.path
    assert first.src.path is first.path


def test_exact_edges_from_a_symbol_keep_only_the_kinds_asked_for(
    tmp_path: Path,
) -> None:
    graph = _indexed(tmp_path, billing_files())
    assert graph.edges_from(REPORT) == FrozenList((CALLS,))
    assert not graph.edges_from(REPORT, kinds=(EdgeKind.TYPE,))


def test_a_hook_loads_the_callee_without_its_own_reads(tmp_path: Path) -> None:
    graph = _indexed(tmp_path, billing_files())
    direct = graph.direct_uses(
        EditSources(
            symbols=FrozenOrderedSet((TEST,)), modules=FrozenOrderedSet()
        )
    )
    assert AMOUNT in direct.by_id
    assert TOTAL not in direct.by_id
    assert direct.uses.get(TEST) == FrozenOrderedSet(graph.edges_from(TEST))
    assert AMOUNT not in direct.uses


def test_a_module_hold_includes_definitions_and_their_named_uses(
    tmp_path: Path,
) -> None:
    graph = _named(tmp_path)
    direct = graph.direct_uses(
        EditSources(
            symbols=FrozenOrderedSet(), modules=FrozenOrderedSet((TEST_FILE,))
        )
    )
    assert TEST in direct.by_id
    assert AMOUNT in direct.by_id
    assert direct.uses.get(TEST) == FrozenOrderedSet(graph.edges_from(TEST))


def test_claims_read_the_requested_definitions_and_follow_only_their_callers(
    tmp_path: Path,
) -> None:
    graph = _indexed(tmp_path, billing_files())
    requested = EditSources(
        symbols=FrozenOrderedSet((REPORT,)), modules=FrozenOrderedSet()
    )
    with graph.pinned() as pinned:
        assert [item.id for item in pinned.definitions(requested)] == [REPORT]
        uses = pinned.direct_uses(requested)
        assert uses.uses.get(REPORT) == FrozenOrderedSet((CALLS,))
        assert TOTAL in uses.by_id
        assert AMOUNT not in uses.by_id
        targets = FrozenList((AMOUNT, TOTAL))
        actual = FrozenOrderedSet(pinned.caller_ids(targets))
        assert actual == FrozenOrderedSet(
            edge.src for edge in graph.symbol_edges() if edge.dst in targets
        )
        assert REPORT in actual


def test_caller_names_skip_self_and_keep_other_same_named_targets(
    tmp_path: Path,
) -> None:
    graph = _named(tmp_path)
    files = FrozenOrderedDict[str, bytes]((
        ("a.rs", b"fn visit() { visit(); } fn call() { visit(); }"),
        ("b.rs", b"fn visit() {}"),
    ))
    _ = stored(graph, files)
    first, second, call = symbols("a.rs::visit", "b.rs::visit", "a.rs::call")
    with graph.pinned() as pinned:
        single = pinned.caller_ids(FrozenList((first, first)))
        assert FrozenList(single) == FrozenList((call,))
        callers = pinned.caller_ids(FrozenList((first, second)))
        both = FrozenList(callers)
        assert FrozenOrderedSet(both) == FrozenOrderedSet((first, call))
        assert len(both) == 2


def test_only_sources_outside_compiler_coverage_use_names(
    tmp_path: Path,
) -> None:
    billing = billing_files()
    graph = _indexed(tmp_path, billing)
    added = FrozenOrderedDict((
        ("later.py", b"def later():\n    return total([])\n"),
        ("lib.rs", b"fn render() { total(); }\n"),
    ))
    original = repo_sources(billing)
    files = FrozenOrderedDict.of(original) | added
    _ = stored(graph, files)
    later = symbol("later.py::later")
    render = symbol("lib.rs::render")
    direct = graph.direct_uses(
        EditSources(
            symbols=FrozenOrderedSet((later, render)),
            modules=FrozenOrderedSet(),
        )
    )
    assert not graph.edges_from(later)
    assert later not in direct.uses
    expected = Edge(
        src=render,
        dst=TOTAL,
        kind=EdgeKind.CALL,
        path=render.path,
        evidence=Evidence.NAME,
    )
    assert expected in graph.edges_to(TOTAL)
    edges = graph.symbol_edges()
    assert expected in edges
    assert expected in entry(direct.uses, render)
    assert not any(edge.src == later for edge in edges)
    with graph.pinned() as pinned:
        callers = pinned.caller_ids(FrozenList((TOTAL,)))
        assert FrozenOrderedSet(callers) == FrozenOrderedSet(
            edge.src for edge in edges if edge.dst == TOTAL
        )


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


def test_a_reparsed_file_drops_the_names_it_no_longer_uses(
    tmp_path: Path,
) -> None:
    graph = _named(tmp_path)
    edited = FrozenOrderedDict((
        *repo_sources(billing_files()).items(),
        (
            "billing.py",
            BILLING.replace("return total(self.items)", "return 0").encode(),
        ),
    ))
    _ = stored(graph, edited)
    assert not graph.edges_to(TOTAL)


def test_a_touched_file_is_fresh_after_the_next_store(tmp_path: Path) -> None:
    graph = _indexed(tmp_path, billing_files())
    sources = repo_sources(billing_files())
    assert stored(graph, sources, mtime_ns=1).parsed == 0

    def read(stale: OrderedMapping[str, FileStat]) -> OrderedSequence[ReadFile]:
        assert not stale
        return FrozenList()

    with graph.updating() as writer:
        _ = writer.store(present(sources, mtime_ns=1), read=read)


def test_a_store_reparses_only_changed_files_and_drops_removed_ones(
    tmp_path: Path,
) -> None:
    graph = _indexed(tmp_path, billing_files())
    sources = repo_sources(billing_files())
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
    graph = _indexed(tmp_path, billing_files())
    sources = repo_sources(billing_files())
    edited = CALLER.replace("return t(inv.items)", "return 0").encode()
    _ = stored(
        graph, FrozenOrderedDict((*sources.items(), ("caller.py", edited)))
    )
    assert not graph.is_exact(REPORT)
    assert stored(graph, sources).parsed == 0
    assert graph.is_exact(REPORT)
    assert REPORT in FrozenList(edge.src for edge in graph.edges_to(TOTAL))


def test_rebuilding_the_working_database_projects_existing_nodes(
    tmp_path: Path,
) -> None:
    files = fixtures_files()
    before = _indexed(tmp_path, files)
    expected = before.synced()
    edges = before.symbol_edges()
    imports = before.file_imports(NO_PACKAGES)
    symbols_before = before.stored_symbols()
    mentions = before.mentions()
    before.path.unlink()
    restored = GraphStore.open(tmp_path / "graph.db")
    with restored.updating() as writer:
        assert writer.load_index(RECORDED_STAMP, contents=_no_contents)
    assert stored(restored, repo_sources(files)).parsed == 0
    assert restored.synced() == expected
    assert restored.symbol_edges() == edges
    assert restored.file_imports(NO_PACKAGES) == imports
    assert restored.stored_symbols() == symbols_before
    assert restored.mentions() == mentions


def test_a_parser_change_invalidates_the_working_graph_and_its_retained_rows(
    tmp_path: Path,
) -> None:
    files = billing_files()
    graph = _indexed(tmp_path, files)
    original = graph.synced()
    sources = repo_sources(files)
    current = present(sources)
    read = partial(read_files, contents=sources)
    assert stored(graph, sources).parsed == 0
    with graph.updating() as writer:
        other = amend(writer, to(GraphUpdate, parser=Digest("different")))
        assert other.load_index(RECORDED_STAMP, contents=_no_contents)
        assert other.store(current, read=read).parsed == len(current)
    assert not graph.is_exact(REPORT)
    assert resync_paths(original, after=graph.synced()) == Rebuild()
    with graph.updating() as writer:
        assert writer.load_index(RECORDED_STAMP, contents=_no_contents)
        assert writer.store(current, read=read).parsed == 0
    assert graph.is_exact(REPORT)
    assert graph.synced() == original


def test_an_unknown_parser_cannot_restore_or_publish_a_graph(
    tmp_path: Path,
) -> None:
    sources = FrozenOrderedDict[str, bytes]((("a.py", b"def f(): return 1\n"),))
    graph = GraphStore.open(tmp_path / "graph.db")
    current = present(sources)
    read = partial(read_files, contents=sources)
    for _ in range(2):
        with graph.updating() as writer:
            unproven = amend(writer, to(GraphUpdate, parser=None))
            assert unproven.load_index(RECORDED_STAMP, contents=_no_contents)
            assert unproven.store(current, read=read).parsed == 1
            assert not writer.history.roots()
    synced = graph.synced()
    assert synced.projection is None
    assert resync_paths(synced, after=synced) == Rebuild()
    assert stored(graph, sources).parsed == 1


def test_a_move_rebinds_symbols_and_a_return_reuses_the_old_path(
    tmp_path: Path,
) -> None:
    source = b'def f(): return "example.json"\n'
    first = FrozenOrderedDict[str, bytes]((("old.py", source),))
    graph = _store(tmp_path / "graph.db", first)
    moved = FrozenOrderedDict[str, bytes]((("new.py", source),))
    assert stored(graph, moved).parsed == 1
    assert symbol("new.py::f") in graph.mentions().literals
    assert symbol("old.py::f") not in graph.mentions().literals
    assert stored(graph, first).parsed == 0
    assert symbol("old.py::f") in graph.mentions().literals
    assert symbol("new.py::f") not in graph.mentions().literals


def test_untracked_parses_stay_in_the_working_database(tmp_path: Path) -> None:
    sources = FrozenOrderedDict[str, bytes]((("a.py", b"def f(): return 1\n"),))
    graph = GraphStore.open(tmp_path / "graph.db")
    current = present(sources)
    with graph.updating() as writer:
        _ = writer.store(
            current,
            read=partial(read_files, contents=sources),
            status=WorktreeStatus(
                tracked=FrozenOrderedSet(),
                untracked=FrozenOrderedSet(sources),
                unchanged=FrozenOrderedDict(),
            ),
        )
    name = symbol("a.py::f")
    assert name in graph.symbols_by_id((name,))
    graph.path.unlink()
    reopened = GraphStore.open(tmp_path / "graph.db")
    assert stored(reopened, sources).parsed == 1


def test_a_damaged_node_cannot_replace_the_current_edges(
    tmp_path: Path,
) -> None:
    graph = _indexed(tmp_path, billing_files())
    original = graph.synced()
    with graph.updating() as writer:
        assert writer.load_index("empty", contents=_no_contents)
    with closing(connect(graph.nodes, isolation_level=None)) as db:
        _ = db.execute(
            "UPDATE history_objects SET data = ? WHERE id = ?",
            (
                b"damaged",
                entry(original.resolutions, SyncedFilePath("caller.py")),
            ),
        )
    with pytest.raises(ValueError, match="Damaged"), graph.updating() as writer:
        _ = writer.load_index(RECORDED_STAMP, contents=_no_contents)
    assert graph.synced().index == "empty"
    assert CALLS not in graph.edges_from(REPORT)
    assert CALLS not in graph.edges_to(TOTAL)


def test_a_damaged_symbol_id_aborts_index_replacement(tmp_path: Path) -> None:
    graph = _indexed(tmp_path, billing_files())
    with closing(connect(graph.path, isolation_level=None)) as db:
        _ = db.execute(
            "UPDATE graph_symbols SET id = ? WHERE id = ?",
            ("missing-separator", str(REPORT)),
        )
    with pytest.raises(FailureError) as failure, graph.updating() as writer:
        _ = writer.load_index("empty", contents=_no_contents)
    error = failure.value.error
    assert isinstance(error, Malformed)
    assert "missing-separator" in error.message
    assert graph.synced().index == RECORDED_STAMP
    assert graph.is_exact(AMOUNT)


def test_loading_an_index_replaces_the_one_before(tmp_path: Path) -> None:
    graph = _indexed(tmp_path, billing_files())
    assert graph.is_exact(REPORT)
    assert CALLS in graph.edges_from(REPORT)
    with graph.updating() as writer:
        assert writer.load_index("empty", contents=_no_contents)
    assert graph.synced().index == "empty"
    assert CALLS not in graph.edges_from(REPORT)
    assert not graph.is_exact(REPORT)


def test_interrupted_refresh_keeps_the_previous_index_and_parses(
    tmp_path: Path,
) -> None:
    graph = _indexed(tmp_path, billing_files())
    before = graph.synced()
    edited = FrozenOrderedDict[str, bytes]((("caller.py", b"OTHER = 1\n"),))
    current = present(edited, mtime_ns=1)

    def interrupt() -> None:
        with graph.updating() as writer:
            assert writer.load_index("interrupted", contents=_no_contents)
            _ = writer.store(current, read=partial(read_files, contents=edited))
            assert graph.synced() == before
            raise InterruptedError

    with pytest.raises(InterruptedError):
        interrupt()
    assert graph.synced() == before
    assert graph.edges_from(REPORT) == FrozenList((CALLS,))
    with graph.updating() as writer:
        assert writer.load_index("interrupted", contents=_no_contents)
        retried = writer.store(
            current, read=partial(read_files, contents=edited)
        )
    assert retried.parsed == 1
    assert graph.synced().index == "interrupted"
    assert REPORT not in graph.symbols_by_id((REPORT,))


def _redirected(files: RecordingFiles, *, edge: Edge) -> IndexContents:
    original = recorded_contents(files, repo_sources(files))
    return amend(
        original,
        to(
            IndexContents,
            edges=FrozenList(
                edge if item == CALLS else item for item in original.edges
            ),
        ),
    )


def test_retargeting_an_unchanged_caller_replaces_both_directions(
    tmp_path: Path,
) -> None:
    files = billing_files()
    graph = _indexed(tmp_path, files)
    before = graph.synced()
    redirected = amend(CALLS, to(Edge, dst=AMOUNT))
    with graph.updating() as writer:
        assert writer.load_index(
            "redirected", contents=partial(_redirected, files, edge=redirected)
        )
    assert stored(graph, repo_sources(files)).parsed == 0
    after = graph.synced()
    assert after.files == before.files
    assert after.projection != before.projection
    assert resync_paths(before, after=after) == FrozenOrderedSet((REPORT.path,))
    assert graph.edges_from(REPORT) == FrozenList((redirected,))
    assert redirected in graph.edges_to(AMOUNT)
    assert CALLS not in graph.edges_to(TOTAL)
    with graph.updating() as writer:
        assert writer.load_index(RECORDED_STAMP, contents=_no_contents)
    assert stored(graph, repo_sources(files)).parsed == 0
    assert graph.synced() == before
    assert graph.edges_from(REPORT) == FrozenList((CALLS,))
    assert redirected not in graph.edges_to(AMOUNT)


def test_a_refreshed_test_uses_the_fixture_its_parameter_names(
    tmp_path: Path,
) -> None:
    graph = _indexed(tmp_path, fixtures_files())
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
    with graph.pinned() as pinned:
        sources = pinned.caller_ids(FrozenList((fixture,)))
        assert FrozenList(sources) == FrozenList((test,))
    direct = graph.direct_uses(
        EditSources(
            symbols=FrozenOrderedSet((test,)), modules=FrozenOrderedSet()
        )
    )
    assert direct.uses.get(test) == FrozenOrderedSet((use,))
    assert fixture in direct.by_id


def test_discovery_changes_relink_unchanged_files(tmp_path: Path) -> None:
    files = fixtures_files()
    graph = _indexed(tmp_path, files)
    fixture = symbol("tests/conftest.py::invoice")
    assert graph.edges_to(fixture)
    sources = repo_sources(files)
    settings = amend(
        DEFAULT_COLLECTION,
        to(CollectionSettings, functions=FrozenList(("check",))),
    )
    with graph.updating() as writer:
        report = writer.store(
            present(sources),
            read=partial(read_files, contents=sources),
            collection=PytestDiscovery.at_root(settings),
        )
    assert report.parsed == 0
    assert not graph.edges_to(fixture)
    assert stored(graph, sources).parsed == 0
    assert graph.edges_to(fixture)


def test_removing_the_last_request_clears_fixture_links(tmp_path: Path) -> None:
    sources = FrozenOrderedDict[str, bytes]((
        (
            "conftest.py",
            b"import pytest\n@pytest.fixture\ndef gate(): return True\n",
        ),
        ("test_x.py", b"def test_a(gate): assert gate\n"),
    ))
    graph = _store(tmp_path / "graph.db", sources)
    fixture = symbol("conftest.py::gate")
    assert graph.edges_to(fixture)
    removed = sources | FrozenOrderedDict((("test_x.py", b""),))
    _ = stored(graph, removed)
    assert not graph.edges_to(fixture)


def _body(graph: GraphStore, test: str) -> Digest:
    found = graph.symbols_by_id((symbol(f"{TEST_FILE}::{test}"),))
    item_found = entry(found, symbol(f"{TEST_FILE}::{test}"))
    return body_of(item_found)


def _ran(
    graph: GraphStore,
    test: str,
    *ran: str,
    body: Digest | None = None,
) -> OrderedMapping[str, FrozenOrderedSet[str]]:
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
    notes.put(graph.shared_of("run"))
    [found] = graph.shared_of(TEST_FILE)
    assert notes.shared == graph.shared_of("run")
    return FrozenOrderedDict(
        (str(each.test), FrozenOrderedSet(map(str, each.symbols)))
        for each in found.cases
    )


def test_recording_a_test_function_keeps_its_siblings_and_replaces_itself(
    tmp_path: Path,
) -> None:
    graph = _indexed(tmp_path, billing_files())
    _ = _ran(graph, "helper", str(TOTAL))
    _ = _ran(graph, "test_amount", str(AMOUNT))
    assert _ran(graph, "helper", str(REPORT)) == FrozenOrderedDict((
        (f"{TEST_FILE}::helper", FrozenOrderedSet((str(REPORT),))),
        (f"{TEST_FILE}::test_amount", FrozenOrderedSet((str(AMOUNT),))),
    ))


def test_recording_a_file_drops_cases_of_tests_gone_or_edited_since(
    tmp_path: Path,
) -> None:
    graph = _indexed(tmp_path, billing_files())
    _ = _ran(graph, "test_total", str(TOTAL), body=Digest("gone"))
    _ = _ran(graph, "helper", str(REPORT), body=Digest("edited"))
    assert _ran(graph, "test_amount", str(AMOUNT)) == FrozenOrderedDict((
        (f"{TEST_FILE}::test_amount", FrozenOrderedSet((str(AMOUNT),))),
    ))
    [recorded] = graph.recorded_tests((TOTAL, REPORT))
    assert recorded.ran == FrozenOrderedSet[SymbolId]()


def _store(db: Path, sources: OrderedMapping[str, bytes]) -> GraphStore:
    graph = GraphStore.open(db)
    _ = stored(graph, sources)
    return graph


def _warm(
    tmp_path: Path,
    sources: OrderedMapping[str, bytes],
    *,
    packages: PackageGraph,
) -> GraphStore:
    graph = _store(tmp_path / "warm.db", sources)
    _ = graph.file_imports(packages)
    return graph


def _fresh_imports(
    tmp_path: Path,
    sources: OrderedMapping[str, bytes],
    *,
    packages: PackageGraph,
) -> ImportRows:
    return _store(tmp_path / "fresh.db", sources).file_imports(packages)


def _replace_root(graph: GraphStore) -> None:
    with graph.updating() as writer:
        assert writer.load_index("empty", contents=_no_contents)
    edited = FrozenOrderedDict[str, bytes]((
        ("caller.py", b'import os\nNEW = "changed.json"\n'),
    ))
    _ = stored(graph, edited)


def test_an_open_graph_keeps_its_rows_when_another_writer_moves_the_root(
    tmp_path: Path,
) -> None:
    files = billing_files()
    graph = _indexed(tmp_path, files)
    reference = recorded_repo(files, tmp_path / "reference.db").graph
    paths = FrozenOrderedSet((REPORT.path, TOTAL.path))
    with graph.pinned() as pinned:
        assert pinned.root == reference.synced()
        _replace_root(graph)
        current = graph.file_imports(NO_PACKAGES)
        assert pinned.root != graph.synced()
        assert pinned.stored_symbols() == reference.stored_symbols()
        assert pinned.mentions() == reference.mentions()
        assert pinned.symbol_edges() == reference.symbol_edges()
        requested = EditSources(
            symbols=FrozenOrderedSet((REPORT,)), modules=FrozenOrderedSet()
        )
        assert [item.id for item in pinned.definitions(requested)] == [REPORT]
        assert pinned.direct_uses(requested) == reference.direct_uses(requested)
        assert REPORT in pinned.caller_ids(FrozenList((TOTAL,)))
        assert pinned.file_imports(NO_PACKAGES) == reference.file_imports(
            NO_PACKAGES
        )
        assert pinned.changed_rows(
            paths, packages=NO_PACKAGES
        ) == reference.changed_rows(paths, packages=NO_PACKAGES)
    assert graph.file_imports(NO_PACKAGES) == current
    assert current != reference.file_imports(NO_PACKAGES)


def test_import_rows_after_an_edit_match_a_fresh_build(tmp_path: Path) -> None:
    sources = repo_sources(imports_py_files())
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
        *repo_sources(imports_py_files()).items(),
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
    sources = repo_sources(billing_files())
    contents = partial(recorded_contents, billing_files(), sources)
    with graph.updating() as writer:
        assert writer.load_index(
            RECORDED_STAMP,
            contents=contents,
        )
    fresh = recorded_repo(billing_files(), tmp_path / "fresh.db").graph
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
        (
            "packages/core/src/index.ts",
            sample("data/web/export-core.ts").encode(),
        ),
        ("packages/app/a.ts", sample("data/web/import-core.ts").encode()),
    ))
    items = FrozenList(map(repo_path, sources))
    tree = file_tree(items)
    packages = _core_package(tree)
    graph = _warm(tmp_path, sources, packages=NO_PACKAGES)
    assert graph.file_imports(packages) == _fresh_imports(
        tmp_path, sources, packages=packages
    )
    assert graph.file_imports(packages) != graph.file_imports(NO_PACKAGES)


def _scanned(listing: Iterable[str]) -> Environment:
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
    kept = graph.environment(
        first, digest=Digest("first"), scan=partial(_scanned, first)
    )
    assert (
        graph.environment(
            first, digest=Digest("first"), scan=partial(_scanned, ())
        )
        == kept
    )
    second = FrozenList(("a-1.1.dist-info",))
    assert graph.environment(
        second, digest=Digest("second"), scan=partial(_scanned, second)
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


def test_a_plugin_registration_relinks_hooks_and_fixtures_on_refresh(
    tmp_path: Path,
) -> None:
    plugin = b"import pytest\n\n@pytest.fixture\ndef gate():\n    return True\n\ndef pytest_runtest_setup(item):\n    pass\n"
    sources = FrozenOrderedDict[str, bytes]((
        ("conftest.py", b""),
        ("test_x.py", b"def test_a(gate):\n    assert gate\n"),
        ("src/pkg/hooks.py", plugin),
    ))
    graph = _store(tmp_path / "graph.db", sources)
    hook = symbol("src/pkg/hooks.py::pytest_runtest_setup")
    fixture = symbol("src/pkg/hooks.py::gate")
    assert not graph.edges_to(hook)
    assert not graph.edges_to(fixture)
    loaded = sources | FrozenOrderedDict((
        ("conftest.py", b'pytest_plugins = "pkg.hooks"\n'),
    ))
    _ = stored(graph, loaded)
    assert FrozenOrderedSet(
        edge.src for edge in graph.edges_to(hook)
    ) == FrozenOrderedSet((symbol("src/pkg/hooks.py::<toplevel>"),))
    assert FrozenOrderedSet(
        edge.src for edge in graph.edges_to(fixture)
    ) == FrozenOrderedSet((symbol("test_x.py::test_a"),))
    assert stored(graph, sources).parsed == 0
    assert not graph.edges_to(hook)
    assert not graph.edges_to(fixture)

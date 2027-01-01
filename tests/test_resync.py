from typing import Final
lazy from pathlib import Path

from std.collections import FrozenList, FrozenOrderedDict, FrozenOrderedSet
from std.record import amend, to
lazy from std.collections import OrderedMapping

from librarian.core.digests import Digest
from librarian.core.keys import NO_LOCK, Snapshot, without_names
from librarian.core.lockfiles import NO_ENVIRONMENT
from librarian.core.packages import NO_PACKAGES
from librarian.core.resync import (
    Current,
    Rebuild,
    Synced,
    SyncedFilePath,
    resync_paths,
    resynced,
)
from librarian.core.selection import ImportGraph
from librarian.core.settings import ConfigFiles
from librarian.core.tree import file_tree
from tests.examples import billing_files, fixtures_files, shop_files
from tests.recorded import RecordedRepo, recorded_repo, repo_sources, stored
from tests.support import PINS, repo_path, symbol
lazy from tools.recordings import RecordingFiles

BILLING_EDIT: Final = b"""import math
import warnings

RATE = 0.5


def total(items):
    return sum(i.price for i in items) + 1


def discount(items):
    warnings.warn("discounted")
    return total(items) * RATE


class Invoice:
    currency = "EUR"

    def amount(self):
        return total(self.items)
"""
ROOT_FIXTURE: Final = b"""import pytest


@pytest.fixture
def invoice():
    return 2
"""
NO_FIXTURES: Final = b"import pytest\n"


SYNCED: Final = Synced(
    index="stamp",
    parser=Digest("parser"),
    files=FrozenOrderedDict((
        (SyncedFilePath("a.py"), Digest("1a")),
        (SyncedFilePath("b.py"), Digest("2b")),
    )),
)


def _resyncs_like_a_fresh_graph(
    tmp_path: Path,
    *,
    files: RecordingFiles,
    start: OrderedMapping[str, bytes],
    edits: OrderedMapping[str, bytes],
) -> ImportGraph:
    graph = recorded_repo(files, tmp_path / "graph.db").graph
    opening = FrozenOrderedDict((*repo_sources(files).items(), *start.items()))
    _ = stored(graph, opening, mtime_ns=1)
    repo = RecordedRepo(
        graph=graph,
        tree=file_tree(FrozenList(repo_path(path) for path in opening)),
    )
    before, opened = repo.graph_of(), graph.synced()
    mentions = graph.mentions()
    _ = stored(
        graph, FrozenOrderedDict((*opening.items(), *edits.items())), mtime_ns=2
    )
    changed = resync_paths(opened, after=graph.synced())
    assert changed == FrozenOrderedSet(repo_path(path) for path in edits)
    assert isinstance(changed, FrozenOrderedSet)
    rows = graph.changed_rows(changed, packages=NO_PACKAGES)
    snapshot = without_names(
        Snapshot(
            tree=repo.tree,
            graph=before,
            files=FrozenOrderedDict(),
            pins=PINS,
            literals=mentions.literals,
            position_readers=mentions.position_readers,
        )
    )
    after = resynced(
        snapshot,
        rows=rows,
        current=Current(files=FrozenOrderedDict(), pins=PINS, lock=NO_LOCK),
        configs=ConfigFiles(
            settings=FrozenOrderedDict(), manifests=FrozenOrderedDict()
        ),
        environment=NO_ENVIRONMENT,
    )
    revised_snapshot = amend(snapshot, to(Snapshot, graph=repo.graph_of()))
    assert after.graph == (without_names(revised_snapshot).graph)
    fresh = graph.mentions()
    assert after.literals == fresh.literals
    assert sorted(after.position_readers) == sorted(fresh.position_readers)
    return after.graph.files


def test_an_edited_module_resyncs_to_the_graph_a_fresh_read_gives(
    tmp_path: Path,
) -> None:
    _ = _resyncs_like_a_fresh_graph(
        tmp_path,
        files=billing_files(),
        start=FrozenOrderedDict[str, bytes](),
        edits=FrozenOrderedDict((("billing.py", BILLING_EDIT),)),
    )


def test_a_closer_fixture_resyncs_to_the_graph_a_fresh_read_gives(
    tmp_path: Path,
) -> None:
    conftest = "tests/conftest.py"
    _ = _resyncs_like_a_fresh_graph(
        tmp_path,
        files=fixtures_files(),
        start=FrozenOrderedDict((
            ("conftest.py", ROOT_FIXTURE),
            (conftest, NO_FIXTURES),
        )),
        edits=FrozenOrderedDict(
            (path, source)
            for path, source in repo_sources(fixtures_files()).items()
            if path == conftest
        ),
    )


def test_moving_an_import_into_functions_resyncs_its_owners(
    tmp_path: Path,
) -> None:
    importer = "tests/test_billing.py"
    edited = b"""\
def test_total():
    import shop.lazy


def test_quote():
    import shop.lazy
"""
    imports = _resyncs_like_a_fresh_graph(
        tmp_path,
        files=shop_files(),
        start=FrozenOrderedDict((
            (importer, b"import shop.lazy\n\ndef test_total():\n    pass\n"),
        )),
        edits=FrozenOrderedDict(((importer, edited),)),
    )
    target = repo_path("shop/lazy.py")
    assert target not in imports.targets(symbol(f"{importer}::<toplevel>"))
    assert imports.importers.get(target) == FrozenOrderedSet((
        symbol(f"{importer}::test_total"),
        symbol(f"{importer}::test_quote"),
        symbol("tests/test_other.py::test_lazy_second"),
    ))


def test_changing_a_reexport_to_lazy_keeps_external_readers_linked(
    tmp_path: Path,
) -> None:
    bridge = "bridge.py"
    importer = "reader.py"
    imported = b"from shop.lazy import SCALE as amount\n"
    reader = b"""import bridge as prices

def total():
    return prices.amount

def other():
    return 0
"""
    imports = _resyncs_like_a_fresh_graph(
        tmp_path,
        files=shop_files(),
        start=FrozenOrderedDict((
            (bridge, imported),
            (importer, reader),
            ("eager.py", b"from bridge import amount\n"),
            ("unrelated.py", b"import bridge\n"),
        )),
        edits=FrozenOrderedDict(((bridge, b"lazy " + imported),)),
    )
    target = repo_path("shop/lazy.py")
    assert target in imports.imported(repo_path(bridge))
    assert repo_path(bridge) in imports.importer_paths(target)
    assert target not in imports.targets(symbol("bridge.py::<toplevel>"))
    assert target not in imports.targets(symbol("unrelated.py::<toplevel>"))
    assert target not in imports.targets(symbol("reader.py::<toplevel>"))
    assert target not in imports.targets(symbol("reader.py::other"))
    assert target in imports.targets(symbol("eager.py::<toplevel>"))
    assert target in imports.targets(symbol("reader.py::total"))
    assert symbol("reader.py::total") in imports.imported_by(target)


def test_importing_a_submodule_member_does_not_read_the_parent_binding(
    tmp_path: Path,
) -> None:
    imports = _resyncs_like_a_fresh_graph(
        tmp_path,
        files=shop_files(),
        start=FrozenOrderedDict((
            ("pkg/__init__.py", b"lazy from shop.lazy import SCALE as n\n"),
            ("pkg/inner.py", b"n = 1\n"),
            ("use.py", b"import pkg\n"),
            ("alias.py", b"import pkg.inner as module\nx = module.n\n"),
            ("dotted.py", b"import pkg.inner\nx = pkg.inner.n\n"),
            ("star.py", b"from pkg.inner import *\n"),
            ("parent.py", b"import pkg.inner\nx = pkg.n\n"),
        )),
        edits=FrozenOrderedDict((("use.py", b"from pkg.inner import n\n"),)),
    )
    loaded = imports.targets(symbol("use.py::<toplevel>"))
    assert repo_path("pkg/__init__.py") in loaded
    assert repo_path("pkg/inner.py") in loaded
    effect = repo_path("shop/lazy.py")
    assert effect not in loaded
    assert effect not in imports.targets(symbol("alias.py::<toplevel>"))
    assert effect not in imports.targets(symbol("dotted.py::<toplevel>"))
    assert effect not in imports.targets(symbol("star.py::<toplevel>"))
    assert effect in imports.targets(symbol("parent.py::<toplevel>"))


def test_resync_follows_a_lazy_chain_only_for_the_function_reading_it(
    tmp_path: Path,
) -> None:
    path = "reader.py"
    before = b"lazy from bridge import total as price\n"
    source = before + b"\ndef cost():\n    return price\n"
    imports = _resyncs_like_a_fresh_graph(
        tmp_path,
        files=shop_files(),
        start=FrozenOrderedDict((
            (path, before),
            ("bridge.py", b"lazy from shop.lazy import SCALE as total\n"),
        )),
        edits=FrozenOrderedDict(((path, source),)),
    )
    assert not imports.targets(symbol("reader.py::<toplevel>"))
    loaded = imports.targets(symbol("reader.py::cost"))
    assert repo_path("bridge.py") in loaded
    assert repo_path("shop/lazy.py") in loaded
    assert repo_path("shop/__init__.py") in loaded


def test_a_resynced_snapshot_keeps_the_files_with_syntax_errors(
    tmp_path: Path,
) -> None:
    repo = recorded_repo(billing_files(), tmp_path / "graph.db")
    broken = FrozenOrderedSet((repo_path("billing.py"),))
    snapshot = Snapshot(
        tree=repo.tree,
        graph=repo.graph_of(),
        files=FrozenOrderedDict(),
        pins=PINS,
        syntax_errors=broken,
    )
    after = resynced(
        snapshot,
        rows=repo.graph.changed_rows(broken, packages=NO_PACKAGES),
        current=Current(files=FrozenOrderedDict(), pins=PINS, lock=NO_LOCK),
        configs=ConfigFiles(
            settings=FrozenOrderedDict(), manifests=FrozenOrderedDict()
        ),
        environment=NO_ENVIRONMENT,
    )
    assert after.syntax_errors == broken


def test_resync_lists_the_files_whose_content_changed() -> None:
    edited = amend(
        SYNCED,
        to(
            Synced,
            files=FrozenOrderedDict((
                (SyncedFilePath("a.py"), Digest("9z")),
                (SyncedFilePath("b.py"), Digest("2b")),
            )),
        ),
    )
    assert resync_paths(SYNCED, after=edited) == FrozenOrderedSet((
        repo_path("a.py"),
    ))


def test_a_new_index_or_a_changed_file_set_rebuilds() -> None:
    reindexed = amend(SYNCED, to(Synced, index="other"))
    added = amend(
        SYNCED,
        to(
            Synced,
            files=FrozenOrderedDict((
                *SYNCED.files.items(),
                (SyncedFilePath("c.py"), Digest("3c")),
            )),
        ),
    )
    assert resync_paths(SYNCED, after=reindexed) == Rebuild()
    assert resync_paths(SYNCED, after=added) == Rebuild()


def test_changed_fixture_settings_rule_out_an_unchanged_graph() -> None:
    before = amend(SYNCED, to(Synced, projection=Digest("before")))
    after = amend(SYNCED, to(Synced, projection=Digest("after")))
    assert resync_paths(before, after=after) == Rebuild()


def test_reindexed_snapshots_need_matching_resolution_coverage() -> None:
    before = amend(SYNCED, to(Synced, resolutions=SYNCED.files))
    unchanged = amend(before, to(Synced, index="new"))
    incomplete = amend(
        unchanged,
        to(
            Synced,
            resolutions=FrozenOrderedDict((
                (SyncedFilePath("a.py"), Digest("1a")),
            )),
        ),
    )
    assert resync_paths(before, after=unchanged) == FrozenOrderedSet()
    assert resync_paths(before, after=incomplete) == Rebuild()
    assert resync_paths(incomplete, after=before) == Rebuild()

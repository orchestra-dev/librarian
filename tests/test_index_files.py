from contextlib import closing
from fcntl import LOCK_EX, flock
from functools import partial
from os import utime
from pathlib import Path
from sqlite3 import connect
from sys import executable
from typing import Final, final

import pytest
from std.collections import FrozenList, FrozenOrderedDict
from std.effect import settled
from std.record import amend, record, to
from std.result import Ok, raised
from std.runtime import run
lazy from std.collections import OrderedMapping
lazy from std.effect import Effect

from librarian.core.digests import Digest
from librarian.core.graph import NO_INDEX
from librarian.core.indexers import (
    Build,
    BuildSources,
    FailedBuild,
    IndexPlan,
    InferredTsconfig,
    JavaScript,
    PythonEnvironment,
    PythonSourcePath,
    detected,
)
from librarian.core.scip import (
    NO_CONTENTS,
    Decoded,
    Document,
    IndexMeta,
    document,
)
from librarian.shell.infrastructure.index.store import (
    SNAPSHOTS,
    BuildRequest,
    Detached,
    IndexFiles,
    busy,
)
from tests import index_builds
from tests.calls import CallLog, call
from tests.index_builds import (
    ONE,
    PYTHON_SHOP,
    REBUILT,
    SHOP,
    TWO,
    UI,
    USE,
    ShopIndex,
)
from tests.indexer import DISCOUNTED, PRICE, compiled, fixture_environment
from tests.scip_fixtures import (
    billing_index,
    doc,
    field_bytes,
    field_int,
    index,
)
from tests.support import BILLING, sample


@record
class FakeLauncher:
    expected: Detached
    marker: Path

    def __call__(self, detached: Detached) -> None:
        assert detached == self.expected
        self.marker.touch()


def test_side_files_are_named_after_the_index(tmp_path: Path) -> None:
    files = index_builds.files(tmp_path)
    out = tmp_path / "out"
    assert (
        files.store.catalog_path
        == out / "index.scip.analyses-v5" / "catalog.json"
    )
    assert files.store.lock_path == out / "index.scip.lock"
    assert files.store.log_path == out / "index.scip.log"


def test_an_index_needs_both_its_data_and_its_meta(tmp_path: Path) -> None:
    files = index_builds.files(tmp_path)
    assert (files.view().state.stamp, files.built()) == (NO_INDEX, None)
    meta = index_builds.publish(files, billing_index())
    assert files.view().state.stamp != NO_INDEX
    assert files.built() == meta
    index_builds.published(files).unlink()
    assert (files.view().state.stamp, files.built()) == (NO_INDEX, None)


def test_only_a_valid_selected_generation_supplies_parsed_inputs(
    tmp_path: Path,
) -> None:
    files = index_builds.files(tmp_path)
    store = files.store
    first = index_builds.publication(files, ONE)
    selected = store.selected(store.catalog(), published=first)
    assert selected is not None
    assert selected.parsed.snapshots
    assert selected.parsed is first.parsed
    _ = index_builds.publish(files, TWO)
    other = store.selected(store.catalog(), published=first)
    assert other is not None
    assert not other.parsed.snapshots
    assert other.data == TWO
    store.select(first.entry, commit="abc")
    snapshot = next(iter(first.parsed.snapshots))
    _ = (store.directory / SNAPSHOTS / snapshot).write_bytes(b"broken")
    assert store.selected(store.catalog(), published=first) is None


def test_a_catalog_cannot_select_an_analysis_from_another_parser(
    tmp_path: Path,
) -> None:
    root = index_builds.project(tmp_path)
    index_builds.shop(root)
    files = index_builds.files(tmp_path)
    _ = index_builds.shop_build(root, files=files, indexer=ShopIndex())
    store = files.store
    catalog = store.catalog()
    [entry] = catalog.recent
    assert entry.parser is not None
    for parser in (None, Digest("different")):
        invalid = amend(entry, to(type(entry), parser=parser))
        store.select(invalid, commit=catalog.commit)
        assert files.view().state.stamp == NO_INDEX
    store.select(entry, commit=catalog.commit)
    assert files.view().state.built is not None


def test_a_damaged_snapshot_invalidates_new_reads_and_can_be_repaired(
    tmp_path: Path,
) -> None:
    files = index_builds.files(tmp_path)
    manifest = index_builds.publish(files, billing_index())
    view = files.view()
    first, second = manifest.files
    directory = files.store.directory / SNAPSHOTS
    path = directory / first.digest
    data = path.read_bytes()
    stamp = path.stat()
    _ = path.write_bytes(data.replace(b"billing", b"missing"))
    utime(path, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
    assert files.built() is None
    assert files.view().state.stamp == NO_INDEX
    assert view.contents().edges
    _ = path.write_bytes((directory / second.digest).read_bytes())
    assert index_builds.files(tmp_path).last_build() is None
    path.unlink()
    assert index_builds.files(tmp_path).view().contents() == NO_CONTENTS
    assert index_builds.publish(files, billing_index()) == manifest
    assert path.read_bytes() == data
    assert files.view().contents() == view.contents()


def test_snapshot_reuse_rechecks_each_file_and_rejects_a_link_to_the_same_bytes(
    tmp_path: Path,
) -> None:
    files = index_builds.files(tmp_path)
    _ = index_builds.publish(files, billing_index())
    before = files.store.current()
    assert before is not None
    first, second = before.stored.snapshots
    path = files.store.directory / SNAPSHOTS / first.id
    saved = tmp_path / "saved"
    _ = path.rename(saved)
    path.symlink_to(saved)
    assert files.store.current() is None
    path.unlink()
    _ = saved.rename(path)
    restored = files.store.current()
    assert restored is not None
    assert restored == before
    changed, same = restored.stored.snapshots
    assert changed is not first
    assert same is second


def test_repeated_reads_decode_unchanged_metadata_once(tmp_path: Path) -> None:
    files = index_builds.files(tmp_path)
    _ = index_builds.publish(files, billing_index())
    original = files.built()
    assert original is not None
    assert files.built() is original
    assert index_builds.files(tmp_path).built() is not original
    path = index_builds.published(files).with_suffix(".json")
    stamp = path.stat()
    replacement = tmp_path / "new-meta"
    _ = replacement.write_bytes(
        path.read_bytes().replace(b"billing", b"missing", 1)
    )
    utime(replacement, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
    _ = replacement.replace(path)
    assert files.built() is None
    assert files.view().state.stamp == NO_INDEX
    assert files.view().contents() == NO_CONTENTS


def test_a_reader_recovers_after_metadata_damage_or_removal(
    tmp_path: Path,
) -> None:
    files = index_builds.files(tmp_path)
    original = index_builds.publish(files, billing_index())
    path = index_builds.published(files).with_suffix(".json")
    data = path.read_bytes()
    _ = path.write_bytes(b"broken")
    assert files.built() is None
    path.unlink()
    assert files.built() is None
    _ = path.write_bytes(data)
    assert files.built() == original


def test_a_broken_catalog_counts_as_no_index(tmp_path: Path) -> None:
    files = index_builds.files(tmp_path)
    _ = index_builds.publish(files, billing_index())
    _ = files.store.catalog_path.write_bytes(
        b'{"commit": "abc", "recent": [1]}'
    )
    assert files.built() is None
    assert files.view().contents() == NO_CONTENTS


def test_a_graph_reload_decodes_only_new_documents(tmp_path: Path) -> None:
    database = tmp_path / "documents.db"
    files = amend(
        index_builds.files(tmp_path), to(IndexFiles, documents_db=database)
    )
    _ = index_builds.publish(files, ONE)
    log = CallLog()

    def decode(raw: bytes) -> Decoded[Document]:
        log.add("decode", raw)
        return document(raw)

    _ = files.view(decode=decode).contents()
    _ = index_builds.publish(files, ONE + TWO)
    assert (
        files.view(decode=decode).contents()
        == amend(files, to(IndexFiles, documents_db=None)).view().contents()
    )
    _ = index_builds.publish(files, TWO)
    _ = files.view(decode=decode).contents()
    _ = index_builds.publish(files, ONE)
    _ = files.view(decode=decode).contents()
    assert log.calls == FrozenList(
        call("decode", field_bytes(1, b"one.py")),
        call("decode", field_bytes(1, b"two.py")),
        call("decode", field_bytes(1, b"one.py")),
    )


def test_reloading_leaves_an_older_readers_documents_intact(
    tmp_path: Path,
) -> None:
    database = tmp_path / "documents.db"
    files = amend(
        index_builds.files(tmp_path), to(IndexFiles, documents_db=database)
    )
    _ = index_builds.publish(files, ONE)
    with closing(connect(database, isolation_level=None)) as old:
        _ = old.executescript(
            "CREATE TABLE scip_documents_v1 (digest BLOB PRIMARY KEY, payload BLOB NOT NULL); INSERT INTO scip_documents_v1 VALUES (X'01', X'02');"
        )
        assert (
            files.view().contents()
            == amend(files, to(IndexFiles, documents_db=None)).view().contents()
        )
        assert old.execute(
            "SELECT digest, payload FROM scip_documents_v1"
        ).fetchall() == [(b"\x01", b"\x02")]


def test_an_override_view_keeps_the_input_that_identifies_it(
    tmp_path: Path,
) -> None:
    path = tmp_path / "supplied.scip"
    files = amend(index_builds.files(tmp_path), to(IndexFiles, supplied=path))
    log = CallLog()

    def decode(raw: bytes) -> Decoded[Document]:
        log.add("decode", raw)
        return document(raw)

    _ = path.write_bytes(ONE)
    original = files.view(decode=decode)
    _ = path.write_bytes(TWO)
    changed = files.view(decode=decode)
    assert original.state.stamp != changed.state.stamp
    _ = original.contents()
    _ = changed.contents()
    assert log.calls == FrozenList(
        call("decode", field_bytes(1, b"one.py")),
        call("decode", field_bytes(1, b"two.py")),
    )
    _ = path.write_bytes(ONE)
    assert files.view().state.stamp == original.state.stamp


def test_a_valid_scip_override_can_use_the_document_cache_filename(
    tmp_path: Path,
) -> None:
    database = tmp_path / "graph.db"
    chosen = database.with_suffix(".scip-documents.db")
    _ = chosen.write_bytes(billing_index())
    files = raised(
        IndexFiles.beside(database, override=str(chosen), cache=tmp_path) > run
    )
    assert (
        files.view().contents()
        == amend(files, to(IndexFiles, documents_db=None)).view().contents()
    )
    assert chosen.read_bytes() == billing_index()


def test_an_unreadable_document_cache_still_loads_the_index(
    tmp_path: Path,
) -> None:
    files = index_builds.files(tmp_path)
    _ = index_builds.publish(files, billing_index())
    database = tmp_path / "damaged.db"
    _ = database.write_bytes(b"invalid SQLite database")
    assert (
        amend(files, to(IndexFiles, documents_db=database)).view().contents()
        == files.view().contents()
    )


def test_a_held_lock_is_busy(tmp_path: Path) -> None:
    files = index_builds.files(tmp_path)
    assert not busy(files)
    with files.store.lock_path.open("ab") as other:
        flock(other, LOCK_EX)
        assert busy(files)
    assert not busy(files)


@final
class CountingIndex:
    prepare = staticmethod(fixture_environment)

    def __init__(self) -> None:
        self.log = CallLog()

    def index(
        self,
        _root: Path,
        /,
        **_options: object,
    ) -> Effect[FrozenList[bytes]]:
        self.log.add("index")
        return compiled(billing_index())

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

    def starts(self) -> int:
        return len(self.log.calls)


@record
class ReportingIndex:
    reporting: str
    dependencies: bytes = b""

    @staticmethod
    def prepare(root: Path, /, *, plan: IndexPlan) -> Effect[PythonEnvironment]:
        return fixture_environment(root, plan=plan)

    def index(
        self,
        _root: Path,
        /,
        **_options: object,
    ) -> Effect[FrozenList[bytes]]:
        error = field_bytes(6, field_int(1, 1))
        encoded_index = index(doc(self.reporting, error), doc("unindexed.py"))
        return compiled(encoded_index)

    def index_dependency(
        self,
        _root: Path,
        /,
        *,
        output: Path,
        **_options: object,
    ) -> Effect[None]:
        _ = output.write_bytes(self.dependencies)
        return settled(Ok(None))


def test_a_build_records_the_files_its_index_reports_errors_in(
    tmp_path: Path,
) -> None:
    files = index_builds.files(tmp_path)
    root = _billing_project(tmp_path)
    _ = (root / "unindexed.py").write_text("x = 1\n", encoding="utf-8")
    view = index_builds.build(
        files,
        BuildRequest(
            root=root,
            plan=index_builds.plan("index"),
            indexer=ReportingIndex(reporting="billing.py"),
        ),
        snapshot=partial(
            index_builds.taken, root, "billing.py", "unindexed.py"
        ),
    )
    built = index_builds.outcome(view)
    assert isinstance(built, IndexMeta)
    assert [str(path) for path in built.syntax_errors] == ["billing.py"]
    assert files.built() == built


def _rebuilt(
    files: IndexFiles,
    root: Path,
    *,
    indexer: CountingIndex,
    chosen: IndexPlan | None = None,
) -> Build | None:
    view = index_builds.build(
        files,
        BuildRequest(
            root=root,
            plan=chosen or index_builds.plan("index"),
            indexer=indexer,
        ),
        snapshot=partial(index_builds.taken, root, "billing.py"),
    )
    return index_builds.outcome(view)


def _billing_project(tmp_path: Path) -> Path:
    root = index_builds.project(tmp_path)
    _ = (root / "billing.py").write_text(BILLING, encoding="utf-8")
    return root


def test_the_index_build_rejects_sources_that_changed_after_the_copy(
    tmp_path: Path,
) -> None:
    files = index_builds.files(tmp_path)
    root = _billing_project(tmp_path)
    changed = tmp_path / "live"
    changed.mkdir()
    _ = (changed / "billing.py").write_text(f"{BILLING}\nLATE = 1\n")
    indexer = CountingIndex()
    view = index_builds.build(
        files,
        BuildRequest(
            root=root, plan=index_builds.plan("index"), indexer=indexer
        ),
        snapshot=partial(index_builds.taken, changed, "billing.py"),
    )
    built = index_builds.outcome(view)
    assert isinstance(built, FailedBuild)
    assert not indexer.starts()
    assert files.built() is None


def test_a_build_with_no_indexed_source_changed_starts_no_indexer(
    tmp_path: Path,
) -> None:
    files = index_builds.files(tmp_path)
    root = _billing_project(tmp_path)
    indexer = CountingIndex()
    first = _rebuilt(files, root, indexer=indexer)
    contents = files.view().contents()
    repeated = FrozenList.of(
        _rebuilt(files, root, indexer=indexer) for _ in range(3)
    )
    assert indexer.starts() == 1
    assert repeated == FrozenList(first, first, first)
    assert files.view().contents() == contents


def test_a_changed_source_rebuilds_the_index(tmp_path: Path) -> None:
    files = index_builds.files(tmp_path)
    root = _billing_project(tmp_path)
    indexer = CountingIndex()
    _ = _rebuilt(files, root, indexer=indexer)
    _ = (root / "billing.py").write_text(f"{BILLING}\nLATE = 1\n")
    _ = _rebuilt(files, root, indexer=indexer)
    assert indexer.starts() == REBUILT


ORDERED: Final = """def price(x: int) -> int:
    if not x:
        return 0
    lines = range(x)
    return sum(len(f"{line}") for line in sorted(lines))
"""


UNORDERED: Final = ORDERED.replace("sorted(lines)", "lines")


def test_a_revert_selects_the_retained_analysis_at_the_new_commit(
    tmp_path: Path,
) -> None:
    root = index_builds.project(tmp_path)
    index_builds.shop(root)
    files = index_builds.files(tmp_path)
    indexer = ShopIndex()
    original = index_builds.shop_build(root, files=files, indexer=indexer)
    stamp = files.view().state.stamp
    _ = (root / "item.py").write_text(DISCOUNTED)
    edited = index_builds.shop_build(root, files=files, indexer=indexer)
    assert edited.data != original.data
    assert files.view().state.stamp != stamp
    _ = (root / "item.py").write_text(PRICE)
    reopened = index_builds.files(tmp_path)
    restored = index_builds.shop_build(
        root, files=reopened, indexer=indexer, commit="def"
    )
    assert len(indexer.log.calls) == REBUILT
    assert (
        restored
        == files.built()
        == amend(original, to(IndexMeta, commit="def"))
    )
    assert files.view().state.stamp == stamp
    fresh = index_builds.files(root)
    assert (
        index_builds.shop_build(
            root, files=fresh, indexer=ShopIndex(), commit="def"
        )
        == restored
    )
    assert reopened.view().contents() == fresh.view().contents()


@pytest.mark.parametrize("suffix", FrozenList(".scip", ".json"))
def test_a_damaged_retained_analysis_cannot_replace_the_current_one(
    tmp_path: Path,
    suffix: str,
) -> None:
    root = index_builds.project(tmp_path)
    index_builds.shop(root)
    files = index_builds.files(tmp_path)
    indexer = ShopIndex()
    original = index_builds.shop_build(root, files=files, indexer=indexer)
    path = index_builds.published(files).with_suffix(suffix)
    other = amend(SHOP, to(IndexPlan, project="other"))
    changed = index_builds.shop_build(
        root, files=files, indexer=indexer, chosen=other
    )
    _ = path.write_bytes(b"damaged")
    assert files.built() == changed
    assert (
        index_builds.shop_build(root, files=files, indexer=indexer) == original
    )
    assert files.built() == original
    full = call("index", SHOP.python_files, SHOP.commands)
    assert indexer.log.calls == FrozenList(full, full, full)


def test_interrupted_publication_keeps_the_previous_selection(
    tmp_path: Path,
) -> None:
    root = index_builds.project(tmp_path)
    index_builds.shop(root)
    files = index_builds.files(tmp_path)
    indexer = ShopIndex()
    original = index_builds.shop_build(root, files=files, indexer=indexer)
    other = amend(SHOP, to(IndexPlan, project="other"))
    separate = index_builds.files(root)
    _ = index_builds.shop_build(
        root, files=separate, indexer=indexer, chosen=other
    )
    orphan = files.store.directory / index_builds.published(separate).name
    blocked = orphan.with_suffix(".json")
    blocked.mkdir()
    view = index_builds.build(
        files,
        BuildRequest(root=root, plan=other, indexer=indexer),
        snapshot=partial(
            index_builds.taken, root, "item.py", "use.py", "ui.ts"
        ),
    )
    failed = index_builds.outcome(view)
    assert isinstance(failed, FailedBuild)
    assert orphan.exists()
    assert index_builds.files(tmp_path).built() == original
    blocked.rmdir()
    assert (
        index_builds.shop_build(root, files=files, indexer=indexer) == original
    )
    assert not orphan.exists()
    assert files.last_build() == original


def test_an_unreported_python_source_prevents_an_exact_hit(
    tmp_path: Path,
) -> None:
    root = _billing_project(tmp_path)
    files = index_builds.files(tmp_path)
    indexer = CountingIndex()
    _ = (root / "other.py").write_text("import billing\n")
    paths = FrozenList("billing.py", "other.py")
    for _ in range(REBUILT):
        _ = index_builds.build(
            files,
            BuildRequest(
                root=root,
                plan=detected(paths, project="billing"),
                indexer=indexer,
            ),
            snapshot=partial(index_builds.taken, root, *paths),
        )
    assert indexer.starts() == REBUILT


def test_unpinned_commands_cannot_restore_an_older_analysis(
    tmp_path: Path,
) -> None:
    files = index_builds.files(tmp_path)
    root = _billing_project(tmp_path)
    indexer = CountingIndex()
    commands = ("index", "index@2", "index")
    for command in commands:
        _ = _rebuilt(
            files, root, indexer=indexer, chosen=index_builds.plan(command)
        )
    assert indexer.starts() == len(commands)


def test_inferred_javascript_support_changes_the_analysis(
    tmp_path: Path,
) -> None:
    root = index_builds.project(tmp_path)
    index_builds.shop(root)
    files = index_builds.files(tmp_path)
    indexer = ShopIndex()
    _ = index_builds.shop_build(root, files=files, indexer=indexer)
    changed = amend(
        SHOP,
        to(IndexPlan, tsconfig=InferredTsconfig(allow_js=JavaScript.ALLOWED)),
    )
    _ = index_builds.shop_build(
        root, files=files, indexer=indexer, chosen=changed
    )
    full = call("index", SHOP.python_files, SHOP.commands)
    assert indexer.log.calls == FrozenList(full, full)


def _fingerprints(files: IndexFiles) -> OrderedMapping[str, str]:
    analysis = files.store.current()
    assert analysis is not None
    return FrozenOrderedDict.of_pairs(
        (str(ref.path), ref.digest) for ref in analysis.stored.meta.files
    )


def test_snapshot_fingerprints_survive_reopen_and_match_a_fresh_build(
    tmp_path: Path,
) -> None:
    files = index_builds.files(tmp_path)
    root = index_builds.project(tmp_path)
    index_builds.shop(root)
    indexer = ShopIndex()
    _ = index_builds.shop_build(
        root, chosen=PYTHON_SHOP, files=files, indexer=indexer
    )
    before = _fingerprints(files)
    snapshots = files.store.directory / SNAPSHOTS
    prior = FrozenOrderedDict.of_pairs(
        (path, path.stat().st_ino) for path in snapshots.iterdir()
    )
    _ = (root / "item.py").write_text(DISCOUNTED)
    _ = index_builds.shop_build(
        root,
        chosen=PYTHON_SHOP,
        files=index_builds.files(tmp_path),
        indexer=indexer,
    )
    after = _fingerprints(index_builds.files(tmp_path))
    items_iterdir = FrozenList.of(snapshots.iterdir())
    assert len(items_iterdir) == len(prior) + 1
    assert all(path.stat().st_ino == inode for path, inode in prior.items())
    assert FrozenList.of(
        path for path, key in after.items() if key != before.get(path)
    ) == ("item.py",)
    fresh = index_builds.files(root)
    _ = index_builds.shop_build(
        root, chosen=PYTHON_SHOP, files=fresh, indexer=ShopIndex()
    )
    assert after == _fingerprints(fresh)


UNPACK: Final = (
    "def price(pair: tuple[int, int]) -> int:\n"
    "    cost, _ = pair\n"
    "    return cost\n"
)


@pytest.mark.parametrize(
    ("before", "edited"),
    FrozenList(
        (PRICE, DISCOUNTED),
        (ORDERED, UNORDERED),
        (UNPACK, UNPACK.replace("cost", "amount")),
        (UNPACK, UNPACK.replace(", _", ", remainder")),
        (UNPACK, UNPACK.replace("cost, _", "cost[0], _")),
        (UNPACK, UNPACK.replace("cost, _", "cost")),
        (UNPACK, UNPACK.replace("cost, _", "cost, tax, _")),
        (UNPACK, UNPACK.replace("cost, _", "cost, __debug__")),
        (UNPACK, UNPACK.replace("cost, _", "cost, cost")),
        (UNPACK, UNPACK.replace("cost, _", "cost, pair")),
        (UNPACK, UNPACK.replace("cost, _", "nonlocal cost\n    cost, _")),
        (UNPACK, UNPACK.replace("pair\n", "read_pair()\n")),
        (UNPACK, UNPACK.replace("pair\n", "fallback\n")),
        (UNPACK, UNPACK.replace("return cost", "yield cost")),
        (ORDERED, UNORDERED.replace("range(x)", "range(x + 1)")),
        (ORDERED, UNORDERED.replace("sum(", "max(")),
        (ORDERED, UNORDERED.replace("len(", "(size := len)(")),
        (ORDERED, UNORDERED.replace("len(", "(lambda s: len(s))(")),
        (ORDERED, UNORDERED.replace("return sum", "yield sum")),
        (
            UNPACK,
            UNPACK.replace("cost, _", "price, currency").replace(
                "return cost", "return price"
            ),
        ),
    ),
)
def test_a_typed_body_edit_only_reindexes_its_python_document(
    tmp_path: Path,
    before: str,
    edited: str,
) -> None:
    files = index_builds.files(tmp_path)
    root = index_builds.project(tmp_path)
    index_builds.shop(root)
    _ = (root / "item.py").write_text(before)
    indexer = ShopIndex()
    first = index_builds.shop_build(
        root, chosen=PYTHON_SHOP, files=files, indexer=indexer
    )
    _ = (root / "item.py").write_text(edited)
    second = index_builds.shop_build(
        root,
        chosen=PYTHON_SHOP,
        files=index_builds.files(tmp_path),
        indexer=indexer,
    )
    assert indexer.log.calls == FrozenList(
        call("index", PYTHON_SHOP.python_files, PYTHON_SHOP.commands),
        call(
            "index",
            FrozenList(PythonSourcePath("item.py")),
            PYTHON_SHOP.commands,
        ),
    )
    assert first.files != second.files
    fresh = index_builds.files(root)
    assert (
        index_builds.shop_build(
            root, chosen=PYTHON_SHOP, files=fresh, indexer=ShopIndex()
        )
        == second
    )
    assert (
        index_builds.published(files).read_bytes()
        == index_builds.published(fresh).read_bytes()
    )
    assert files.view().contents() == fresh.view().contents()


@pytest.mark.parametrize(
    ("before", "edited"),
    FrozenList(
        (UNPACK, UNPACK.replace("cost, _", "item.cost, _")),
        (UNPACK, UNPACK.replace("cost, _", "global cost\n    cost, _")),
        (UNPACK, UNPACK.replace(" -> int", "")),
    ),
)
def test_a_changed_contract_of_an_unindexed_module_requires_a_full_index(
    tmp_path: Path,
    before: str,
    edited: str,
) -> None:
    root = index_builds.project(tmp_path)
    index_builds.shop(root)
    files = index_builds.files(tmp_path)
    indexer = ShopIndex()
    for source in (before, edited):
        _ = (root / "item.py").write_text(source)
        _ = index_builds.shop_build(
            root, chosen=PYTHON_SHOP, files=files, indexer=indexer
        )
    full = call("index", PYTHON_SHOP.python_files, PYTHON_SHOP.commands)
    assert indexer.log.calls == FrozenList(full, full)


@pytest.mark.parametrize(
    "source",
    FrozenList(
        DISCOUNTED.replace("-> int", "-> float"),
        DISCOUNTED.replace("return", "global default\n    return"),
        DISCOUNTED.replace(" -> int", ""),
        f"@memoize\n{DISCOUNTED}",
        f"import tax\n{DISCOUNTED}",
        f"{DISCOUNTED}\nTAX = 1\n",
    ),
)
def test_an_edit_that_can_change_resolution_rebuilds_the_whole_plan(
    tmp_path: Path,
    source: str,
) -> None:
    files = index_builds.files(tmp_path)
    root = index_builds.project(tmp_path)
    index_builds.shop(root)
    indexer = ShopIndex()
    _ = index_builds.shop_build(
        root, chosen=PYTHON_SHOP, files=files, indexer=indexer
    )
    _ = (root / "item.py").write_text(source)
    _ = index_builds.shop_build(
        root, chosen=PYTHON_SHOP, files=files, indexer=indexer
    )
    full = call("index", PYTHON_SHOP.python_files, PYTHON_SHOP.commands)
    assert indexer.log.calls == FrozenList(full, full)


def test_a_different_project_cannot_reuse_the_same_source_index(
    tmp_path: Path,
) -> None:
    files = index_builds.files(tmp_path)
    root = index_builds.project(tmp_path)
    index_builds.shop(root)
    indexer = ShopIndex()
    _ = index_builds.shop_build(root, files=files, indexer=indexer)
    _ = index_builds.shop_build(
        root,
        files=files,
        indexer=indexer,
        chosen=amend(SHOP, to(IndexPlan, project="store")),
    )
    full = call("index", SHOP.python_files, SHOP.commands)
    assert indexer.log.calls == FrozenList(full, full)


def test_new_resolution_inputs_prevent_reusing_a_typed_body(
    tmp_path: Path,
) -> None:
    root = index_builds.project(tmp_path)
    index_builds.shop(root)
    files = index_builds.files(tmp_path)
    indexer = ShopIndex()
    _ = index_builds.shop_build(
        root, chosen=PYTHON_SHOP, files=files, indexer=indexer
    )
    _ = (root / "item.py").write_text(DISCOUNTED)
    settings = b'[project]\nname = "shop"\n'
    _ = (root / "pyproject.toml").write_bytes(settings)
    taken = amend(
        index_builds.taken(root, "item.py", "use.py"),
        to(
            BuildSources,
            settings=FrozenOrderedDict(("pyproject.toml", settings)),
        ),
    )

    def snapshot() -> BuildSources:
        return taken

    _ = index_builds.build(
        files,
        BuildRequest(root=root, plan=PYTHON_SHOP, indexer=indexer),
        snapshot=snapshot,
    )
    full = call("index", PYTHON_SHOP.python_files, PYTHON_SHOP.commands)
    assert indexer.log.calls == FrozenList(full, full)


def _edited_beside_typescript(
    tmp_path: Path,
    *,
    companion: bytes,
) -> ShopIndex:
    root = index_builds.project(tmp_path)
    index_builds.shop(root)
    files = index_builds.files(tmp_path)
    indexer = ShopIndex(companion=companion)
    _ = index_builds.shop_build(root, files=files, indexer=indexer)
    _ = (root / "item.py").write_text(DISCOUNTED)
    _ = index_builds.shop_build(root, files=files, indexer=indexer)
    fresh = index_builds.files(root)
    _ = index_builds.shop_build(root, files=fresh, indexer=ShopIndex())
    assert files.view().contents() == fresh.view().contents()
    assert (
        index_builds.published(files).read_bytes()
        == index_builds.published(fresh).read_bytes()
    )
    return indexer


def test_a_body_edit_runs_typescript_again_to_confirm_its_output(
    tmp_path: Path,
) -> None:
    indexer = _edited_beside_typescript(tmp_path, companion=index(UI))
    item = FrozenList(PythonSourcePath("item.py"))
    assert indexer.log.calls == FrozenList(
        call("index", SHOP.python_files, SHOP.commands),
        call("index", item, SHOP.commands),
    )


def test_a_typescript_output_that_moved_with_python_requires_a_full_index(
    tmp_path: Path,
) -> None:
    moved = index(UI) + field_bytes(3, b"moved")
    indexer = _edited_beside_typescript(tmp_path, companion=moved)
    full = call("index", SHOP.python_files, SHOP.commands)
    item = FrozenList(PythonSourcePath("item.py"))
    assert indexer.log.calls == FrozenList(
        full, call("index", item, SHOP.commands), full
    )


def test_a_simultaneous_typescript_change_keeps_both_indexers(
    tmp_path: Path,
) -> None:
    root = index_builds.project(tmp_path)
    index_builds.shop(root)
    files = index_builds.files(tmp_path)
    indexer = ShopIndex()
    _ = index_builds.shop_build(root, files=files, indexer=indexer)
    _ = (root / "item.py").write_text(DISCOUNTED)
    _ = (root / "ui.ts").write_text(sample("data/web/export-core.ts"))
    _ = index_builds.shop_build(root, files=files, indexer=indexer)
    full = call("index", SHOP.python_files, SHOP.commands)
    assert indexer.log.calls == FrozenList(full, full)


_DOCUMENT: Final = doc("use.py", field_int(3, 1))


_FIELD: Final = field_bytes(6, field_int(1, 1))


INVALID_OCCURRENCE: Final = doc("item.py", _FIELD)


INVALID_ENCODING: Final = doc("item.py", field_bytes(2, b"\xff"))


@pytest.mark.parametrize(
    "partial_output",
    FrozenList(
        b"\x80",
        index(USE),
        index(doc("item.py"))[:-1],
        index(doc("item.py"), doc("item.py")),
        index(doc("item.py"), doc("extra.py")),
        index(doc("item.py"), _DOCUMENT),
        index(INVALID_OCCURRENCE),
        index(INVALID_ENCODING),
    ),
)
def test_an_unusable_partial_index_falls_back_to_a_full_build(
    tmp_path: Path,
    partial_output: bytes,
) -> None:
    files = index_builds.files(tmp_path)
    root = index_builds.project(tmp_path)
    index_builds.shop(root)
    indexer = ShopIndex(partial_output=partial_output)
    _ = index_builds.shop_build(
        root, chosen=PYTHON_SHOP, files=files, indexer=indexer
    )
    _ = (root / "item.py").write_text(DISCOUNTED)
    updated = index_builds.shop_build(
        root, chosen=PYTHON_SHOP, files=files, indexer=indexer
    )
    full = call("index", PYTHON_SHOP.python_files, PYTHON_SHOP.commands)
    assert indexer.log.calls == FrozenList(
        full,
        call(
            "index",
            FrozenList(PythonSourcePath("item.py")),
            PYTHON_SHOP.commands,
        ),
        full,
    )
    fresh = index_builds.files(root)
    assert (
        index_builds.shop_build(
            root, chosen=PYTHON_SHOP, files=fresh, indexer=ShopIndex()
        )
        == updated
    )
    assert (
        index_builds.published(files).read_bytes()
        == index_builds.published(fresh).read_bytes()
    )


@pytest.mark.parametrize("chosen", FrozenList(SHOP, PYTHON_SHOP))
def test_a_replaced_index_cannot_supply_documents_for_a_body_edit(
    tmp_path: Path,
    chosen: IndexPlan,
) -> None:
    files = index_builds.files(tmp_path)
    root = index_builds.project(tmp_path)
    index_builds.shop(root)
    indexer = ShopIndex()
    _ = index_builds.shop_build(
        root, files=files, indexer=indexer, chosen=chosen
    )
    encoded_index = index(doc("item.py"), USE)
    _ = index_builds.published(files).write_bytes(encoded_index)
    _ = (root / "item.py").write_text(DISCOUNTED)
    _ = index_builds.shop_build(
        root, files=files, indexer=indexer, chosen=chosen
    )
    full = call("index", chosen.python_files, chosen.commands)
    assert indexer.log.calls == FrozenList(full, full)
    result = index_builds.published(files).read_bytes()
    assert result.startswith(index(USE))
    assert result.endswith(index(UI)) == (chosen == SHOP)


def test_unedited_sources_cannot_keep_a_replaced_index(tmp_path: Path) -> None:
    files = index_builds.files(tmp_path)
    root = _billing_project(tmp_path)
    indexer = CountingIndex()
    original = _rebuilt(files, root, indexer=indexer)
    stamp = files.view().state.stamp
    path = index_builds.published(files)
    stat = path.stat()
    replacement = tmp_path / "other-index"
    _ = replacement.write_bytes(billing_index().replace(b"caller", b"absent"))
    utime(replacement, ns=(stat.st_atime_ns, stat.st_mtime_ns))
    _ = replacement.replace(path)
    assert files.view().state.stamp != stamp
    assert files.built() is None
    assert files.view().contents() == NO_CONTENTS
    assert _rebuilt(files, root, indexer=indexer) == original
    assert indexer.starts() == REBUILT
    assert index_builds.published(files).read_bytes() == billing_index()


def test_touching_a_source_without_changing_it_keeps_the_index(
    tmp_path: Path,
) -> None:
    files = index_builds.files(tmp_path)
    root = _billing_project(tmp_path)
    indexer = CountingIndex()
    _ = _rebuilt(files, root, indexer=indexer)
    utime(root / "billing.py", ns=(1, 1))
    _ = _rebuilt(files, root, indexer=indexer)
    assert indexer.starts() == 1


def test_changed_index_commands_rebuild_the_index(tmp_path: Path) -> None:
    files = index_builds.files(tmp_path)
    root = _billing_project(tmp_path)
    indexer = CountingIndex()
    _ = _rebuilt(files, root, indexer=indexer)
    _ = _rebuilt(
        files, root, indexer=indexer, chosen=index_builds.plan("index@2")
    )
    assert indexer.starts() == REBUILT


def test_a_missing_index_file_is_rebuilt(tmp_path: Path) -> None:
    files = index_builds.files(tmp_path)
    root = _billing_project(tmp_path)
    indexer = CountingIndex()
    _ = _rebuilt(files, root, indexer=indexer)
    index_builds.published(files).unlink()
    _ = _rebuilt(files, root, indexer=indexer)
    assert indexer.starts() == REBUILT


def test_a_kept_index_records_the_new_commit(tmp_path: Path) -> None:
    files = index_builds.files(tmp_path)
    root = _billing_project(tmp_path)
    indexer = CountingIndex()
    first = _rebuilt(files, root, indexer=indexer)
    view = index_builds.build(
        files,
        BuildRequest(
            root=root, plan=index_builds.plan("index"), indexer=indexer
        ),
        snapshot=partial(
            index_builds.at_commit, root, "billing.py", commit="def"
        ),
    )
    kept = index_builds.outcome(view)
    assert indexer.starts() == 1
    assert isinstance(first, IndexMeta)
    assert kept == files.built() == amend(first, to(IndexMeta, commit="def"))


def test_a_rebuild_launches_the_rebuild_module_with_its_log(
    tmp_path: Path,
) -> None:
    files = index_builds.files(tmp_path)
    root = index_builds.project(tmp_path)
    marker = tmp_path / "launched"
    launcher = FakeLauncher(
        expected=Detached(
            arguments=FrozenList(
                executable,
                "-m",
                "librarian.shell.interfaces.rebuild",
                str(root),
            ),
            log=files.store.log_path,
        ),
        marker=marker,
    )
    assert amend(files, to(IndexFiles, launch=launcher)).rebuild(root)
    assert marker.exists()

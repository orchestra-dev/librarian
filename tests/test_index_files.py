from contextlib import closing
from dataclasses import replace
from fcntl import LOCK_EX, flock
from functools import partial
from os import utime
from pathlib import Path
from sqlite3 import connect
from sys import executable
from typing import Final, final

import pytest
from std.collections import FrozenList, FrozenOrderedDict
from std.record import record
from std.result import raised
lazy from std.collections import OrderedMapping

from librarian.core.graph import NO_INDEX
from librarian.core.indexers import (
    Build,
    BuildSources,
    FailedBuild,
    IndexPlan,
    InferredTsconfig,
    JavaScript,
    Package,
    PythonEnvironment,
    PythonSearchPath,
    PythonSourcePath,
    detected,
)
from librarian.core.lockfiles import DistributionFile
from librarian.core.scip import (
    NO_CONTENTS,
    Decoded,
    Document,
    IndexMeta,
    document,
)
from librarian.shell.infrastructure.index import (
    CONFIG,
    ENVIRONMENT,
    PACKAGES,
    REBUILD,
    SNAPSHOTS,
    Detached,
    IndexFiles,
    ProcessIndexer,
    PyrightFile,
    SharedInstalls,
)
from tests import index_builds
from tests.calls import CallLog, call
from tests.commands import Command
from tests.index_builds import (
    DISCOUNTED,
    IN_VENV,
    ONE,
    OUTPUT,
    PRICE,
    REBUILT,
    SHOP,
    TWO,
    UI,
    USE,
    VERSION,
    Reply,
    ShopIndex,
)
from tests.indexer import fixture_environment
from tests.scip_fixtures import (
    billing_index,
    doc,
    field_bytes,
    field_int,
    index,
)
from tests.support import BILLING, repo_path, sample


@final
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
        == out / "index.scip.analyses-v4" / "catalog.json"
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
    files = replace(index_builds.files(tmp_path), documents_db=database)
    _ = index_builds.publish(files, ONE)
    log = CallLog()

    def decode(raw: bytes) -> Decoded[Document]:
        log.add("decode", raw)
        return document(raw)

    _ = files.view(decode=decode).contents()
    _ = index_builds.publish(files, ONE + TWO)
    assert (
        files.view(decode=decode).contents()
        == replace(files, documents_db=None).view().contents()
    )
    _ = index_builds.publish(files, TWO)
    _ = files.view(decode=decode).contents()
    _ = index_builds.publish(files, ONE)
    _ = files.view(decode=decode).contents()
    assert log.calls == FrozenList((
        call("decode", field_bytes(1, b"one.py")),
        call("decode", field_bytes(1, b"two.py")),
        call("decode", field_bytes(1, b"one.py")),
    ))


def test_reloading_leaves_an_older_readers_documents_intact(
    tmp_path: Path,
) -> None:
    database = tmp_path / "documents.db"
    files = replace(index_builds.files(tmp_path), documents_db=database)
    _ = index_builds.publish(files, ONE)
    with closing(connect(database, isolation_level=None)) as old:
        _ = old.executescript(
            "CREATE TABLE scip_documents_v1 (digest BLOB PRIMARY KEY, payload BLOB NOT NULL); INSERT INTO scip_documents_v1 VALUES (X'01', X'02');"
        )
        assert (
            files.view().contents()
            == replace(files, documents_db=None).view().contents()
        )
        assert old.execute(
            "SELECT digest, payload FROM scip_documents_v1"
        ).fetchall() == [(b"\x01", b"\x02")]


def test_an_override_view_keeps_the_input_that_identifies_it(
    tmp_path: Path,
) -> None:
    path = tmp_path / "supplied.scip"
    files = replace(index_builds.files(tmp_path), supplied=path)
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
    assert log.calls == FrozenList((
        call("decode", field_bytes(1, b"one.py")),
        call("decode", field_bytes(1, b"two.py")),
    ))
    _ = path.write_bytes(ONE)
    assert files.view().state.stamp == original.state.stamp


def test_a_valid_scip_override_can_use_the_document_cache_filename(
    tmp_path: Path,
) -> None:
    database = tmp_path / "graph.db"
    chosen = database.with_suffix(".scip-documents.db")
    _ = chosen.write_bytes(billing_index())
    files = IndexFiles.beside(database, override=str(chosen), cache=tmp_path)
    assert (
        files.view().contents()
        == replace(files, documents_db=None).view().contents()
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
        replace(files, documents_db=database).view().contents()
        == files.view().contents()
    )


def test_a_held_lock_is_busy(tmp_path: Path) -> None:
    files = index_builds.files(tmp_path)
    assert not files.busy()
    with files.store.lock_path.open("ab") as other:
        flock(other, LOCK_EX)
        assert files.busy()
    assert not files.busy()


def test_a_build_joins_each_command_part_into_the_index(tmp_path: Path) -> None:
    files = index_builds.files(tmp_path)
    root = index_builds.project(tmp_path)
    starter = index_builds.starter(
        tmp_path,
        FrozenOrderedDict((
            (index_builds.process(root, "setup", "--fast"), Reply()),
            (
                index_builds.process(
                    root, "first", "app", OUTPUT, index_builds.part(0)
                ),
                Reply(output=ONE),
            ),
            (
                index_builds.process(
                    root, "second", OUTPUT, index_builds.part(1)
                ),
                Reply(output=TWO),
            ),
        )),
    )
    meta = files.build(
        root,
        plan=index_builds.plan(
            "first {project} --output {output}",
            "second --output {output}",
            setup=("setup --fast",),
        ),
        indexer=index_builds.indexer(tmp_path, starter),
        snapshot=index_builds.no_sources,
    )
    assert meta is not None
    assert files.built() == meta
    assert index_builds.published(files).read_bytes() == ONE + TWO
    assert index_builds.all_started(starter)
    assert sorted(path.name for path in files.store.path.parent.iterdir()) == [
        "index.scip.analyses-v4",
        "index.scip.lock",
    ]
    assert not files.busy()


def test_a_build_links_the_checkout_beside_its_python_environment(
    tmp_path: Path,
) -> None:
    files = index_builds.files(tmp_path)
    root = index_builds.project(tmp_path)
    work = (tmp_path / "work").resolve()
    environment = PythonEnvironment(
        paths=FrozenList((
            PythonSearchPath(f"{root.resolve()}/src"),
            PythonSearchPath("/elsewhere"),
        )),
        packages=FrozenList((
            Package(
                name="dep",
                version="1.0",
                files=FrozenList((DistributionFile("dep.py"),)),
            ),
        )),
    )
    starter = index_builds.starter(
        tmp_path,
        FrozenOrderedDict((
            (
                index_builds.process(root, "environment", output="CAPTURE"),
                Reply(stdout=raised(ENVIRONMENT.render(environment))),
            ),
            (
                index_builds.process(
                    root, "index", str(work), OUTPUT, index_builds.part(0)
                ),
                Reply(output=b"index"),
            ),
        )),
    )
    chosen = IndexPlan(
        project="app",
        setup=FrozenList(),
        commands=FrozenList(("index {workdir} --output {output}",)),
        environment="environment",
        python_roots=FrozenList((repo_path("custom"), repo_path("custom"))),
        python_files=FrozenList((
            PythonSourcePath("src/a.py"),
            PythonSourcePath(".github/tools/bootstrap.py"),
        )),
        tsconfig=None,
    )
    _ = files.build(
        root,
        plan=chosen,
        indexer=index_builds.indexer(tmp_path, starter),
        snapshot=index_builds.no_sources,
    )
    assert index_builds.all_started(starter)
    assert (work / "checkout").resolve() == root.resolve()
    config = (work / "pyrightconfig.json").read_text()
    assert raised(CONFIG.parse(config)) == PyrightFile(
        python_version="3.12",
        include=FrozenList((
            "checkout/src/a.py",
            "checkout/.github/tools/bootstrap.py",
        )),
        exclude=FrozenList(("**/__pycache__", "**/node_modules")),
        extra_paths=FrozenList((
            PythonSearchPath("checkout/custom"),
            PythonSearchPath("checkout"),
            PythonSearchPath("checkout/src"),
        )),
    )
    packages = (work / "environment.json").read_text()
    assert raised(PACKAGES.parse(packages)) == environment.packages


def test_search_path_changes_rebuild_even_without_mounted_dependencies(
    tmp_path: Path,
) -> None:
    files = index_builds.files(tmp_path)
    root = index_builds.project(tmp_path)
    chosen = replace(
        index_builds.plan("index --output {output}"), environment="environment"
    )
    for directory, data in (("first", ONE), ("second", TWO)):
        environment = PythonEnvironment(
            paths=FrozenList((PythonSearchPath(str(root / directory)),)),
            packages=FrozenList(),
        )
        starter = index_builds.starter(
            tmp_path,
            FrozenOrderedDict((
                (
                    index_builds.process(root, "environment", output="CAPTURE"),
                    Reply(stdout=raised(ENVIRONMENT.render(environment))),
                ),
                (
                    index_builds.process(
                        root, "index", OUTPUT, index_builds.part(0)
                    ),
                    Reply(output=data),
                ),
            )),
        )
        _ = files.build(
            root,
            plan=chosen,
            indexer=index_builds.indexer(tmp_path, starter),
            snapshot=index_builds.no_sources,
        )
        assert index_builds.published(files).read_bytes() == data


def test_an_empty_index_plan_records_an_empty_index_without_starting_a_tool(
    tmp_path: Path,
) -> None:
    files = index_builds.files(tmp_path)
    starter = index_builds.starter(tmp_path)
    built = files.build(
        index_builds.project(tmp_path),
        plan=index_builds.plan(setup=("setup",)),
        indexer=index_builds.indexer(tmp_path, starter),
        snapshot=index_builds.no_sources,
    )
    assert built == files.built()
    assert built is not None
    assert not starter.journal.exists()
    assert index_builds.published(files).read_bytes() == b""


def _failing(process: Command) -> str:
    program, *_ = process.arguments
    if target := index_builds.output(process.arguments):
        _ = target.write_bytes(b"incomplete")
    raise ChildProcessError(program)


def _failing_indexer(tmp_path: Path) -> ProcessIndexer:
    return ProcessIndexer(
        installs=SharedInstalls(
            path=tmp_path / "shared", install=index_builds.installed
        ),
        workdir=tmp_path / "work",
        version=VERSION,
        environment=IN_VENV,
        start=_failing,
    )


def test_a_failing_command_records_the_failed_build(tmp_path: Path) -> None:
    files = index_builds.files(tmp_path)
    failed = files.build(
        index_builds.project(tmp_path),
        plan=index_builds.plan("false"),
        indexer=_failing_indexer(tmp_path),
        snapshot=index_builds.no_sources,
    )
    assert failed == FailedBuild(commit="abc", commands=FrozenList(("false",)))
    assert files.last_build() == failed
    assert files.built() is None


def test_an_interrupted_build_discards_parts_and_keeps_the_published_index(
    tmp_path: Path,
) -> None:
    files = index_builds.files(tmp_path)
    _ = index_builds.publish(files, ONE)
    failed = files.build(
        index_builds.project(tmp_path),
        plan=index_builds.plan("index --output {output}"),
        indexer=_failing_indexer(tmp_path),
        snapshot=index_builds.no_sources,
    )
    assert isinstance(failed, FailedBuild)
    assert index_builds.published(files).read_bytes() == ONE
    assert sorted(files.store.path.parent.iterdir()) == sorted((
        files.store.directory,
        files.store.lock_path,
    ))


def test_a_build_after_a_failure_clears_it(tmp_path: Path) -> None:
    files = index_builds.files(tmp_path)
    root = index_builds.project(tmp_path)
    _ = files.build(
        root,
        plan=index_builds.plan("false"),
        indexer=_failing_indexer(tmp_path),
        snapshot=index_builds.no_sources,
    )
    starter = index_builds.starter(
        tmp_path,
        FrozenOrderedDict((
            (
                index_builds.process(
                    root, "index", OUTPUT, index_builds.part(0)
                ),
                (Reply(output=ONE)),
            ),
        )),
    )
    meta = files.build(
        root,
        plan=index_builds.plan("index --output {output}"),
        indexer=index_builds.indexer(tmp_path, starter),
        snapshot=index_builds.no_sources,
    )
    assert files.last_build() == meta == files.built()
    assert files.store.catalog().failed is None


@final
class CountingIndex:
    prepare = staticmethod(fixture_environment)

    def __init__(self) -> None:
        self.log = CallLog()

    def index(
        self,
        _root: Path,
        /,
        *,
        output: Path,
        **_options: object,
    ) -> None:
        self.log.add("index")
        _ = output.write_bytes(billing_index())

    def index_dependency(
        self,
        _root: Path,
        /,
        *,
        output: Path,
        **_options: object,
    ) -> None:
        self.log.add("index_dependency")
        _ = output.write_bytes(b"")

    def starts(self) -> int:
        return len(self.log.calls)


@final
@record
class ReportingIndex:
    prepare = staticmethod(fixture_environment)

    reporting: str
    dependencies: bytes = b""

    def index(
        self,
        _root: Path,
        /,
        *,
        output: Path,
        **_options: object,
    ) -> None:
        error = field_bytes(6, field_int(1, 1))
        encoded_index = index(doc(self.reporting, error), doc("unindexed.py"))
        _ = output.write_bytes(encoded_index)

    def index_dependency(
        self,
        _root: Path,
        /,
        *,
        output: Path,
        **_options: object,
    ) -> None:
        _ = output.write_bytes(self.dependencies)


def test_a_build_records_the_files_its_index_reports_errors_in(
    tmp_path: Path,
) -> None:
    files = index_builds.files(tmp_path)
    root = _billing_project(tmp_path)
    _ = (root / "unindexed.py").write_text("x = 1\n", encoding="utf-8")
    built = files.build(
        root,
        plan=index_builds.plan("index"),
        indexer=ReportingIndex(reporting="billing.py"),
        snapshot=partial(
            index_builds.taken, root, "billing.py", "unindexed.py"
        ),
    )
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
    return files.build(
        root,
        plan=chosen or index_builds.plan("index"),
        indexer=indexer,
        snapshot=partial(index_builds.taken, root, "billing.py"),
    )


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
    built = files.build(
        root,
        plan=index_builds.plan("index"),
        indexer=indexer,
        snapshot=partial(index_builds.taken, changed, "billing.py"),
    )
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
    repeated = FrozenList(
        _rebuilt(files, root, indexer=indexer) for _ in range(3)
    )
    assert indexer.starts() == 1
    assert repeated == FrozenList((first, first, first))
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
    assert restored == files.built() == replace(original, commit="def")
    assert files.view().state.stamp == stamp
    fresh = index_builds.files(root)
    assert (
        index_builds.shop_build(
            root, files=fresh, indexer=ShopIndex(), commit="def"
        )
        == restored
    )
    assert reopened.view().contents() == fresh.view().contents()


@pytest.mark.parametrize("suffix", FrozenList((".scip", ".json")))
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
    other = replace(SHOP, project="other")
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
    assert indexer.log.calls == FrozenList((full, full, full))


def test_interrupted_publication_keeps_the_previous_selection(
    tmp_path: Path,
) -> None:
    root = index_builds.project(tmp_path)
    index_builds.shop(root)
    files = index_builds.files(tmp_path)
    indexer = ShopIndex()
    original = index_builds.shop_build(root, files=files, indexer=indexer)
    other = replace(SHOP, project="other")
    separate = index_builds.files(root)
    _ = index_builds.shop_build(
        root, files=separate, indexer=indexer, chosen=other
    )
    orphan = files.store.directory / index_builds.published(separate).name
    blocked = orphan.with_suffix(".json")
    blocked.mkdir()
    failed = files.build(
        root,
        plan=other,
        indexer=indexer,
        snapshot=partial(
            index_builds.taken, root, "item.py", "use.py", "ui.ts"
        ),
    )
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
    paths = FrozenList(("billing.py", "other.py"))
    for _ in range(REBUILT):
        _ = files.build(
            root,
            plan=detected(paths, project="billing"),
            indexer=indexer,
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
    changed = replace(
        SHOP, tsconfig=InferredTsconfig(allow_js=JavaScript.ALLOWED)
    )
    _ = index_builds.shop_build(
        root, files=files, indexer=indexer, chosen=changed
    )
    full = call("index", SHOP.python_files, SHOP.commands)
    assert indexer.log.calls == FrozenList((full, full))


def _fingerprints(files: IndexFiles) -> OrderedMapping[str, str]:
    analysis = files.store.current()
    assert analysis is not None
    return FrozenOrderedDict(
        (str(ref.path), ref.digest) for ref in analysis.stored.meta.files
    )


def test_snapshot_fingerprints_survive_reopen_and_match_a_fresh_build(
    tmp_path: Path,
) -> None:
    files = index_builds.files(tmp_path)
    root = index_builds.project(tmp_path)
    index_builds.shop(root)
    indexer = ShopIndex()
    _ = index_builds.shop_build(root, files=files, indexer=indexer)
    before = _fingerprints(files)
    snapshots = files.store.directory / SNAPSHOTS
    prior = FrozenOrderedDict(
        (path, path.stat().st_ino) for path in snapshots.iterdir()
    )
    _ = (root / "item.py").write_text(DISCOUNTED)
    _ = index_builds.shop_build(
        root, files=index_builds.files(tmp_path), indexer=indexer
    )
    after = _fingerprints(index_builds.files(tmp_path))
    items_iterdir = FrozenList(snapshots.iterdir())
    assert len(items_iterdir) == len(prior) + 1
    assert all(path.stat().st_ino == inode for path, inode in prior.items())
    assert FrozenList(
        path for path, key in after.items() if key != before.get(path)
    ) == ("item.py",)
    fresh = index_builds.files(root)
    _ = index_builds.shop_build(root, files=fresh, indexer=ShopIndex())
    assert after == _fingerprints(fresh)


UNPACK: Final = (
    "def price(pair: tuple[int, int]) -> int:\n"
    "    cost, _ = pair\n"
    "    return cost\n"
)


@pytest.mark.parametrize(
    ("before", "edited"),
    FrozenList((
        (PRICE, DISCOUNTED),
        (ORDERED, UNORDERED),
        (UNPACK, UNPACK.replace("cost", "amount")),
        (UNPACK, UNPACK.replace(", _", ", remainder")),
        (
            UNPACK,
            UNPACK.replace("cost, _", "price, currency").replace(
                "return cost", "return price"
            ),
        ),
    )),
)
def test_a_typed_return_edit_only_reindexes_its_python_document(
    tmp_path: Path,
    before: str,
    edited: str,
) -> None:
    files = index_builds.files(tmp_path)
    root = index_builds.project(tmp_path)
    index_builds.shop(root)
    _ = (root / "item.py").write_text(before)
    indexer = ShopIndex()
    first = index_builds.shop_build(root, files=files, indexer=indexer)
    _ = (root / "item.py").write_text(edited)
    second = index_builds.shop_build(
        root, files=index_builds.files(tmp_path), indexer=indexer
    )
    assert indexer.log.calls == FrozenList((
        call("index", SHOP.python_files, SHOP.commands),
        call(
            "index",
            FrozenList((PythonSourcePath("item.py"),)),
            SHOP.commands[:1],
        ),
    ))
    assert first.files != second.files
    fresh = index_builds.files(root)
    assert (
        index_builds.shop_build(root, files=fresh, indexer=ShopIndex())
        == second
    )
    assert (
        index_builds.published(files).read_bytes()
        == index_builds.published(fresh).read_bytes()
    )
    assert files.view().contents() == fresh.view().contents()


@pytest.mark.parametrize(
    ("before", "edited"),
    FrozenList((
        (UNPACK, UNPACK.replace("cost, _", "item.cost, _")),
        (UNPACK, UNPACK.replace("cost, _", "cost[0], _")),
        (UNPACK, UNPACK.replace("cost, _", "cost")),
        (UNPACK, UNPACK.replace("cost, _", "cost, tax, _")),
        (UNPACK, UNPACK.replace("cost, _", "cost, __debug__")),
        (UNPACK, UNPACK.replace("cost, _", "cost, cost")),
        (UNPACK, UNPACK.replace("cost, _", "cost, pair")),
        (UNPACK, UNPACK.replace("cost, _", "global cost\n    cost, _")),
        (UNPACK, UNPACK.replace("cost, _", "nonlocal cost\n    cost, _")),
        (UNPACK, UNPACK.replace("pair\n", "read_pair()\n")),
        (UNPACK, UNPACK.replace("pair\n", "fallback\n")),
        (UNPACK, UNPACK.replace(" -> int", "")),
        (UNPACK, UNPACK.replace("return cost", "yield cost")),
        (ORDERED, UNORDERED.replace("range(x)", "range(x + 1)")),
        (ORDERED, UNORDERED.replace("sum(", "max(")),
        (ORDERED, UNORDERED.replace("len(", "(size := len)(")),
        (ORDERED, UNORDERED.replace("len(", "(lambda s: len(s))(")),
        (ORDERED, UNORDERED.replace("return sum", "yield sum")),
    )),
)
def test_a_changed_binding_or_return_contract_requires_a_full_index(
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
        _ = index_builds.shop_build(root, files=files, indexer=indexer)
    full = call("index", SHOP.python_files, SHOP.commands)
    assert indexer.log.calls == FrozenList((full, full))


@pytest.mark.parametrize(
    "source",
    FrozenList((
        DISCOUNTED.replace("-> int", "-> float"),
        DISCOUNTED.replace("return", "yield"),
        DISCOUNTED.replace("return", "global default\n    return"),
        DISCOUNTED.replace(" -> int", ""),
        f"@memoize\n{DISCOUNTED}",
        f"import tax\n{DISCOUNTED}",
        f"{DISCOUNTED}\nTAX = 1\n",
        DISCOUNTED.replace("x - 1", "cost(x)"),
    )),
)
def test_an_edit_that_can_change_resolution_rebuilds_the_whole_plan(
    tmp_path: Path,
    source: str,
) -> None:
    files = index_builds.files(tmp_path)
    root = index_builds.project(tmp_path)
    index_builds.shop(root)
    indexer = ShopIndex()
    _ = index_builds.shop_build(root, files=files, indexer=indexer)
    _ = (root / "item.py").write_text(source)
    _ = index_builds.shop_build(root, files=files, indexer=indexer)
    full = call("index", SHOP.python_files, SHOP.commands)
    assert indexer.log.calls == FrozenList((full, full))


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
        chosen=replace(SHOP, project="store"),
    )
    full = call("index", SHOP.python_files, SHOP.commands)
    assert indexer.log.calls == FrozenList((full, full))


def test_new_resolution_inputs_prevent_reusing_a_typed_body(
    tmp_path: Path,
) -> None:
    root = index_builds.project(tmp_path)
    index_builds.shop(root)
    files = index_builds.files(tmp_path)
    indexer = ShopIndex()
    _ = index_builds.shop_build(root, files=files, indexer=indexer)
    _ = (root / "item.py").write_text(DISCOUNTED)
    settings = b'[project]\nname = "shop"\n'
    _ = (root / "pyproject.toml").write_bytes(settings)
    taken = replace(
        index_builds.taken(root, "item.py", "use.py", "ui.ts"),
        settings=FrozenOrderedDict((("pyproject.toml", settings),)),
    )

    def snapshot() -> BuildSources:
        return taken

    _ = files.build(root, plan=SHOP, indexer=indexer, snapshot=snapshot)
    full = call("index", SHOP.python_files, SHOP.commands)
    assert indexer.log.calls == FrozenList((full, full))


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
    assert indexer.log.calls == FrozenList((full, full))


_DOCUMENT: Final = doc("use.py", field_int(3, 1))


_FIELD: Final = field_bytes(6, field_int(1, 1))


INVALID_OCCURRENCE: Final = doc("item.py", _FIELD)


INVALID_ENCODING: Final = doc("item.py", field_bytes(2, b"\xff"))


@pytest.mark.parametrize(
    "partial_output",
    FrozenList((
        b"\x80",
        index(USE),
        index(doc("item.py"))[:-1],
        index(doc("item.py"), doc("item.py")),
        index(doc("item.py"), doc("extra.py")),
        index(doc("item.py"), _DOCUMENT),
        index(INVALID_OCCURRENCE),
        index(INVALID_ENCODING),
    )),
)
def test_an_unusable_partial_index_falls_back_to_a_full_build(
    tmp_path: Path,
    partial_output: bytes,
) -> None:
    files = index_builds.files(tmp_path)
    root = index_builds.project(tmp_path)
    index_builds.shop(root)
    indexer = ShopIndex(partial_output=partial_output)
    _ = index_builds.shop_build(root, files=files, indexer=indexer)
    _ = (root / "item.py").write_text(DISCOUNTED)
    updated = index_builds.shop_build(root, files=files, indexer=indexer)
    full = call("index", SHOP.python_files, SHOP.commands)
    assert indexer.log.calls == FrozenList((
        full,
        call(
            "index",
            FrozenList((PythonSourcePath("item.py"),)),
            SHOP.commands[:1],
        ),
        full,
    ))
    fresh = index_builds.files(root)
    assert (
        index_builds.shop_build(root, files=fresh, indexer=ShopIndex())
        == updated
    )
    assert (
        index_builds.published(files).read_bytes()
        == index_builds.published(fresh).read_bytes()
    )


def test_a_replaced_index_cannot_supply_documents_for_a_body_edit(
    tmp_path: Path,
) -> None:
    files = index_builds.files(tmp_path)
    root = index_builds.project(tmp_path)
    index_builds.shop(root)
    indexer = ShopIndex()
    _ = index_builds.shop_build(root, files=files, indexer=indexer)
    encoded_index = index(USE, doc("item.py"))
    _ = index_builds.published(files).write_bytes(encoded_index)
    _ = (root / "item.py").write_text(DISCOUNTED)
    _ = index_builds.shop_build(root, files=files, indexer=indexer)
    full = call("index", SHOP.python_files, SHOP.commands)
    assert indexer.log.calls == FrozenList((full, full))
    assert index_builds.published(files).read_bytes().endswith(index(UI))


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
    kept = files.build(
        root,
        plan=index_builds.plan("index"),
        indexer=indexer,
        snapshot=partial(
            index_builds.at_commit, root, "billing.py", commit="def"
        ),
    )
    assert indexer.starts() == 1
    assert isinstance(first, IndexMeta)
    assert kept == files.built() == replace(first, commit="def")


def test_a_rebuild_launches_the_rebuild_module_with_its_log(
    tmp_path: Path,
) -> None:
    files = index_builds.files(tmp_path)
    root = index_builds.project(tmp_path)
    marker = tmp_path / "launched"
    launcher = FakeLauncher(
        expected=Detached(
            arguments=FrozenList((executable, "-m", REBUILD, str(root))),
            log=files.store.log_path,
        ),
        marker=marker,
    )
    assert replace(files, launch=launcher).rebuild(root)
    assert marker.exists()

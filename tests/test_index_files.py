from dataclasses import replace
from fcntl import LOCK_EX, flock
from functools import partial
from os import utime
from pathlib import Path
from shlex import join, split
from sys import executable
from typing import Final, final
lazy from collections.abc import Iterable

import pytest
from std.collections import FrozenList, FrozenOrderedDict
from std.record import record
from std.result import raised
lazy from std.collections import OrderedMapping, OrderedSequence

from librarian.core.digests import content_digest
from librarian.core.graph import NO_INDEX
from librarian.core.indexers import (
    PYTHON_ENVIRONMENT,
    SCIP_PYTHON_PATCH,
    SCIP_PYTHON_TAG,
    Build,
    BuildSources,
    FailedBuild,
    IndexPlan,
    InferredTsconfig,
    JavaScript,
    PythonSearchPath,
    PythonSourcePath,
    TsconfigPresence,
    UvLockPresence,
    detected,
    plan,
)
from librarian.core.keys import Version
from librarian.core.lockfiles import DistributionFile
from librarian.core.scip import (
    NO_CONTENTS,
    Decoded,
    Document,
    IndexerPin,
    IndexInfo,
    IndexManifest,
    IndexMeta,
    document,
    index_meta,
)
from librarian.shell import version
from librarian.shell.index_wire import (
    EncodedMeta,
    decoded_meta,
    dependency_bytes,
)
from librarian.shell.infrastructure.graph import GraphStore
from librarian.shell.infrastructure.index import (
    CONFIG,
    ENVIRONMENT,
    NPM_BIN,
    PACKAGES,
    REBUILD,
    RETAINED,
    SNAPSHOTS,
    TSCONFIG_FILE,
    AnalysisStore,
    DependencyIndexes,
    Detached,
    IndexFiles,
    Package,
    ProcessIndexer,
    PyrightFile,
    PythonEnvironment,
    SharedInstalls,
    TsconfigFile,
    TsconfigOptions,
)
from librarian.shell.infrastructure.shared.database import connect
from librarian.shell.infrastructure.shared.processes import (
    Inherit,
    Process,
    ProcessOutput,
)
from tests.examples import package_files
from tests.fakes import CallLog, call, fixture_environment
from tests.scip_fixtures import (
    CALLER,
    Range,
    billing_index,
    doc,
    field_bytes,
    field_int,
    index,
    occ,
)
from tests.support import BILLING, entry, repo_path, sample
from tools.recordings import recorded

OUTPUT: Final = "--output"
REBUILT: Final = 2
VERSION: Final = Version("1.2.3")
NO_SOURCES: Final = BuildSources(commit="abc", sources=FrozenOrderedDict())
ONE: Final = index(doc("one.py"))
TWO: Final = index(doc("two.py"))
TYPESCRIPT: Final = index(doc("app.ts"))
VENV: Final = "/trees/venv"
IN_VENV: Final = FrozenOrderedDict[str, str]((
    ("UV_PROJECT_ENVIRONMENT", VENV),
    ("UV_LINK_MODE", "copy"),
))
META_SOURCE: Final = b"""\
type Ids = list[int]


class Invoice:
    def total(self, items: Ids) -> int:
        return sum(str(item) for item in items)
"""


def _stored_meta() -> bytes:
    return (Path(__file__).parent / "data/index-meta.json").read_bytes()


def _no_sources() -> BuildSources:
    return NO_SOURCES


@final
@record
class Reply:
    stdout: str = ""
    output: bytes = b""


def _output(arguments: OrderedSequence[str]) -> Path | None:
    if OUTPUT not in arguments:
        return None
    argument, *_ = arguments[arguments.index(OUTPUT) + 1 :]
    return Path(argument)


@final
@record
class FakeStarter:
    replies: FrozenOrderedDict[Process, Reply]
    journal: Path

    def __call__(self, process: Process) -> str:
        arguments = process.arguments
        target = _output(arguments)
        normalized = FrozenList(
            target.name if target is not None and item == str(target) else item
            for item in arguments
        )
        reply = entry(self.replies, replace(process, arguments=normalized))
        with self.journal.open("a", encoding="utf-8") as journal:
            _ = journal.write(join(normalized) + "\n")
        if target is not None:
            _ = target.write_bytes(reply.output)
        return reply.stdout


@final
@record
class FakeLauncher:
    expected: Detached
    marker: Path

    def __call__(self, detached: Detached) -> None:
        assert detached == self.expected
        self.marker.touch()


def _files(tmp_path: Path) -> IndexFiles:
    output = tmp_path / "out"
    output.mkdir(exist_ok=True)
    return IndexFiles(
        store=AnalysisStore(path=output / "index.scip"),
        cache=DependencyIndexes(path=tmp_path / "deps"),
    )


def _starter(
    tmp_path: Path,
    replies: OrderedMapping[Process, Reply] | None = None,
) -> FakeStarter:
    return FakeStarter(
        replies=FrozenOrderedDict.of(
            replies or FrozenOrderedDict[Process, Reply]()
        ),
        journal=tmp_path / "started",
    )


def _all_started(starter: FakeStarter) -> bool:
    journal = starter.journal
    started = journal.read_text(encoding="utf-8") if journal.exists() else ""
    return FrozenList(started.splitlines()) == FrozenList(
        join(process.arguments) for process in starter.replies
    )


def _indexer(
    tmp_path: Path,
    starter: FakeStarter | None = None,
) -> ProcessIndexer:
    return ProcessIndexer(
        installs=SharedInstalls(path=tmp_path / "shared", install=_installed),
        workdir=tmp_path / "work",
        version=VERSION,
        environment=IN_VENV,
        start=starter or _starter(tmp_path),
    )


def _installed(spec: IndexerPin, into: Path) -> None:
    _ = (spec, into)


def _tool(tmp_path: Path, name: str, version: str) -> str:
    return str(tmp_path / "shared" / name / version / NPM_BIN / name)


def _project(tmp_path: Path) -> Path:
    root = tmp_path / "proj"
    root.mkdir()
    return root


def _plan(*commands: str, setup: Iterable[str] = ()) -> IndexPlan:
    return IndexPlan(
        project="app",
        setup=FrozenList(setup),
        commands=FrozenList(commands),
        environment=None,
        tsconfig=None,
    )


def _process(
    root: Path,
    *arguments: str,
    output: ProcessOutput = ProcessOutput.DIAGNOSTIC,
    inherit: Inherit = Inherit.CALLER,
) -> Process:
    return Process(
        arguments=FrozenList(arguments),
        cwd=root,
        environment=IN_VENV,
        output=output,
        inherit=inherit,
    )


def _part(number: int) -> str:
    return f"index.tmp.part{number}"


def test_files_sit_beside_the_database(tmp_path: Path) -> None:
    database = tmp_path / "db" / "graph.db"
    cache = tmp_path / "deps"
    shared = DependencyIndexes(path=cache)
    default = IndexFiles.beside(database, override=None, cache=cache)
    documents = database.with_suffix(".scip-documents.db")
    assert default == IndexFiles(
        store=AnalysisStore(path=tmp_path / "db" / "index.scip"),
        cache=shared,
        documents_db=documents,
    )
    assert IndexFiles.beside(database, override="", cache=cache) == default
    chosen = IndexFiles.beside(
        database, override=str(tmp_path / "x.scip"), cache=cache
    )
    assert chosen == IndexFiles(
        store=AnalysisStore(path=tmp_path / "x.scip"),
        supplied=tmp_path / "x.scip",
        cache=shared,
        documents_db=documents,
    )
    assert ProcessIndexer.beside(
        database, installs=cache, venv=Path(VENV)
    ) == ProcessIndexer(
        installs=SharedInstalls(path=cache),
        workdir=tmp_path / "db" / "scip-python",
        version=version.VERSION,
        environment=IN_VENV,
    )


def test_side_files_are_named_after_the_index(tmp_path: Path) -> None:
    files = _files(tmp_path)
    out = tmp_path / "out"
    assert (
        files.store.catalog_path
        == out / "index.scip.analyses-v4" / "catalog.json"
    )
    assert files.store.lock_path == out / "index.scip.lock"
    assert files.store.log_path == out / "index.scip.log"


def _published(files: IndexFiles) -> Path:
    analysis = files.store.current()
    assert analysis is not None
    return files.store.directory / f"{analysis.entry.generation}.scip"


def _publish(files: IndexFiles, data: bytes) -> IndexManifest:
    meta = index_meta(
        "abc",
        commands=FrozenList(),
        sources=FrozenOrderedDict((
            ("billing.py", BILLING.encode()),
            ("caller.py", CALLER.encode()),
        )),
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


def test_an_index_needs_both_its_data_and_its_meta(tmp_path: Path) -> None:
    files = _files(tmp_path)
    assert (files.view().stamp, files.built()) == (NO_INDEX, None)
    meta = _publish(files, billing_index())
    assert files.view().stamp != NO_INDEX
    assert files.built() == meta
    _published(files).unlink()
    assert (files.view().stamp, files.built()) == (NO_INDEX, None)


def test_reopening_keeps_only_snapshot_references_until_resolution(
    tmp_path: Path,
) -> None:
    files = _files(tmp_path)
    published = _publish(files, billing_index())
    graph = GraphStore.open(tmp_path / "graph.db")
    first = files.view()
    assert graph.load_index(first.stamp, contents=first.load)
    reopened = _files(tmp_path)
    view = reopened.view()
    assert reopened.built() == reopened.last_build() == published
    assert view.stamp == first.stamp
    assert not graph.load_index(view.stamp, contents=view.load)
    assert FrozenList(str(ref.path) for ref in published.files) == (
        "billing.py",
        "caller.py",
    )
    for ref in published.files:
        node = files.store.directory / SNAPSHOTS / ref.digest
        assert content_digest(node.read_bytes()) == ref.digest
    assert view.contents() == first.contents()


def test_a_damaged_snapshot_invalidates_new_reads_and_can_be_repaired(
    tmp_path: Path,
) -> None:
    files = _files(tmp_path)
    manifest = _publish(files, billing_index())
    view = files.view()
    first, second = manifest.files
    directory = files.store.directory / SNAPSHOTS
    path = directory / first.digest
    data = path.read_bytes()
    stamp = path.stat()
    _ = path.write_bytes(data.replace(b"billing", b"missing"))
    utime(path, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
    assert files.built() is None
    assert files.view().stamp == NO_INDEX
    assert view.contents().edges
    _ = path.write_bytes((directory / second.digest).read_bytes())
    assert _files(tmp_path).last_build() is None
    path.unlink()
    assert _files(tmp_path).view().contents() == NO_CONTENTS
    assert _publish(files, billing_index()) == manifest
    assert path.read_bytes() == data
    assert files.view().contents() == view.contents()


def test_repeated_reads_decode_unchanged_metadata_once(tmp_path: Path) -> None:
    files = _files(tmp_path)
    _ = _publish(files, billing_index())
    original = files.built()
    assert original is not None
    assert files.built() is original
    assert _files(tmp_path).built() is not original
    path = _published(files).with_suffix(".json")
    stamp = path.stat()
    replacement = tmp_path / "new-meta"
    _ = replacement.write_bytes(
        path.read_bytes().replace(b"billing", b"missing", 1)
    )
    utime(replacement, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
    _ = replacement.replace(path)
    assert files.built() is None
    assert files.view().stamp == NO_INDEX
    assert files.view().contents() == NO_CONTENTS


def test_a_reader_recovers_after_metadata_damage_or_removal(
    tmp_path: Path,
) -> None:
    files = _files(tmp_path)
    original = _publish(files, billing_index())
    path = _published(files).with_suffix(".json")
    data = path.read_bytes()
    _ = path.write_bytes(b"broken")
    assert files.built() is None
    path.unlink()
    assert files.built() is None
    _ = path.write_bytes(data)
    assert files.built() == original


def test_meta_is_written_in_its_stored_format() -> None:
    meta = index_meta(
        "abc",
        commands=FrozenList(("index",)),
        sources=FrozenOrderedDict((("billing.py", META_SOURCE),)),
        data=billing_index(),
    )
    encoded = EncodedMeta.of(meta)
    assert dependency_bytes(encoded.manifest) == _stored_meta()
    assert decoded_meta(_stored_meta()) == encoded.manifest
    (node,) = encoded.additions
    assert (
        node.data
        == (Path(__file__).parent / "data/index-snapshot.json").read_bytes()
    )


def test_a_dependency_cannot_reuse_a_fingerprint_for_a_different_snapshot() -> (
    None
):
    original = _stored_meta()
    assert decoded_meta(original) is not None
    assert decoded_meta(original.replace(b"billing.py", b"other.py")) is None


def test_a_broken_catalog_counts_as_no_index(tmp_path: Path) -> None:
    files = _files(tmp_path)
    _ = _publish(files, billing_index())
    _ = files.store.catalog_path.write_bytes(
        b'{"commit": "abc", "recent": [1]}'
    )
    assert files.built() is None
    assert files.view().contents() == NO_CONTENTS


def test_contents_decode_the_index_with_its_meta(tmp_path: Path) -> None:
    files = _files(tmp_path)
    assert files.view().contents() == NO_CONTENTS
    meta = _publish(files, billing_index())
    contents = files.view().contents()
    assert EncodedMeta.of(contents.meta).manifest == meta
    assert contents.edges


def test_a_graph_reload_decodes_only_new_documents(tmp_path: Path) -> None:
    database = tmp_path / "documents.db"
    files = replace(_files(tmp_path), documents_db=database)
    _ = _publish(files, ONE)
    log = CallLog()

    def decode(raw: bytes) -> Decoded[Document]:
        log.add("decode", raw)
        return document(raw)

    _ = files.view(decode=decode).contents()
    _ = _publish(files, ONE + TWO)
    assert (
        files.view(decode=decode).contents()
        == replace(files, documents_db=None).view().contents()
    )
    _ = _publish(files, TWO)
    _ = files.view(decode=decode).contents()
    _ = _publish(files, ONE)
    _ = files.view(decode=decode).contents()
    assert log.calls == FrozenList((
        call("decode", field_bytes(1, b"one.py")),
        call("decode", field_bytes(1, b"two.py")),
        call("decode", field_bytes(1, b"one.py")),
    ))


def test_an_edit_skips_cached_payloads_and_keeps_them_for_later_reads(
    tmp_path: Path,
) -> None:
    database = tmp_path / "documents.db"
    files = replace(_files(tmp_path), documents_db=database)
    graph = GraphStore.open(tmp_path / "graph.db")
    _ = _publish(files, ONE + TWO)
    first = files.view()
    assert graph.load_index(first.stamp, contents=first.load)
    skipped = field_bytes(1, b"two.py")
    with connect(database) as cache:
        _ = cache.execute(
            "UPDATE scip_documents_v4 SET payload = ? WHERE digest = ?",
            (b"damaged", bytes.fromhex(content_digest(skipped))),
        )
    log = CallLog()

    def decode(raw: bytes) -> Decoded[Document]:
        log.add("decode", raw)
        return document(raw)

    _ = _publish(files, ONE + TWO + doc("added.py"))
    edited = files.view(decode=decode)
    assert graph.load_index(edited.stamp, contents=edited.load)
    added = call("decode", field_bytes(1, b"added.py"))
    assert log.calls == FrozenList((added,))
    assert (
        edited.contents() == replace(files, documents_db=None).view().contents()
    )
    assert log.calls == FrozenList((added, call("decode", skipped)))


def test_reloading_leaves_an_older_readers_documents_intact(
    tmp_path: Path,
) -> None:
    database = tmp_path / "documents.db"
    files = replace(_files(tmp_path), documents_db=database)
    _ = _publish(files, ONE)
    with connect(database) as old:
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
    files = replace(_files(tmp_path), supplied=path)
    log = CallLog()

    def decode(raw: bytes) -> Decoded[Document]:
        log.add("decode", raw)
        return document(raw)

    _ = path.write_bytes(ONE)
    original = files.view(decode=decode)
    _ = path.write_bytes(TWO)
    changed = files.view(decode=decode)
    assert original.stamp != changed.stamp
    _ = original.contents()
    _ = changed.contents()
    assert log.calls == FrozenList((
        call("decode", field_bytes(1, b"one.py")),
        call("decode", field_bytes(1, b"two.py")),
    ))
    _ = path.write_bytes(ONE)
    assert files.view().stamp == original.stamp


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
    files = _files(tmp_path)
    _ = _publish(files, billing_index())
    database = tmp_path / "damaged.db"
    _ = database.write_bytes(b"invalid SQLite database")
    assert (
        replace(files, documents_db=database).view().contents()
        == files.view().contents()
    )


def test_a_held_lock_is_busy(tmp_path: Path) -> None:
    files = _files(tmp_path)
    assert not files.busy()
    with files.store.lock_path.open("ab") as other:
        flock(other, LOCK_EX)
        assert files.busy()
    assert not files.busy()


def test_a_build_joins_each_command_part_into_the_index(tmp_path: Path) -> None:
    files = _files(tmp_path)
    root = _project(tmp_path)
    starter = _starter(
        tmp_path,
        FrozenOrderedDict((
            (_process(root, "setup", "--fast"), Reply()),
            (
                _process(root, "first", "app", OUTPUT, _part(0)),
                Reply(output=ONE),
            ),
            (
                _process(root, "second", OUTPUT, _part(1)),
                Reply(output=TWO),
            ),
        )),
    )
    meta = files.build(
        root,
        plan=_plan(
            "first {project} --output {output}",
            "second --output {output}",
            setup=("setup --fast",),
        ),
        indexer=_indexer(tmp_path, starter),
        snapshot=_no_sources,
    )
    assert meta is not None
    assert files.built() == meta
    assert _published(files).read_bytes() == ONE + TWO
    assert _all_started(starter)
    assert sorted(path.name for path in files.store.path.parent.iterdir()) == [
        "index.scip.analyses-v4",
        "index.scip.lock",
    ]
    assert not files.busy()


def test_a_build_links_the_checkout_beside_its_python_environment(
    tmp_path: Path,
) -> None:
    files = _files(tmp_path)
    root = _project(tmp_path)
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
    starter = _starter(
        tmp_path,
        FrozenOrderedDict((
            (
                _process(root, "environment", output=ProcessOutput.CAPTURE),
                Reply(stdout=raised(ENVIRONMENT.render(environment))),
            ),
            (
                _process(root, "index", str(work), OUTPUT, _part(0)),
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
        indexer=_indexer(tmp_path, starter),
        snapshot=_no_sources,
    )
    assert _all_started(starter)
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
    files = _files(tmp_path)
    root = _project(tmp_path)
    chosen = replace(
        _plan("index --output {output}"), environment="environment"
    )
    for directory, data in (("first", ONE), ("second", TWO)):
        environment = PythonEnvironment(
            paths=FrozenList((PythonSearchPath(str(root / directory)),)),
            packages=FrozenList(),
        )
        starter = _starter(
            tmp_path,
            FrozenOrderedDict((
                (
                    _process(root, "environment", output=ProcessOutput.CAPTURE),
                    Reply(stdout=raised(ENVIRONMENT.render(environment))),
                ),
                (_process(root, "index", OUTPUT, _part(0)), Reply(output=data)),
            )),
        )
        _ = files.build(
            root,
            plan=chosen,
            indexer=_indexer(tmp_path, starter),
            snapshot=_no_sources,
        )
        assert _published(files).read_bytes() == data


def test_an_empty_index_plan_records_an_empty_index_without_starting_a_tool(
    tmp_path: Path,
) -> None:
    files = _files(tmp_path)
    starter = _starter(tmp_path)
    built = files.build(
        _project(tmp_path),
        plan=_plan(setup=("setup",)),
        indexer=_indexer(tmp_path, starter),
        snapshot=_no_sources,
    )
    assert built == files.built()
    assert built is not None
    assert not starter.journal.exists()
    assert _published(files).read_bytes() == b""


def _failing(process: Process) -> str:
    program, *_ = process.arguments
    if target := _output(process.arguments):
        _ = target.write_bytes(b"incomplete")
    raise ChildProcessError(program)


def _failing_indexer(tmp_path: Path) -> ProcessIndexer:
    return ProcessIndexer(
        installs=SharedInstalls(path=tmp_path / "shared", install=_installed),
        workdir=tmp_path / "work",
        version=VERSION,
        environment=IN_VENV,
        start=_failing,
    )


def test_a_failing_command_records_the_failed_build(tmp_path: Path) -> None:
    files = _files(tmp_path)
    failed = files.build(
        _project(tmp_path),
        plan=_plan("false"),
        indexer=_failing_indexer(tmp_path),
        snapshot=_no_sources,
    )
    assert failed == FailedBuild(commit="abc", commands=FrozenList(("false",)))
    assert files.last_build() == failed
    assert files.built() is None


def test_an_interrupted_build_discards_parts_and_keeps_the_published_index(
    tmp_path: Path,
) -> None:
    files = _files(tmp_path)
    _ = _publish(files, ONE)
    failed = files.build(
        _project(tmp_path),
        plan=_plan("index --output {output}"),
        indexer=_failing_indexer(tmp_path),
        snapshot=_no_sources,
    )
    assert isinstance(failed, FailedBuild)
    assert _published(files).read_bytes() == ONE
    assert sorted(files.store.path.parent.iterdir()) == sorted((
        files.store.directory,
        files.store.lock_path,
    ))


def test_a_build_after_a_failure_clears_it(tmp_path: Path) -> None:
    files = _files(tmp_path)
    root = _project(tmp_path)
    _ = files.build(
        root,
        plan=_plan("false"),
        indexer=_failing_indexer(tmp_path),
        snapshot=_no_sources,
    )
    starter = _starter(
        tmp_path,
        FrozenOrderedDict((
            (
                _process(root, "index", OUTPUT, _part(0)),
                (Reply(output=ONE)),
            ),
        )),
    )
    meta = files.build(
        root,
        plan=_plan("index --output {output}"),
        indexer=_indexer(tmp_path, starter),
        snapshot=_no_sources,
    )
    assert files.last_build() == meta == files.built()
    assert files.store.catalog().failed is None


@final
@record
class EditingIndex:
    prepare = staticmethod(fixture_environment)

    source: Path

    def index(
        self,
        _root: Path,
        /,
        *,
        output: Path,
        **_options: object,
    ) -> None:
        _ = output.write_bytes(billing_index())
        _ = self.source.write_text(f"{BILLING}\nLATE = 1\n", encoding="utf-8")

    def index_dependency(
        self,
        _root: Path,
        /,
        *,
        output: Path,
        **_options: object,
    ) -> None:
        _ = output.write_bytes(self.source.read_bytes())


def _at_commit(root: Path, *paths: str, commit: str) -> BuildSources:
    return replace(_taken(root, *paths), commit=commit)


def _taken(root: Path, *paths: str) -> BuildSources:
    return BuildSources(
        commit="abc",
        sources=FrozenOrderedDict(
            (path, (root / path).read_bytes()) for path in paths
        ),
    )


def test_a_build_records_the_sources_taken_before_it_ran(
    tmp_path: Path,
) -> None:
    files = _files(tmp_path)
    root = _project(tmp_path)
    _ = (root / "billing.py").write_text(BILLING, encoding="utf-8")
    _ = (root / "unindexed.py").write_text("x = 1\n", encoding="utf-8")
    _ = (root / "Cargo.toml").write_bytes(b"[workspace]")
    meta = files.build(
        root,
        plan=_plan("index"),
        indexer=EditingIndex(source=root / "billing.py"),
        snapshot=partial(
            _taken, root, "billing.py", "unindexed.py", "Cargo.toml"
        ),
    )
    assert isinstance(meta, IndexMeta)
    expected = index_meta(
        "abc",
        commands=FrozenList(("index",)),
        data=billing_index(),
        sources=FrozenOrderedDict((
            ("billing.py", BILLING.encode()),
            ("Cargo.toml", b"[workspace]"),
        )),
    )
    assert replace(meta, revision=None) == EncodedMeta.of(expected).manifest
    assert meta == files.built()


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
        _ = output.write_bytes(
            index(doc(self.reporting, error), doc("unindexed.py"))
        )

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
    files = _files(tmp_path)
    root = _billing_project(tmp_path)
    _ = (root / "unindexed.py").write_text("x = 1\n", encoding="utf-8")
    built = files.build(
        root,
        plan=_plan("index"),
        indexer=ReportingIndex(reporting="billing.py"),
        snapshot=partial(_taken, root, "billing.py", "unindexed.py"),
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
        plan=chosen or _plan("index"),
        indexer=indexer,
        snapshot=partial(_taken, root, "billing.py"),
    )


def _billing_project(tmp_path: Path) -> Path:
    root = _project(tmp_path)
    _ = (root / "billing.py").write_text(BILLING, encoding="utf-8")
    return root


def test_the_index_build_rejects_sources_that_changed_after_the_copy(
    tmp_path: Path,
) -> None:
    files = _files(tmp_path)
    root = _billing_project(tmp_path)
    changed = tmp_path / "live"
    changed.mkdir()
    _ = (changed / "billing.py").write_text(f"{BILLING}\nLATE = 1\n")
    indexer = CountingIndex()
    built = files.build(
        root,
        plan=_plan("index"),
        indexer=indexer,
        snapshot=partial(_taken, changed, "billing.py"),
    )
    assert isinstance(built, FailedBuild)
    assert not indexer.starts()
    assert files.built() is None


def test_a_build_with_no_indexed_source_changed_starts_no_indexer(
    tmp_path: Path,
) -> None:
    files = _files(tmp_path)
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
    files = _files(tmp_path)
    root = _billing_project(tmp_path)
    indexer = CountingIndex()
    _ = _rebuilt(files, root, indexer=indexer)
    _ = (root / "billing.py").write_text(f"{BILLING}\nLATE = 1\n")
    _ = _rebuilt(files, root, indexer=indexer)
    assert indexer.starts() == REBUILT


PRICE: Final = "def price(x: int) -> int:\n    return x + 1\n"
DISCOUNTED: Final = PRICE.replace("x + 1", "x - 1")
ORDERED: Final = """def price(x: int) -> int:
    if not x:
        return 0
    lines = range(x)
    return sum(len(f"{line}") for line in sorted(lines))
"""
UNORDERED: Final = ORDERED.replace("sorted(lines)", "lines")
SHOP: Final = detected(
    FrozenList(("item.py", "use.py", "ui.ts")), project="shop"
)
USE: Final = doc("use.py")
UI: Final = doc("ui.ts")


@final
class ShopIndex:
    prepare = staticmethod(fixture_environment)

    def __init__(self, *, partial_output: bytes | None = None) -> None:
        self.log = CallLog()
        self.partial_output = partial_output

    def index(
        self,
        root: Path,
        /,
        *,
        output: Path,
        plan: IndexPlan,
        prepared: PythonEnvironment | None,
    ) -> None:
        _ = prepared
        self.log.add("index", plan.python_files, plan.commands)
        item = (
            doc("item.py", occ("local 0", Range(line=1, start=11, end=12)))
            if (root / "item.py").read_text() == DISCOUNTED
            else doc("item.py")
        )
        if plan.python_files == SHOP.python_files:
            data = index(USE, item) + index(UI)
        elif self.partial_output is not None:
            data = self.partial_output
        else:
            data = index(item, USE)
        _ = output.write_bytes(data)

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


def _shop(root: Path) -> None:
    _ = (root / "item.py").write_text(PRICE)
    _ = (root / "use.py").write_text("from item import price\n")
    _ = (root / "ui.ts").write_text(sample("data/web/export-ui.ts"))


def _shop_build(
    root: Path,
    *,
    files: IndexFiles,
    indexer: ShopIndex,
    chosen: IndexPlan = SHOP,
    commit: str = "abc",
) -> IndexInfo:
    result = files.build(
        root,
        indexer=indexer,
        plan=chosen,
        snapshot=partial(
            _at_commit, root, "item.py", "use.py", "ui.ts", commit=commit
        ),
    )
    assert isinstance(result, IndexMeta)
    return result


def test_a_revert_selects_the_retained_analysis_at_the_new_commit(
    tmp_path: Path,
) -> None:
    root = _project(tmp_path)
    _shop(root)
    files = _files(tmp_path)
    indexer = ShopIndex()
    original = _shop_build(root, files=files, indexer=indexer)
    stamp = files.view().stamp
    _ = (root / "item.py").write_text(DISCOUNTED)
    edited = _shop_build(root, files=files, indexer=indexer)
    assert edited.data != original.data
    assert files.view().stamp != stamp
    _ = (root / "item.py").write_text(PRICE)
    reopened = _files(tmp_path)
    restored = _shop_build(root, files=reopened, indexer=indexer, commit="def")
    assert len(indexer.log.calls) == REBUILT
    assert restored == files.built() == replace(original, commit="def")
    assert files.view().stamp == stamp
    fresh = _files(root)
    assert (
        _shop_build(root, files=fresh, indexer=ShopIndex(), commit="def")
        == restored
    )
    assert reopened.view().contents() == fresh.view().contents()


def test_an_open_view_survives_reselection_and_eviction(tmp_path: Path) -> None:
    root = _project(tmp_path)
    _shop(root)
    files = _files(tmp_path)
    indexer = ShopIndex()
    original = _shop_build(root, files=files, indexer=indexer)
    view = files.view()
    first = _published(files)
    for number in range(RETAINED):
        _ = _shop_build(
            root,
            files=files,
            indexer=indexer,
            chosen=replace(SHOP, project=f"shop-{number}"),
        )
    assert not first.exists()
    assert not first.with_suffix(".json").exists()
    assert len(files.store.catalog().recent) == RETAINED
    assert EncodedMeta.of(view.contents().meta).manifest == original
    assert view.stamp != files.view().stamp
    assert _shop_build(root, files=files, indexer=indexer) == original
    assert len(indexer.log.calls) == RETAINED + REBUILT


@pytest.mark.parametrize("suffix", FrozenList((".scip", ".json")))
def test_a_damaged_retained_analysis_cannot_replace_the_current_one(
    tmp_path: Path,
    suffix: str,
) -> None:
    root = _project(tmp_path)
    _shop(root)
    files = _files(tmp_path)
    indexer = ShopIndex()
    original = _shop_build(root, files=files, indexer=indexer)
    path = _published(files).with_suffix(suffix)
    other = replace(SHOP, project="other")
    changed = _shop_build(root, files=files, indexer=indexer, chosen=other)
    _ = path.write_bytes(b"damaged")
    assert files.built() == changed
    assert _shop_build(root, files=files, indexer=indexer) == original
    assert files.built() == original
    full = call("index", SHOP.python_files, SHOP.commands)
    assert indexer.log.calls == FrozenList((full, full, full))


def test_interrupted_publication_keeps_the_previous_selection(
    tmp_path: Path,
) -> None:
    root = _project(tmp_path)
    _shop(root)
    files = _files(tmp_path)
    indexer = ShopIndex()
    original = _shop_build(root, files=files, indexer=indexer)
    other = replace(SHOP, project="other")
    separate = _files(root)
    _ = _shop_build(root, files=separate, indexer=indexer, chosen=other)
    orphan = files.store.directory / _published(separate).name
    blocked = orphan.with_suffix(".json")
    blocked.mkdir()
    failed = files.build(
        root,
        plan=other,
        indexer=indexer,
        snapshot=partial(_taken, root, "item.py", "use.py", "ui.ts"),
    )
    assert isinstance(failed, FailedBuild)
    assert orphan.exists()
    assert _files(tmp_path).built() == original
    blocked.rmdir()
    assert _shop_build(root, files=files, indexer=indexer) == original
    assert not orphan.exists()
    assert files.last_build() == original


def test_an_unreported_python_source_prevents_an_exact_hit(
    tmp_path: Path,
) -> None:
    root = _billing_project(tmp_path)
    files = _files(tmp_path)
    indexer = CountingIndex()
    _ = (root / "other.py").write_text("import billing\n")
    paths = FrozenList(("billing.py", "other.py"))
    for _ in range(REBUILT):
        _ = files.build(
            root,
            plan=detected(paths, project="billing"),
            indexer=indexer,
            snapshot=partial(_taken, root, *paths),
        )
    assert indexer.starts() == REBUILT


def test_unpinned_commands_cannot_restore_an_older_analysis(
    tmp_path: Path,
) -> None:
    files = _files(tmp_path)
    root = _billing_project(tmp_path)
    indexer = CountingIndex()
    commands = ("index", "index@2", "index")
    for command in commands:
        _ = _rebuilt(files, root, indexer=indexer, chosen=_plan(command))
    assert indexer.starts() == len(commands)


def test_inferred_javascript_support_changes_the_analysis(
    tmp_path: Path,
) -> None:
    root = _project(tmp_path)
    _shop(root)
    files = _files(tmp_path)
    indexer = ShopIndex()
    _ = _shop_build(root, files=files, indexer=indexer)
    changed = replace(
        SHOP, tsconfig=InferredTsconfig(allow_js=JavaScript.ALLOWED)
    )
    _ = _shop_build(root, files=files, indexer=indexer, chosen=changed)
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
    files = _files(tmp_path)
    root = _project(tmp_path)
    _shop(root)
    indexer = ShopIndex()
    _ = _shop_build(root, files=files, indexer=indexer)
    before = _fingerprints(files)
    snapshots = files.store.directory / SNAPSHOTS
    prior = FrozenOrderedDict(
        (path, path.stat().st_ino) for path in snapshots.iterdir()
    )
    _ = (root / "item.py").write_text(DISCOUNTED)
    _ = _shop_build(root, files=_files(tmp_path), indexer=indexer)
    after = _fingerprints(_files(tmp_path))
    assert len(FrozenList(snapshots.iterdir())) == len(prior) + 1
    assert all(path.stat().st_ino == inode for path, inode in prior.items())
    assert FrozenList(
        path for path, key in after.items() if key != before.get(path)
    ) == ("item.py",)
    fresh = _files(root)
    _ = _shop_build(root, files=fresh, indexer=ShopIndex())
    assert after == _fingerprints(fresh)


@pytest.mark.parametrize(
    ("before", "edited"),
    FrozenList(((PRICE, DISCOUNTED), (ORDERED, UNORDERED))),
)
def test_a_typed_return_edit_only_reindexes_its_python_document(
    tmp_path: Path,
    before: str,
    edited: str,
) -> None:
    files = _files(tmp_path)
    root = _project(tmp_path)
    _shop(root)
    _ = (root / "item.py").write_text(before)
    indexer = ShopIndex()
    first = _shop_build(root, files=files, indexer=indexer)
    _ = (root / "item.py").write_text(edited)
    second = _shop_build(root, files=_files(tmp_path), indexer=indexer)
    assert indexer.log.calls == FrozenList((
        call("index", SHOP.python_files, SHOP.commands),
        call(
            "index",
            FrozenList((PythonSourcePath("item.py"),)),
            SHOP.commands[:1],
        ),
    ))
    assert first.files != second.files
    fresh = _files(root)
    assert _shop_build(root, files=fresh, indexer=ShopIndex()) == second
    assert _published(files).read_bytes() == _published(fresh).read_bytes()
    assert files.view().contents() == fresh.view().contents()


@pytest.mark.parametrize(
    "edited",
    FrozenList((
        UNORDERED.replace("range(x)", "range(x + 1)"),
        UNORDERED.replace("sum(", "max("),
        UNORDERED.replace("len(", "(size := len)("),
        UNORDERED.replace("len(", "(lambda s: len(s))("),
        UNORDERED.replace("return sum", "yield sum"),
    )),
)
def test_a_changed_binding_or_return_contract_requires_a_full_index(
    tmp_path: Path,
    edited: str,
) -> None:
    root = _project(tmp_path)
    _shop(root)
    files = _files(tmp_path)
    indexer = ShopIndex()
    for source in (ORDERED, edited):
        _ = (root / "item.py").write_text(source)
        _ = _shop_build(root, files=files, indexer=indexer)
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
    files = _files(tmp_path)
    root = _project(tmp_path)
    _shop(root)
    indexer = ShopIndex()
    _ = _shop_build(root, files=files, indexer=indexer)
    _ = (root / "item.py").write_text(source)
    _ = _shop_build(root, files=files, indexer=indexer)
    full = call("index", SHOP.python_files, SHOP.commands)
    assert indexer.log.calls == FrozenList((full, full))


def test_a_different_project_cannot_reuse_the_same_source_index(
    tmp_path: Path,
) -> None:
    files = _files(tmp_path)
    root = _project(tmp_path)
    _shop(root)
    indexer = ShopIndex()
    _ = _shop_build(root, files=files, indexer=indexer)
    _ = _shop_build(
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
    root = _project(tmp_path)
    _shop(root)
    files = _files(tmp_path)
    indexer = ShopIndex()
    _ = _shop_build(root, files=files, indexer=indexer)
    _ = (root / "item.py").write_text(DISCOUNTED)
    settings = b'[project]\nname = "shop"\n'
    _ = (root / "pyproject.toml").write_bytes(settings)
    taken = replace(
        _taken(root, "item.py", "use.py", "ui.ts"),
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
    root = _project(tmp_path)
    _shop(root)
    files = _files(tmp_path)
    indexer = ShopIndex()
    _ = _shop_build(root, files=files, indexer=indexer)
    _ = (root / "item.py").write_text(DISCOUNTED)
    _ = (root / "ui.ts").write_text(sample("data/web/export-core.ts"))
    _ = _shop_build(root, files=files, indexer=indexer)
    full = call("index", SHOP.python_files, SHOP.commands)
    assert indexer.log.calls == FrozenList((full, full))


@pytest.mark.parametrize(
    "partial_output",
    FrozenList((
        b"\x80",
        index(USE),
        index(doc("item.py"))[:-1],
        index(doc("item.py"), doc("item.py")),
        index(doc("item.py"), doc("extra.py")),
        index(doc("item.py"), doc("use.py", field_int(3, 1))),
        index(doc("item.py", field_bytes(6, field_int(1, 1)))),
        index(doc("item.py", field_bytes(2, b"\xff"))),
    )),
)
def test_an_unusable_partial_index_falls_back_to_a_full_build(
    tmp_path: Path,
    partial_output: bytes,
) -> None:
    files = _files(tmp_path)
    root = _project(tmp_path)
    _shop(root)
    indexer = ShopIndex(partial_output=partial_output)
    _ = _shop_build(root, files=files, indexer=indexer)
    _ = (root / "item.py").write_text(DISCOUNTED)
    updated = _shop_build(root, files=files, indexer=indexer)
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
    fresh = _files(root)
    assert _shop_build(root, files=fresh, indexer=ShopIndex()) == updated
    assert _published(files).read_bytes() == _published(fresh).read_bytes()


def test_a_replaced_index_cannot_supply_documents_for_a_body_edit(
    tmp_path: Path,
) -> None:
    files = _files(tmp_path)
    root = _project(tmp_path)
    _shop(root)
    indexer = ShopIndex()
    _ = _shop_build(root, files=files, indexer=indexer)
    _ = _published(files).write_bytes(index(USE, doc("item.py")))
    _ = (root / "item.py").write_text(DISCOUNTED)
    _ = _shop_build(root, files=files, indexer=indexer)
    full = call("index", SHOP.python_files, SHOP.commands)
    assert indexer.log.calls == FrozenList((full, full))
    assert _published(files).read_bytes().endswith(index(UI))


def test_unedited_sources_cannot_keep_a_replaced_index(tmp_path: Path) -> None:
    files = _files(tmp_path)
    root = _billing_project(tmp_path)
    indexer = CountingIndex()
    original = _rebuilt(files, root, indexer=indexer)
    stamp = files.view().stamp
    path = _published(files)
    stat = path.stat()
    replacement = tmp_path / "other-index"
    _ = replacement.write_bytes(billing_index().replace(b"caller", b"absent"))
    utime(replacement, ns=(stat.st_atime_ns, stat.st_mtime_ns))
    _ = replacement.replace(path)
    assert files.view().stamp != stamp
    assert files.built() is None
    assert files.view().contents() == NO_CONTENTS
    assert _rebuilt(files, root, indexer=indexer) == original
    assert indexer.starts() == REBUILT
    assert _published(files).read_bytes() == billing_index()


def test_touching_a_source_without_changing_it_keeps_the_index(
    tmp_path: Path,
) -> None:
    files = _files(tmp_path)
    root = _billing_project(tmp_path)
    indexer = CountingIndex()
    _ = _rebuilt(files, root, indexer=indexer)
    utime(root / "billing.py", ns=(1, 1))
    _ = _rebuilt(files, root, indexer=indexer)
    assert indexer.starts() == 1


def test_changed_index_commands_rebuild_the_index(tmp_path: Path) -> None:
    files = _files(tmp_path)
    root = _billing_project(tmp_path)
    indexer = CountingIndex()
    _ = _rebuilt(files, root, indexer=indexer)
    _ = _rebuilt(files, root, indexer=indexer, chosen=_plan("index@2"))
    assert indexer.starts() == REBUILT


def test_a_missing_index_file_is_rebuilt(tmp_path: Path) -> None:
    files = _files(tmp_path)
    root = _billing_project(tmp_path)
    indexer = CountingIndex()
    _ = _rebuilt(files, root, indexer=indexer)
    _published(files).unlink()
    _ = _rebuilt(files, root, indexer=indexer)
    assert indexer.starts() == REBUILT


def test_a_kept_index_records_the_new_commit(tmp_path: Path) -> None:
    files = _files(tmp_path)
    root = _billing_project(tmp_path)
    indexer = CountingIndex()
    first = _rebuilt(files, root, indexer=indexer)
    kept = files.build(
        root,
        plan=_plan("index"),
        indexer=indexer,
        snapshot=partial(_at_commit, root, "billing.py", commit="def"),
    )
    assert indexer.starts() == 1
    assert isinstance(first, IndexMeta)
    assert kept == files.built() == replace(first, commit="def")


def _built(
    tmp_path: Path,
    root: Path,
    chosen: IndexPlan,
    starter: FakeStarter,
) -> bytes:
    files = _files(tmp_path)
    _ = files.build(
        root,
        plan=chosen,
        indexer=_indexer(tmp_path, starter),
        snapshot=_no_sources,
    )
    assert _all_started(starter)
    return _published(files).read_bytes()


def test_scip_python_runs_in_the_synced_environment_named_by_the_project(
    tmp_path: Path,
) -> None:
    root = _project(tmp_path)
    work = str((tmp_path / "work").resolve())
    chosen = plan(
        ("pkg/mod.py",),
        project="app",
        has_tsconfig=TsconfigPresence.ABSENT,
        has_uv_lock=UvLockPresence.PRESENT,
    )
    package = recorded(package_files()).index
    uv = ("uv", "run", "--frozen", "--all-packages")
    environment = PythonEnvironment(
        paths=FrozenList((PythonSearchPath(f"{root.resolve()}/src"),)),
        packages=FrozenList(),
    )
    output = raised(ENVIRONMENT.render(environment))
    starter = _starter(
        tmp_path,
        FrozenOrderedDict((
            (
                _process(
                    root,
                    "uv",
                    "sync",
                    "--frozen",
                    "--all-packages",
                    "--all-groups",
                    "--quiet",
                    inherit=Inherit.TOOLCHAIN,
                ),
                Reply(),
            ),
            (
                _process(
                    root,
                    *uv,
                    *split(PYTHON_ENVIRONMENT),
                    output=ProcessOutput.CAPTURE,
                    inherit=Inherit.TOOLCHAIN,
                ),
                Reply(stdout=output),
            ),
            (
                _process(
                    root,
                    *uv,
                    _tool(
                        tmp_path,
                        "scip-python",
                        f"{SCIP_PYTHON_TAG}-{SCIP_PYTHON_PATCH}",
                    ),
                    "index",
                    "--cwd",
                    work,
                    "--target-only",
                    f"{work}/checkout",
                    "--project-name",
                    "app",
                    "--project-version",
                    "1.2.3",
                    OUTPUT,
                    _part(0),
                    "--quiet",
                    "--environment",
                    f"{work}/environment.json",
                    inherit=Inherit.TOOLCHAIN,
                ),
                Reply(output=package),
            ),
        )),
    )
    assert _built(tmp_path, root, chosen, starter) == package


def test_scip_typescript_reads_an_inferred_tsconfig_from_the_workdir(
    tmp_path: Path,
) -> None:
    root = _project(tmp_path)
    work = (tmp_path / "work").resolve()
    chosen = plan(
        ("web/app.ts",),
        project="app",
        has_tsconfig=TsconfigPresence.ABSENT,
        has_uv_lock=UvLockPresence.ABSENT,
    )
    starter = _starter(
        tmp_path,
        FrozenOrderedDict((
            (
                _process(
                    root,
                    _tool(tmp_path, "scip-typescript", "0.6.2"),
                    "index",
                    OUTPUT,
                    _part(0),
                    f"{work}/tsconfig.json",
                ),
                Reply(output=TYPESCRIPT),
            ),
        )),
    )
    assert _built(tmp_path, root, chosen, starter) == TYPESCRIPT
    config = (work / "tsconfig.json").read_text()
    assert raised(TSCONFIG_FILE.parse(config)) == TsconfigFile(
        compiler_options=TsconfigOptions(
            allow_js=False,
            type_roots=FrozenList((f"{root.resolve()}/node_modules/@types",)),
        ),
        include=FrozenList((f"{root.resolve()}/**/*",)),
    )
    assert not (root / "tsconfig.json").exists()


@pytest.mark.parametrize(
    "version",
    FrozenList(("1.100.0 (0ef1bc3 2026-11-09)", "1.100.0 (unrecognized)")),
)
def test_rust_analyzer_indexes_only_with_the_pinned_release(
    tmp_path: Path,
    version: str,
) -> None:
    root = _project(tmp_path)
    rust = index(doc("src/lib.rs"))
    chosen = plan(
        ("Cargo.toml",),
        project="app",
        has_tsconfig=TsconfigPresence.ABSENT,
        has_uv_lock=UvLockPresence.ABSENT,
    )
    starter = _starter(
        tmp_path,
        FrozenOrderedDict((
            (
                _process(
                    root,
                    "rustup",
                    "toolchain",
                    "install",
                    "1.100.0",
                    "--profile",
                    "minimal",
                    "--component",
                    "rust-analyzer",
                    "--component",
                    "rust-src",
                    "--no-self-update",
                ),
                Reply(),
            ),
            (
                _process(
                    root,
                    "rustup",
                    "run",
                    "1.100.0",
                    "rust-analyzer",
                    "--version",
                    output=ProcessOutput.CAPTURE,
                ),
                Reply(stdout=f"rust-analyzer {version}\n"),
            ),
            (
                _process(
                    root,
                    "rustup",
                    "run",
                    "1.100.0",
                    "rust-analyzer",
                    "scip",
                    ".",
                    OUTPUT,
                    _part(0),
                ),
                Reply(output=rust),
            ),
        )),
    )
    if version == "1.100.0 (0ef1bc3 2026-11-09)":
        assert _built(tmp_path, root, chosen, starter) == rust
        return
    files = _files(tmp_path)
    assert isinstance(
        files.build(
            root,
            plan=chosen,
            indexer=_indexer(tmp_path, starter),
            snapshot=_no_sources,
        ),
        FailedBuild,
    )
    assert files.built() is None


def test_a_rebuild_launches_the_rebuild_module_with_its_log(
    tmp_path: Path,
) -> None:
    files = _files(tmp_path)
    root = _project(tmp_path)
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

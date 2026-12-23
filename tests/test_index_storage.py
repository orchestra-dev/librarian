from contextlib import closing
from dataclasses import replace
from functools import partial
from pathlib import Path
from shlex import split
from sqlite3 import connect
from typing import Final, final

import pytest
from std.collections import FrozenList, FrozenOrderedDict
from std.record import record
from std.result import raised

from librarian.core.digests import content_digest
from librarian.core.indexers import (
    PYTHON_ENVIRONMENT,
    SCIP_PYTHON_PATCH,
    SCIP_PYTHON_TAG,
    FailedBuild,
    IndexPlan,
    PythonEnvironment,
    PythonSearchPath,
    TsconfigPresence,
    UvLockPresence,
    plan,
)
from librarian.core.scip import (
    NO_CONTENTS,
    Decoded,
    Document,
    IndexMeta,
    document,
    index_meta,
)
from librarian.shell import version
from librarian.shell.index_wire import EncodedMeta
from librarian.shell.infrastructure.graph import GraphStore
from librarian.shell.infrastructure.index import (
    ENVIRONMENT,
    NPM_BIN,
    RETAINED,
    SNAPSHOTS,
    TSCONFIG_FILE,
    AnalysisStore,
    DependencyIndexes,
    IndexFiles,
    ProcessIndexer,
    SharedInstalls,
    TsconfigFile,
    TsconfigOptions,
)
from tests import index_builds
from tests.calls import CallLog, call
from tests.examples import package_files
from tests.index_builds import (
    IN_VENV,
    ONE,
    OUTPUT,
    REBUILT,
    SHOP,
    TWO,
    VENV,
    FakeStarter,
    Reply,
    ShopIndex,
)
from tests.indexer import fixture_environment
from tests.scip_fixtures import billing_index, doc, field_bytes, index
from tests.support import BILLING
from tools.recordings import recorded

TYPESCRIPT: Final = index(doc("app.ts"))


def _tool(tmp_path: Path, name: str, version: str) -> str:
    return str(tmp_path / "shared" / name / version / NPM_BIN / name)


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


def test_reopening_keeps_only_snapshot_references_until_resolution(
    tmp_path: Path,
) -> None:
    files = index_builds.files(tmp_path)
    published = index_builds.publish(files, billing_index())
    graph = GraphStore.open(tmp_path / "graph.db")
    first = files.view()
    assert graph.load_index(first.state.stamp, contents=first.load)
    reopened = index_builds.files(tmp_path)
    view = reopened.view()
    assert reopened.built() == reopened.last_build() == published
    assert view.state.stamp == first.state.stamp
    assert not graph.load_index(view.state.stamp, contents=view.load)
    assert FrozenList(str(ref.path) for ref in published.files) == (
        "billing.py",
        "caller.py",
    )
    for ref in published.files:
        node = files.store.directory / SNAPSHOTS / ref.digest
        assert content_digest(node.read_bytes()) == ref.digest
    assert view.contents() == first.contents()


def test_contents_decode_the_index_with_its_meta(tmp_path: Path) -> None:
    files = index_builds.files(tmp_path)
    assert files.view().contents() == NO_CONTENTS
    meta = index_builds.publish(files, billing_index())
    contents = files.view().contents()
    assert EncodedMeta.of(contents.meta).manifest == meta
    assert contents.edges


def test_an_edit_skips_cached_payloads_and_keeps_them_for_later_reads(
    tmp_path: Path,
) -> None:
    database = tmp_path / "documents.db"
    files = replace(index_builds.files(tmp_path), documents_db=database)
    graph = GraphStore.open(tmp_path / "graph.db")
    _ = index_builds.publish(files, ONE + TWO)
    first = files.view()
    assert graph.load_index(first.state.stamp, contents=first.load)
    skipped = field_bytes(1, b"two.py")
    with closing(connect(database, isolation_level=None)) as cache:
        _ = cache.execute(
            "UPDATE scip_documents_v4 SET payload = ? WHERE digest = ?",
            (b"damaged", bytes.fromhex(content_digest(skipped))),
        )
    log = CallLog()

    def decode(raw: bytes) -> Decoded[Document]:
        log.add("decode", raw)
        return document(raw)

    _ = index_builds.publish(files, ONE + TWO + doc("added.py"))
    edited = files.view(decode=decode)
    assert graph.load_index(edited.state.stamp, contents=edited.load)
    added = call("decode", field_bytes(1, b"added.py"))
    assert log.calls == FrozenList((added,))
    assert (
        edited.contents() == replace(files, documents_db=None).view().contents()
    )
    assert log.calls == FrozenList((added, call("decode", skipped)))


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


def test_a_build_records_the_sources_taken_before_it_ran(
    tmp_path: Path,
) -> None:
    files = index_builds.files(tmp_path)
    root = index_builds.project(tmp_path)
    _ = (root / "billing.py").write_text(BILLING, encoding="utf-8")
    _ = (root / "unindexed.py").write_text("x = 1\n", encoding="utf-8")
    _ = (root / "Cargo.toml").write_bytes(b"[workspace]")
    meta = files.build(
        root,
        plan=index_builds.plan("index"),
        indexer=EditingIndex(source=root / "billing.py"),
        snapshot=partial(
            index_builds.taken, root, "billing.py", "unindexed.py", "Cargo.toml"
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


def test_an_open_view_survives_reselection_and_eviction(tmp_path: Path) -> None:
    root = index_builds.project(tmp_path)
    index_builds.shop(root)
    files = index_builds.files(tmp_path)
    indexer = ShopIndex()
    original = index_builds.shop_build(root, files=files, indexer=indexer)
    view = files.view()
    first = index_builds.published(files)
    for number in range(RETAINED):
        _ = index_builds.shop_build(
            root,
            files=files,
            indexer=indexer,
            chosen=replace(SHOP, project=f"shop-{number}"),
        )
    assert not first.exists()
    assert not first.with_suffix(".json").exists()
    assert len(files.store.catalog().recent) == RETAINED
    assert EncodedMeta.of(view.contents().meta).manifest == original
    assert view.state.stamp != files.view().state.stamp
    assert (
        index_builds.shop_build(root, files=files, indexer=indexer) == original
    )
    assert len(indexer.log.calls) == RETAINED + REBUILT


def _built(
    tmp_path: Path,
    root: Path,
    chosen: IndexPlan,
    starter: FakeStarter,
) -> bytes:
    files = index_builds.files(tmp_path)
    _ = files.build(
        root,
        plan=chosen,
        indexer=index_builds.indexer(tmp_path, starter),
        snapshot=index_builds.no_sources,
    )
    assert index_builds.all_started(starter)
    return index_builds.published(files).read_bytes()


def test_scip_python_runs_in_the_synced_environment_named_by_the_project(
    tmp_path: Path,
) -> None:
    root = index_builds.project(tmp_path)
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
    starter = index_builds.starter(
        tmp_path,
        FrozenOrderedDict((
            (
                index_builds.process(
                    root,
                    "uv",
                    "sync",
                    "--frozen",
                    "--all-packages",
                    "--all-groups",
                    "--quiet",
                    inherit="TOOLCHAIN",
                ),
                Reply(),
            ),
            (
                index_builds.process(
                    root,
                    *uv,
                    *split(PYTHON_ENVIRONMENT),
                    output="CAPTURE",
                    inherit="TOOLCHAIN",
                ),
                Reply(stdout=output),
            ),
            (
                index_builds.process(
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
                    index_builds.part(0),
                    "--quiet",
                    "--environment",
                    f"{work}/environment.json",
                    inherit="TOOLCHAIN",
                ),
                Reply(output=package),
            ),
        )),
    )
    assert _built(tmp_path, root, chosen, starter) == package


def test_scip_typescript_reads_an_inferred_tsconfig_from_the_workdir(
    tmp_path: Path,
) -> None:
    root = index_builds.project(tmp_path)
    work = (tmp_path / "work").resolve()
    chosen = plan(
        ("web/app.ts",),
        project="app",
        has_tsconfig=TsconfigPresence.ABSENT,
        has_uv_lock=UvLockPresence.ABSENT,
    )
    starter = index_builds.starter(
        tmp_path,
        FrozenOrderedDict((
            (
                index_builds.process(
                    root,
                    _tool(tmp_path, "scip-typescript", "0.6.2"),
                    "index",
                    OUTPUT,
                    index_builds.part(0),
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
    root = index_builds.project(tmp_path)
    rust = index(doc("src/lib.rs"))
    chosen = plan(
        ("Cargo.toml",),
        project="app",
        has_tsconfig=TsconfigPresence.ABSENT,
        has_uv_lock=UvLockPresence.ABSENT,
    )
    starter = index_builds.starter(
        tmp_path,
        FrozenOrderedDict((
            (
                index_builds.process(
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
                index_builds.process(
                    root,
                    "rustup",
                    "run",
                    "1.100.0",
                    "rust-analyzer",
                    "--version",
                    output="CAPTURE",
                ),
                Reply(stdout=f"rust-analyzer {version}\n"),
            ),
            (
                index_builds.process(
                    root,
                    "rustup",
                    "run",
                    "1.100.0",
                    "rust-analyzer",
                    "scip",
                    ".",
                    OUTPUT,
                    index_builds.part(0),
                ),
                Reply(output=rust),
            ),
        )),
    )
    if version == "1.100.0 (0ef1bc3 2026-11-09)":
        assert _built(tmp_path, root, chosen, starter) == rust
        return
    files = index_builds.files(tmp_path)
    build = files.build(
        root,
        plan=chosen,
        indexer=index_builds.indexer(tmp_path, starter),
        snapshot=index_builds.no_sources,
    )
    assert isinstance(
        build,
        FailedBuild,
    )
    assert files.built() is None

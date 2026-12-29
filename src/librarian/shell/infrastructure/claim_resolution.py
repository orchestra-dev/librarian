from compression.zstd import ZstdError, ZstdFile
from dataclasses import replace
from io import BytesIO
from stat import S_ISREG
from typing import Final, final
lazy from collections.abc import Iterable, Iterator
lazy from pathlib import Path

from std.codec import Json, Utf8
from std.collections import FrozenList, FrozenOrderedDict
from std.files import file_stat, write
from std.record import record, stateful
from std.result import Err, FailureError, Ok, catching, raised
lazy from std.collections import OrderedMapping

from librarian.core.digests import Digest
from librarian.core.scip import IndexManifest, IndexMeta, IndexRevision
from librarian.shell.file_reads import view_contents
from librarian.shell.graph_nodes import index_for
from librarian.shell.history_objects import (
    HistoryError,
    Object,
    Roots,
    StaleRootError,
    Update,
)
from librarian.shell.index_inputs import IndexDocuments
from librarian.shell.index_wire import ENVELOPE
from librarian.shell.runtime import run
from librarian.shell.syntax import implementation_digest
lazy from librarian.shell.graph_nodes import Resolved
lazy from librarian.shell.history_objects import Store
lazy from librarian.shell.index_inputs import IndexInput


@final
@record
class _Inputs:
    location: str
    implementation: Digest
    parser: Digest
    files: IndexManifest
    sources: FrozenOrderedDict[str, Digest]
    settings: FrozenOrderedDict[str, Digest]
    documents: FrozenList[tuple[str, Digest]]


@final
@record
class _Directory:
    identity: Digest
    roots: Roots
    sizes: FrozenOrderedDict[Digest, int]

    @staticmethod
    def read(line: bytes) -> _Directory:
        header = raised(Utf8.parse(line))
        envelope = raised(ENVELOPE.parse(header))
        checked = envelope.checked()
        text = raised(Utf8.parse(checked))
        return raised(_DIRECTORY.parse(text))

    def objects(self, stream: ZstdFile) -> Iterator[Object]:
        for digest, size in self.sizes.items():
            if size <= 0:
                raise HistoryError(reason="Invalid resolution object size")
            yield Object(id=digest, data=stream.read(size))
        if stream.read(1):
            raise HistoryError(reason="Unexpected resolution data")


_INPUTS: Final = Json(_Inputs, preserve_type=False)
_DIRECTORY: Final = Json(_Directory, preserve_type=False)
_INDEX_AND_ANALYSIS: Final = 2
_MODULES: Final = FrozenList((
    __name__,
    "librarian.shell.history_objects",
    "librarian.shell.infrastructure.graph",
))


@final
@record
class _Archive:
    path: Path
    identity: Digest

    @property
    def previous(self) -> str:
        return f"resolution/{self.identity}"

    @catching(
        OSError,
        EOFError,
        ZstdError,
        ValueError,
        FailureError,
        StaleRootError,
        OverflowError,
    )
    def restore(self, store: Store) -> str | None:
        info = raised(self.path >> file_stat(follow_symlinks=False) > run)
        if not S_ISREG(info.st_mode) or info.st_nlink != 1:
            return None
        raw = raised(view_contents(self.path) > run)
        if raw is None:
            return None
        with ZstdFile(BytesIO(raw)) as stream:
            directory = _Directory.read(stream.readline())
            if (
                directory.identity != self.identity
                or len(directory.roots) != _INDEX_AND_ANALYSIS
            ):
                return None
            updates = (
                Update(
                    name=prefix + self.previous, expected=None, target=digest
                )
                for prefix, digest in directory.roots.items()
            )
            store.publish(updates, objects=directory.objects(stream))
            return self.previous

    @catching(OSError, ZstdError, ValueError, FailureError, OverflowError)
    def save(
        self,
        roots: Roots,
        *,
        objects: OrderedMapping[Digest, Object],
    ) -> None:
        match self.path >> file_stat(follow_symlinks=False) > run:
            case Ok(info) if S_ISREG(info.st_mode) and info.st_nlink == 1:
                pass
            case Err(FileNotFoundError()):
                pass
            case _:
                return
        sizes = FrozenOrderedDict(
            (key, len(node.data)) for key, node in objects.items()
        )
        directory = _Directory(identity=self.identity, roots=roots, sizes=sizes)
        encoded = Object.encoded(directory, codec=_DIRECTORY)
        header = raised(ENVELOPE.render(encoded))
        buffer = BytesIO()
        with ZstdFile(buffer, "wb", level=1) as stream:
            _ = stream.write((header + "\n").encode())
            for node in objects.values():
                _ = stream.write(node.data)
        _ = buffer.getvalue() >> write(bytes, mode="replace") >> self.path > run


@final
@stateful
class _Recording:
    store: Store
    archive: _Archive
    stamp: str

    def roots(self) -> Roots:
        return self.store.roots()

    def target(self, name: str) -> Digest | None:
        return self.store.target(name)

    def read(self, key: Digest) -> bytes:
        return self.store.read(key)

    def publish(
        self,
        updates: Iterable[Update],
        *,
        objects: Iterable[Object],
    ) -> None:
        batch = FrozenList(updates)
        nodes = FrozenList(objects)
        self.store.publish(batch, objects=nodes)
        roots = FrozenOrderedDict(
            (item.name.removesuffix(self.stamp), item.target)
            for item in batch
            if item.expected is None and item.name.endswith(f"/{self.stamp}")
        )
        if len(roots) != _INDEX_AND_ANALYSIS or len(roots) != len(batch):
            return
        saved = FrozenOrderedDict((node.id, node) for node in nodes)
        _ = self.archive.save(roots, objects=saved)


@final
@record
class ClaimResolution:
    path: Path
    parser: Digest

    @catching(FailureError)
    def _archive(self, source: IndexInput) -> _Archive | None:
        match source:
            case IndexDocuments(
                meta=IndexMeta(revision=IndexRevision() as revision) as meta
            ):
                pass
            case _:
                return None
        implementation = implementation_digest(_MODULES)
        if (
            implementation is None
            or revision.context.parser != self.parser
            or meta.syntax_errors
            or not source.versions
        ):
            return None
        inputs = _Inputs(
            location=str(self.path),
            implementation=implementation,
            parser=self.parser,
            files=replace(meta, revision=None, data=None),
            sources=revision.sources,
            settings=revision.settings,
            documents=FrozenList(
                (item.prefix, item.node.id) for item in source.versions
            ),
        )
        identity = Object.encoded(inputs, codec=_INPUTS).id
        return _Archive(path=self.path, identity=identity)

    def _history(
        self,
        store: Store,
        *,
        stamp: str,
        source: IndexInput,
    ) -> tuple[Store, str | None]:
        match self._archive(source):
            case Ok(_Archive() as archive):
                pass
            case _:
                return store, None
        match archive.restore(store):
            case Ok(str() as restored):
                return store, restored
            case _:
                return _Recording(
                    store=store, stamp=stamp, archive=archive
                ), None

    def resolve(
        self,
        store: Store,
        *,
        stamp: str,
        source: IndexInput,
    ) -> Resolved:
        def contents() -> IndexInput:
            return source

        history, previous = self._history(store, stamp=stamp, source=source)
        return index_for(history, stamp, contents=contents, previous=previous)

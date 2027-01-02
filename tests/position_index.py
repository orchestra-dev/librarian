from typing import Final
lazy from pathlib import Path

from std.collections import FrozenOrderedDict
from std.result import raised
from std.runtime import run

from librarian.core.indexers import BuildSources, IndexPlan
from librarian.shell.infrastructure.index.store import BuildRequest, IndexFiles
from tests import index_builds
from tests.indexer import RecordedIndex
from tests.scip_fixtures import index
from tests.test_scip_edges import DEFINITION, document, occurrence

PROBE: Final = "test_probe.py"


EXPECTED: Final = "scip-python python probe 1 test_probe/expected."


TEST: Final = "scip-python python probe 1 test_probe/test_value()."


def column_index(column: int, encoding: bytes = b"") -> bytes:
    source_document = document(
        PROBE,
        occurrence(EXPECTED, 0, column, column + 8, DEFINITION),
        occurrence(TEST, 2, 4, 14, DEFINITION),
        occurrence(EXPECTED, 3, 11, 19),
        infos=encoding,
    )
    return index(source_document)


def probe(prefix: str, value: int) -> str:
    return f'prefix = "{prefix}"; expected = {value}\n\ndef test_value():\n    assert expected == 7\n'


def build(
    root: Path,
    source: bytes,
    *,
    plan: IndexPlan,
    data: bytes,
) -> IndexFiles:
    root.mkdir(exist_ok=True)
    _ = (root / PROBE).write_bytes(source)

    def taken() -> BuildSources:
        return BuildSources(
            commit=None, sources=FrozenOrderedDict((PROBE, source))
        )

    files = raised(
        IndexFiles.beside(root / "graph.db", override=None, cache=root) > run
    )
    _ = index_builds.build(
        files,
        BuildRequest(root=root, plan=plan, indexer=RecordedIndex(data=data)),
        snapshot=taken,
    )
    return files

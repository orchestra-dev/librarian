from typing import Final

from std.collections import FrozenList, FrozenOrderedDict, FrozenOrderedSet
lazy from std.collections import OrderedSequence

from librarian.core.digests import content_digest
from librarian.core.incremental import IndexPublication
from librarian.core.scip import (
    IndexContext,
    IndexMeta,
    IndexOutput,
    IndexRevision,
    Snapshot,
)
from tests.scip_fixtures import doc, index

GENERATION: Final = content_digest(b"one analysis")
PYTHON: Final = index(doc("pkg/app.py"))
SCRIPT: Final = index(doc("app.ts"))
RUST: Final = index(doc("main.rs"))


def product_of(
    commands: OrderedSequence[str],
    *,
    python: bytes = PYTHON,
) -> IndexPublication:
    parts = (python, SCRIPT, RUST)
    revision = IndexRevision(
        context=IndexContext(
            digest=GENERATION,
            parser=content_digest(b"parser"),
            scripts=FrozenList(),
            isolated=FrozenOrderedSet(),
        ),
        sources=FrozenOrderedDict(),
        settings=FrozenOrderedDict(),
        python=FrozenOrderedDict(),
        outputs=FrozenList.of(
            IndexOutput(size=len(data), complete=None) for data in parts
        ),
    )
    meta = IndexMeta[Snapshot](
        commit="first",
        files=FrozenList(),
        commands=FrozenList.of(commands),
        revision=revision,
    )
    return IndexPublication(
        data=b"".join(parts),
        meta=meta,
        decoded=FrozenList(),
        working=FrozenOrderedDict(),
    )

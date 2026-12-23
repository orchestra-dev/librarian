from pathlib import Path
from typing import Final

from std.collections import FrozenList, FrozenOrderedDict

from librarian.core.scip import index_meta
from librarian.shell.index_wire import (
    EncodedMeta,
    decoded_meta,
    dependency_bytes,
)
from tests.scip_fixtures import billing_index

META_SOURCE: Final = b"""\
type Ids = list[int]


class Invoice:
    def total(self, items: Ids) -> int:
        return sum(str(item) for item in items)
"""


def _stored_meta() -> bytes:
    return (Path(__file__).parent / "data/index-meta.json").read_bytes()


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

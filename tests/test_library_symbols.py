from typing import Final

from std.collections import FrozenList, FrozenOrderedSet
from std.result import raised

from librarian.core.scip import decode_index
from tests.examples import library_files
from tools.recordings import recorded

LIBRARY: Final = "scip-python python python-stdlib 3.12 _ast"


def test_each_library_class_keeps_its_own_name_and_package() -> None:
    index = recorded(library_files()).index
    documents = raised(decode_index(index))
    classes = FrozenOrderedSet.of(
        occurrence.symbol
        for document in documents
        for occurrence in document.occurrences
        if "_ast" in occurrence.symbol and occurrence.symbol.endswith("#")
    )
    assert FrozenList.of(sorted(classes)) == FrozenList(
        f"{LIBRARY}/alias#", f"{LIBRARY}/arg#", f"{LIBRARY}/arguments#"
    )

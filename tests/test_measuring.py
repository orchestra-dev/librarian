from std.collections import FrozenOrderedDict

from librarian.core.measures import BUILT_IN, LINES, TOKENS
from librarian.shell.measuring import source_counts


def test_sources_are_counted_per_symbol_and_other_files_skipped() -> None:
    sources = FrozenOrderedDict.of({
        "a.py": b"X = 1\n",
        "notes.md": b"# words\n",
        "b//c.py": b"Y = 2\n",
        "lib.rs": b"fn f() {}\n",
    })
    counted = source_counts(sources, measures=BUILT_IN)
    assert FrozenOrderedDict.of_pairs(counted) == FrozenOrderedDict.of({
        "a.py::X": FrozenOrderedDict.of({
            TOKENS: 3,
            LINES: 1,
            "statements": 1,
            "literals": 1,
        }),
        "lib.rs::f": FrozenOrderedDict.of({TOKENS: 6, LINES: 1}),
    })

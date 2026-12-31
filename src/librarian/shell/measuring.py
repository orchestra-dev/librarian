lazy from collections.abc import Iterator

from std.collections import FrozenOrderedDict
lazy from std.collections import OrderedMapping

from librarian.core.languages import parser_for
from librarian.core.measures import measured
from librarian.core.symbols import parsed_source
from librarian.core.tree import InvalidPath, parse_path
lazy from librarian.core.measures import Counts, Measures


def _file_counts(
    name: str,
    *,
    source: bytes,
    measures: Measures,
) -> Iterator[tuple[str, Counts]]:
    match parse_path(name):
        case InvalidPath():
            return
        case path:
            parsed = parsed_source(path, source=source, parsers=parser_for)
    if parsed is None:
        return
    counted = measured(
        parsed.root, spec=parsed.spec, owners=parsed.owners, measures=measures
    )
    yield from ((str(symbol), counts) for symbol, counts in counted.items())


def source_counts(
    sources: OrderedMapping[str, bytes],
    *,
    measures: Measures,
) -> FrozenOrderedDict[str, Counts]:
    return FrozenOrderedDict(
        pair
        for name, source in sources.items()
        for pair in _file_counts(name, source=source, measures=measures)
    )

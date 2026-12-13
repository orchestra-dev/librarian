from pathlib import Path
from sys import argv, stdout
lazy from collections.abc import Sequence

from std.collections import FrozenList

from librarian.core.recordings import file_name
from librarian.shell.interfaces.library import Keys


def backfilled(keys: Keys) -> int:
    notes = keys.librarian.notes
    missing = FrozenList(
        found
        for path in keys.session.digests
        if (found := keys.recording(path)) is not None
        and notes.cases(file_name(found)) is None
    )
    notes.put(missing)
    return len(missing)


def main(arguments: Sequence[str]) -> int:
    match Keys.at(Path(next(iter(arguments), "."))):
        case Keys() as keys:
            _ = stdout.write(
                f"noted the cases of {backfilled(keys)} test files\n"
            )
            return 0
        case failed:
            _ = stdout.write(
                f"librarian could not open the repository: {failed}\n"
            )
            return 1


if __name__ == "__main__":
    raise SystemExit(main(argv[1:]))

import os
import sys
from pathlib import Path
from typing import Final, Protocol
lazy from collections.abc import Mapping, Sequence

from librarian.shell.application import Librarian
lazy from librarian.core.indexers import IndexPlan

OK: Final = 0
USAGE: Final = (
    "usage: python -m librarian.shell.interfaces.rebuild <repository>"
)
NOT_A_REPOSITORY: Final = "librarian: not inside a git repository"


class Application(Protocol):
    def build_index(self) -> IndexPlan: ...


class Opener(Protocol):
    def __call__(
        self, start: Path, *, environment: Mapping[str, str]
    ) -> Application | None: ...


def _rebuild(
    root: Path, *, environment: Mapping[str, str], open_application: Opener
) -> int:
    match open_application(root, environment=environment):
        case None:
            raise SystemExit(NOT_A_REPOSITORY)
        case librarian:
            _ = librarian.build_index()
            return OK


def main(
    arguments: Sequence[str],
    *,
    environment: Mapping[str, str] = os.environ,
    open_application: Opener = Librarian.at,
) -> int:
    match arguments:
        case [_, root]:
            return _rebuild(
                Path(root),
                environment=environment,
                open_application=open_application,
            )
        case _:
            raise SystemExit(USAGE)


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))

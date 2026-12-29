import os
import sys
from pathlib import Path
from typing import Final, Protocol
lazy from collections.abc import Iterable

from std.collections import FrozenList

from librarian.core.indexers import IndexPlan
from librarian.core.resync import IndexPolicy
from librarian.shell.application import Discovery, Librarian
lazy from librarian.shell.application import IndexResult
lazy from librarian.shell.process_environment import EnvironmentVariables

OK: Final = 0
USAGE: Final = (
    "usage: python -m librarian.shell.interfaces.rebuild <repository>"
)
NOT_A_REPOSITORY: Final = "librarian: not inside a git repository"


class Application(Protocol):
    def build_index(self, *, policy: IndexPolicy) -> IndexResult: ...


class Opener(Protocol):
    def __call__(
        self,
        start: Path,
        *,
        environment: EnvironmentVariables,
    ) -> Application | None: ...


def _at_root(
    start: Path,
    *,
    environment: EnvironmentVariables,
) -> Application | None:
    return Librarian.at(
        start, environment=environment, discovery=Discovery.ROOT
    )


def _rebuild(
    root: Path,
    *,
    environment: EnvironmentVariables,
    open_application: Opener,
) -> int:
    match open_application(root, environment=environment):
        case None:
            raise SystemExit(NOT_A_REPOSITORY)
        case librarian:
            match librarian.build_index(policy=IndexPolicy.CLAIM):
                case IndexPlan():
                    return OK
                case failure:
                    message = f"librarian: {failure}"
                    raise SystemExit(message)


def main(
    arguments: Iterable[str] | None = None,
    *,
    environment: EnvironmentVariables = os.environ,
    open_application: Opener = _at_root,
) -> int:
    match FrozenList(arguments if arguments is not None else sys.argv):
        case [_, root]:
            return _rebuild(
                Path(root),
                environment=environment,
                open_application=open_application,
            )
        case _:
            raise SystemExit(USAGE)

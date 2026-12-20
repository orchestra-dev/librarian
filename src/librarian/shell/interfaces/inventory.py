from importlib.metadata import version
from os import environ
from sys import stderr
from typing import Final, final

import pytest
from std.collections import FrozenList, OrderedSequence
from std.record import stateful

from librarian.core.inventory import (
    DEFAULT_INVENTORY,
    STALE_SNAPSHOT,
    CollectedCase,
    CollectionResult,
    PytestInvocation,
    RunnerInventory,
)
from librarian.core.symbols import QualName, SymbolId, parse_qualname
from librarian.core.tree import RepoPath, parse_path
from librarian.shell.application import (
    Librarian,
    collection_snapshot,
    record_collection,
)
from librarian.shell.interfaces.recording import test_qualname
lazy from librarian.core.digests import Digest

COLLECT_ONLY: Final = "collectonly"
NAME_OPTION: Final = "--librarian-inventory"


INVALID_NAME: Final = f"{NAME_OPTION} expects an identifier"
NOT_COLLECTING: Final = "Librarian inventory requires --collect-only"


@final
@stateful
class Started:
    librarian: Librarian
    snapshot: Digest | None
    arguments: FrozenList[str]


STARTED: Final = pytest.StashKey[Started]()


def pytest_addoption(parser: pytest.Parser) -> None:
    parser.addoption(
        NAME_OPTION,
        default=DEFAULT_INVENTORY,
        help="name for the Librarian pytest collection",
    )


@pytest.hookimpl(tryfirst=True)
def pytest_load_initial_conftests(
    early_config: pytest.Config, args: OrderedSequence[str]
) -> None:
    if not (
        librarian := Librarian.at(early_config.rootpath, environment=environ)
    ):
        return
    started = Started(
        librarian=librarian,
        snapshot=collection_snapshot(librarian.checkout),
        arguments=FrozenList(args),
    )
    _ = early_config.stash.setdefault(STARTED, started)


def _name(config: pytest.Config) -> str | None:
    name: object = config.getoption(NAME_OPTION)
    return name if isinstance(name, str) and name.isidentifier() else None


@pytest.hookimpl(tryfirst=True)
def pytest_cmdline_main(config: pytest.Config) -> int | None:
    collecting: object = config.getoption(COLLECT_ONLY)
    if collecting and _name(config):
        return None
    message = INVALID_NAME if collecting else NOT_COLLECTING
    _ = stderr.write(f"librarian: {message}\n")
    return pytest.ExitCode.USAGE_ERROR


def _symbol(item: pytest.Item, *, librarian: Librarian) -> SymbolId | None:
    match item:
        case pytest.Function() if name := librarian.checkout.relative(
            item.path
        ):
            return _test_id(name, test=test_qualname(item))
        case _:
            return None


def _test_id(name: str, *, test: str) -> SymbolId | None:
    match parse_path(name), parse_qualname(test):
        case RepoPath() as path, QualName() as qualname:
            return SymbolId(path=path, qualname=qualname)
        case _:
            return None


def pytest_sessionfinish(session: pytest.Session, exitstatus: int) -> None:
    config = session.config
    if not (started := config.stash.get(STARTED, None)):
        return
    if not (name := _name(config)):
        return
    status = (
        CollectionResult.COMPLETE
        if exitstatus
        in {pytest.ExitCode.OK, pytest.ExitCode.NO_TESTS_COLLECTED}
        else CollectionResult.PARTIAL
    )
    inventory = RunnerInventory(
        snapshot=started.snapshot or STALE_SNAPSHOT,
        invocation=PytestInvocation(
            directory=str(config.invocation_params.dir),
            arguments=started.arguments,
            targets=FrozenList(config.args),
            version=version("pytest"),
        ),
        status=status,
        cases=FrozenList(
            CollectedCase(
                node=item.nodeid,
                test=_symbol(item, librarian=started.librarian),
            )
            for item in session.items
        ),
    )
    record_collection(started.librarian, inventory, name=name)

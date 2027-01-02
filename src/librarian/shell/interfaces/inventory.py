from importlib.metadata import version
from os import environ
from pathlib import Path
from sys import stderr
from typing import Final, final
lazy from collections.abc import Iterator

import pytest
from std.codec import validated
from std.collections import FrozenList
from std.record import stateful
from std.result import raised

from librarian.core.inventory import (
    DEFAULT_INVENTORY,
    STALE_SNAPSHOT,
    CollectedCase,
    CollectionResult,
    PytestInvocation,
    RunnerInventory,
)
from librarian.shell.application import (
    Librarian,
    collection_snapshot,
    record_collection,
)
from librarian.shell.interfaces.recording import collected_symbol
from librarian.shell.manifests import IGNORE, IGNORE_GLOB
lazy from librarian.core.digests import Digest

type Exclusions = FrozenList[str]

COLLECT_ONLY: Final = "collectonly"
NAME_OPTION: Final = "--librarian-inventory"


INVALID_NAME: Final = f"{NAME_OPTION} expects an identifier"
NOT_COLLECTING: Final = "Librarian inventory requires --collect-only"


@final
@stateful
class Started:
    librarian: Librarian
    snapshot: Digest | None


STARTED: Final = pytest.StashKey[Started]()


def pytest_addoption(parser: pytest.Parser) -> None:
    parser.addoption(
        NAME_OPTION,
        default=DEFAULT_INVENTORY,
        help="name for the Librarian pytest collection",
    )


@pytest.hookimpl(tryfirst=True)
def pytest_load_initial_conftests(early_config: pytest.Config) -> None:
    if not (
        librarian := Librarian.at(early_config.rootpath, environment=environ)
    ):
        return
    started = Started(
        librarian=librarian,
        snapshot=collection_snapshot(librarian.checkout),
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


def _path(text: str, *, directory: Path) -> str:
    path = Path(text)
    if path.is_absolute():
        return (
            path.relative_to(directory).as_posix()
            if path.is_relative_to(directory)
            else "[external]"
        )
    return text


def _excluded(config: pytest.Config, *, flag: str) -> Iterator[str]:
    paths: object = config.getoption(flag)
    for path in raised(validated(paths or (), Exclusions)):
        yield f"{flag}={_path(path, directory=config.invocation_params.dir)}"


def _invocation(
    config: pytest.Config,
    *,
    librarian: Librarian,
    name: str,
) -> PytestInvocation:
    directory = config.invocation_params.dir
    targets = FrozenList.of(
        _path(target, directory=directory) for target in config.args
    )
    filters = FrozenList.of(
        flag for flag in ("-k", "-m") if config.getoption(flag)
    )
    return PytestInvocation(
        directory=librarian.checkout.relative(directory) or "[external]",
        arguments=FrozenList(
            "--collect-only",
            f"{NAME_OPTION}={name}",
            *_excluded(config, flag=IGNORE),
            *_excluded(config, flag=IGNORE_GLOB),
            *(f"{flag} [filtered]" for flag in filters),
            *targets,
        ),
        targets=targets,
        version=version("pytest"),
    )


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
        invocation=_invocation(config, librarian=started.librarian, name=name),
        status=status,
        cases=FrozenList.of(
            CollectedCase(
                node=item.nodeid,
                test=collected_symbol(
                    item, root=started.librarian.checkout.root
                ),
            )
            for item in session.items
        ),
    )
    record_collection(started.librarian, inventory, name=name)

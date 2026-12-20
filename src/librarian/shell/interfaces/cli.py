import os
import sys
from argparse import ArgumentParser
from enum import Enum
from functools import partial
from pathlib import Path
from time import time
from typing import Final, Literal, Protocol, final
lazy from collections.abc import Iterable
lazy from typing import IO

from std.collections import FrozenList
from std.record import record, stateful
from std.result import Err, catching

from librarian.core.agents import AGENT_ENV, SESSION_ENV, Session, committer
from librarian.core.inventory import DEFAULT_INVENTORY
from librarian.core.writes import report
from librarian.shell.application import (
    Librarian,
    Notification,
    callers_at,
    committed_by,
    publish_notes,
    sync_notes,
    worktrees,
)
lazy from librarian.core.agents import Committer, Identity
lazy from librarian.core.codemap import NoMergeBase, summary
lazy from librarian.core.observations import Refused
lazy from librarian.shell.interfaces import hook, mcp
lazy from librarian.shell.interfaces.map.render import page
lazy from librarian.shell.outcome_request import (
    MainPublication,
    Migration,
    PromotedPublication,
    Publication,
    PullPublication,
)
lazy from librarian.shell.process_environment import (
    EnvironmentVariables,
    ProcessEnvironment,
)

NO_AGENT: Final = "error: pass --agent, set LIBRARIAN_AGENT or commit from a Claude Code session"
OK: Final = 0
REFUSED: Final = 1
DAY_SECONDS: Final = 86_400


class Opener(Protocol):
    def __call__(
        self, start: Path, *, environment: EnvironmentVariables
    ) -> mcp.Application | None: ...


def _committer(value: str | None, *, fallback: Identity | None) -> Identity:
    found = committer(named=value, session=None) or fallback
    if found is None:
        raise SystemExit(NO_AGENT)
    return found


def _fallback(environment: EnvironmentVariables) -> Committer | None:
    return committer(
        named=environment.get(AGENT_ENV), session=environment.get(SESSION_ENV)
    )


@final
@stateful
class Invocation:
    librarian: mcp.Application
    fallback: Identity | None


@final
@record
class HookCommand:
    repo: str


@final
@record
class FallbackAgent:
    pass


@final
@record
class GateCommand:
    repo: str
    agent: str | FallbackAgent = FallbackAgent()
    notify: Notification

    def run(self, invocation: Invocation) -> int:
        decision = invocation.librarian.gate(
            _committer(
                self.agent if isinstance(self.agent, str) else None,
                fallback=invocation.fallback,
            ),
            notify=self.notify,
        )
        _ = sys.stderr.write(report(decision))
        return OK if decision.allowed else REFUSED


@final
@record
class McpCommand:
    repo: str

    def run(
        self, *, environment: EnvironmentVariables, open_application: Opener
    ) -> int:
        mcp.build_server(
            callers_at(environment),
            fallback=_fallback(environment),
            start=Path(self.repo).absolute(),
            worktree=worktrees(
                partial(open_application, environment=environment),
                environment=environment,
            ),
        ).run()
        return OK


class MapIndex(Enum):
    SAVED = "saved"
    BUILD = "build"


class MapOutput(Enum):
    HTML = "html"
    MARKDOWN = "markdown"


@final
@record
class DefaultBase:
    pass


@final
@record
class MapCommand:
    repo: str
    base: str | DefaultBase = DefaultBase()
    output: MapOutput
    inventory: str = DEFAULT_INVENTORY
    index: MapIndex = MapIndex.SAVED

    def run(self, invocation: Invocation) -> int:
        if self.index is MapIndex.BUILD:
            _ = invocation.librarian.build_index()
        match invocation.librarian.codemap(
            self.base if isinstance(self.base, str) else None,
            inventory=self.inventory,
        ):
            case NoMergeBase() as unrelated:
                _ = sys.stderr.write(f"librarian: {unrelated}\n")
                return REFUSED
            case codemap:
                _ = sys.stdout.write(
                    summary(codemap)
                    if self.output is MapOutput.MARKDOWN
                    else page(codemap)
                )
                return OK


NOT_A_REPOSITORY: Final = "librarian: not inside a git repository"


@final
@record
class NotesSyncCommand:
    repo: str
    remote: str
    keep_days: int | None = None

    def run(self, *, environment: ProcessEnvironment) -> int:
        if self.keep_days is not None and self.keep_days < 1:
            _ = sys.stderr.write("librarian: --keep-days must be positive\n")
            return REFUSED
        before = (
            int(time()) - self.keep_days * DAY_SECONDS
            if self.keep_days is not None
            else None
        )
        match sync_notes(
            Path(self.repo),
            remote=self.remote,
            environment=environment,
            prune_before=before,
        ):
            case None:
                raise SystemExit(NOT_A_REPOSITORY)
            case Refused(kind=kind, reason=reason):
                failed = f"{kind.name} notes did not sync with {self.remote}"
                _ = sys.stderr.write(f"librarian: {failed}: {reason}\n")
                return REFUSED
            case synced:
                names = ", ".join(kind.name for kind in synced.kinds)
                _ = sys.stdout.write(f"librarian: synced {names} notes\n")
                return OK


@catching(OSError, ValueError, KeyError)
def _publish(
    start: Path,
    *,
    operation: Publication | int,
    environment: ProcessEnvironment,
) -> bool:
    return publish_notes(start, operation=operation, environment=environment)


@final
@record
class OutcomeCommand:
    repo: str
    operation: Publication | int

    def run(self, *, environment: ProcessEnvironment) -> int:
        published = _publish(
            Path(self.repo), operation=self.operation, environment=environment
        )
        if isinstance(published, Err):
            _ = sys.stderr.write(f"librarian: {published.error}\n")
            return REFUSED
        if published.value:
            return OK
        _ = sys.stderr.write(
            "librarian: outcome publication refused; check the current revision and PR state\n"
        )
        return REFUSED


@final
@record
class InvalidPublicationCommand:
    reason: str


type Command = (
    HookCommand
    | GateCommand
    | McpCommand
    | MapCommand
    | NotesSyncCommand
    | OutcomeCommand
    | InvalidPublicationCommand
)


@final
class Arguments:
    command: Literal["hook", "gate", "mcp", "map", "notes"] = "mcp"
    repo: str = "."
    agent: str | None = None
    no_notify: bool = False
    base: str | None = None
    summary: bool = False
    build_index: bool = False
    inventory: str = DEFAULT_INVENTORY
    remote: str = "origin"
    keep_days: int | None = None
    action: str = "sync"
    plan: str = ""
    merge_plan: str | None = None
    pr: int | None = None
    promote: int | None = None
    number: int = 0
    migrate: bool = False
    retire_legacy: bool = False

    def parsed(self) -> Command:
        match self.command:
            case "hook":
                return HookCommand(repo=self.repo)
            case "gate":
                return GateCommand(
                    repo=self.repo,
                    agent=self.agent
                    if self.agent is not None
                    else FallbackAgent(),
                    notify=Notification.SKIP
                    if self.no_notify
                    else Notification.SEND,
                )
            case "mcp":
                return McpCommand(repo=self.repo)
            case "notes":
                return self.notes()
            case _:
                return MapCommand(
                    repo=self.repo,
                    inventory=self.inventory,
                    index=MapIndex.BUILD
                    if self.build_index
                    else MapIndex.SAVED,
                    base=self.base if self.base is not None else DefaultBase(),
                    output=MapOutput.MARKDOWN
                    if self.summary
                    else MapOutput.HTML,
                )

    def notes(
        self,
    ) -> OutcomeCommand | NotesSyncCommand | InvalidPublicationCommand:
        match self.action:
            case "publish":
                return self.publication()
            case "retire":
                return OutcomeCommand(repo=self.repo, operation=self.number)
            case _:
                return NotesSyncCommand(
                    repo=self.repo, remote=self.remote, keep_days=self.keep_days
                )

    def publication(self) -> OutcomeCommand | InvalidPublicationCommand:
        if self.retire_legacy and not self.migrate:
            return InvalidPublicationCommand(
                reason="--retire-legacy requires --migrate"
            )
        if self.migrate and (self.promote is not None or self.pr is not None):
            return InvalidPublicationCommand(
                reason="migration requires the main scope"
            )
        if (self.promote is None) != (self.merge_plan is None):
            return InvalidPublicationCommand(
                reason="--promote requires the complete plan for the actual merge commit"
            )
        return OutcomeCommand(
            repo=self.repo, operation=self.target(Path(self.plan))
        )

    def target(self, path: Path) -> Publication:
        if self.pr is not None:
            return PullPublication(path=path, number=self.pr)
        if self.promote is not None and self.merge_plan is not None:
            return PromotedPublication(
                path=path, number=self.promote, merge_plan=Path(self.merge_plan)
            )
        if self.migrate:
            return MainPublication(
                path=path,
                migration=Migration.RETIRE_LEGACY
                if self.retire_legacy
                else Migration.RETAIN_LEGACY,
            )
        return MainPublication(path=path)


def build_parser() -> ArgumentParser:
    parser = ArgumentParser(
        prog="librarian",
        description="Explore the codebase graph behind check reuse and agent holds.",
    )
    _ = parser.add_argument(
        "--repo", default=".", help="path inside the repository (default: cwd)"
    )
    sub = parser.add_subparsers(dest="command", required=True)

    _ = sub.add_parser("mcp", help="run the MCP server over stdio")

    _ = sub.add_parser(
        "hook", help="Claude Code PreToolUse hook (reads JSON on stdin)"
    )

    found = sub.add_parser("gate", help="pre-commit check of staged changes")
    _ = found.add_argument("--agent")
    _ = found.add_argument("--no-notify", action="store_true")

    drawn = sub.add_parser(
        "map", help="write an HTML map of symbol dependencies to stdout"
    )
    _ = drawn.add_argument(
        "--base",
        help="show committed changes since the merge base with this revision",
    )
    _ = drawn.add_argument(
        "--summary",
        action="store_true",
        help="write a Markdown summary instead of the HTML",
    )
    _ = drawn.add_argument(
        "--build-index",
        action="store_true",
        help="refresh the index before mapping a trusted checkout (may run project code)",
    )
    _ = drawn.add_argument(
        "--inventory",
        default=DEFAULT_INVENTORY,
        help="saved pytest collection to show (default: default)",
    )
    notes = sub.add_parser("notes", help="share observed metadata in git notes")
    _notes_parser(notes)
    return parser


def _notes_parser(notes: ArgumentParser) -> None:
    actions = notes.add_subparsers(dest="action", required=True)
    synced = actions.add_parser(
        "sync", help="fetch, merge and push every kind of note"
    )
    _ = synced.add_argument(
        "remote", nargs="?", default="origin", help="default: origin"
    )
    prune = actions.add_parser(
        "prune-runs",
        help="sync runs and drop old records absent from all live branches and recent commits",
    )
    _ = prune.add_argument("remote", nargs="?", default="origin")
    _ = prune.add_argument("--keep-days", type=int, required=True)
    publish = actions.add_parser(
        "publish", help="publish outcomes for a complete revision plan"
    )
    _ = publish.add_argument("plan")
    scope = publish.add_mutually_exclusive_group()
    _ = scope.add_argument("--pr", type=int)
    _ = scope.add_argument("--promote", type=int)
    _ = publish.add_argument("--merge-plan")
    _ = publish.add_argument("--migrate", action="store_true")
    _ = publish.add_argument("--retire-legacy", action="store_true")
    retire = actions.add_parser(
        "retire", help="retire a closed unmerged PR's outcomes"
    )
    _ = retire.add_argument("number", type=int)


def parse(argv: Iterable[str] | None) -> Command:
    return (
        build_parser()
        .parse_args(
            FrozenList(argv) if argv is not None else None,
            namespace=Arguments(),
        )
        .parsed()
    )


def main(
    argv: Iterable[str] | None = None,
    *,
    environment: ProcessEnvironment = os.environ,
    open_application: Opener = Librarian.at,
    stdin: IO[str] = sys.stdin,
) -> int:
    match parse(argv):
        case InvalidPublicationCommand(reason=reason):
            _ = sys.stderr.write(f"librarian: {reason}\n")
            return REFUSED
        case HookCommand():
            return hook.run(stdin=stdin, env=environment)
        case NotesSyncCommand() | OutcomeCommand() as notes:
            return notes.run(environment=environment)
        case McpCommand() as served:
            return served.run(
                environment=environment, open_application=open_application
            )
        case command:
            return _in_repository(
                command,
                environment=environment,
                open_application=open_application,
            )


def _in_repository(
    command: GateCommand | MapCommand,
    *,
    environment: EnvironmentVariables,
    open_application: Opener,
) -> int:
    match open_application(Path(command.repo), environment=environment):
        case None:
            raise SystemExit(NOT_A_REPOSITORY)
        case librarian:
            return command.run(
                Invocation(
                    librarian=librarian,
                    fallback=_committing(command, environment=environment),
                )
            )


def _committing(
    command: GateCommand | MapCommand, *, environment: EnvironmentVariables
) -> Identity | None:
    match command, _fallback(environment):
        case GateCommand(repo=repo), Session() as session:
            return committed_by(
                session,
                callers=callers_at(environment),
                start=Path(repo),
                environment=environment,
            )
        case _, found:
            return found

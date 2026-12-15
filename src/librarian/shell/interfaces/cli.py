import os
import sys
from argparse import ArgumentParser
from functools import partial
from pathlib import Path
from typing import Final, Literal, Protocol, final
lazy from collections.abc import Mapping, Sequence
lazy from typing import IO

from std.record import record

from librarian.core.agents import AGENT_ENV, SESSION_ENV, Session, committer
from librarian.core.codemap import NoMergeBase, page, summary
from librarian.core.observations import Refused
from librarian.core.writes import report
from librarian.shell.application import (
    Librarian,
    callers_at,
    committed_by,
    publish_notes,
    sync_notes,
    worktrees,
)
from librarian.shell.interfaces import hook, mcp
from librarian.shell.outcome_request import Publication
lazy from librarian.core.agents import Committer, Identity

NO_AGENT: Final = "error: pass --agent, set LIBRARIAN_AGENT or commit from a Claude Code session"
OK: Final = 0
REFUSED: Final = 1


class Opener(Protocol):
    def __call__(
        self, start: Path, *, environment: Mapping[str, str]
    ) -> mcp.Application | None: ...


def _committer(value: str | None, *, fallback: Identity | None) -> Identity:
    found = committer(named=value, session=None) or fallback
    if found is None:
        raise SystemExit(NO_AGENT)
    return found


def _fallback(environment: Mapping[str, str]) -> Committer | None:
    return committer(
        named=environment.get(AGENT_ENV), session=environment.get(SESSION_ENV)
    )


@final
@record
class Invocation:
    librarian: mcp.Application
    fallback: Identity | None


@final
@record
class HookCommand:
    repo: str


@final
@record
class GateCommand:
    repo: str
    agent: str | None
    no_notify: bool

    def run(self, invocation: Invocation) -> int:
        decision = invocation.librarian.gate(
            _committer(self.agent, fallback=invocation.fallback),
            notify=not self.no_notify,
        )
        _ = sys.stderr.write(report(decision))
        return OK if decision.allowed else REFUSED


@final
@record
class McpCommand:
    repo: str

    def run(
        self, *, environment: Mapping[str, str], open_application: Opener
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


@final
@record
class MapCommand:
    repo: str
    base: str | None
    summary: bool

    def run(self, invocation: Invocation) -> int:
        match invocation.librarian.codemap(self.base):
            case NoMergeBase() as unrelated:
                _ = sys.stderr.write(f"librarian: {unrelated}\n")
                return REFUSED
            case codemap:
                _ = sys.stdout.write(
                    summary(codemap) if self.summary else page(codemap)
                )
                return OK


NOT_A_REPOSITORY: Final = "librarian: not inside a git repository"


@final
@record
class NotesSyncCommand:
    repo: str
    remote: str

    def run(self, *, environment: Mapping[str, str]) -> int:
        match sync_notes(
            Path(self.repo), remote=self.remote, environment=environment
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


@final
@record
class OutcomeCommand:
    repo: str
    operation: Publication | int

    def run(self, *, environment: Mapping[str, str]) -> int:
        try:
            done = publish_notes(
                Path(self.repo),
                operation=self.operation,
                environment=environment,
            )
        except (OSError, ValueError, KeyError) as failed:
            _ = sys.stderr.write(f"librarian: {failed}\n")
            return REFUSED
        if not done:
            _ = sys.stderr.write(
                "librarian: outcome publication refused; check the current revision and PR state\n"
            )
            return REFUSED
        return OK


type Command = (
    HookCommand
    | GateCommand
    | McpCommand
    | MapCommand
    | NotesSyncCommand
    | OutcomeCommand
)


@final
class Arguments:
    command: Literal["hook", "gate", "mcp", "map", "notes"] = "mcp"
    repo: str = "."
    agent: str | None = None
    no_notify: bool = False
    base: str | None = None
    summary: bool = False
    remote: str = "origin"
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
                    repo=self.repo, agent=self.agent, no_notify=self.no_notify
                )
            case "mcp":
                return McpCommand(repo=self.repo)
            case "notes":
                return self.notes()
            case _:
                return MapCommand(
                    repo=self.repo, base=self.base, summary=self.summary
                )

    def notes(self) -> OutcomeCommand | NotesSyncCommand:
        match self.action:
            case "publish":
                return OutcomeCommand(
                    repo=self.repo,
                    operation=Publication(
                        path=Path(self.plan),
                        pr=self.pr,
                        promote=self.promote,
                        migrate=self.migrate,
                        retire_legacy=self.retire_legacy,
                        merge_plan=Path(self.merge_plan)
                        if self.merge_plan is not None
                        else None,
                    ),
                )
            case "retire":
                return OutcomeCommand(repo=self.repo, operation=self.number)
            case _:
                return NotesSyncCommand(repo=self.repo, remote=self.remote)


def build_parser() -> ArgumentParser:
    parser = ArgumentParser(
        prog="librarian",
        description="Symbol-level holds for parallel coding agents.",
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
        "map", help="write an HTML map of the codebase to stdout for CI"
    )
    _ = drawn.add_argument(
        "--base", help="mark the symbols changed since this revision"
    )
    _ = drawn.add_argument(
        "--summary",
        action="store_true",
        help="write a Markdown summary instead of the HTML",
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


def parse(argv: Sequence[str] | None) -> Command:
    return build_parser().parse_args(argv, namespace=Arguments()).parsed()


def main(
    argv: Sequence[str] | None = None,
    *,
    environment: Mapping[str, str] = os.environ,
    open_application: Opener = Librarian.at,
    stdin: IO[str] = sys.stdin,
) -> int:
    match parse(argv):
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
    environment: Mapping[str, str],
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
    command: GateCommand | MapCommand, *, environment: Mapping[str, str]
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

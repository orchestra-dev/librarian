import os
import sys
from argparse import ArgumentParser
from functools import partial
from pathlib import Path
from typing import Final, Literal, Protocol, final
lazy from collections.abc import Mapping, Sequence
lazy from typing import IO

from std.record import record

from librarian.core.agents import AGENT_ENV, SESSION_ENV, committer
from librarian.core.codemap import NoMergeBase, page, summary
from librarian.core.observations import Refused
from librarian.core.recordings import unrecorded_reason
from librarian.core.writes import report
from librarian.shell.application import (
    Librarian,
    callers_at,
    sync_notes,
    worktrees,
)
from librarian.shell.interfaces import hook, mcp
from librarian.shell.interfaces.vitest import SETUP, record_vitest
lazy from librarian.core.agents import Committer

NO_AGENT: Final = "error: pass --agent, set LIBRARIAN_AGENT or commit from a Claude Code session"
OK: Final = 0
REFUSED: Final = 1


class Opener(Protocol):
    def __call__(
        self, start: Path, *, environment: Mapping[str, str]
    ) -> mcp.Application | None: ...


def _committer(value: str | None, *, fallback: Committer | None) -> Committer:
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
    fallback: Committer | None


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
                partial(open_application, environment=environment)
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
class VitestSetupCommand:
    setup: Path

    def run(self) -> int:
        _ = sys.stdout.write(f"{self.setup}\n")
        return OK


@final
@record
class VitestRecordCommand:
    repo: str
    runs: str

    def run(self, *, environment: Mapping[str, str]) -> int:
        match Librarian.at(Path(self.repo), environment=environment):
            case None:
                raise SystemExit(NOT_A_REPOSITORY)
            case librarian:
                for each in record_vitest(librarian, runs=Path(self.runs)):
                    reason = unrecorded_reason(each)
                    _ = sys.stderr.write(f"librarian: not recorded: {reason}\n")
                return OK


type Command = (
    HookCommand
    | GateCommand
    | McpCommand
    | MapCommand
    | NotesSyncCommand
    | VitestSetupCommand
    | VitestRecordCommand
)


@final
class Arguments:
    command: Literal["hook", "gate", "mcp", "map", "notes", "vitest"] = "mcp"
    action: str = ""
    runs: str = ""
    repo: str = "."
    agent: str | None = None
    no_notify: bool = False
    base: str | None = None
    summary: bool = False
    remote: str = "origin"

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
                return NotesSyncCommand(repo=self.repo, remote=self.remote)
            case "vitest":
                return self._vitest()
            case _:
                return MapCommand(
                    repo=self.repo, base=self.base, summary=self.summary
                )

    def _vitest(self) -> VitestSetupCommand | VitestRecordCommand:
        if self.action == "setup":
            return VitestSetupCommand(setup=SETUP)
        return VitestRecordCommand(repo=self.repo, runs=self.runs)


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
    actions = notes.add_subparsers(dest="action", required=True)
    synced = actions.add_parser(
        "sync", help="fetch, merge and push every kind of note"
    )
    _ = synced.add_argument(
        "remote", nargs="?", default="origin", help="default: origin"
    )
    vitest = sub.add_parser("vitest", help="record what each vitest test ran")
    steps = vitest.add_subparsers(dest="action", required=True)
    _ = steps.add_parser("setup", help="print the path of the setup file")
    recording = steps.add_parser(
        "record", help="record the runs the setup file wrote"
    )
    _ = recording.add_argument(
        "runs", help="the file LIBRARIAN_VITEST_RUNS named"
    )
    return parser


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
        case NotesSyncCommand() as notes:
            return notes.run(environment=environment)
        case VitestSetupCommand() as setup:
            return setup.run()
        case VitestRecordCommand() as recording:
            return recording.run(environment=environment)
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
                Invocation(librarian=librarian, fallback=_fallback(environment))
            )

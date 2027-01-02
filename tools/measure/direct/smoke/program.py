from pathlib import Path
from sys import argv, stderr
from typing import Final

import std.files
from std.collections import FrozenOrderedDict, FrozenOrderedSet
from std.files import read, resolved_path
from std.record import amend, to
from std.result import raised

from librarian.shell.runtime import run
from tools.measure.direct.program import (
    direct_command,
    input_gaps,
    invoke,
    outcome_refs,
)
from tools.measure.paired.program import (
    Arm,
    checked_command,
    checkout_identity,
    environment,
    git,
    make_directory,
    save_text,
)
from tools.measure.paired_results import check_results
from tools.measure.paired_workload import BASELINE_REVISION

CHECKS: Final = """[[part]]
language = "python"
path = "."
checks = ["bool-rules", "test"]

[[check]]
name = "fixture"
command = ["git", "status", "--porcelain"]
paths = ["example.py"]
"""

PROJECT: Final = """[project]
name = "example"
version = "0"
requires-python = ">=3.15"

[dependency-groups]
dev = ["pytest==9.2.0"]

[tool.pytest]
minversion = "9.0"
"""

CASES: Final = """from example import example

def test_first():
    assert example(1) == 2

def test_second():
    assert example(2) == 3
"""

PASSING: Final = "def example(value: int) -> int:\n    return value + 1\n"
FAILING: Final = (
    "def example(flag: bool) -> int:\n    return 1 if flag else 2\n"
)


def fixture(scratch: Path, *, baseline: Path) -> Arm:
    root = scratch / "project"
    make_directory(root)
    make_directory(scratch / "tmp")
    env = environment(scratch, revision=BASELINE_REVISION)
    _ = git(root, env, "init", "--initial-branch=main")
    _ = git(root, env, "config", "user.name", "Fixture")
    _ = git(root, env, "config", "user.email", "fixture@example.invalid")
    sources = FrozenOrderedDict.of({
        "checks.toml": CHECKS,
        "pyproject.toml": PROJECT,
        "test_example.py": CASES,
        "example.py": PASSING,
        ".gitignore": ".venv/\n.pytest_cache/\n__pycache__/\n",
    })
    for name, text in sources.items():
        save_text(root / name, text)
    _ = checked_command(root, env, "uv", "sync", "--offline")
    _ = git(root, env, "add", ".")
    _ = git(root, env, "commit", "-m", "passing")
    return Arm(
        command=baseline / ".venv/bin/checks",
        root=root,
        folder=scratch,
        checkout=checkout_identity(root, env),
        env=env,
    )


def passing(arm: Arm) -> None:
    command = direct_command(arm.command.with_name("python"))
    execution = invoke(
        arm,
        command=command,
        name="pass",
    )
    results = check_results(arm.folder / "pass.jsonl")
    scopes = FrozenOrderedSet.of(
        (row.check, str(row.scope))
        for row in results.checks
        if row.status == "passed"
    )
    expected = FrozenOrderedSet(
        ("bool-rules", "."),
        ("fixture", "."),
        ("test", "test_example.py::test_first"),
        ("test", "test_example.py::test_second"),
    )
    stderr = raised(
        (arm.folder / "pass.stderr") >> read >> std.files.text > run
    )
    if (
        execution.status
        or scopes != expected
        or '"argv":["git","status","--porcelain"]' not in stderr
    ):
        message = f"Expected passing Boolean, pytest and command results in {arm.folder}"
        raise ValueError(message)


def failing(passing_arm: Arm) -> Arm:
    save_text(passing_arm.root / "example.py", FAILING)
    _ = git(passing_arm.root, passing_arm.env, "add", "example.py")
    _ = git(passing_arm.root, passing_arm.env, "commit", "-m", "failing")
    arm = amend(
        passing_arm,
        to(
            Arm,
            checkout=checkout_identity(passing_arm.root, passing_arm.env),
        ),
    )
    command = direct_command(arm.command.with_name("python"))
    execution = invoke(
        arm,
        command=command,
        name="fail",
    )
    results = check_results(arm.folder / "fail.jsonl")
    rules = FrozenOrderedSet.of(
        finding.rule for row in results.checks for finding in row.findings
    )
    if execution.status != 1 or rules != FrozenOrderedSet("bool-parameter"):
        message = f"Expected a Boolean finding in {arm.folder}"
        raise ValueError(message)
    return arm


def main() -> int:
    match argv[1:]:
        case [baseline, output]:
            scratch = raised(Path(output) >> resolved_path > run)
        case _:
            _ = stderr.write(
                "usage: python -m tools.measure.direct.smoke BASELINE SCRATCH\n"
            )
            return 2
    pinned = raised(Path(baseline) >> resolved_path > run)
    arm = fixture(scratch, baseline=pinned)
    refs = outcome_refs(arm)
    passing(arm)
    if gaps := input_gaps(arm, refs=refs):
        message = ", ".join(gaps)
        raise ValueError(message)
    failed = failing(arm)
    if gaps := input_gaps(failed, refs=refs):
        message = ", ".join(gaps)
        raise ValueError(message)
    return 0

from pathlib import Path

from std.collections import FrozenList, FrozenOrderedDict
from std.command import PARENT_STDERR

from librarian.shell.infrastructure.shared.processes import (
    Inherit,
    Process,
    ProcessOutput,
)


def test_uncaptured_indexer_output_goes_to_stderr() -> None:
    process = Process(
        arguments=FrozenList(),
        cwd=Path(),
        environment=FrozenOrderedDict[str, str](),
        output=ProcessOutput.DIAGNOSTIC,
    )
    assert process.stdout is PARENT_STDERR


def test_tool_setup_ignores_caller_overrides_and_keeps_its_own_project() -> (
    None
):
    caller = FrozenOrderedDict[str, str]((
        ("PATH", "/tools/bin"),
        ("HOME", "/home"),
        ("UV_OFFLINE", "1"),
        ("UV_PROJECT", "/wrong"),
        ("UV_WORKING_DIR", "/wrong"),
        ("UV_NO_INSTALL_PROJECT", "1"),
        ("UV_PROJECT_ENVIRONMENT", "/wrong"),
        ("SHOP_MODE", "fast"),
        ("PYTHONPATH", "/other"),
    ))
    project = FrozenOrderedDict[str, str]((
        ("UV_PROJECT_ENVIRONMENT", "/private"),
    ))
    process = Process(
        arguments=FrozenList(("uv", "sync")),
        cwd=Path("/tree"),
        environment=project,
        output=ProcessOutput.CAPTURE,
        inherit=Inherit.TOOLCHAIN,
    )
    assert process.variables(caller) == FrozenOrderedDict((
        ("PATH", "/tools/bin"),
        ("HOME", "/home"),
        ("UV_OFFLINE", "1"),
        ("UV_PROJECT_ENVIRONMENT", "/private"),
    ))


def test_a_command_can_extend_the_callers_environment() -> None:
    process = Process(
        arguments=FrozenList(("npm", "ci")),
        cwd=Path("/tree"),
        environment=FrozenOrderedDict((("npm_config_cache", "/private"),)),
        output=ProcessOutput.CAPTURE,
    )
    caller = FrozenOrderedDict[str, str]((
        ("EDITOR", "vi"),
        ("npm_config_cache", "/other"),
    ))
    assert process.variables(caller) == FrozenOrderedDict((
        ("EDITOR", "vi"),
        ("npm_config_cache", "/private"),
    ))

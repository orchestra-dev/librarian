import re
from pathlib import PurePosixPath
from re import escape
from typing import Final

from std.collections import FrozenList, FrozenOrderedDict, FrozenOrderedSet

LOADER: Final = PurePosixPath("/usr/bin/ld.so")
LOADER_PATH: Final = escape(str(LOADER))
LIB: Final = PurePosixPath("/lib")
DIRECTORIES: Final = r"(?:[A-Za-z0-9_+-][A-Za-z0-9_.+-]*/)*"
ADDRESS: Final = r" \(0x[0-9a-fA-F]+\)"
VIRTUAL: Final = re.compile(r"linux-(?:vdso|gate)\.so\.\d+" + ADDRESS)
LINKER_NAME: Final = r"ld-linux[-A-Za-z0-9_.]*\.so\.[0-9]+"
SONAME: Final = r"lib[A-Za-z0-9_+.-]+\.so(?:\.[0-9]+)*"
INTERPRETER: Final = re.compile(
    rf"(/lib(?:64)?/{DIRECTORIES}{LINKER_NAME}) => {LOADER_PATH}{ADDRESS}"
)
LIBRARY: Final = re.compile(rf"({SONAME}) => ({LIB}/{DIRECTORIES}\1){ADDRESS}")


def shared_objects(
    trace: bytes,
) -> FrozenOrderedDict[PurePosixPath, PurePosixPath] | None:
    match lines := FrozenList.of(
        line.strip()
        for line in trace.decode("ascii", errors="replace").splitlines()
    ):
        case [first, *rest] if VIRTUAL.fullmatch(first):
            entries = FrozenList.of(rest)
        case _:
            entries = lines
    match FrozenList.of(
        PurePosixPath(match.group(1))
        for line in entries
        if (match := INTERPRETER.fullmatch(line))
    ):
        case [interpreter]:
            pass
        case _:
            return None
    libraries = FrozenList.of(
        PurePosixPath(match.group(2))
        for line in entries
        if (match := LIBRARY.fullmatch(line))
    )
    names = FrozenOrderedSet.of(path.name for path in libraries)
    if (
        not names
        or len(names) != len(libraries)
        or len(libraries) + 1 != len(entries)
    ):
        return None
    return FrozenOrderedDict(
        (interpreter, LOADER), *((path, path) for path in libraries)
    )

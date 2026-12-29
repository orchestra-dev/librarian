from pathlib import PurePosixPath
from typing import Final

import pytest
from std.collections import FrozenList, FrozenOrderedDict

from librarian.core.native import shared_objects

VIRTUAL: Final = b"\tlinux-vdso.so.1 (0x0000716cb2786000)\n"
LOADER: Final = b"\t/lib/ld-linux-aarch64.so.1 => /usr/bin/ld.so (0x111)\n"
LIBRARY: Final = b"\tlibc.so.6 => /lib/aarch64-linux-gnu/libc.so.6 (0x222)\n"
VALID: Final = VIRTUAL + LIBRARY + LOADER


def test_only_the_libs_and_interpreter_are_exposed() -> None:
    c = PurePosixPath("/lib/aarch64-linux-gnu/libc.so.6")
    gcc = PurePosixPath("/lib/libgcc_s.so.1")
    target = PurePosixPath("/lib/ld-linux-aarch64.so.1")
    loader = PurePosixPath("/usr/bin/ld.so")
    trace = LIBRARY + b"libgcc_s.so.1 => /lib/libgcc_s.so.1 (0x333)\n" + LOADER
    expected = FrozenOrderedDict(((target, loader), (c, c), (gcc, gcc)))
    assert shared_objects(trace) == expected
    assert shared_objects(VIRTUAL + trace) == expected


@pytest.mark.parametrize(
    "trace",
    FrozenList((
        b"",
        b"statically linked\n",
        LIBRARY,
        LOADER,
        VALID + VIRTUAL,
        VALID + LIBRARY,
        VALID + LOADER,
        VALID + b"libm.so.6 => not found\n",
        VALID + b"libc.so.6 => /lib/other/libc.so.6 (0x444)\n",
        VALID + b"unexpected\n",
        VALID.replace(b"/lib/ld-linux", b"/bin/ld-linux"),
        VALID.replace(b"/usr/bin/ld.so", b"/tools/ld.so"),
        VALID.replace(b"/lib/aarch64-linux-gnu", b"/work"),
        VALID.replace(b"/lib/aarch64-linux-gnu", b"/lib/.."),
        VALID.replace(b"/lib/aarch64-linux-gnu", b"/lib//lib"),
        VALID.replace(b"/lib/aarch64-linux-gnu", b"lib"),
        VALID.replace(b"/libc.so.6", b"/other.so.6"),
        VALID.replace(b"libc.so.6", b"../libc.so.6"),
        VALID.replace(b"libc.so.6", b"lib\xff.so.6"),
        VALID.replace(b"libc.so.6", b"libc"),
        VALID.replace(b"(0x222)", b"(unknown)"),
    )),
)
def test_unrecognized_links_cannot_supply_mounts(trace: bytes) -> None:
    assert shared_objects(trace) is None

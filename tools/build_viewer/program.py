from argparse import ArgumentParser
from gzip import compress, decompress
from pathlib import Path
from typing import Final, final

from std.collections import FrozenList, FrozenOrderedDict
from std.files import read_bytes, write_bytes
from std.result import raised

from librarian.shell.infrastructure.shared.processes import (
    Process,
    ProcessOutput,
    start_process,
)
from librarian.shell.runtime import run

VIEWER: Final = Path("viewer")
ASSET: Final = Path("src/librarian/shell/interfaces/map/viewer.js.gz")


@final
class Options:
    check: bool = False


def bundle() -> bytes:
    return start_process(
        Process(
            arguments=FrozenList(("npm", "run", "--silent", "bundle")),
            cwd=VIEWER,
            environment=FrozenOrderedDict(),
            output=ProcessOutput.CAPTURE,
        )
    ).encode()


def main() -> int:
    parser = ArgumentParser()
    _ = parser.add_argument("--check", action="store_true")
    options = Options()
    _ = parser.parse_args(namespace=options)
    compiled = bundle()
    if options.check:
        if decompress(raised(run(read_bytes(ASSET)))) != compiled:
            parser.error(
                "stale map viewer. Run uv run --frozen python -m tools.build_viewer"
            )
    else:
        _ = raised(run(write_bytes(ASSET, compress(compiled, mtime=0))))
    return 0

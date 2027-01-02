from pathlib import Path
from sys import argv
lazy from collections.abc import Iterable

from std.collections import FrozenList

from tools.replay import correctness
from tools.replay.program import history_main


def main(arguments: Iterable[str] | None = None) -> int:
    match FrozenList.of(arguments if arguments is not None else argv[1:]):
        case ["--correctness"]:
            return correctness.main(Path.cwd())
        case given:
            return history_main(given)

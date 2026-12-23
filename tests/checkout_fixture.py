from pathlib import Path

from std.collections import FrozenOrderedDict

from librarian.shell.infrastructure.checkout import Checkout


def checkout(repo: Path) -> Checkout:
    found = Checkout.at(repo, environment=FrozenOrderedDict[str, str]())
    assert found is not None
    return found

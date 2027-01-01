from pathlib import Path
from typing import Final

from std.collections import FrozenList, FrozenOrderedDict, FrozenOrderedSet
from std.record import amend, to

from librarian.core.digests import content_digest
from librarian.core.index_parts import CommandProofs
from librarian.core.indexers import detected
from librarian.shell.infrastructure.index.proofs import (
    PROOF_SUFFIX,
    CommandStore,
)
from tests.index_products import GENERATION, product_of

SOURCES: Final = FrozenList(("pkg/app.py", "app.ts", "main.rs", "Cargo.toml"))


def _store(directory: Path) -> CommandStore:
    store = CommandStore.at(directory)
    assert store is not None
    return store


def _proofs() -> CommandProofs:
    commands = detected(SOURCES, project="mixed").commands
    python, script, _ = commands
    proofs = CommandProofs.published(
        GENERATION,
        product=product_of(commands),
        selection=FrozenOrderedDict((
            (python, FrozenOrderedSet(("pkg/app.py",))),
            (script, FrozenOrderedSet(("app.ts",))),
        )),
        inputs=FrozenOrderedDict((
            (python, content_digest(b"python inputs")),
            (script, content_digest(b"script inputs")),
        )),
    )
    assert proofs is not None
    return proofs


def test_saved_commands_require_the_same_worktree_generation_and_implementation(
    tmp_path: Path,
) -> None:
    store = _store(tmp_path)
    assert store.load(GENERATION) is None
    proofs = _proofs()
    store.save(proofs)
    original = tmp_path / f"{GENERATION}{PROOF_SUFFIX}"
    data = original.read_bytes()
    other = content_digest(b"a different analysis")
    _ = (tmp_path / f"{other}{PROOF_SUFFIX}").write_bytes(data)
    assert store.load(other) is None
    checkout = tmp_path / "other"
    checkout.mkdir()
    _ = (checkout / original.name).write_bytes(data)
    assert _store(checkout).load(GENERATION) is None
    changed = amend(store, to(CommandStore, implementation=other))
    assert changed.load(GENERATION) is None
    changed.save(proofs)
    assert store.load(GENERATION) == proofs


def test_damaged_or_missing_command_evidence_requires_fresh_work(
    tmp_path: Path,
) -> None:
    store = _store(tmp_path)
    proofs = _proofs()
    path = tmp_path / f"{GENERATION}{PROOF_SUFFIX}"
    path.mkdir()
    store.save(proofs)
    assert store.load(GENERATION) is None
    path.rmdir()
    store.save(proofs)
    data = path.read_bytes()
    key = next(iter(proofs.regions))
    altered = data.replace(key.encode(), content_digest(b"edit").encode())
    assert altered != data
    _ = path.write_bytes(altered)
    assert store.load(GENERATION) is None
    _ = path.write_bytes(b"{")
    assert store.load(GENERATION) is None


def test_links_cannot_supply_command_proofs(tmp_path: Path) -> None:
    store = _store(tmp_path)
    store.save(_proofs())
    path = tmp_path / f"{GENERATION}{PROOF_SUFFIX}"
    copy = tmp_path / "copy"
    _ = path.rename(copy)
    path.symlink_to(copy)
    assert store.load(GENERATION) is None
    path.unlink()
    path.hardlink_to(copy)
    assert store.load(GENERATION) is None

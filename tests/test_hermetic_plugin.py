from hypothesis import settings

from librarian.shell.plugins.librarian_hermetic import hermetic


def test_the_hermetic_profile_drops_the_database_and_derandomizes() -> None:
    found = hermetic(settings(max_examples=3))
    assert (found.database, found.derandomize, found.max_examples) == (
        None,
        True,
        3,
    )

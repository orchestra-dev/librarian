from librarian.core.observations import merged


def test_a_note_known_on_one_side_survives_the_merge() -> None:
    assert merged("", theirs="b\n") == "b\n"
    assert merged("a\n", theirs="") == "a\n"


def test_conflicts_keep_every_line_once_in_order() -> None:
    assert merged("a\nc\n", theirs="a\nb\n") == "a\nb\nc\n"

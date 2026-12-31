from pathlib import PurePosixPath
from typing import Final

import pytest
from std.codec import Toml
from std.collections import FrozenList, FrozenOrderedDict
from std.result import Err, Ok

from librarian.core.languages import Grammar
from librarian.core.measures import BUILT_IN, LINES, TOKENS, Counts, Syntax
from librarian.core.profiles import (
    CODE,
    DATA,
    DEFAULT_PROFILE,
    TESTS,
    Category,
    Glob,
    Profile,
    Scale,
    Share,
    Subject,
    matches,
    measure_names,
)

NO_COUNTS: Final[Counts] = FrozenOrderedDict()
TABLE: Final[Counts] = FrozenOrderedDict.of({TOKENS: 40, "literals": 10})
LOGIC: Final[Counts] = FrozenOrderedDict.of({
    TOKENS: 40,
    "literals": 9,
    "branches": 3,
    "nesting": 1,
})
PROFILE_TEXT: Final = """
ignore = ["vendor/**"]

[measures.unwraps.queries]
rust = "(identifier) @count"

[measures.depth]
counting = "nested"
queries = { python = "(if_statement) @count" }

[[categories]]
name = "generated"
paths = ["**/generated/**"]
kinds = ["constant"]
roles = ["code"]
share = { measure = "literals", at_least = 0.5, of = "lines", over = 4 }

[scales.size.measures]
tokens = 1
unwraps = 2.5

[scales.size.categories]
generated = 0
"""


def _subject(
    path_text: str = "src/a.py",
    *,
    kind: str = "function",
    role: str = "code",
    counts: Counts = NO_COUNTS,
) -> Subject:
    return Subject(
        path=PurePosixPath(path_text), kind=kind, role=role, counts=counts
    )


def test_the_default_profile_separates_tests_and_data_from_code() -> None:
    assert DEFAULT_PROFILE.category(_subject(role="test_candidate")) == TESTS
    assert DEFAULT_PROFILE.category(_subject(role="confirmed_test")) == TESTS
    assert DEFAULT_PROFILE.category(_subject(counts=TABLE)) == DATA
    assert DEFAULT_PROFILE.category(_subject(counts=LOGIC)) == CODE
    assert DEFAULT_PROFILE.category(_subject()) == CODE


def test_a_share_needs_enough_of_the_whole() -> None:
    share = Share(measure="literals", at_least=0.25, over=39)
    small = FrozenOrderedDict.of({TOKENS: 39, "literals": 39})
    assert share.holds(TABLE)
    assert not share.holds(small)
    assert not share.holds(LOGIC)
    assert not share.holds(NO_COUNTS)


def test_a_share_reads_the_named_whole() -> None:
    share = Share(measure="literals", at_least=1.0, of=LINES)
    assert share.holds(FrozenOrderedDict.of({LINES: 2, "literals": 2}))
    assert not share.holds(FrozenOrderedDict.of({TOKENS: 2, "literals": 2}))


def test_a_category_requires_every_selector_it_names() -> None:
    category = Category(
        name="tables",
        paths=FrozenList((Glob("data/**"), Glob("*.rs"))),
        kinds=FrozenList(("constant",)),
        roles=FrozenList(("code",)),
        share=Share(measure="literals", at_least=0.25),
    )
    table = _subject("data/a/b.py", kind="constant", counts=TABLE)
    assert category.holds(table)
    assert category.holds(_subject("x.rs", kind="constant", counts=TABLE))
    assert not category.holds(
        _subject("src/b.py", kind="constant", counts=TABLE)
    )
    assert not category.holds(_subject("data/b.py", counts=TABLE))
    assert not category.holds(
        _subject("data/b.py", kind="constant", role="x", counts=TABLE)
    )
    assert not category.holds(
        _subject("data/b.py", kind="constant", counts=LOGIC)
    )


def test_the_first_matching_category_names_the_subject() -> None:
    profile = Profile(
        categories=FrozenList((
            Category(name="first", kinds=FrozenList(("function",))),
            Category(name="second"),
        ))
    )
    assert profile.category(_subject()) == "first"
    assert profile.category(_subject(kind="class")) == "second"


def test_a_glob_matches_whole_paths() -> None:
    globs = FrozenList((Glob("@deps/**"),))
    assert matches(PurePosixPath("@deps/a/b.py"), globs=globs)
    assert not matches(PurePosixPath("src/@deps/b.py"), globs=globs)
    assert not matches(PurePosixPath("a.py"), globs=FrozenList[Glob]())


def test_a_scale_weighs_measures_then_the_category() -> None:
    scale = Scale(
        measures=FrozenOrderedDict.of({TOKENS: 1.0, "branches": 4.0, "x": 9.0}),
        categories=FrozenOrderedDict.of({DATA: 0.5}),
    )
    assert scale.score(LOGIC, category=CODE) == pytest.approx(52.0)
    assert scale.score(LOGIC, category=DATA) == pytest.approx(26.0)


def test_default_scores_lower_tests_and_data() -> None:
    scores = DEFAULT_PROFILE.scores(
        FrozenOrderedDict.of({CODE: LOGIC, TESTS: LOGIC, DATA: TABLE})
    )
    assert scores == FrozenOrderedDict.of({
        "weighted": 60.0 + 30.0 + 4.0,
        TOKENS: 120.0,
        "statements": 0.0,
    })


def test_a_profile_adds_measures_to_the_built_in_ones() -> None:
    parsed = Toml(Profile).parse(PROFILE_TEXT)
    assert isinstance(parsed, Ok)
    profile = parsed.value
    assert FrozenList(measure_names(profile)) == (
        TOKENS,
        LINES,
        *BUILT_IN,
        "unwraps",
        "depth",
    )
    assert profile.syntax.get("unwraps") == Syntax(
        queries=FrozenOrderedDict.of({Grammar.RUST: "(identifier) @count"})
    )
    assert profile.ignore == FrozenList((Glob("vendor/**"),))
    assert profile.categories == FrozenList((
        Category(
            name="generated",
            paths=FrozenList((Glob("**/generated/**"),)),
            kinds=FrozenList(("constant",)),
            roles=FrozenList(("code",)),
            share=Share(measure="literals", at_least=0.5, of=LINES, over=4),
        ),
    ))
    assert profile.scales == FrozenOrderedDict.of({
        "size": Scale(
            measures=FrozenOrderedDict.of({TOKENS: 1.0, "unwraps": 2.5}),
            categories=FrozenOrderedDict.of({"generated": 0.0}),
        )
    })


def test_an_empty_profile_is_the_default_and_unknown_keys_are_refused() -> None:
    assert Toml(Profile).parse("") == Ok(DEFAULT_PROFILE)
    assert isinstance(Toml(Profile).parse("scale = 1\n"), Err)

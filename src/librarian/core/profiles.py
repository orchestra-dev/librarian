from pathlib import PurePosixPath
from typing import Final, NewType, final
lazy from collections.abc import Iterator

from std.collections import FrozenList, FrozenOrderedDict
from std.record import record
lazy from std.collections import OrderedMapping, OrderedSequence

from librarian.core.measures import BUILT_IN, LINES, TOKENS, Syntax
lazy from librarian.core.measures import Counts, Measures

CODE: Final = "code"
TESTS: Final = "tests"
DATA: Final = "data"
Glob = NewType("Glob", str)
ANY: Final = FrozenList[str]()
ANYWHERE: Final = FrozenList[Glob]()
NO_SYNTAX: Final = FrozenOrderedDict[str, Syntax]()
MOUNTED: Final = FrozenList((Glob("@deps/**"),))


def matches(path: PurePosixPath, *, globs: OrderedSequence[Glob]) -> bool:
    return any(path.full_match(glob) for glob in globs)


@final
@record
class Share:
    measure: str
    at_least: float
    of: str = TOKENS
    over: int = 0

    def holds(self, counts: Counts) -> bool:
        whole = counts.get(self.of, 0)
        part = counts.get(self.measure, 0)
        return whole > self.over and part >= self.at_least * whole


@final
@record
class Subject:
    path: PurePosixPath
    kind: str
    role: str
    counts: Counts


@final
@record
class Category:
    name: str
    paths: FrozenList[Glob] = ANYWHERE
    kinds: FrozenList[str] = ANY
    roles: FrozenList[str] = ANY
    share: Share | None = None

    def holds(self, subject: Subject) -> bool:
        return (
            (not self.paths or matches(subject.path, globs=self.paths))
            and (not self.kinds or subject.kind in self.kinds)
            and (not self.roles or subject.role in self.roles)
            and (self.share is None or self.share.holds(subject.counts))
        )


@final
@record
class Scale:
    measures: FrozenOrderedDict[str, float]
    categories: FrozenOrderedDict[str, float] = FrozenOrderedDict()

    def score(self, counts: Counts, *, category: str) -> float:
        raw = sum(
            weight * counts.get(name, 0)
            for name, weight in self.measures.items()
        )
        return self.categories.get(category, 1.0) * raw


DEFAULT_CATEGORIES: Final = FrozenList((
    Category(
        name=TESTS, roles=FrozenList(("confirmed_test", "test_candidate"))
    ),
    Category(
        name=DATA, share=Share(measure="literals", at_least=0.25, over=32)
    ),
))
DEFAULT_SCALES: Final[FrozenOrderedDict[str, Scale]] = FrozenOrderedDict.of({
    "weighted": Scale(
        measures=FrozenOrderedDict.of({
            TOKENS: 1.0,
            "branches": 4.0,
            "nesting": 8.0,
        }),
        categories=FrozenOrderedDict.of({TESTS: 0.5, DATA: 0.1}),
    ),
    TOKENS: Scale(measures=FrozenOrderedDict.of({TOKENS: 1.0})),
    "statements": Scale(measures=FrozenOrderedDict.of({"statements": 1.0})),
})


@final
@record
class Profile:
    measures: FrozenOrderedDict[str, Syntax] = NO_SYNTAX
    categories: FrozenList[Category] = DEFAULT_CATEGORIES
    scales: FrozenOrderedDict[str, Scale] = DEFAULT_SCALES
    ignore: FrozenList[Glob] = MOUNTED

    @property
    def syntax(self) -> Measures:
        return BUILT_IN | self.measures

    def category(self, subject: Subject) -> str:
        names = (each.name for each in self.categories if each.holds(subject))
        return next(names, CODE)

    def scores(
        self,
        counts: OrderedMapping[str, Counts],
    ) -> OrderedMapping[str, float]:
        return FrozenOrderedDict(
            (
                name,
                sum(
                    scale.score(found, category=category)
                    for category, found in counts.items()
                ),
            )
            for name, scale in self.scales.items()
        )


DEFAULT_PROFILE: Final = Profile()


def measure_names(profile: Profile) -> Iterator[str]:
    yield TOKENS
    yield LINES
    yield from profile.syntax

# Examples of the Python standards

## `name-delegated-result`

Fails:

```python
def read_count_file(path):
    return (yield from read_count(path))
```

Passes:

```python
from collections.abc import Generator


def counted(rows: Generator[str, None, int]) -> Generator[str, None, int]:
    count = yield from rows
    return count
```

## `name-each-value`

Fails:

```python
def cleaned(raw):
    text = raw.strip()
    text = text.lower()
    return text
```

Passes:

```python
def cleaned(raw: str) -> str:
    stripped = raw.strip()
    return stripped.lower()
```

## `names-stay-bound`

Fails:

```python
def counted(rows):
    total = len(rows)
    del total
    return len(rows)
```

Passes:

```python
from std.collections import OrderedCollection


def counted(rows: OrderedCollection[str]) -> int:
    return len(rows)
```

## `strenum-auto`

Fails:

```python
from enum import StrEnum


class ShipmentStatus(StrEnum):
    PENDING = "pending"
    IN_TRANSIT = "in_transit"
```

Passes:

```python
from enum import StrEnum, auto


class ShipmentStatus(StrEnum):
    PENDING = auto()
    IN_TRANSIT = auto()
```

## `conditional-same-target-subscript-assign`

Fails:

```python
def f(d, key, flag):
    if flag:
        d[key] = 1
    else:
        d[key] = 2
```

Passes:

```python
from std.collections import FrozenOrderedDict, OrderedMapping


def rate(key: str, balance: int) -> OrderedMapping[str, int]:
    return FrozenOrderedDict.of({key: 1 if balance > 0 else 2})
```

## `declarations-are-final`

Fails:

```python
LIMIT = 3
```

Passes:

```python
from typing import Final

LIMIT: Final = 3
```

## `immutable-annotations`

Fails:

```python
from collections.abc import Mapping


def counted(rows: Mapping[str, list[int]]) -> int:
    return len(rows)
```

Passes:

```python
from std.collections import OrderedMapping, OrderedSequence


def counted(rows: OrderedMapping[str, OrderedSequence[int]]) -> int:
    return sum(len(row) for row in rows.values())
```

## `immutable-constructors`

Fails:

```python
TABLE = dict()
```

Passes:

```python
from std.collections import FrozenList, OrderedSequence


def snapshot(rows: OrderedSequence[int]) -> OrderedSequence[int]:
    return FrozenList.of(reversed(rows))
```

## `immutable-literals`

Fails:

```python
import pygit2

project_call([])
```

Passes:

```python
from std.collections import FrozenList, OrderedSequence


def defaults() -> OrderedSequence[int]:
    return FrozenList(1)
```

## `init-populate-iterate-dict`

Fails:

```python
def f(rows):
    totals = {}
    for row in rows:
        totals[row.key] = row.value
    for key, value in totals.items():
        g(key, value)
```

Passes:

```python
from collections.abc import Iterable, Iterator

from std.collections import FrozenOrderedDict


def inventory(keys: Iterable[str]) -> Iterator[str]:
    lengths = FrozenOrderedDict.of_pairs((key, len(key)) for key in keys)
    return (f"{key} has {size} letters" for key, size in lengths.items())
```

## `manual-set-union-loop`

Fails:

```python
def f(rows):
    tags = set()
    for row in rows:
        tags.update(row.tags())
    return tags
```

Passes:

```python
from collections.abc import Iterable

from std.collections import FrozenOrderedSet, OrderedSet


def tags(rows: Iterable[Iterable[str]]) -> OrderedSet[str]:
    return FrozenOrderedSet.of(tag for row in rows for tag in row)
```

## `mapping-merge`

Fails:

```python
def merged(patches):
    acc = {}
    for patch in patches:
        acc.update(patch)
    return acc
```

Passes:

```python
from collections.abc import Iterable

from std.collections import FrozenOrderedDict, OrderedMapping


def merged(
    patches: Iterable[OrderedMapping[str, int]],
) -> OrderedMapping[str, int]:
    return FrozenOrderedDict.of({
        key: value for patch in patches for key, value in patch.items()
    })
```

## `no-fromkeys`

Fails:

```python
keys = dict.fromkeys(rows)
```

Passes:

```python
from collections.abc import Iterable

from std.collections import FrozenOrderedSet, OrderedSet


def unique(rows: Iterable[str]) -> OrderedSet[str]:
    return FrozenOrderedSet.of(rows)
```

## `parameters-are-not-mutated`

Fails:

```python
def with_tag(tags: list[str]) -> list[str]:
    tags.append("reviewed")
    return tags
```

Passes:

```python
from std.collections import FrozenList, OrderedSequence


def with_tag(tags: OrderedSequence[str]) -> OrderedSequence[str]:
    return FrozenList(*tags, "reviewed")
```

## `records-are-already-final`

Fails:

```python
from typing import final
from std.record import record


@final
@record
class Order:
    amount: int
```

Passes:

```python
from typing import final

from std.record import error, record


@record
class Order:
    amount: int


@final
@error
class MissingOrderError(Exception):
    order: int
```

## `repeated-dict-key-assignment`

Fails:

```python
def f(d, a, b):
    d["a"] = g(a)
    d["b"] = g(b)
```

Passes:

```python
from std.collections import FrozenOrderedDict, OrderedMapping


def normalized(fields: OrderedMapping[str, str]) -> OrderedMapping[str, str]:
    return FrozenOrderedDict.of_pairs(
        (name, value.strip()) for name, value in fields.items()
    )
```

## `replace-the-record`

Fails:

```python
from std.record import record


@record
class Order:
    total: int


def applied(order: Order, rate: int) -> None:
    order.total = order.total * rate
```

Passes:

```python
from std.record import amend, record, to


@record
class Order:
    total: int


def charged(order: Order, fee: int) -> Order:
    return amend(order, to(Order, total=order.total + fee))
```

## `return-concrete`

Fails:

```python
from collections.abc import Iterable

Row = tuple


def ranked(rows: Iterable[Row]) -> list[Row]:
    return sorted(rows)
```

Passes:

```python
from collections.abc import Iterable, Iterator


def ranked(rows: Iterable[str]) -> Iterator[tuple[int, str]]:
    return enumerate(rows, start=1)
```

## `slice-assign-listcomp-self`

Fails:

```python
def f(xs):
    xs[:] = [x + 1 for x in xs]
```

Passes:

```python
from collections.abc import Iterable

from std.collections import FrozenList, OrderedSequence


def incremented(values: Iterable[int]) -> OrderedSequence[int]:
    return FrozenList.of(value + 1 for value in values)
```

## `variadic-tuple`

Fails:

```python
rows = tuple(found)
```

Passes:

```python
from std.collections import FrozenList, OrderedSequence


def selected(rows: OrderedSequence[int]) -> OrderedSequence[int]:
    return FrozenList.of(row for row in rows if row > 0)
```

## `verbose-dict-update`

Fails:

```python
def f(rows):
    out = {}
    for row in rows:
        out[row.key] = row.value
    return out
```

Passes:

```python
from collections.abc import Iterable

from std.collections import FrozenOrderedDict, OrderedMapping


def lengths(keys: Iterable[str]) -> OrderedMapping[str, int]:
    return FrozenOrderedDict.of_pairs((name, len(name)) for name in keys)
```

## `bind-in-the-test`

Fails:

```python
def written(rows):
    found = parse(rows)
    if found:
        print(found)
```

Passes:

```python
def heading(row: str) -> str:
    if title := row.strip():
        return title.upper()
    return "UNTITLED"
```

## `bind-the-match-subject`

Fails:

```python
def named(raw):
    parsed = parse(raw)
    match parsed:
        case _:
            return parsed
```

Passes:

```python
def first_word(raw: str) -> str:
    match raw.split():
        case [word, *_]:
            return word
        case _:
            return ""
```

## `bounded-iteration`

Fails:

```python
def values():
    for value in count():
        yield value
```

Passes:

```python
from collections.abc import Iterator
from itertools import count, islice


def labels(size: int) -> Iterator[int]:
    return islice(count(1), size)
```

## `consecutive-if-same-variable`

Fails:

```python
def f(x):
    if x == 1:
        return "one"
    if x == 2:
        return "two"
    return "many"
```

Passes:

```python
def quantity(count: int) -> str:
    match count:
        case 0:
            return "none"
        case 1:
            return "one"
        case _:
            return "many"
```

## `defensive-if-return-same`

Fails:

```python
def f(x):
    if x:
        return x
    return None
```

Passes:

```python
def title(raw: str) -> str | None:
    return raw.strip() or None
```

## `dispatch-by-string-equality`

Fails:

```python
def f(op):
    if op == "ADD":
        return 1
    if op == "SUB":
        return 2
    return 0
```

Passes:

```python
from typing import Final

from std.collections import FrozenOrderedDict

CODES: Final = FrozenOrderedDict.of({"ADD": 1, "SUB": 2})


def code(operation: str) -> int:
    return CODES.get(operation, 0)
```

## `duplicated-if-condition`

Fails:

```python
if a:
    f()
elif a:
    g()
```

Passes:

```python
def direction(delta: int) -> str:
    if delta > 0:
        return "up"
    return "down" if delta < 0 else "level"
```

## `else-is-a-guard`

Fails:

```python
def written(rows, path):
    if rows:
        first = len(rows)
        second = len(path)
    else:
        raise ValueError
    return first + second
```

Passes:

```python
from std.collections import OrderedSequence
from std.result import Err, Ok, Result


def mean(rows: OrderedSequence[int]) -> Result[float, ValueError]:
    if not rows:
        return Err(ValueError())
    return Ok(sum(rows) / len(rows))
```

## `explicit-lifetime`

Fails:

```python
class Value:
    def __del__(self):
        pass
```

Passes:

```python
from contextlib import closing
from io import BytesIO


def prefix(raw: bytes, size: int) -> bytes:
    with closing(BytesIO(raw)) as stream:
        return stream.read(size)
```

## `fixed-chunk-file-hash`

Fails:

```python
while True:
    chunk = f.read(4096)
    if not chunk:
        break
    h.update(chunk)
```

Passes:

```python
from hashlib import file_digest
from io import BufferedReader


def checksum(stream: BufferedReader) -> str:
    return file_digest(stream, "sha256").hexdigest()
```

## `guard-return-none`

Fails:

```python
def f(x):
    if x is None:
        return None
    return x.y
```

Passes:

```python
def trimmed(value: str | None) -> str | None:
    return value.strip() if value is not None else None
```

## `happy-path-is-flat`

Fails:

```python
def written(rows, path):
    found = len(rows)
    if found:
        print(path)
        print(found)
```

Passes:

```python
from std.collections import OrderedSequence


def summary(rows: OrderedSequence[int]) -> str:
    if not rows:
        return "empty"
    total = sum(rows)
    return f"{len(rows)} rows, total {total}"
```

## `if-pass-else-action`

Fails:

```python
def f(x):
    if x:
        pass
    else:
        g()
```

Passes:

```python
from collections.abc import Callable


def start_if_idle(pending: int, start: Callable[[], None]) -> None:
    if not pending:
        start()
```

## `match-ends-in-a-catchall`

Fails:

```python
def named(found):
    match found:
        case Rejected():
            return "no"
        case Approved():
            return "yes"
```

Passes:

```python
from enum import Enum, auto
from typing import assert_never


class Decision(Enum):
    ACCEPT = auto()
    REJECT = auto()


def label(choice: Decision) -> str:
    match choice:
        case Decision.ACCEPT:
            return "yes"
        case Decision.REJECT:
            return "no"
        case _:
            assert_never(choice)
```

## `pointless-bool-cast`

Fails:

```python
if bool(x):
    f()
```

Passes:

```python
def salutation(name: str) -> str:
    if name:
        return f"Hello {name}"
    return "Hello"
```

## `redundant-bool-in-condition`

Fails:

```python
if bool(a) and b:
    f()
```

Passes:

```python
def joined(first: str, last: str) -> str:
    if first and last:
        return f"{first} {last}"
    return first or last
```

## `redundant-continue`

Fails:

```python
for x in xs:
    f(x)
    continue
```

Passes:

```python
from collections.abc import Callable, Iterable


def send(rows: Iterable[str], emit: Callable[[str], None]) -> None:
    for row in rows:
        emit(row)
```

## `redundant-guard-same-return`

Fails:

```python
def f(c, r):
    if c:
        return r
    return r
```

Passes:

```python
def label(raw: str) -> str:
    return raw.strip()
```

## `redundant-none-empty-check`

Fails:

```python
def f(x):
    return x is not None and len(x) > 0
```

Passes:

```python
def default_name(name: str | None) -> str:
    return name or "guest"
```

## `repeated-function-or-chain`

Fails:

```python
def f(a, b, c, d):
    return g(a) or g(b) or g(c) or g(d)
```

Passes:

```python
from collections.abc import Iterable


def has_blank(rows: Iterable[str]) -> bool:
    return any(not row.strip() for row in rows)
```

## `repeated-if-continue`

Fails:

```python
def f(items):
    for item in items:
        if item.a:
            continue
        if item.b:
            continue
        g(item)
```

Passes:

```python
from collections.abc import Iterable, Iterator


def content(lines: Iterable[str]) -> Iterator[str]:
    return (line for line in lines if line and not line.startswith("#"))
```

## `shift-under-and-is-bracketed`

Fails:

```python
paired = fetch_user & fetch_orders >> summarise
```

Passes:

```python
from std.effect import Effect


def total(left: Effect[int], right: Effect[int]) -> Effect[int]:
    return (left & right) >> sum
```

## `stdout-or-if-stdout`

Fails:

```python
out = (stdout or "") if stdout else ""
```

Passes:

```python
def output(stdout: str | None) -> str:
    return stdout or ""
```

## `structured-tasks`

Fails:

```python
async def launch(job):
    return create_task(job)
```

Passes:

```python
from asyncio import Queue, TaskGroup


async def received(queue: Queue[int]) -> int:
    async with TaskGroup() as group:
        task = group.create_task(queue.get())
    return task.result()
```

## `tail-predicate-chain`

Fails:

```python
def f(a, b):
    if not a:
        return False
    if not b:
        return False
    return a == b
```

Passes:

```python
def same_positive(left: int, right: int) -> bool:
    return left > 0 and right > 0 and left == right
```

## `ternary-none-comparison`

Fails:

```python
def f(x, y):
    return y if x is None else x
```

Passes:

```python
def count(value: int | None, default: int) -> int:
    return value if value is not None else default
```

## `verbose-and-return`

Fails:

```python
def f(a):
    if not a.ok:
        return False
    return a.ready()
```

Passes:

```python
def inside(value: int, limit: int) -> bool:
    return 0 <= value < limit
```

## `verbose-dict-elif-updates`

Fails:

```python
def f(d, x):
    if x > 0:
        a()
        d["sign"] = 1
        b()
    elif x < 0:
        a()
        d["sign"] = -1
        b()
```

Passes:

```python
from std.collections import FrozenOrderedDict, OrderedMapping


def direction(delta: int) -> OrderedMapping[str, int]:
    return FrozenOrderedDict.of({"sign": 1 if delta > 0 else -1})
```

## `verbose-or-return`

Fails:

```python
def f(a):
    if a.ok:
        return True
    return a.ready()
```

Passes:

```python
def outside(value: int, limit: int) -> bool:
    return value < 0 or value >= limit
```

## `class-method-count`

Fails:

```python
class Reader:
    def _read_1(self): ...
    def _read_2(self): ...
    def _read_3(self): ...
    def _read_4(self): ...
    def _read_5(self): ...
    def _read_6(self): ...
    def _read_7(self): ...
    def _read_8(self): ...
    def _read_9(self): ...
    def _read_10(self): ...
    def _read_11(self): ...
    def _read_12(self): ...
    def _read_13(self): ...
    def _read_14(self): ...
    @classmethod
    async def open(cls): ...
    @property
    def current(self): ...
```

Passes:

```python
from std.record import record


@record
class Header:
    title: str


def header(line: str) -> Header:
    return Header(title=line.strip())


def rendered(heading: Header) -> str:
    return f"# {heading.title}"
```

## `closures-return-values`

Fails:

```python
def counted(items):
    total = 0

    def step(item):
        nonlocal total
        total += item

    for item in items:
        step(item)
    return total
```

Passes:

```python
from collections.abc import Iterable
from functools import reduce


def charged(items: Iterable[int], fee: int) -> int:
    def step(carried: int, price: int) -> int:
        return carried + price + fee

    return reduce(step, items, 0)
```

## `empty-init`

Fails:

```python
class Box:
    def __init__(self):
        pass
```

Passes:

```python
from std.record import record


@record
class Box:
    width: int
    height: int
```

## `fetchone-none-check`

Fails:

```python
def f(cursor):
    row = cursor.fetchone()
    if row is None:
        return 0
    return row[0]
```

Passes:

```python
from collections.abc import Callable


def count(fetch_one_or_none: Callable[[], int | None]) -> int:
    match fetch_one_or_none():
        case None:
            return 0
        case amount:
            return amount
```

## `keyword-only-tail`

Fails:

```python
Document = str


def render(doc: Document, minify: bool, inline_css: bool) -> str:
    return doc
```

Passes:

```python
def heading(title: str, *, prefix: str, suffix: str) -> str:
    return f"{prefix}{title}{suffix}"
```

## `keywords-are-declared`

Fails:

```python
from domain import Unpack


def configured(**options: Unpack[str]) -> None: ...
```

Passes:

```python
def configured(*, attempts: int, delay: int) -> int:
    return attempts * delay
```

## `lambda-generator-throw`

Fails:

```python
fail = lambda: (_ for _ in ()).throw(ValueError())
```

Passes:

```python
from std.result import Err


def fail() -> Err[ValueError]:
    return Err(ValueError())
```

## `len-arity-raise`

Fails:

```python
def f(args):
    if len(args) != ARITY:
        raise ValueError
    return args
```

Passes:

```python
def span(start: int, end: int) -> int:
    return end - start
```

## `measure-through-telemetry`

Fails:

```python
started = time.perf_counter()
```

Passes:

```python
from typing import Never

from std.effect import Effect, Tracer


def measured[T](work: Effect[T]) -> Effect[T, Never, Tracer]:
    return work.traced("refresh")
```

## `named-functions`

Fails:

```python
row_name = lambda row: row.name
```

Passes:

```python
def row_name(row: str) -> str:
    return row.strip()
```

## `optional-param-self-getter-fallback`

Fails:

```python
class A:
    def f(self, x=None):
        x = x if x is not None else self.default()
        return x
```

Passes:

```python
from std.record import record


@record
class Page:
    size: int

    def offset(self, number: int) -> int:
        return self.size * number
```

## `partial-blocking-call`

Fails:

```python
def counted(path):
    return blocking.call(partial(line_count, path, blank=False))
```

Passes:

```python
from pathlib import Path
from typing import Final
from zlib import compress

from std import blocking
from std.effect import Effect

resolved: Final = blocking.step(catching=OSError)(Path.resolve)


@blocking.step
def compacted(contents: bytes, *, level: int) -> bytes:
    return compress(contents, level=level)


def smallest(contents: bytes) -> Effect[bytes]:
    return contents >> compacted(level=9)


def required(path: Path) -> Effect[Path, OSError]:
    return path >> resolved(strict=True)
```

## `repeated-validation-calls`

Fails:

```python
def f(x):
    validate_name(x)
    validate_size(x)
```

Passes:

```python
from collections.abc import Callable, Iterable


def check(text: str, validators: Iterable[Callable[[str], None]]) -> None:
    for validate in validators:
        validate(text)
```

## `too-few-public-methods`

Fails:

```python
class Exporter:
    def __init__(self, root: str) -> None:
        self._root = root

    def render(self) -> bytes:
        return self._root.encode()
```

Passes:

```python
from pathlib import Path


def destination(root: Path, name: str) -> Path:
    return root / f"{name}.csv"
```

## `update-if-present-dict`

Fails:

```python
def f(updates, a, b):
    if a is not None:
        updates["a"] = a
    if b is not None:
        updates["b"] = b
```

Passes:

```python
from std.collections import FrozenOrderedDict, OrderedMapping


def updated(*, label: str, owner: str) -> OrderedMapping[str, str]:
    return FrozenOrderedDict.of({"label": label, "owner": owner})
```

## `verbose-none-default`

Fails:

```python
def f(x=None):
    if x is None:
        x = 1
    return x
```

Passes:

```python
def numbered(text: str, start: int = 1) -> str:
    return f"{start}. {text}"
```

## `wrapper-isvalid-oneliner`

Fails:

```python
import re


def is_valid_name(name: str) -> bool:
    return bool(re.fullmatch(r"\w+", name))
```

Passes:

```python
def is_valid_name(name: str) -> bool:
    return name.isidentifier()
```

## `yield-the-stream`

Fails:

```python
def events(payloads):
    found: list[object] = []
    for payload in payloads:
        try:
            found.append(parse_event(payload))
        except UnknownEventError:
            continue
    return tuple(found)
```

Passes:

```python
from collections.abc import Iterable, Iterator


def events(rows: Iterable[str]) -> Iterator[str]:
    for row in rows:
        if label := row.strip():
            yield label.upper()
```

## `accept-abstract`

Fails:

```python
def total(prices: list[int]) -> int:
    return sum(prices)
```

Passes:

```python
from std.collections import OrderedSequence


def total(prices: OrderedSequence[int]) -> int:
    return sum(prices)
```

## `attributes-are-declared`

Fails:

```python
class Marked:
    def applied(self, field, value):
        setattr(self, field, value)
```

Passes:

```python
from std.record import amend, record, to


@record
class Ticket:
    label: str


def marked(ticket: Ticket, label: str) -> Ticket:
    return amend(ticket, to(Ticket, label=label))
```

## `bool-numeric-triple-guard`

Fails:

```python
def f(x):
    return not isinstance(x, bool) and isinstance(x, int)
```

Passes:

```python
from typing import TypeGuard


def is_count(value: object) -> TypeGuard[int]:
    return isinstance(value, int) and not isinstance(value, bool)
```

## `classes-are-named`

Fails:

```python
class Held:
    def doubled(self):
        return type(self)(self.total * 2)
```

Passes:

```python
from std.record import record


@record
class Held:
    total: int

    def doubled(self) -> Held:
        return Held(total=self.total * 2)
```

## `closed-callables`

Fails:

```python
from collections.abc import Callable


def read(callback: Callable) -> None:
    pass
```

Passes:

```python
from collections.abc import Callable


def rendered(value: int, format_value: Callable[[int], str]) -> str:
    return format_value(value)
```

## `closed-typeddict`

Fails:

```python
from typing import TypedDict


class RowPayload(TypedDict):
    amount: int
```

Passes:

```python
from typing import TypedDict


class RowPayload(TypedDict, closed=True):
    amount: int
```

## `declared-class-hooks`

Fails:

```python
class Value:
    def __init_subclass__(cls):
        pass
```

Passes:

```python
from std.record import record


@record
class Token:
    text: str


def token(raw: str) -> Token:
    return Token(text=raw.strip())
```

## `deep-dict-access`

Fails:

```python
def f(d):
    return d["a"]["b"]["c"]["d"]
```

Passes:

```python
from pathlib import Path

from std.record import record


@record
class Build:
    cache: Path


@record
class Config:
    build: Build


def artifacts(config: Config) -> Path:
    return config.build.cache / "artifacts"
```

## `defensive-function-isinstance-heavy`

Fails:

```python
def f(a, b):
    if not isinstance(a, int):
        return 0
    if isinstance(b, str):
        return 1
    return 2
```

Passes:

```python
def line_item(label: str, quantity: int) -> str:
    return f"{quantity} x {label}"
```

## `defensive-function-nullable-heavy`

Fails:

```python
def f(a, b):
    if a is None:
        return 0
    if b is None:
        return 0
    return a + b
```

Passes:

```python
def total(price: int, quantity: int, *, tax: int) -> int:
    return price * quantity + tax
```

## `defensive-isinstance-raise-heavy`

Fails:

```python
def f(a, b, c):
    if not isinstance(a, int):
        raise TypeError
    if not isinstance(b, int):
        raise TypeError
    if not isinstance(c, int):
        raise TypeError
```

Passes:

```python
def cost(price: int, quantity: int, *, shipping: int) -> int:
    return price * quantity + shipping
```

## `defensive-isinstance-return`

Fails:

```python
def f(x):
    if not isinstance(x, int):
        return "error"
    return x
```

Passes:

```python
def next_page(page: int) -> int:
    return page + 1
```

## `defensive-none-return-heavy`

Fails:

```python
def f(a, b, c):
    if a is None:
        return None
    if b is None:
        return None
    if c is None:
        return None
    return a + b + c
```

Passes:

```python
def distance(start: int, end: int, *, scale: int) -> int:
    return (end - start) * scale
```

## `defensive-validator-returnmix`

Fails:

```python
def f(x, y):
    if not isinstance(x, int):
        return 0
    if y is None:
        return 1
    return x
```

Passes:

```python
def padded(width: int, padding: int) -> int:
    return width + 2 * padding
```

## `direct-attributes`

Fails:

```python
from std.record import record


@record
class Basket:
    _owner: str

    @property
    def owner(self) -> str:
        return self._owner
```

Passes:

```python
from std.record import record


@record
class Basket:
    owner: str
```

## `filesystem-path-type`

Fails:

```python
def read(path: str) -> bytes:
    return Path(path).read_bytes()
```

Passes:

```python
from pathlib import Path

from std.effect import Effect
from std.files import read


def contents(path: Path) -> Effect[bytes, OSError]:
    return path >> read
```

## `function-with-many-type-guards`

Fails:

```python
def f(a, b):
    if not isinstance(a, int):
        raise TypeError
    if not isinstance(b, int):
        raise TypeError
    return a + b
```

Passes:

```python
def dimensions(width: int, height: int) -> str:
    return f"{width} x {height}"
```

## `generic-with-any`

Fails:

```python
from typing import Any


def f(x: dict[str, Any]) -> int:
    return len(x)
```

Passes:

```python
from std.collections import OrderedMapping


def total(counts: OrderedMapping[str, int]) -> int:
    return sum(counts.values())
```

## `implicit-type-alias`

Fails:

```python
Items = list[int]
```

Passes:

```python
from std.collections import OrderedSequence

type Items = OrderedSequence[int]
```

## `isinstance-branch`

Fails:

```python
def label(value: str | int) -> str:
    if isinstance(value, str):
        return value.strip()
    return str(value)
```

Passes:

```python
def label(value: str | int) -> str:
    return str(value).strip()
```

## `isinstance-guard-raise`

Fails:

```python
def f(x):
    if not isinstance(x, int):
        raise TypeError
    return x
```

Passes:

```python
def next_count(count: int) -> int:
    return count + 1
```

## `isinstance-return-constructor`

Fails:

```python
def f(x):
    if isinstance(x, Path):
        return Path(x)
    return None
```

Passes:

```python
from decimal import Decimal


def amount(value: Decimal | int) -> Decimal:
    match value:
        case Decimal():
            return value
        case _:
            return Decimal(value)
```

## `isinstance-return-ladder`

Fails:

```python
def f(x):
    if isinstance(x, int):
        return "int"
    if isinstance(x, str):
        return "str"
    return "other"
```

Passes:

```python
def label(value: int | str) -> str:
    match value:
        case int():
            return "number"
        case _:
            return "text"
```

## `isinstance-then-bound-check`

Fails:

```python
def f(x):
    if not isinstance(x, int):
        raise TypeError
    if x < 0:
        raise ValueError
    return x
```

Passes:

```python
from typing import NewType

from std.result import Err, Ok, Result

Count = NewType("Count", int)


def count(value: int) -> Result[Count, ValueError]:
    if value < 0:
        return Err(ValueError())
    return Ok(Count(value))
```

## `long-tuple-unpacking`

Fails:

```python
def f(row):
    a, b, c, d, e = row
    return a + b + c + d + e
```

Passes:

```python
from std.record import record


@record
class Box:
    width: int
    height: int
    depth: int


def volume(box: Box) -> int:
    return box.width * box.height * box.depth
```

## `multi-none-or-chain`

Fails:

```python
def f(a, b):
    if a is None or b is None:
        return 0
    return a + b
```

Passes:

```python
def distance(start: int, stop: int) -> int:
    return stop - start
```

## `mutual-isinstance-or-and`

Fails:

```python
def f(left, right):
    if isinstance(left, int) or isinstance(right, int):
        return (
            isinstance(left, int) and isinstance(right, int) and left == right
        )
    return False
```

Passes:

```python
def same_number(left: object, right: object) -> bool:
    match left, right:
        case int(), int():
            return left == right
        case _:
            return False
```

## `name-the-fields`

Fails:

```python
def field_of(raw: str) -> tuple[str, str, str]:
    return raw
```

Passes:

```python
from std.record import record


@record
class Field:
    key: str
    separator: str
    value: str


def field_of(raw: str) -> Field:
    key, separator, value = raw.partition("=")
    return Field(key=key, separator=separator, value=value)
```

## `namespaces-are-declared`

Fails:

```python
def listed(target):
    return target.__dict__
```

Passes:

```python
from std.record import record


@record
class Item:
    title: str
    amount: int


def listing(item: Item) -> str:
    return f"{item.title} x {item.amount}"
```

## `no-dataclass`

Fails:

```python
@dataclass
class Point:
    across: int
```

Passes:

```python
from std.record import record


@record
class Point:
    across: int
    down: int
```

## `no-reflection`

Fails:

```python
def read(value):
    return value.__mro__
```

Passes:

```python
from std.record import record


@record
class Event:
    name: str


def label(event: Event) -> str:
    return event.name.upper()
```

## `own-hook-base`

Fails:

```python
from typing import final, override

from app.exporters import Exporter


@final
class CsvExporter(Exporter):
    @override
    def render(self) -> bytes: ...
```

Passes:

```python
from typing import Protocol


class Exporter(Protocol):
    def render(self) -> bytes: ...


def size(exporter: Exporter) -> int:
    return len(exporter.render())
```

## `path-composition`

Fails:

```python
target = Path(root, "config", name)
```

Passes:

```python
from pathlib import Path


def target(root: Path, name: str) -> Path:
    return root / "config" / name
```

## `per-method-assert-not-none`

Fails:

```python
class A:
    def f(self):
        assert self.conn is not None
        return self.conn
```

Passes:

```python
from std.record import record


@record
class Account:
    owner: str

    def greeting(self) -> str:
        return f"Hello {self.owner}"
```

## `records-come-from-std`

Fails:

```python
from dataclasses import field, replace
```

Passes:

```python
from std.record import amend, record, to


@record
class Order:
    total: int


def charged(order: Order, fee: int) -> Order:
    return amend(order, to(Order, total=order.total + fee))
```

## `redundant-coerce-to-str`

Fails:

```python
def f(x):
    return str(x) if x is not None else ""
```

Passes:

```python
def page_label(number: int) -> str:
    return str(number)
```

## `repeated-isinstance-validation`

Fails:

```python
def f(a, b):
    if not isinstance(a, int):
        raise TypeError
    if not isinstance(b, int):
        raise TypeError
    return a + b
```

Passes:

```python
def days_to_hours(days: int, extra_hours: int) -> int:
    return days * 24 + extra_hours
```

## `return-none-guard-ladder`

Fails:

```python
def f(a, b):
    if a:
        return None
    if b:
        return None
    return 1
```

Passes:

```python
from std.result import Err, Ok, Result


def discounted(price: int, credit: int) -> Result[int, ValueError]:
    if credit < 0 or credit > price:
        return Err(ValueError())
    return Ok(price - credit)
```

## `returncode-int-cast`

Fails:

```python
code = int(proc.returncode)
```

Passes:

```python
from subprocess import CompletedProcess


def exit_code(process: CompletedProcess[bytes]) -> int:
    return process.returncode
```

## `rewrap-the-domain-type`

Fails:

```python
from typing import NewType

Money = NewType("Money", Decimal)
Rate = NewType("Rate", Decimal)


def discounted(total: Money, *, rate: Rate) -> Decimal:
    return total * (1 - rate)
```

Passes:

```python
from decimal import Decimal
from typing import NewType

Money = NewType("Money", Decimal)


def doubled(total: Money) -> Decimal:
    return Money(total * 2)
```

## `stream-is-an-iterator`

Fails:

```python
def lines_of(source: Path) -> Iterable[str]:
    with source.open(encoding="utf-8") as handle:
        for line in handle:
            yield line.rstrip("\n")
```

Passes:

```python
from collections.abc import Iterable, Iterator


def lines_of(rows: Iterable[str]) -> Iterator[str]:
    return (row.removesuffix("\n") for row in rows)
```

## `stringly-typed-field`

Fails:

```python
@record
class Reads:
    files: FrozenList[str]
```

Passes:

```python
from pathlib import Path

from std.collections import FrozenList
from std.record import record


@record
class Reads:
    files: FrozenList[Path]
```

## `structural-inheritance`

Fails:

```python
import ast
from typing import final, override


@final
class CallCounter(ast.NodeVisitor):
    @override
    def __init__(self) -> None:
        super().__init__()

    @override
    def visit_Call(self, node: ast.Call) -> None:
        self.generic_visit(node)
```

Passes:

```python
from ast import Call, Module, walk


def call_count(tree: Module) -> int:
    return sum(1 for node in walk(tree) if isinstance(node, Call))
```

## `type-probe-ladder`

Fails:

```python
def f(x):
    if isinstance(x, int):
        g(x)
    if isinstance(x, str):
        h(x)
```

Passes:

```python
def heading(value: int | str) -> str:
    match value:
        case int():
            return f"Chapter {value}"
        case _:
            return value.upper()
```

## `type-tests-are-variants`

Fails:

```python
def named(node):
    if isinstance(node, Name):
        return node.value
    elif isinstance(node, Attribute):
        return node.attr
    return None
```

Passes:

```python
from typing import assert_never

from std.record import record


@record
class Name:
    value: str


@record
class Index:
    number: int


def label(node: Name | Index) -> str:
    match node:
        case Name(value=value):
            return value
        case Index(number=number):
            return f"#{number}"
        case _:
            assert_never(node)
```

## `type-the-reader-by-its-target`

Fails:

```python
names = FrozenList[str].of(found)
```

Passes:

```python
from collections.abc import Iterable

from std.collections import FrozenList, OrderedSequence


def names(found: Iterable[str]) -> OrderedSequence[str]:
    return FrozenList.of(found)
```

## `typeis-predicate`

Fails:

```python
class Row: ...


class UnpaidRow(Row): ...


def is_unpaid(row: Row) -> bool:
    return isinstance(row, UnpaidRow)
```

Passes:

```python
from typing import TypeIs


def is_text(value: object) -> TypeIs[str]:
    return isinstance(value, str)
```

## `defensive-fstring-raise-heavy`

Fails:

```python
def f(a, b, c):
    if a:
        raise ValueError(f"bad a {a}")
    if b:
        raise ValueError(f"bad b {b}")
    if c:
        raise ValueError(f"bad c {c}")
```

Passes:

```python
from std.record import record


@record
class Interval:
    start: int
    end: int


def duration(interval: Interval) -> int:
    return interval.end - interval.start
```

## `defensive-validator-function`

Fails:

```python
def f(x):
    if not isinstance(x, int):
        raise TypeError(f"not an int: {x}")
    return x
```

Passes:

```python
def doubled(amount: int) -> int:
    return amount * 2
```

## `double-guard-same-value`

Fails:

```python
def f(x):
    if not isinstance(x, str):
        raise TypeError
    if not x:
        raise ValueError
    return x
```

Passes:

```python
from std.result import Err, Ok, Result


def require_text(value: str) -> Result[str, ValueError]:
    if not value:
        return Err(ValueError())
    return Ok(value)
```

## `empty-exception-subclass`

Fails:

```python
class ParseError(Exception):
    pass
```

Passes:

```python
from typing import final

from std.record import error


@final
@error
class ParseError(Exception):
    line: int
```

## `go-style-err-tuple-return`

Fails:

```python
def f(x):
    if not x:
        return None, "empty"
    return x, None
```

Passes:

```python
from std.result import Err, Ok, Result


def label(raw: str) -> Result[str, ValueError]:
    if not raw:
        return Err(ValueError())
    return Ok(raw)
```

## `lbyl-isfile-before-open`

Fails:

```python
if os.path.isfile(path):
    with open(path) as f:
        read(f)
```

Passes:

```python
from pathlib import Path

from std.effect import Effect
from std.files import read


def contents(path: Path) -> Effect[bytes, OSError]:
    return path >> read
```

## `no-try-except`

Fails:

```python
def read(path: Path) -> Result[str, OSError]:
    try:
        return Ok(path.read_text())
    except OSError as error:
        return Err(error)
```

Passes:

```python
from std.result import catching


@catching(ValueError)
def quantity(text: str) -> int:
    return int(text)
```

## `raise-guard-ladder`

Fails:

```python
def f(a, b):
    if a:
        raise ValueError
    if b:
        raise TypeError
    return a
```

Passes:

```python
from std.record import record


@record
class Rectangle:
    width: int
    height: int


def area(rectangle: Rectangle) -> int:
    return rectangle.width * rectangle.height
```

## `repeated-if-return-error`

Fails:

```python
def f(a, b):
    if a:
        return "error: a"
    if b:
        return "error: b"
    return ""
```

Passes:

```python
from std.result import Err, Ok, Result


def validated(text: str) -> Result[str, ValueError]:
    if not text or not text.isidentifier():
        return Err(ValueError())
    return Ok(text)
```

## `tuple-value-err-caller-unpack`

Fails:

```python
def f(x):
    value, error = parse(x)
    if error:
        return error
    return value
```

Passes:

```python
from typing import assert_never

from std.result import Err, Ok, Result


def described(result: Result[int, str]) -> str:
    match result:
        case Err(problem):
            return problem
        case Ok(value):
            return str(value)
        case _:
            assert_never(result)
```

## `imports-keep-their-names`

Fails:

```python
import numpy as np
```

Passes:

```python
from decimal import Decimal


def amount(raw: str) -> Decimal:
    return Decimal(raw)
```

## `static-imports`

Fails:

```python
if fast:
    import math
```

Passes:

```python
from math import hypot


def length(width: int, height: int) -> float:
    return hypot(width, height)
```

## `static-modules`

Fails:

```python
from importlib import import_module
```

Passes:

```python
from decimal import Decimal


def price(text: str) -> Decimal:
    return Decimal(text)
```

## `telemetry-configured-once`

Fails:

```python
import opentelemetry.sdk.trace as sdk
```

Passes:

```python
from std.effect import Effect, Environment, Scope, TracerPort, Unset
from std.telemetry import written


def traces() -> Effect[TracerPort, OSError | Unset, Scope | Environment]:
    return written("checkout")
```

## `command-record-parser`

Fails:

```python
parser.add_argument("--depth", type=int)
```

Passes:

```python
from std.files import STDOUT
from std.program import ARGV, Option, Positional, parsed, program
from std.record import record
from std.stream import step


@record
class Show:
    name: Positional[str] = Positional(text="symbol to show")
    depth: Option[int] = Option(default=1, text="maximum hops")


@step
def shown(given: Show) -> str:
    return f"{given.name} to depth {given.depth}\n"


def main() -> int:
    return ARGV >> parsed(Show) >> shown >> STDOUT > program
```

## `comprehension-past-a-guard`

Fails:

```python
def amounts(rows):
    found: list[int] = []
    for line in rows:
        value = try_parse(line)
        if value is None:
            continue
        found.append(value)
    return tuple(found)
```

Passes:

```python
from collections.abc import Iterable, Iterator


def amounts(rows: Iterable[str]) -> Iterator[int]:
    return (int(text) for line in rows if (text := line.strip()).isdecimal())
```

## `consume-iterator-once`

Fails:

```python
def consume(rows):
    values = iter(rows)
    first = tuple(values)
    return tuple(values)
```

Passes:

```python
from collections.abc import Iterable

from std.collections import FrozenList


def total_and_count(rows: Iterable[int]) -> tuple[int, int]:
    values = FrozenList.of(rows)
    return sum(values), len(values)
```

## `dict-get-empty-string-default`

Fails:

```python
def f(data, key):
    value = data.get(key, "")
    if value:
        return value
    return "none"
```

Passes:

```python
from std.collections import OrderedMapping


def title(data: OrderedMapping[str, str], key: str) -> str:
    if (value := data.get(key)) is not None:
        return value
    return "Untitled"
```

## `fold-the-accumulator`

Fails:

```python
def total_of(rows):
    total = 0
    for row in rows:
        total += row
    return total
```

Passes:

```python
from collections.abc import Iterable


def total_of(rows: Iterable[int]) -> int:
    return sum(rows)
```

## `for-range-len`

Fails:

```python
for i in range(len(xs)):
    f(i, xs[i])
```

Passes:

```python
from collections.abc import Iterable, Iterator


def numbered(rows: Iterable[str]) -> Iterator[str]:
    return (f"{i}. {text}" for i, text in enumerate(rows, start=1))
```

## `get-then-none-check`

Fails:

```python
def f(d):
    v = d.get("k")
    if v is None:
        return 0
    return v
```

Passes:

```python
from std.collections import OrderedMapping


def amount(rows: OrderedMapping[str, int]) -> int:
    match rows.get("k"):
        case None:
            return 0
        case found:
            return found
```

## `hand-built-relation`

Fails:

```python
def f(pairs):
    found = {}
    for key, value in pairs:
        found.setdefault(key, set()).add(value)
    return found
```

Passes:

```python
from collections.abc import Iterable

from std.collections import Relation
from std.consumers import related


def owners(pairs: Iterable[tuple[str, str]]) -> Relation[str, str]:
    return pairs ^ related()
```

## `len-as-condition`

Fails:

```python
ok = len(xs) == 0
```

Passes:

```python
from std.collections import OrderedSequence


def heading(rows: OrderedSequence[str]) -> str:
    if not rows:
        return "empty"
    return f"{len(rows)} rows"
```

## `len-comparison`

Fails:

```python
ok = len(xs) > 0
```

Passes:

```python
from std.collections import OrderedSequence


def summary(rows: OrderedSequence[str]) -> str:
    if rows:
        return ", ".join(rows)
    return "none"
```

## `list-dict-keys`

Fails:

```python
ks = list(d.keys())
```

Passes:

```python
from std.collections import FrozenList, OrderedMapping, OrderedSequence


def keys(index: OrderedMapping[str, int]) -> OrderedSequence[str]:
    return FrozenList.of(index)
```

## `list-map-filter`

Fails:

```python
def f(xs):
    return list(map(str, xs))
```

Passes:

```python
from collections.abc import Iterable

from std.collections import FrozenList, OrderedSequence


def labels(values: Iterable[int]) -> OrderedSequence[str]:
    return FrozenList.of(str(value) for value in values if value > 0)
```

## `manual-dict-counter-if-else`

Fails:

```python
def f(words):
    counts = {}
    for word in words:
        if word in counts:
            counts[word] += 1
        else:
            counts[word] = 1
    return counts
```

Passes:

```python
from collections.abc import Iterable

from std.collections import OrderedMapping
from std.consumers import tallied


def counts(words: Iterable[str]) -> OrderedMapping[str, int]:
    return words ^ tallied()
```

## `manual-find-return-none`

Fails:

```python
def f(items):
    for item in items:
        if item.ok:
            return item
    return None
```

Passes:

```python
from collections.abc import Iterable


def first_positive(values: Iterable[int]) -> int | None:
    return next((value for value in values if value > 0), None)
```

## `materialize-then-sort-return`

Fails:

```python
def f(items):
    names = [item.name for item in items]
    return sorted(names)
```

Passes:

```python
from collections.abc import Iterable

from std.collections import FrozenList, OrderedSequence


def ordered(names: Iterable[str]) -> OrderedSequence[str]:
    return FrozenList.of(sorted(name.strip() for name in names))
```

## `none-continue-in-loop`

Fails:

```python
def f(items):
    for item in items:
        if item is None:
            continue
        g(item)
```

Passes:

```python
from collections.abc import Iterable, Iterator


def labels(items: Iterable[str | None]) -> Iterator[str]:
    return (item.upper() for item in items if item is not None)
```

## `operator-item-access`

Fails:

```python
from operator import getitem

value = getitem(items, key)
```

Passes:

```python
from std.collections import OrderedMapping


def title(items: OrderedMapping[str, str]) -> str | None:
    return items.get("title")
```

## `readability-budget`

Fails:

```python
cells = [
    c
    for row in grid
    for c in row
    if c.visible and c.owner == player and not c.frozen
]
```

Passes:

```python
from collections.abc import Iterable, Iterator

from std.record import record


@record
class Cell:
    owner: str
    contents: str


def selectable(cell: Cell, player: str) -> bool:
    return cell.owner == player and not cell.contents


def choices(grid: Iterable[Cell], player: str) -> Iterator[Cell]:
    return (cell for cell in grid if selectable(cell, player))
```

## `repetitive-list-append-elif`

Fails:

```python
def f(codes):
    labels = []
    for code in codes:
        if code == 1:
            labels.append("one")
        elif code == 2:
            labels.append("two")
        elif code == 3:
            labels.append("three")
    return labels
```

Passes:

```python
from collections.abc import Iterable
from typing import Final

from std.collections import FrozenList, FrozenOrderedDict, OrderedSequence

LABELS: Final = FrozenOrderedDict.of({1: "open", 2: "closed"})


def labels(codes: Iterable[int]) -> OrderedSequence[str]:
    return FrozenList.of(
        label for code in codes if (label := LABELS.get(code)) is not None
    )
```

## `sorted-dict-keys-wrap`

Fails:

```python
ks = sorted(d.keys())
```

Passes:

```python
from std.collections import FrozenList, OrderedMapping, OrderedSequence


def sorted_names(amounts: OrderedMapping[str, int]) -> OrderedSequence[str]:
    return FrozenList.of(sorted(amounts))
```

## `sorted-key-indexed-dict-comprehension`

Fails:

```python
d2 = {k: d[k] for k in sorted(d.keys())}
```

Passes:

```python
from std.collections import FrozenOrderedDict, OrderedMapping


def ordered(values: OrderedMapping[str, int]) -> OrderedMapping[str, int]:
    pairs = sorted(values.items())
    return FrozenOrderedDict.of_pairs(pairs)
```

## `sorted-list-comprehension-wrap`

Fails:

```python
ys = sorted([f(x) for x in xs])
```

Passes:

```python
from collections.abc import Iterable

from std.collections import FrozenList, OrderedSequence


def ranked(words: Iterable[str]) -> OrderedSequence[int]:
    return FrozenList.of(sorted(len(word) for word in words))
```

## `stateless-fields`

Fails:

```python
@dataclass(frozen=True, slots=True, kw_only=True)
class Record:
    values: tuple[Iterator[int], ...]
```

Passes:

```python
from collections.abc import Iterator

from std.collections import FrozenList
from std.record import record


@record
class Rows:
    values: FrozenList[int]

    def positive(self) -> Iterator[int]:
        return (value for value in self.values if value > 0)
```

## `tokenizer-char-append-branch`

Fails:

```python
class Lexer:
    def step(self, token):
        self.tokens.append(token)
        self.pos += 1
```

Passes:

```python
from collections.abc import Iterator
from typing import Final

from std.collections import FrozenOrderedDict

TOKENS: Final = FrozenOrderedDict.of({"+": "plus", "-": "minus"})


def tokens(text: str) -> Iterator[str]:
    return (token for char in text if (token := TOKENS.get(char)) is not None)
```

## `triple-attr-none-default-chain`

Fails:

```python
def f(data):
    name = data.get("name", "") or "anonymous"
    g(name)
```

Passes:

```python
from std.collections import OrderedMapping


def author(data: OrderedMapping[str, str]) -> str:
    return data.get("name", "anonymous")
```

## `unnecessary-list-call`

Fails:

```python
for x in list(xs):
    f(x)
```

Passes:

```python
from collections.abc import Callable, Iterable


def emit_all(words: Iterable[str], emit: Callable[[str], None]) -> None:
    for word in words:
        emit(word)
```

## `verbose-dict-key-access`

Fails:

```python
def f(d):
    v = None
    if "name" in d:
        v = d["name"]
    return v
```

Passes:

```python
from std.collections import OrderedMapping


def title(row: OrderedMapping[str, str]) -> str | None:
    return row.get("name")
```

## `verbose-missing-remove-loop`

Fails:

```python
def f(required, target):
    missing = list(required)
    for item in required:
        if item in target:
            missing.remove(item)
    return missing
```

Passes:

```python
from collections.abc import Iterable

from std.collections import FrozenList, OrderedSequence, OrderedSet


def missing(
    required: Iterable[str],
    present: OrderedSet[str],
) -> OrderedSequence[str]:
    return FrozenList.of(item for item in required if item not in present)
```

## `zip-pairs-by-position`

Fails:

```python
for x, y in zip(xs, ys):
    f(x, y)
```

Passes:

```python
from std.collections import OrderedMapping


def total(prices: OrderedMapping[str, int]) -> int:
    return sum(prices.values())
```

## `double-conversion-int-float`

Fails:

```python
n = int(float(x))
```

Passes:

```python
def quantity(text: str) -> int:
    return int(text)
```

## `duplicate-regex-return`

Fails:

```python
def kind(text):
    if re.search("a", text):
        return 1
    if re.search("b", text):
        return 1
    return 0
```

Passes:

```python
from re import search


def archived(name: str) -> bool:
    return search(r"\.(zip|tar)$", name) is not None
```

## `join-list-comprehension`

Fails:

```python
s = "".join([str(x) for x in xs])
```

Passes:

```python
from collections.abc import Iterable


def digits(values: Iterable[int]) -> str:
    return "".join(str(number) for number in values)
```

## `manual-bool-str-parse`

Fails:

```python
def f(val):
    out = None
    if val == "true":
        out = True
    elif val == "false":
        out = False
    return out
```

Passes:

```python
from enum import Enum, auto
from typing import Final

from std.collections import FrozenOrderedDict


class Power(Enum):
    ON = auto()
    OFF = auto()


STATES: Final = FrozenOrderedDict.of({"true": Power.ON, "false": Power.OFF})


def power(text: str) -> Power | None:
    return STATES.get(text)
```

## `manual-float-dot-check`

Fails:

```python
def f(val):
    out = 0.0
    if "." in val:
        out = float(val)
    return out
```

Passes:

```python
from std.result import catching


@catching(ValueError)
def amount(text: str) -> float:
    return float(text)
```

## `manual-line-continuation-join`

Fails:

```python
def f(parts):
    line = ""
    for part in parts:
        line += " " + part
    return line
```

Passes:

```python
from collections.abc import Iterable


def line(parts: Iterable[str]) -> str:
    return " ".join(parts)
```

## `manual-quote-strip`

Fails:

```python
def f(val):
    out = val
    if val.startswith('"') and val.endswith('"'):
        out = val[1:-1]
    return out
```

Passes:

```python
def unquoted(text: str) -> str:
    return text.strip('"')
```

## `manual-removeprefix-replace`

Fails:

```python
t = s.replace(p, "") if s.startswith(p) else s
```

Passes:

```python
def label(text: str) -> str:
    return text.removeprefix("Name ")
```

## `oswalk-relpath-sep-replace`

Fails:

```python
import os


def f(root):
    for base, _dirs, files in os.walk(root):
        for name in files:
            g(
                os.path.relpath(os.path.join(base, name), root).replace(
                    os.sep, "/"
                )
            )
```

Passes:

```python
from collections.abc import Iterable, Iterator
from pathlib import Path


def relative_names(root: Path, files: Iterable[Path]) -> Iterator[str]:
    return (entry.relative_to(root).as_posix() for entry in files)
```

## `redundant-blank-check`

Fails:

```python
def f(lines):
    for line in lines:
        if line.isspace() or not line:
            continue
        text = line.strip()
        if not text:
            continue
        g(text)
```

Passes:

```python
from collections.abc import Iterable, Iterator


def nonblank(lines: Iterable[str]) -> Iterator[str]:
    return (text for line in lines if (text := line.strip()))
```

## `suffix-slice-removesuffix`

Fails:

```python
stem = name[: -len(".py")]
```

Passes:

```python
def module_name(name: str) -> str:
    return name.removesuffix(".py")
```

## `verbose-string-concat-str`

Fails:

```python
s = str(x) + str(y)
```

Passes:

```python
def initials(first: str, last: str) -> str:
    return f"{first}{last}"
```

## `verbose-string-literal-plus-str`

Fails:

```python
s = "n=" + str(x)
```

Passes:

```python
def quantity(count: int) -> str:
    return f"n={count}"
```

## `verbose-type-conversion-chain`

Fails:

```python
s = str(int(x))
```

Passes:

```python
def parsed_count(text: str) -> int:
    return int(text)
```

## `assert-meaningful`

Fails:

```python
def test_compute(value: int) -> None:
    assert True, "constant"
```

Passes:

```python
def subtotal(price: int, quantity: int) -> int:
    return price * max(0, quantity)


def test_subtotal_includes_each_item() -> None:
    assert subtotal(4, 3) == 12
```

## `no-monkeypatch`

Fails:

```python
def test_reads(monkeypatch):
    monkeypatch.setenv("PATH", "/bin")
```

Passes:

```python
from std.collections import FrozenOrderedDict, OrderedMapping


def profile(environment: OrderedMapping[str, str]) -> str:
    return environment.get("PROFILE", "default")


def test_profile_uses_the_supplied_environment() -> None:
    settings = FrozenOrderedDict.of({"PROFILE": "local"})
    assert profile(settings) == "local"
```

## `setup-from-helpers`

Fails:

```python
@pytest.fixture(autouse=True)
def reset():
    clear()
```

Passes:

```python
from std.record import record


@record
class Cart:
    items: int

    def added(self) -> Cart:
        return Cart(items=self.items + 1)


def empty_cart() -> Cart:
    return Cart(items=0)


def test_adding_one_item() -> None:
    cart = empty_cart()
    assert cart.added().items == 1
```

## `starts-own-program`

Fails:

```python
def ran(case: Case, example: Path, project: Path, gate: Gate) -> Ran:
    lay(example, case, project)
    done = gate(project, "commit", f"--checks={case.unit}")
    return Ran(done.outcome(case.unit))
```

Passes:

```python
def display_name(raw: str) -> str:
    return raw.strip() or "anonymous"


def test_blank_name_uses_default() -> None:
    assert display_name("  ") == "anonymous"
```

## `pure-import-time`

Fails:

```python
def register():
    pass


register()
```

Passes:

```python
from collections.abc import Callable


def start(register: Callable[[str], None]) -> None:
    register("csv")
```

## `static-builtins`

Fails:

```python
from builtins import compile as build

build("1", "input", "eval")
```

Passes:

```python
def perimeter(width: int, height: int) -> int:
    return (width + height) * 2
```

## `clock-read`

Fails:

```python
def due() -> bool:
    return datetime.now() > DEADLINE
```

Passes:

```python
from datetime import datetime


def due(now: datetime, *, deadline: datetime) -> bool:
    return now >= deadline
```

## `core-no-raise`

Fails:

```python
def compute():
    raise ValueError("input")
```

Passes:

```python
from std.result import Err, Ok, Result


def compute(text: str) -> Result[int, str]:
    if not text.isdecimal():
        return Err("input")
    return Ok(int(text))
```

## `core-no-while`

Fails:

```python
def compute():
    while True:
        break
```

Passes:

```python
from collections.abc import Iterable


def total(values: Iterable[int]) -> int:
    return sum(values)
```

## `handle-results`

Fails:

```python
def compute():
    _ = compute()
```

Passes:

```python
from typing import assert_never

from std.result import Err, Ok, Result


def described(found: Result[int, str]) -> str:
    match found:
        case Err(problem):
            return problem
        case Ok(count):
            return f"{count} items"
        case _:
            assert_never(found)
```

## `the-core-touches-nothing`

Fails:

```python
x = open
```

Passes:

```python
from datetime import datetime


def is_expired(expires_at: datetime, *, now: datetime) -> bool:
    return expires_at < now
```

## `typeddict-in-shell`

Fails:

```python
class Payload(TypedDict):
    word: str
    count: int
```

Passes:

```python
from std.record import record


@record
class Tally:
    word: str
    count: int
```
